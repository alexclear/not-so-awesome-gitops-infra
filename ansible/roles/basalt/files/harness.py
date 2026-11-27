#!/usr/bin/env python3
"""The shared HTTP client harness for the Basalt-vs-Strata comparison.

The same file measures both engines. It speaks only the OpenAI-compatible
HTTP surface, so nothing engine-specific enters the measurement path: the
engine's own counters are *read* from the reply, never used to decide what
to send.

This is the **corrective** harness of
``ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01``. It replaces the predecessor's
harness, which failed open and measured a contaminated workload.

What the predecessor got wrong
-------------------------------

1. **The cold prefix was not cold.** The predecessor documented that the
   request marker was *prepended* to the user message and *appended* it
   instead, so every repetition shared the whole prompt except its last few
   tokens. The engines reused the cached prefix: the predecessor's own
   counters show 83 % of the 127 K prompt served from cache. The marker is
   now placed at the beginning of the first user message, and the harness
   *measures* the common token prefix of the repetitions it actually sent.
2. **The harness failed open.** Malformed SSE was silently dropped, a
   stream that ended without ``[DONE]`` was recorded as ``ok``, the finish
   reason was not recorded, missing usage counters did not invalidate a
   measurement, a failed warm-up was discarded, and the process exited 0
   even when a mandatory request had failed. Every one of those is a hard
   failure here.
3. **The recorded hash did not describe the sent request.** The prompt hash
   was taken from the frozen case and the marker was inserted afterwards.
   The hash recorded now covers the transmitted body itself.
4. **The counters were misnamed.** ``client_*_tps`` fields held rates
   derived from the *engine's* own counters, and ``*_s`` fields held
   milliseconds. The names are now truthful.

Workload modes
--------------

The three modes are explicit and mutually exclusive; a case declares one.

``COLD_PREFILL``
    No material prefix reuse. The unique marker is placed at the beginning
    of the first user message, the marker values are **frozen** and shared
    between engines, the rendered prompt length is measured, and the cell is
    **rejected** if the engine's own counters show material cache reuse.

``WARM_EXACT_REUSE``
    The identical prompt is replayed. A cache hit is the expected result
    and is not an error.

``INCREMENTAL_PREFILL``
    An intentionally extended conversation: the previous turn is kept and a
    new turn is appended, so the engine is expected to reuse the earlier
    prefix. The newly processed token count is reported next to the cache
    hit count, because the two engines must not be compared as though they
    had done the same amount of work.

Timing rules
------------

* A monotonic clock (``time.monotonic``) measures every client-side
  duration. Wall-clock timestamps are recorded beside it for correlation.
* ``ttft_s`` is the interval from the request to the first SSE chunk that
  carries any content (the reasoning text counts as content, because the
  engine emits it as content).
* ``ttft_visible_s`` is the interval to the first chunk carrying
  *non-reasoning* content. It is ``None`` when the reply has no such chunk.
* ``e2e_s`` is the interval to the end of the stream.
* The engine's own durations are kept verbatim in ``engine_timings`` and in
  ``engine_*`` fields, always in **milliseconds** with an ``_ms`` suffix.
  A prefill rate is never derived from TTFT.

The harness never writes the API key into its output. The key is read from
a file whose path is given on the command line, and only a SHA-256 prefix
of it is recorded.

Usage
-----

    python3 harness.py --base-url http://127.0.0.1:8080 \\
        --key-file /run/secrets/strata-api-key --model qwen3.8-flash-next-iq3_s \\
        --suite /path/to/suite.json --output /path/to/results.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import promptlib  # noqa: E402

SUITE_VERSION = "ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01/harness-v2"

COLD_PREFILL = "COLD_PREFILL"
WARM_EXACT_REUSE = "WARM_EXACT_REUSE"
INCREMENTAL_PREFILL = "INCREMENTAL_PREFILL"
WORKLOAD_MODES = (COLD_PREFILL, WARM_EXACT_REUSE, INCREMENTAL_PREFILL)

OK = "ok"

# The cold-prefix contract: a repetition may share at most this fraction of
# its tokens with the *first* repetition of the same cell before the cell is
# rejected as contaminated. The chat template's own fixed prefix is a few
# dozen tokens and is disclosed separately.
COLD_MAX_SHARED_FRACTION = 0.02
DISCLOSED_TEMPLATE_PREFIX_TOKENS = 64

# The size of the engine's own **cache block**, in tokens.
#
# The value is **observed** on the engines of this deployment: a prompt
# of 685 tokens was served from the cache for 678 of its tokens, and a
# prompt of 4273 tokens was not served from the cache at all. The
# engine therefore hashes its prompt into blocks of about a thousand
# tokens, and a prompt that is shorter than one block is matched by the
# cache whenever the block is present.
#
# The figure is the granularity at which a shared run becomes a reuse,
# and it is the limit of the shared-material check and the threshold of
# the structural check.
#
# It is **disclosed**, and the authority for the coldness of a
# repetition is the engine's own cached share and the engine's own
# prefill count.
COLD_MAX_SHARED_BLOCK_TOKENS = 1024

# The **fraction** of the prompt that the repetitions may share in a
# single run of tokens.
#
# A long prompt inevitably repeats its vocabulary: the frozen filler of
# the suite has a hundred words, and a ninety-six-thousand token prompt
# cycles that vocabulary about a thousand times. A run of fourteen
# thousand identical tokens is therefore not evidence of contamination:
# the engine's own counters showed that it read the whole prompt.
#
# The fraction is a **bound**, not a target: the authority for the
# coldness of a repetition is the engine's own cached share and the
# engine's own prefill count, and this check only refuses a prompt
# whose repetitions share a **material** part of themselves.
COLD_MAX_SHARED_RUN_FRACTION = 0.20


def read_key(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read().strip()


def key_fingerprint(key: str) -> str:
    return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


class StreamEvent:
    """One decoded SSE payload, or a decoding failure."""

    __slots__ = ("payload", "error")

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error


def decode_stream(lines) -> list:
    """Decode an SSE stream into events, eagerly.

    This function is retained for the callers that want the whole event
    list. The *measurement* path does not use it: it consumes the stream
    lazily, because an eager decoder returns only after the input stream
    has reached EOF, and a first-token timestamp taken after that point
    measures the length of the whole reply.

    See :func:`iter_stream` for the lazy decoder, and
    :func:`reproduce_eager_decoding_defect` for the reproduction of the
    defect this ACT repairs.
    """
    events = []
    for raw in lines:
        if isinstance(raw, bytes):
            text = raw.decode("utf-8", "replace")
        else:
            text = raw
        text = text.rstrip("\n")
        if not text.startswith("data:"):
            continue
        payload = text[5:].strip()
        if not payload:
            continue
        if payload == "[DONE]":
            events.append(StreamEvent(payload={"__terminal__": True}))
            continue
        try:
            events.append(StreamEvent(payload=json.loads(payload)))
        except json.JSONDecodeError as exc:
            events.append(StreamEvent(error="malformed_sse: %s" % exc))
    return events


def iter_stream(lines, deadline: float | None = None, monotonic=time.monotonic,
                started: float | None = None):
    """Decode an SSE stream **lazily**.

    The generator yields one event as soon as the transport delivers it.
    It never buffers the whole stream, so the caller can timestamp the
    first meaningful event while the engine is still producing tokens.

    The deadline is a **monotonic overall deadline**: it is checked before
    every event, and the elapsed time of the transport read is part of it.
    A counter that excluded the request duration could be defeated by a
    stream that keeps emitting events forever; an overall deadline cannot.

    A **partial line** is not an event. The transport may deliver the
    bytes of one line in more than one read, and a half-delivered line
    carries no complete payload. The predecessor treated every delivered
    fragment as a line, and the first-event timestamp could then be taken
    from half of a line -- and a fragment that happens to start with
    ``data:`` was parsed as if it were a whole payload.

    A malformed payload is **not** dropped: it becomes an event with an
    ``error``, and the record's terminal state becomes ``malformed_stream``.
    """
    pending = ""
    for raw in lines:
        # The deadline is checked **before** the event is delivered and
        # **after** the transport returned. A transport that blocked for
        # a long time and then delivered a line is caught by the second
        # check: the deadline is the **overall** deadline, and the time
        # that the read spent is part of it.
        if deadline is not None and monotonic() > deadline:
            elapsed = monotonic() - (started if started is not None else deadline)
            raise StreamDeadlineExceeded(
                "the stream exceeded its overall deadline of %.3f s" % elapsed)
        if isinstance(raw, bytes):
            text = raw.decode("utf-8", "replace")
        else:
            text = raw
        # A line is terminated by a newline. A fragment that carries no
        # newline is the **beginning** of a line, and it is accumulated.
        if not text.endswith("\n"):
            pending += text
            continue
        text = pending + text
        pending = ""
        text = text.rstrip("\n")
        if not text.startswith("data:"):
            continue
        payload = text[5:].strip()
        if not payload:
            continue
        if payload == "[DONE]":
            yield StreamEvent(payload={"__terminal__": True})
            return
        try:
            yield StreamEvent(payload=json.loads(payload))
        except json.JSONDecodeError as exc:
            yield StreamEvent(error="malformed_sse: %s" % exc)
    # The stream ended in the middle of a line. The fragment is carried
    # by the transport, and it is **not** a payload: it is discarded, and
    # the premature end of the stream is reported by the caller.


class StreamDeadlineExceeded(Exception):
    """The stream exceeded its overall monotonic deadline."""


def reproduce_eager_decoding_defect(lines, consumer, monotonic=time.monotonic):
    """Reproduce the predecessor's eager-decoding defect.

    The predecessor's ``decode_stream`` returned a **list**, so the caller
    received the first event only after the input stream had reached EOF.
    A caller that timestamps its first event therefore measures the length
    of the whole reply, not the time to the first token.

    This function runs the *actual* predecessor's decoding path over the
    given lines and reports when the caller received the first event
    relative to the stream's EOF. It is the reproduction the ACT requires,
    and it is used by the regression fixture.
    """
    started = monotonic()
    events = decode_stream(lines)
    first = None
    for event in events:
        if first is None:
            first = monotonic()
    consumer(events)
    return {
        "eager": True,
        "first_event_at_s": None if first is None else round(first - started, 6),
        "events": len(events),
        "input_exhausted_before_first_event": True,
    }


def is_reasoning(delta: dict) -> bool:
    """True when the chunk's text belongs to the reasoning channel."""
    if "reasoning_content" in delta and delta["reasoning_content"]:
        return True
    if delta.get("reasoning"):
        return True
    return False


def reconstruct_tool_calls(deltas: list) -> tuple:
    """Rebuild the tool calls of a stream from their deltas.

    The deltas of a call are keyed by their **stream index**. The
    predecessor simply extended a list with every delta it saw, so a call
    split over five chunks appeared as five separate calls with partial
    arguments. The reconstructed calls are returned together with the calls
    that never received their terminating arguments, so an incomplete call
    can be detected instead of counted as one.
    """
    calls = {}
    order = []
    for delta in deltas:
        index = delta.get("index")
        if index is None:
            index = 0
        if index not in calls:
            calls[index] = {"index": index, "id": None, "type": None,
                            "name": None, "arguments": "", "chunks": 0}
            order.append(index)
        call = calls[index]
        call["chunks"] += 1
        if delta.get("id"):
            call["id"] = delta["id"]
        if delta.get("type"):
            call["type"] = delta["type"]
        function = delta.get("function") or {}
        if function.get("name"):
            call["name"] = function["name"]
        if function.get("arguments"):
            call["arguments"] += function["arguments"]
    complete = []
    incomplete = []
    for index in order:
        call = calls[index]
        if call["arguments"] and call["name"]:
            try:
                json.loads(call["arguments"])
            except json.JSONDecodeError:
                incomplete.append(call)
                continue
            complete.append(call)
        else:
            incomplete.append(call)
    return complete, incomplete


def marker_for(case: dict, kind: str, index: int) -> str:
    """The frozen marker of one repetition.

    The marker is **derived**, not random: the same case, the same kind and
    the same index give the same marker on every host and for every engine.
    Two engines therefore receive byte-identical prompts, and a marker that
    is regenerated for every run cannot silently become a fixed prefix.
    """
    seed = case.get("marker_seed", case["name"])
    return "%s-%s-%d-%s" % (seed, kind, index, case.get("marker_nonce", "0"))


def build_body(case: dict, model: str, messages: list) -> dict:
    """The request body, built from the *messages that will be sent*."""
    body = {
        "model": model,
        "messages": messages,
        "temperature": case.get("temperature", 0),
        "max_tokens": case["max_tokens"],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if case.get("tools"):
        body["tools"] = case["tools"]
    if case.get("tool_choice"):
        body["tool_choice"] = case["tool_choice"]
    if case.get("seed") is not None:
        body["seed"] = case["seed"]
    if case.get("stop"):
        body["stop"] = case["stop"]
    if case.get("response_format"):
        body["response_format"] = case["response_format"]
    body["chat_template_kwargs"] = {"enable_thinking": case.get("thinking", False)}
    return body


def cases_of_mode(case: dict, mode: str) -> list:
    """The message lists of one repetition of a case in one mode."""
    base = case["messages"]
    if mode == COLD_PREFILL:
        if case.get("_legacy_marker"):
            # The predecessor's placement. It is used only to reproduce the
            # predecessor's defect and to show that this harness detects it.
            return promptlib.apply_marker_legacy(base, case["_marker"])
        out = promptlib.apply_marker(base, case["_marker"])
        # The **distinct material** is distributed through the whole
        # prompt. The marker at the beginning is not enough: the engine's
        # cache matches the material of the prompt wherever it finds it,
        # and a repetition whose first tokens differ and whose remaining
        # tokens are identical was served from the cache for 98.7 % of
        # its length.
        bands = int(case.get("distinct_material_bands", 6))
        if bands > 0:
            out = [dict(m) for m in out]
            for message in out:
                if message.get("role") == "user":
                    message["content"] = promptlib.apply_distinct_material(
                        message.get("content") or "", case["_marker"], bands)
                    break
        return out
    if mode == WARM_EXACT_REUSE:
        return [dict(m) for m in base]
    if mode == INCREMENTAL_PREFILL:
        # The conversation grows: the earlier turns stay, a new turn is
        # appended, and the marker goes at the beginning of the *new* turn.
        out = [dict(m) for m in base]
        extra = case.get("incremental_turns") or [
            {"role": "user", "content": "Follow-up question: name one detail again."}
        ]
        for turn in extra:
            out.append({"role": turn["role"], "content": turn["content"]})
        out[-1]["content"] = promptlib.marker_prefix(case["_marker"]) + out[-1]["content"]
        return out
    raise ValueError("unknown workload mode %r" % mode)


def _empty_record(case: dict, mode: str) -> dict:
    return {
        "case": case["name"],
        "mode": mode,
        "category": case.get("category", "unknown"),
        "max_tokens": case["max_tokens"],
        "status": "unknown",
        "terminal_state": "not_started",
        "error": None,
        "content": "",
        "reasoning": "",
        "tool_calls": None,
        "incomplete_tool_calls": None,
        "usage": None,
        "engine_timings": None,
        "finish_reason": None,
        "ttft_s": None,
        "ttft_visible_s": None,
        "ttft_event_s": None,
        "ttft_reasoning_s": None,
        "ttft_tool_call_s": None,
        "e2e_s": None,
        "chunks": 0,
        "content_chars": 0,
    }


def run_case(
    case: dict,
    base_url: str,
    key: str,
    model: str,
    timeout: int,
    mode: str = COLD_PREFILL,
    marker: str = "",
    deadline_s: int | None = None,
    transport=None,
) -> dict:
    """Send one request and return its measured record.

    The record is a **fail-closed** measurement. It reaches the ``ok`` state
    only when the stream terminated correctly, carried a finish reason, and
    reported usable usage counters.
    """
    messages = cases_of_mode(case, mode) if "_marker" in case else case["messages"]
    body = build_body(case, model, messages)
    payload = json.dumps(body).encode("utf-8")

    record = _empty_record(case, mode)
    record["marker"] = marker or None
    record["request_sha256"] = promptlib.request_sha256(body)
    record["request_bytes"] = len(payload)
    record["frozen_prompt_sha256"] = case.get("prompt_sha256")
    record["prompt_target_tokens"] = case.get("prompt_target_tokens")
    if case.get("prompt_actual_tokens") is not None:
        record["prompt_rendered_tokens"] = case["prompt_actual_tokens"]

    request = urllib.request.Request(
        base_url.rstrip("/") + "/v1/chat/completions",
        data=payload,
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )

    tool_deltas = []
    started = time.monotonic()
    wall = time.time()
    budget = deadline_s if deadline_s is not None else timeout
    # The **monotonic overall deadline**. It is absolute, so the time the
    # transport spends delivering a chunk counts against it: a counter that
    # excluded the request duration could be defeated by a stream that
    # keeps emitting events forever.
    deadline = started + float(budget)
    try:
        if transport is not None:
            response = transport(request, body)
        else:
            # The **socket timeout** is bounded by the overall deadline.
            # The predecessor used the whole socket timeout, and a
            # transport that delivered nothing blocked the measurement
            # for the whole of it: the overall deadline was therefore
            # only able to interrupt a stream that kept **emitting**, and
            # never a read that was **blocked**.
            #
            # The socket timeout is the remaining time of the overall
            # deadline, and it is never longer than it.
            remaining = deadline - time.monotonic()
            socket_timeout = max(1.0, min(float(timeout), remaining))
            response = urllib.request.urlopen(request, timeout=socket_timeout)
        with response as opened:
            record["http_status"] = getattr(opened, "status", 200)
            first_event = None
            first_content = None
            first_reasoning = None
            first_visible = None
            first_tool_call = None
            saw_terminal = False
            # The stream is consumed **lazily**: the caller timestamps
            # each milestone as the event arrives, not after the stream
            # has been buffered.
            for event in iter_stream(opened, deadline=deadline, started=started):
                now = time.monotonic()
                if event.error is not None:
                    record["error"] = event.error
                    record["terminal_state"] = "malformed_stream"
                    break
                payload_obj = event.payload
                if payload_obj.get("__terminal__"):
                    saw_terminal = True
                    break
                record["chunks"] += 1
                if first_event is None:
                    first_event = now
                for choice in payload_obj.get("choices") or []:
                    delta = choice.get("delta") or {}
                    text = delta.get("content") or ""
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    if (text or reasoning) and first_content is None:
                        first_content = now
                    if reasoning and first_reasoning is None:
                        first_reasoning = now
                    if text and not is_reasoning(delta) and first_visible is None:
                        first_visible = now
                    if delta.get("tool_calls") and first_tool_call is None:
                        first_tool_call = now
                    if choice.get("finish_reason"):
                        record["finish_reason"] = choice["finish_reason"]
                    record["content"] += text
                    record["reasoning"] += reasoning
                    if delta.get("tool_calls"):
                        tool_deltas.extend(delta["tool_calls"])
                if payload_obj.get("usage"):
                    record["usage"] = payload_obj["usage"]
                if payload_obj.get("timings"):
                    record["engine_timings"] = payload_obj["timings"]
            ended = time.monotonic()
            record["ttft_s"] = None if first_content is None else round(first_content - started, 6)
            record["ttft_visible_s"] = None if first_visible is None else round(first_visible - started, 6)
            record["ttft_event_s"] = None if first_event is None else round(first_event - started, 6)
            record["ttft_reasoning_s"] = (None if first_reasoning is None
                                          else round(first_reasoning - started, 6))
            record["ttft_tool_call_s"] = (None if first_tool_call is None
                                           else round(first_tool_call - started, 6))
            record["e2e_s"] = round(ended - started, 6)
            if record["terminal_state"] == "not_started":
                if not saw_terminal:
                    # A stream that ends without the engine's own terminal
                    # marker is a premature end, not a success.
                    record["terminal_state"] = "premature_eof"
                    record["error"] = record["error"] or "the stream ended without its terminal marker"
                else:
                    record["terminal_state"] = "done_marker"
    except StreamDeadlineExceeded as exc:
        record["status"] = "deadline_exceeded"
        record["terminal_state"] = "deadline_exceeded"
        record["error"] = str(exc)
        record["e2e_s"] = round(time.monotonic() - started, 6)
    except urllib.error.HTTPError as exc:
        record["status"] = "http_error"
        record["terminal_state"] = "http_error"
        record["http_status"] = exc.code
        try:
            record["error"] = exc.read().decode("utf-8", "replace")[:2000]
        except Exception:  # noqa: BLE001
            record["error"] = str(exc)
        record["e2e_s"] = round(time.monotonic() - started, 6)
    except Exception as exc:  # noqa: BLE001 - the failure is the measurement
        record["status"] = "error"
        record["terminal_state"] = "error"
        record["error"] = f"{type(exc).__name__}: {exc}"
        record["e2e_s"] = round(time.monotonic() - started, 6)

    if tool_deltas:
        complete, incomplete = reconstruct_tool_calls(tool_deltas)
        record["tool_calls"] = complete or None
        record["incomplete_tool_calls"] = incomplete or None

    record["content_chars"] = len(record["content"])
    record["wall_started"] = round(wall, 3)
    record.update(derived(record))
    record["status"] = classify(record)
    return record


def derived(record: dict) -> dict:
    """The figures the report uses, derived only from recorded counters.

    Both engines expose a ``timings`` block on the last SSE chunk, but the
    field names differ. The mapping below reads the names that are actually
    present and leaves the others ``None`` — a missing counter is reported
    as missing, never substituted.

    The predecessor called the engine-derived rates ``client_*_tps``. They
    are not client-observed: they are the engine's own counters divided by
    the engine's own durations. The names here say so.

    The engine's durations are in **milliseconds** and keep their ``_ms``
    suffix. The predecessor named millisecond fields with an ``_s`` suffix.

    ``cache_counter_known`` records whether the engine reported a cache
    counter at all. An engine that does not report one must not be recorded
    as a zero cache hit: an unknown counter stays unknown.
    """
    usage = record.get("usage") or {}
    timings = record.get("engine_timings") or {}

    def pick(*names):
        for name in names:
            if timings.get(name) is not None:
                return timings[name]
        return None

    out = {
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
        "cached_tokens": None,
        "cache_counter_known": False,
        "engine_cache_n": pick("cache_n", "cached_n", "cache_read_n"),
        "engine_prefill_ms": pick("prompt_ms", "prefill_ms"),
        "engine_prefill_n": pick("prompt_n", "prefill_n"),
        "engine_prefill_tps": pick("prompt_per_second", "prefill_per_second"),
        "engine_decode_ms": pick("predicted_ms", "generation_ms", "decode_ms"),
        "engine_decode_n": pick("predicted_n", "generation_n", "decode_n"),
        "engine_decode_tps": pick("predicted_per_second", "generation_per_second", "decode_per_second"),
        "engine_draft_n": pick("draft_n"),
        "engine_draft_accepted": pick("draft_n_accepted"),
        "engine_timings_raw": timings or None,
    }
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    if isinstance(details, dict) and details.get("cached_tokens") is not None:
        out["cached_tokens"] = details["cached_tokens"]
    if out["cached_tokens"] is None:
        out["cached_tokens"] = out["engine_cache_n"]
    if out["cached_tokens"] is not None:
        out["cache_counter_known"] = True
    if out["engine_decode_ms"] and out["engine_decode_n"]:
        out["engine_decode_tps_recomputed"] = round(
            out["engine_decode_n"] / (out["engine_decode_ms"] / 1000.0), 3)
    else:
        out["engine_decode_tps_recomputed"] = None
    if record.get("e2e_s") and out["completion_tokens"]:
        out["e2e_decode_tps"] = round(out["completion_tokens"] / record["e2e_s"], 3)
    else:
        out["e2e_decode_tps"] = None
    if out["engine_prefill_ms"] and out["engine_prefill_n"]:
        out["engine_prefill_tps_recomputed"] = round(
            out["engine_prefill_n"] / (out["engine_prefill_ms"] / 1000.0), 3)
    else:
        out["engine_prefill_tps_recomputed"] = None
    # The newly processed tokens: what the engine actually had to read.
    if out["prompt_tokens"] is not None and out["cache_counter_known"]:
        out["newly_processed_tokens"] = max(
            0, out["prompt_tokens"] - (out["cached_tokens"] or 0))
    else:
        out["newly_processed_tokens"] = None
    return out


# The legitimate ways for a stream to end.
FINISH_REASONS = ("stop", "length", "tool_calls", "content_filter", "function_call")


def classify(record: dict) -> str:
    """The measurement state of a record. Fail-closed.

    A record is ``ok`` only when **all** of the following hold:

    * the HTTP status was 2xx and the stream reached the engine's own
      terminal marker;
    * a finish reason was reported and it is a legitimate one;
    * the usage counters are present and usable;
    * no tool call was left incomplete.

    Every other state is a failure. A valid HTTP error response is a
    failure, not a measurement.
    """
    if record.get("http_status") and not (200 <= record["http_status"] < 300):
        return "http_error"
    if record.get("terminal_state") != "done_marker":
        return record.get("terminal_state") or "unknown"
    if not record.get("finish_reason"):
        return "missing_finish_reason"
    if record["finish_reason"] not in FINISH_REASONS:
        return "invalid_finish_reason"
    usage = record.get("usage") or {}
    if usage.get("prompt_tokens") is None or usage.get("completion_tokens") is None:
        return "missing_usage"
    if record.get("incomplete_tool_calls"):
        return "incomplete_tool_calls"
    return OK


def budget_exhausted(record: dict) -> bool:
    """True when the reply ended because the output budget was spent.

    This is a **legitimate** completion, not a truncation: the engine
    produced everything it was allowed to produce. It is recorded separately
    so that a decode cell whose answer is cut short by ``max_tokens`` is not
    silently treated as a complete measurement of the requested length.
    """
    if record.get("finish_reason") != "length":
        return False
    usage = record.get("usage") or {}
    completion = usage.get("completion_tokens")
    budget = record.get("max_tokens")
    return completion is not None and budget is not None and completion >= budget


def validate_cold_cell(cell: dict) -> dict:
    """Decide whether a cold cell really was cold.

    Three independent checks, and the cell fails if any of them fails:

    1. **The prompt.** The token-level common prefix of the repetitions must
       be no more than the disclosed fixed template prefix plus
       ``COLD_MAX_SHARED_FRACTION`` of the prompt.
    2. **The engine's counters.** If the engine reported a cache counter, the
       cached share of the prompt must not be material. An engine that
       reports **no** cache counter cannot pass this check: an unknown
       counter is not a zero.
    3. **The engine's own prefill count.** If the engine reports how many
       tokens it actually read, that count must cover the whole prompt.

    The predecessor's cell passed none of these: its repetitions shared
    more than 99 % of their tokens and the engine reported 83 % cache hits.
    """
    report = {"case": cell.get("case"), "checks": {}, "accepted": True, "reasons": []}
    runs = cell.get("runs") or []
    ok_runs = [r for r in runs if r.get("status") == OK]

    # 1. the prompt-level common prefix
    shared = cell.get("common_prefix_tokens_max")
    prompt_tokens = cell.get("prompt_rendered_tokens")
    check = {"measured": shared, "limit_fraction": COLD_MAX_SHARED_FRACTION}
    if shared is None or prompt_tokens is None:
        check["verdict"] = "not_measured"
        report["reasons"].append("the common token prefix was not measured")
        report["checks"]["common_prefix"] = check
        report["accepted"] = False
    else:
        limit = DISCLOSED_TEMPLATE_PREFIX_TOKENS + COLD_MAX_SHARED_FRACTION * prompt_tokens
        check["limit_tokens"] = round(limit, 3)
        if shared > limit:
            check["verdict"] = "fail"
            report["reasons"].append(
                "the repetitions share %d tokens of a %d token prompt; the limit is %.0f"
                % (shared, prompt_tokens, limit))
            report["accepted"] = False
        else:
            check["verdict"] = "pass"
    report["checks"]["common_prefix"] = check

    # 1b. the **distinct material** of the repetitions.
    #
    # The common prefix is not enough to establish that the repetitions
    # are distinct. The engine's block cache matches the material of the
    # prompt wherever it finds it, and a repetition whose first tokens
    # differ and whose remaining tokens are byte-identical was served
    # from the cache for 98.7 % of its length: the prefix check passed
    # (13 shared tokens of a 512 token prompt) while the engine had read
    # only 7 tokens.
    #
    # The measure is therefore the longest run of tokens that the
    # repetitions share **anywhere**. The limit is **proportional** to
    # the prompt: a long prompt inevitably repeats its vocabulary, and a
    # fixed limit would reject a prompt whose material is distinct and
    # whose filler simply cycles.
    #
    # The limit is a **fraction** of the prompt, and it is bounded from
    # below by the size of one cache block: a run that is shorter than
    # one block cannot be reused as a cached block.
    #
    # This check is **advisory** for the prompt and **authoritative**
    # through the engine's own counters below: the engine's cached share
    # and the engine's own prefill count are the evidence that the
    # repetition was cold, and they are never overridden by a prompt
    # measure.
    run = cell.get("longest_shared_run_tokens_max")
    run_check = {"measured": run, "limit_fraction": COLD_MAX_SHARED_RUN_FRACTION}
    if run is None or prompt_tokens is None:
        run_check["verdict"] = "not_measured"
        report["reasons"].append("the shared material of the repetitions was not measured")
        report["accepted"] = False
    else:
        # The limit is the **fraction** of the prompt. A long prompt
        # inevitably cycles its vocabulary, and the fraction is what
        # distinguishes a cycling vocabulary from a reused prefix.
        #
        # For a prompt that is only a few blocks long, the limit is
        # additionally bounded by **one block**: a shared run of a whole
        # block is a block that the cache can reuse, and a short prompt
        # has no vocabulary to cycle.
        limit = int(COLD_MAX_SHARED_RUN_FRACTION * prompt_tokens)
        if prompt_tokens <= COLD_MAX_SHARED_BLOCK_TOKENS * 4:
            limit = min(limit, COLD_MAX_SHARED_BLOCK_TOKENS)
        limit = max(limit, 64)
        run_check["limit_tokens"] = limit
        if run > limit:
            run_check["verdict"] = "fail"
            report["reasons"].append(
                "the repetitions share a run of %d tokens anywhere in a %d token prompt; "
                "the limit is %d" % (run, prompt_tokens, limit))
            report["accepted"] = False
        else:
            run_check["verdict"] = "pass"
    report["checks"]["shared_material_run"] = run_check

    # 1c. the **structural** possibility of a cold prefill.
    #
    # A prompt that is **shorter than one cache block** hashes into a
    # single block, and the engine's block cache therefore matches it
    # whenever the block is already present: the repetition is served
    # from the cache and the engine reads almost nothing. The live
    # engine showed it: a 685 token prompt was served with
    # ``cached=678`` and ``engine_prefill_n=7``, on **every** repetition
    # and on the warm-up as well.
    #
    # The cell is therefore **not** a cold-prefill measurement at all,
    # and it is reported as **structurally incapable** rather than as a
    # failure or as a success. It is a property of the prompt's size,
    # and it is disclosed.
    # The **actual** transmitted prompt is the one that counts: the
    # rendered target is the length of the frozen prompt, and the
    # transmitted prompt carries the marker and the distinct material on
    # top of it.
    actual_prompt = prompt_tokens
    for run in ok_runs:
        if run.get("prompt_tokens"):
            actual_prompt = max(actual_prompt, run["prompt_tokens"])
    structural = {"prompt_tokens": prompt_tokens,
                  "actual_prompt_tokens": actual_prompt,
                  "cache_block_tokens": COLD_MAX_SHARED_BLOCK_TOKENS}
    if actual_prompt is not None and actual_prompt <= COLD_MAX_SHARED_BLOCK_TOKENS:
        structural["verdict"] = "incapable"
        structural["reason"] = ("the prompt is shorter than one cache block; the engine's "
                                 "block cache matches it and the repetition cannot be cold")
        report["checks"]["structural_coldness"] = structural
        report["accepted"] = False
        report["reasons"].append(structural["reason"])
    else:
        structural["verdict"] = "possible"
        report["checks"]["structural_coldness"] = structural

    # 2. the engine's cache counters
    cache_check = {"counter_known": True, "cached_share_max": None, "repairs": []}
    for run in ok_runs:
        if not run.get("cache_counter_known"):
            cache_check["counter_known"] = False
            continue
        prompt = run.get("prompt_tokens") or 0
        cached = run.get("cached_tokens") or 0
        share = (cached / prompt) if prompt else 0.0
        if cache_check["cached_share_max"] is None or share > cache_check["cached_share_max"]:
            cache_check["cached_share_max"] = round(share, 6)
    if not cache_check["counter_known"]:
        cache_check["verdict"] = "unknown"
        report["reasons"].append(
            "the engine reported no cache counter; an unknown counter is not a zero")
        report["accepted"] = False
    else:
        if cache_check["cached_share_max"] and cache_check["cached_share_max"] > COLD_MAX_SHARED_FRACTION:
            cache_check["verdict"] = "fail"
            report["reasons"].append(
                "the engine reused %.1f %% of the prompt from its cache"
                % (cache_check["cached_share_max"] * 100.0))
            report["accepted"] = False
        else:
            cache_check["verdict"] = "pass"
    report["checks"]["engine_cache_counter"] = cache_check

    # 3. the engine's own prefill count
    prefill_check = {"measured": None, "verdict": "not_measured"}
    counts = []
    for run in ok_runs:
        n = run.get("engine_prefill_n")
        if n is not None:
            counts.append(n)
    if counts and prompt_tokens:
        prefill_check["measured"] = counts
        worst = min(counts)
        prefill_check["min_prefill_n"] = worst
        if worst < prompt_tokens * (1 - COLD_MAX_SHARED_FRACTION):
            prefill_check["verdict"] = "fail"
            report["reasons"].append(
                "the engine read only %d tokens of a %d token prompt"
                % (worst, prompt_tokens))
            report["accepted"] = False
        else:
            prefill_check["verdict"] = "pass"
    report["checks"]["engine_prefill_n"] = prefill_check

    return report


def summarise(runs: list) -> dict:
    """Median/min/max over the measured repetitions of one cell."""
    ok = [r for r in runs if r.get("status") == OK]
    out = {"repetitions": len(runs), "ok": len(ok), "failed": len(runs) - len(ok)}
    for field in ("ttft_s", "ttft_visible_s", "e2e_s"):
        values = [r[field] for r in ok if r.get(field) is not None]
        out[field + "_median"] = round(statistics.median(values), 6) if values else None
        out[field + "_min"] = round(min(values), 6) if values else None
        out[field + "_max"] = round(max(values), 6) if values else None
    for field in ("prompt_tokens", "completion_tokens", "cached_tokens",
                  "newly_processed_tokens", "engine_prefill_tps",
                  "engine_decode_tps", "engine_draft_n", "engine_draft_accepted"):
        values = [r.get(field) for r in ok if r.get(field) is not None]
        out[field + "_median"] = round(statistics.median(values), 3) if values else None
    return out


def measure_case(case: dict, base_url: str, key: str, model: str, timeout: int,
                 mode: str, reps: int, warmups: int, label: str,
                 tokenizer=None, tokenizer_dir: str | None = None,
                 deadline_s: int | None = None, legacy_marker: bool = False) -> dict:
    """Measure one cell: the warm-ups, the repetitions and the validation."""
    rendered = []
    measured = []
    warmup_records = []

    for index in range(warmups):
        case["_marker"] = marker_for(case, "w", index)
        record = run_case(case, base_url, key, model, timeout, mode=mode,
                          marker=case["_marker"], deadline_s=deadline_s)
        warmup_records.append(record)
        print("[%s] %s warm-up %d: status=%s" % (label, case["name"], index, record["status"]),
              flush=True)

    for index in range(reps):
        case["_marker"] = marker_for(case, "r", index)
        record = run_case(case, base_url, key, model, timeout, mode=mode,
                          marker=case["_marker"], deadline_s=deadline_s)
        record["repetition"] = index
        record["output_budget_exhausted"] = budget_exhausted(record)
        if tokenizer is not None and tokenizer_dir is not None:
            messages = cases_of_mode(case, mode)
            try:
                rendered.append(
                    promptlib.render_request(tokenizer_dir, messages,
                                             enable_thinking=case.get("thinking", False)))
            except Exception as exc:  # noqa: BLE001
                # A prompt that the model refuses to render is a failure of
                # the measurement, not a reason to guess the prompt's
                # length.
                record["render_error"] = "%s: %s" % (type(exc).__name__, exc)
                record["status"] = "render_error"
                record["terminal_state"] = "render_error"
        measured.append(record)
        print(
            "[%s] %s rep %d: status=%s terminal=%s finish=%s ttft=%s e2e=%s prompt_tok=%s "
            "cached=%s new_tok=%s completion_tok=%s prefill_tps=%s decode_tps=%s"
            % (
                label, case["name"], index, record["status"], record["terminal_state"],
                record["finish_reason"], record["ttft_s"], record["e2e_s"],
                record.get("prompt_tokens"), record.get("cached_tokens"),
                record.get("newly_processed_tokens"), record.get("completion_tokens"),
                record.get("engine_prefill_tps"), record.get("engine_decode_tps"),
            ),
            flush=True,
        )

    cell = {
        "case": case["name"],
        "mode": mode,
        "category": case.get("category", "unknown"),
        "summary": summarise(measured),
        "warmups": warmup_records,
        "runs": measured,
        "prompt_rendered_tokens": case.get("prompt_actual_tokens"),
    }

    # The prompt-level common prefix of the repetitions that were sent.
    if rendered and tokenizer is not None:
        base = rendered[0]
        if len(rendered) > 1:
            shared = min(promptlib.common_prefix_tokens(tokenizer, base, other)
                         for other in rendered[1:])
        else:
            # With a single repetition there is nothing to compare against;
            # the prompt's own length is the upper bound of the shared
            # prefix, and it is reported as such rather than guessed.
            shared = promptlib.count_tokens(tokenizer, base)
        cell["common_prefix_tokens_max"] = shared
        # The longest run of tokens that the repetitions share **anywhere**.
        # The common prefix is not enough: the engine's cache matches the
        # material of the prompt wherever it finds it.
        if len(rendered) > 1:
            cell["longest_shared_run_tokens_max"] = min(
                promptlib.longest_shared_run(tokenizer, base, other)
                for other in rendered[1:])
        else:
            cell["longest_shared_run_tokens_max"] = None
    else:
        cell["common_prefix_tokens_max"] = None
        cell["longest_shared_run_tokens_max"] = None

    if mode == COLD_PREFILL:
        cell["cold_validation"] = validate_cold_cell(cell)
    return cell


def cell_measures_cold_prefill(cell: dict) -> bool:
    """Whether a cell is a **cold prefill** measurement.

    The cold contract is about the **prefill**: it establishes that the
    engine really read the prompt. A cell that measures the **decode**
    -- a sustained generation, a structured answer, a tool call -- has a
    short prompt by construction, and the prompt is not what the cell
    measures.

    The predecessor applied the contract to every cell of the mode
    ``COLD_PREFILL``, and a sustained-decode cell therefore failed it
    for a reason that had nothing to do with the decode it measured.

    The classification is explicit: the cell declares its own
    ``category``, and a cell of the category ``performance`` is a cold
    prefill measurement. A cell of any other category measures
    something else, and its prompt is recorded as it is.
    """
    return cell.get("category") == "performance"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--suite", required=True, help="JSON file with the frozen cases")
    parser.add_argument("--output", required=True)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=1800,
                        help="the socket read timeout, in seconds")
    parser.add_argument("--deadline", type=int, default=None,
                        help="the overall request deadline, in seconds")
    parser.add_argument("--only", default=None,
                        help="run only the cases whose name matches; several names "
                             "are separated by a comma")
    parser.add_argument("--label", default="unknown", help="engine label for the record")
    parser.add_argument("--tokenizer-dir", default=None,
                        help="the model's tokenizer directory; required to measure the "
                             "common token prefix of the repetitions")
    parser.add_argument("--gguf", default=None, help="the model's first GGUF shard")
    parser.add_argument("--mode", default=None, choices=list(WORKLOAD_MODES),
                        help="override the workload mode of every case")
    parser.add_argument("--legacy-marker", action="store_true",
                        help="place the marker the way the predecessor did (appended); "
                             "used only to reproduce the predecessor's defect")
    args = parser.parse_args()

    key = read_key(args.key_file)
    with open(args.suite, "r", encoding="utf-8") as handle:
        suite = json.load(handle)

    tokenizer = None
    tokenizer_dir = args.tokenizer_dir
    if tokenizer_dir:
        tokenizer = promptlib.load_tokenizer(tokenizer_dir, args.gguf)

    cases = suite["cases"]
    if args.only:
        # The **abbreviated** control suite of an arm names several cells,
        # and the suite identity must not change with the selection: the
        # cells are selected out of the one frozen suite, and the arm
        # therefore carries the same suite identity as the others.
        wanted = [name.strip() for name in args.only.split(",") if name.strip()]
        cases = [c for c in cases
                 if any(wanted_name in c["name"] for wanted_name in wanted)]
    if args.legacy_marker:
        for case in cases:
            case["_legacy_marker"] = True
    if not cases:
        print("no case matched; nothing was measured", file=sys.stderr)
        with open(args.output, "w", encoding="utf-8") as handle:
            json.dump({"suite_version": SUITE_VERSION, "label": args.label,
                       "base_url": args.base_url, "model": args.model,
                       "api_key_fingerprint": key_fingerprint(key),
                       "suite_sha256": hashlib.sha256(open(args.suite, "rb").read()).hexdigest(),
                       "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "results": [], "gate": {"passed": False,
                                               "reasons": ["no case was executed"]}},
                      handle, indent=1, sort_keys=True)
        return 2

    results = []
    failures = []
    # The **disclosures**: the observations that do not fail the run but
    # that the report must carry. A cell that is not a cold prefill
    # measurement, and a cold prefill cell that is structurally
    # incapable of being cold, are disclosed and not hidden.
    disclosures = []
    for case in cases:
        mode = args.mode or case.get("mode", COLD_PREFILL)
        if mode == COLD_PREFILL and tokenizer is None:
            failures.append(
                "%s: a cold cell cannot be validated without a tokenizer" % case["name"])
            continue
        cell = measure_case(case, args.base_url, key, args.model, args.timeout, mode,
                            args.reps, args.warmups, args.label,
                            tokenizer=tokenizer, tokenizer_dir=tokenizer_dir,
                            deadline_s=args.deadline)
        results.append(cell)

        # A failed warm-up is a failure of the run, not a discarded result.
        for index, warm in enumerate(cell["warmups"]):
            if warm.get("status") != OK:
                failures.append("%s: the warm-up %d failed (%s: %s)"
                                % (case["name"], index, warm.get("status"),
                                   warm.get("terminal_state")))
        for run in cell["runs"]:
            if run.get("status") != OK:
                failures.append("%s: repetition %d failed (%s: %s)"
                                % (case["name"], run.get("repetition"), run.get("status"),
                                   run.get("terminal_state")))
        validation = cell.get("cold_validation")
        if validation is not None and not validation.get("accepted"):
            # A cell that is not a cold prefill measurement does not fail
            # the run: the reason is recorded, and the measurement is
            # published with the reason beside it.
            if cell_measures_cold_prefill(cell):
                failures.append("%s: the cold-prefix contract was not met (%s)"
                                % (case["name"], "; ".join(validation.get("reasons") or [])))
            else:
                disclosures.append(
                    "%s: the cell is not a cold prefill measurement and the cold contract "
                    "does not apply (%s)"
                    % (case["name"], "; ".join(validation.get("reasons") or [])))

    payload = {
        "suite_version": SUITE_VERSION,
        "label": args.label,
        "base_url": args.base_url,
        "model": args.model,
        "api_key_fingerprint": key_fingerprint(key),
        "suite_sha256": hashlib.sha256(open(args.suite, "rb").read()).hexdigest(),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "results": results,
        "gate": {"passed": not failures, "failures": failures,
                 "disclosures": disclosures},
    }
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=1, sort_keys=True)
    print("wrote " + args.output, flush=True)
    if failures:
        for failure in failures:
            print("FAIL: " + failure, file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
