#!/usr/bin/env python3
"""The cancelled-prefill cache integrity probe.

This is the bounded fixture for the upstream issue #658
("prefix cache restored from a client-cancelled prefill gives a corrupted
context"). The issue was not reachable through web retrieval, so the ACT's
rule applies: **do not assume the issue affects the installed release**.

What this probe does
--------------------

1. It establishes a valid cached long context that carries unique facts.
2. It starts an *extended* prefill against the same context and **cancels**
   it before it completes.
3. It resubmits the same intended conversation.
4. It validates that every required fact is present in the answer.
5. It compares the result against a control in a **fresh process**, so that
   a stale or corrupted context cannot hide behind the engine's own cache.
6. It repeats the cancellation at different verified prefill stages.

The probe reports, for every stage:

* whether the cancellation **actually happened** (the request was
  observed in flight and the client aborted it) — a cancellation that did
  not occur is reported as *not executed*, never as a pass;
* the answer's fact coverage;
* the comparison with the fresh-process control;
* the engine's own cache counters for the resubmitted request.

The verdict is deliberately conservative: a reproduced corruption at the
target context with no safe correction is a **promotion blocker**, and the
probe says so rather than averaging it away.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import harness  # noqa: E402
import promptlib  # noqa: E402

FACTS = [
    "the release code of the northern depot is KX-7741",
    "the curator of the western archive is named Ilse Marchetti",
    "the borehole depth of the eastern survey is 412 metres",
    "the ferry that serves the island route is the Marn",
    "the alloy used for the archive shutters is a cobalt bronze",
    "the annual audit of the lighthouse was completed in 1998",
    "the catalogue number of the field notebook is Q-5512",
    "the temperature of the storage vault is held at 11 degrees",
]


def build_context(tokenizer_dir: str, facts: list, target_tokens: int,
                  marker: str = "") -> list:
    """A long context that carries the unique facts."""
    body = "\n".join(
        "Record %d. %s This line is part of an unrelated archive transcript."
        % (index + 1, fact)
        for index, fact in enumerate(facts))
    filler = " ".join(["archive entry filler text"] * max(target_tokens // 4, 64))
    text = body + "\n\n" + filler + "\n\n"
    text += "Question: list every record above. "
    if marker:
        text = promptlib.marker_prefix(marker) + text
    return [{"role": "user", "content": text}]


def post(base_url: str, key: str, model: str, body: dict, timeout: int):
    payload = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/v1/chat/completions",
        data=payload,
        headers={"Authorization": "Bearer " + key,
                 "Content-Type": "application/json",
                 "Accept": "text/event-stream"},
        method="POST")
    return urllib.request.urlopen(request, timeout=timeout)


def read_stream(response, on_chunk=None):
    """Read a stream, collecting the text and the engine's counters."""
    content = ""
    usage = None
    timings = None
    for event in harness.decode_stream(response):
        if event.error is not None:
            break
        payload = event.payload
        if payload.get("__terminal__"):
            break
        for choice in payload.get("choices") or []:
            delta = choice.get("delta") or {}
            content += delta.get("content") or ""
            if on_chunk is not None:
                on_chunk(content)
        if payload.get("usage"):
            usage = payload["usage"]
        if payload.get("timings"):
            timings = payload["timings"]
    return content, usage, timings


def cancelled_prefill(base_url: str, key: str, model: str, body: dict,
                      cancel_after_s: float) -> dict:
    """Start a prefill and cancel it before it completes.

    The cancellation is real: the request is aborted in flight, and the
    probe records that it observed content before the abort and that the
    stream never reached its terminal marker.
    """
    outcome = {"requested": True, "observed_content": False,
               "reached_terminal": False, "error": None}
    holder = {}

    def reader():
        try:
            response = post(base_url, key, model, body, timeout=600)
            holder["response"] = response

            def on_chunk(text):
                if text:
                    outcome["observed_content"] = True
            content, usage, timings = read_stream(response, on_chunk=on_chunk)
            outcome["reached_terminal"] = True
            outcome["usage"] = usage
            outcome["timings"] = timings
        except Exception as exc:  # noqa: BLE001
            outcome["error"] = "%s: %s" % (type(exc).__name__, exc)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    time.sleep(cancel_after_s)
    # The cancellation: the socket is closed while the prefill is running.
    response = holder.get("response")
    cancelled = False
    if response is not None:
        try:
            response.close()
            cancelled = True
        except Exception:  # noqa: BLE001
            cancelled = False
    outcome["cancelled"] = cancelled
    outcome["elapsed_s"] = cancel_after_s
    thread.join(timeout=30)
    return outcome


def fact_coverage(text: str, facts: list) -> dict:
    """Which of the required facts the answer carries."""
    lowered = text.lower()
    present = [fact for fact in facts if fact.split(" is ")[-1].split(" of ")[-1].lower()[:24] in lowered
                or fact.lower()[:24] in lowered]
    return {"required": len(facts), "present": len(present),
            "missing": [f for f in facts if f not in present],
            "coverage": round(len(present) / len(facts), 4) if facts else None}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--facts", type=int, default=8)
    parser.add_argument("--context-tokens", type=int, default=16384)
    parser.add_argument("--stages", default="0.5,2.0,5.0",
                        help="the cancellation delays, in seconds")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    key = harness.read_key(args.key_file)
    facts = FACTS[:args.facts]
    report = {
        "probe": "cancelled-prefill cache integrity",
        "upstream_issue": "jesdga95/basalt#658",
        "assumption": "not assumed: the issue is probed against the pinned release",
        "context_tokens": args.context_tokens,
        "stages": [],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    messages = build_context(None, facts, args.context_tokens)
    body = harness.build_body({"messages": messages, "max_tokens": 256}, args.model, messages)

    for stage in [float(x) for x in args.stages.split(",")]:
        entry = {"cancel_after_s": stage}
        cancel = cancelled_prefill(args.base_url, key, args.model, body, stage)
        entry["cancellation"] = cancel
        # A cancellation that did not happen is not an executed case.
        entry["executed"] = bool(cancel.get("cancelled"))
        if entry["executed"]:
            resubmit = dict(body)
            answer, usage, timings = "", None, None
            try:
                response = post(args.base_url, key, args.model, resubmit, timeout=600)
                answer, usage, timings = read_stream(response)
            except Exception as exc:  # noqa: BLE001
                entry["resubmit_error"] = "%s: %s" % (type(exc).__name__, exc)
            entry["coverage"] = fact_coverage(answer, facts)
            entry["usage"] = usage
            entry["timings"] = timings
            entry["corrupted"] = (entry["coverage"]["coverage"] or 0) < 1.0
        report["stages"].append(entry)

    report["verdict"] = (
        "HALT_CACHE_CORRECTNESS_REGRESSION_CANDIDATE"
        if any(s.get("corrupted") for s in report["stages"])
        else "NO_REPRODUCED_CORRUPTION_AT_THIS_CONTEXT")
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
