#!/usr/bin/env python3
"""The shared HTTP client harness for the Basalt-vs-Strata comparison.

The same file measures both engines. It speaks only the OpenAI-compatible
HTTP surface, so nothing engine-specific enters the measurement path: the
engine's own counters are *read* from the reply, never used to decide what
to send.

Timing rules
------------

* A monotonic clock (``time.monotonic``) measures every client-side
  duration. Wall-clock timestamps are recorded beside it for correlation.
* ``ttft_s`` is the interval from the first byte of the request to the
  first SSE chunk that carries any content (the reasoning text counts as
  content, because the engine emits it as content).
* ``ttft_visible_s`` is the interval to the first chunk carrying
  *non-reasoning* content. It is ``None`` when the reply has no such
  chunk, and it is not replaced by a guess.
* ``e2e_s`` is the interval to the end of the stream.
* The engine's own prefill/generation durations and token counts are kept
  verbatim in ``engine_timings``. A prefill rate is **never** derived from
  TTFT: TTFT includes the whole prompt read *and* the first decode
  window, and with a cached prefix it collapses. The engine-reported
  ``prompt_n``/``prompt_ms`` pair is the only prefill figure used, and it
  is reported next to the cached-token count so a mostly-cached prompt is
  visible as such.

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
import statistics
import sys
import time
import urllib.error
import urllib.request

SUITE_VERSION = "ACT-INFRA-BASALT-STRATA-COMPARISON-01/harness-v1"


def read_key(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read().strip()


def key_fingerprint(key: str) -> str:
    return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def sse_lines(response):
    """Yield the decoded ``data:`` payloads of a chunked SSE stream."""
    for raw in response:
        line = raw.decode("utf-8", "replace").rstrip("\n")
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload:
            continue
        if payload == "[DONE]":
            yield None
            continue
        try:
            yield json.loads(payload)
        except json.JSONDecodeError:
            continue


def is_reasoning(delta: dict) -> bool:
    """True when the chunk's text belongs to the reasoning channel."""
    if "reasoning_content" in delta and delta["reasoning_content"]:
        return True
    if delta.get("reasoning"):
        return True
    return False


def run_case(case: dict, base_url: str, key: str, model: str, timeout: int, nonce: str = "") -> dict:
    """Send one request and return its measured record.

    ``nonce`` is prepended to the user message when it is not empty. It
    exists for one reason: a *cold* prefix. The engine caches the prompt
    prefix between requests, so the second and third repetition of the
    same case would otherwise be answered from the cache and would not
    measure a prefill at all. With a nonce, every measured repetition
    reads a fresh prefix. The dedicated prefix-reuse case passes an empty
    nonce, because reuse is what it means to measure.
    """
    messages = case["messages"]
    if nonce:
        messages = [
            {
                "role": m["role"],
                "content": (m["content"] + "\n\n[request marker: " + nonce + "]")
                if m["role"] == "user"
                else m["content"],
            }
            for m in messages
        ]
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

    payload = json.dumps(body).encode("utf-8")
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

    record = {
        "case": case["name"],
        "prompt_sha256": case["prompt_sha256"],
        "prompt_target_tokens": case.get("prompt_target_tokens"),
        "max_tokens": case["max_tokens"],
        "category": case.get("category", "unknown"),
        "status": "unknown",
        "error": None,
        "content": "",
        "reasoning": "",
        "tool_calls": None,
        "usage": None,
        "engine_timings": None,
        "ttft_s": None,
        "ttft_visible_s": None,
        "e2e_s": None,
        "chunks": 0,
        "content_chars": 0,
    }

    started = time.monotonic()
    wall = time.time()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            record["http_status"] = response.status
            first_content = None
            first_visible = None
            for event in sse_lines(response):
                if event is None:
                    break
                record["chunks"] += 1
                now = time.monotonic()
                for choice in event.get("choices") or []:
                    delta = choice.get("delta") or {}
                    text = delta.get("content") or ""
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    if (text or reasoning) and first_content is None:
                        first_content = now
                    if text and not is_reasoning(delta) and first_visible is None:
                        first_visible = now
                    record["content"] += text
                    record["reasoning"] += reasoning
                    if delta.get("tool_calls"):
                        if record["tool_calls"] is None:
                            record["tool_calls"] = []
                        record["tool_calls"].extend(delta["tool_calls"])
                if event.get("usage"):
                    record["usage"] = event["usage"]
                if event.get("timings"):
                    record["engine_timings"] = event["timings"]
            ended = time.monotonic()
            record["ttft_s"] = None if first_content is None else round(first_content - started, 6)
            record["ttft_visible_s"] = None if first_visible is None else round(first_visible - started, 6)
            record["e2e_s"] = round(ended - started, 6)
            record["status"] = "ok"
    except urllib.error.HTTPError as exc:
        record["status"] = "http_error"
        record["http_status"] = exc.code
        try:
            record["error"] = exc.read().decode("utf-8", "replace")[:2000]
        except Exception:
            record["error"] = str(exc)
        record["e2e_s"] = round(time.monotonic() - started, 6)
    except Exception as exc:  # noqa: BLE001 - the failure is the measurement
        record["status"] = "error"
        record["error"] = f"{type(exc).__name__}: {exc}"
        record["e2e_s"] = round(time.monotonic() - started, 6)

    record["content_chars"] = len(record["content"])
    record["wall_started"] = round(wall, 3)
    return record


def derived(record: dict) -> dict:
    """The figures the report uses, derived only from recorded counters.

    Both engines expose a ``timings`` block on the last SSE chunk, but the
    field names differ. The mapping below reads the names that are
    actually present and leaves the others ``None`` — a missing counter is
    reported as missing, never substituted.

    Strata (observed): ``prompt_ms``, ``prompt_n``, ``prompt_per_second``,
    ``predicted_ms``, ``predicted_n``, ``predicted_per_second``,
    ``cache_n``, ``draft_n``, ``draft_n_accepted``.

    The decode rate is taken from the engine's own generation counters when
    it gives them, and otherwise from the client-observed end-to-end time
    over the completion tokens, which is labelled ``e2e_decode_tps``
    because it also contains the prefill and the network time.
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
        "engine_cache_n": pick("cache_n", "cached_n", "cache_read_n"),
        "engine_prefill_s": pick("prompt_ms", "prefill_ms"),
        "engine_prefill_n": pick("prompt_n", "prefill_n"),
        "engine_prefill_tps": pick("prompt_per_second", "prefill_per_second"),
        "engine_decode_s": pick("predicted_ms", "generation_ms", "decode_ms"),
        "engine_decode_n": pick("predicted_n", "generation_n", "decode_n"),
        "engine_decode_tps": pick("predicted_per_second", "generation_per_second", "decode_per_second"),
        "engine_draft_n": pick("draft_n"),
        "engine_draft_accepted": pick("draft_n_accepted"),
        "engine_timings_raw": timings or None,
    }
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    if isinstance(details, dict) and "cached_tokens" in details:
        out["cached_tokens"] = details["cached_tokens"]
    if out["engine_decode_s"] and out["engine_decode_n"]:
        out["client_decode_tps"] = round(out["engine_decode_n"] / (out["engine_decode_s"] / 1000.0), 3)
    else:
        out["client_decode_tps"] = None
    if record.get("e2e_s") and out["completion_tokens"]:
        out["e2e_decode_tps"] = round(out["completion_tokens"] / record["e2e_s"], 3)
    else:
        out["e2e_decode_tps"] = None
    if out["engine_prefill_s"] and out["engine_prefill_n"]:
        out["client_prefill_tps"] = round(out["engine_prefill_n"] / (out["engine_prefill_s"] / 1000.0), 3)
    else:
        out["client_prefill_tps"] = None
    return out


def summarise(runs: list) -> dict:
    """Median/min/max over the measured repetitions of one cell."""
    ok = [r for r in runs if r["status"] == "ok"]
    out = {"repetitions": len(runs), "ok": len(ok), "failed": len(runs) - len(ok)}
    for field in ("ttft_s", "ttft_visible_s", "e2e_s"):
        values = [r[field] for r in ok if r.get(field) is not None]
        out[field + "_median"] = round(statistics.median(values), 6) if values else None
        out[field + "_min"] = round(min(values), 6) if values else None
        out[field + "_max"] = round(max(values), 6) if values else None
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--suite", required=True, help="JSON file with the frozen cases")
    parser.add_argument("--output", required=True)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--only", default=None, help="run only the cases whose name matches")
    parser.add_argument("--label", default="unknown", help="engine label for the record")
    args = parser.parse_args()

    key = read_key(args.key_file)
    with open(args.suite, "r", encoding="utf-8") as handle:
        suite = json.load(handle)

    cases = suite["cases"]
    if args.only:
        cases = [c for c in cases if args.only in c["name"]]

    results = []
    for case in cases:
        # A case marked ``cold_prefix`` gets a fresh nonce on every
        # repetition; every other case keeps its prompt byte-identical
        # across the repetitions, which is what a prefix-reuse case
        # needs.
        cold = bool(case.get("cold_prefix", True))
        print(f"[{args.label}] {case['name']}: warm-up", flush=True)
        for index in range(args.warmups):
            run_case(case, args.base_url, key, args.model, args.timeout,
                     nonce=("%s-w%d" % (case["name"], index)) if cold else "")
        measured = []
        for index in range(args.reps):
            nonce = ("%s-r%d" % (case["name"], index)) if cold else ""
            record = run_case(case, args.base_url, key, args.model, args.timeout, nonce=nonce)
            record["repetition"] = index
            record["nonce"] = nonce or None
            record.update(derived(record))
            measured.append(record)
            print(
                "[%s] %s rep %d: status=%s ttft=%s e2e=%s prompt_tok=%s completion_tok=%s "
                "prefill_tps=%s decode_tps=%s"
                % (
                    args.label, case["name"], index, record["status"],
                    record["ttft_s"], record["e2e_s"],
                    (record.get("usage") or {}).get("prompt_tokens"),
                    (record.get("usage") or {}).get("completion_tokens"),
                    record.get("engine_prefill_tps"),
                    record.get("engine_decode_tps"),
                ),
                flush=True,
            )
        results.append({"case": case["name"], "summary": summarise(measured), "runs": measured})

    payload = {
        "suite_version": SUITE_VERSION,
        "label": args.label,
        "base_url": args.base_url,
        "model": args.model,
        "api_key_fingerprint": key_fingerprint(key),
        "suite_sha256": hashlib.sha256(open(args.suite, "rb").read()).hexdigest(),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "results": results,
    }
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=1, sort_keys=True)
    print("wrote " + args.output, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
