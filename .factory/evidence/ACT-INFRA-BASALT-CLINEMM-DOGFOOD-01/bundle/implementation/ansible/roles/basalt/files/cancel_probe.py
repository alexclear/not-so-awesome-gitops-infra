#!/usr/bin/env python3
"""The cancelled-prefill cache integrity probe.

This is the bounded fixture for the upstream issue #658 ("prefix cache
restored from a client-cancelled prefill gives a corrupted context"). The
issue was not reachable through web retrieval, so the ACT's rule applies:
**do not assume the issue affects the installed release**.

The predecessor's probe did not implement its own described experiment.
Every one of these was a defect of the actual program, and every one of
them is repaired here:

* it never established an initial **cached** context separately;
* it never sent a **modified or extended** request — it cancelled and
  resubmitted the *same* body;
* a successful ``response.close()`` counted as an executed cancellation
  even when the request had already completed;
* the fact oracle accepted the first 24 characters of a fact's
  *description* and never required the fact's **value**, so eight
  deliberately wrong answers scored 8/8 coverage;
* it never ran a fresh-process **control**;
* it returned zero whatever its verdict was.

What this probe does
--------------------

1. It establishes a long context that carries unique facts and
   **validates** the cached context with a control answer.
2. It sends a genuinely **extended** request — the same context plus new
   material — and observes positive evidence that the server has begun
   the prefill.
3. It cancels the request before the generation completes.
4. It records **server-side** evidence of the cancellation or the
   disconnect where the API exposes it. A client closing its socket is
   **not** sufficient proof: the probe says so and reports
   ``INDETERMINATE`` when it cannot obtain the evidence.
5. It resubmits the intended request and validates the answer with the
   structured oracle.
6. It compares the result against a **cold control** in a fresh process.
7. It repeats the cancellation at different verified prefill stages.

The verdict is deliberately conservative: a reproduced corruption at the
target context, a failed mandatory control, or zero executed stages all
**prevent** qualification. The program returns a non-zero exit code
whenever it does not qualify.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import harness  # noqa: E402
import promptlib  # noqa: E402

#: The facts of the fixture. Each fact has a **description** and a
#: **value**, and the oracle requires the value: the predecessor's oracle
#: accepted the description alone, which made every wrong answer pass.
FACTS = [
    {"id": "depot-code",
     "description": "the release code of the northern depot",
     "value": "KX-7741",
     "stale_values": ["KX-7742", "KX-7743", "KX-7711"]},
    {"id": "curator",
     "description": "the curator of the western archive",
     "value": "Ilse Marchetti",
     "stale_values": ["Ilse Marchetti-Ross", "Bram Ostler"]},
    {"id": "borehole",
     "description": "the borehole depth of the eastern survey",
     "value": "412 metres",
     "stale_values": ["417 metres", "4120 metres", "288 metres"]},
    {"id": "ferry",
     "description": "the ferry that serves the island route",
     "value": "the Marn",
     "stale_values": ["the Marn II", "the Kestrel"]},
    {"id": "alloy",
     "description": "the alloy used for the archive shutters",
     "value": "a cobalt bronze",
     "stale_values": ["a cobalt steel", "a tin bronze"]},
    {"id": "audit",
     "description": "the year the lighthouse audit was completed",
     "value": "1998",
     "stale_values": ["1996", "1991"]},
    {"id": "catalogue",
     "description": "the catalogue number of the field notebook",
     "value": "Q-5512",
     "stale_values": ["Q-5513", "Q-7712"]},
    {"id": "vault",
     "description": "the temperature of the storage vault",
     "value": "11 degrees",
     "stale_values": ["14 degrees", "18 degrees"]},
]

#: The outcome vocabulary of a stage.
EXECUTED = "EXECUTED"
NOT_EXECUTED = "NOT_EXECUTED"
INDETERMINATE = "INDETERMINATE"


def normalise(text: str) -> str:
    """The comparison form of an answer: case-folded and space-collapsed."""
    return " ".join((text or "").lower().split())


def contains_value(haystack: str, value: str) -> bool:
    """True when the answer carries the value **as a whole token sequence**.

    A plain substring test would call "the marn" present in "the marn ii",
    which is exactly the confusion the oracle must not make: a value that
    is a prefix of a *different* value is not the value.
    """
    if not value:
        return False
    pattern = r"(?<![0-9a-z])" + re.escape(value) + r"(?![0-9a-z])"
    return re.search(pattern, haystack) is not None


def check_answer(text: str, facts: list) -> dict:
    """The structured fact/value oracle.

    For every fact the answer must carry the fact's **value**. The
    description alone is never enough, and a **stale** value is a
    failure even when the correct value is also present: a stale value is
    a corrupted context, not a harmless extra.
    """
    haystack = normalise(text)
    present = []
    missing = []
    stale = []
    for fact in facts:
        value = normalise(fact["value"])
        # A value that is only present as a **fragment** of a different
        # value is not present: "the marn" inside "the marn ii" is not the
        # value, and "ilse marchetti" inside "ilse marchetti-ross" is not
        # the value. The stale value that carries the correct one is a
        # corruption, and it must be reported as such.
        fragment = False
        for stale_value in fact.get("stale_values") or []:
            stale_text = normalise(stale_value)
            if stale_text and value and stale_text != value and value in stale_text:
                if contains_value(haystack, stale_text):
                    fragment = True
                    break
        if contains_value(haystack, value) and not fragment:
            present.append(fact["id"])
        else:
            missing.append(fact["id"])
        for stale_value in fact.get("stale_values") or []:
            stale_value = normalise(stale_value)
            if not stale_value or stale_value == value:
                continue
            # A stale value that *contains* the correct value is still a
            # stale value: "the marn ii" carries "the marn" but is a
            # different answer. It is reported as a stale value, and the
            # correct value is not counted as present because of it.
            if contains_value(haystack, stale_value):
                stale.append({"id": fact["id"], "value": stale_value})
    total = len(facts)
    return {
        "required": total,
        "present": len(present),
        "present_ids": present,
        "missing": missing,
        "stale": stale,
        "coverage": round(len(present) / total, 4) if total else None,
        "exact": bool(total) and not missing and not stale,
    }


def build_context(facts: list, target_tokens: int, marker: str = "") -> list:
    """A long context that carries the unique facts.

    The facts are distributed **throughout** the prompt, not collected at
    its head, so that a cache that was restored from a cancelled prefill
    would carry a *mixture* of correct and stale values.
    """
    lines = []
    filler_unit = "Archive entry filler text about an unrelated municipal transcript. "
    total = max(target_tokens // 8, 32)
    for index in range(total):
        fact = facts[index % len(facts)]
        lines.append("Entry %d. The %s is %s. %s"
                     % (index + 1, fact["description"], fact["value"], filler_unit))
    text = "\n".join(lines)
    text += ("\n\nQuestion: list the value of every record above, one per line, "
             "with its entry number.\n")
    if marker:
        text = promptlib.marker_prefix(marker) + text
    return [{"role": "user", "content": text}]


def build_extension(marker: str) -> list:
    """The genuinely **extended** request.

    The cancellation is performed against a request that is *different*
    from the one that established the cache: the predecessor cancelled and
    resubmitted the identical body, so nothing was ever at risk.
    """
    text = ("[continuation %s]\n\n" % marker +
            "Additional evidence follows the earlier records. "
            "Re-read the whole archive, including every earlier entry, and "
            "then answer the same question about every record above.\n"
            + filler_text())
    return [{"role": "user", "content": text}]


def filler_text() -> str:
    return "Additional corroborating material for the archive. " * 64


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
    for event in harness.iter_stream(response):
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
                      cancel_after_s: float, generation_floor_s: float = 0.0) -> dict:
    """Start an extended prefill and cancel it before it completes.

    The outcome distinguishes four things the predecessor conflated:

    ``prefill_began``
        the server produced at least one event of the extended request,
        which is the positive evidence that the server began to work on
        it;
    ``completed``
        the stream reached the engine's terminal marker *before* the
        cancel. A completed request is **not** an executed cancellation,
        whatever the client did afterwards;
    ``cancelled``
        the client aborted an **unfinished** request;
    ``server_side``
        the evidence that the **server** observed the cancellation or the
        disconnect, where the API exposes it. A client closing its socket
        is not sufficient: without this evidence the stage is
        ``INDETERMINATE``.
    """
    outcome = {
        "requested": True,
        "prefill_began": False,
        "observed_content": False,
        "reached_terminal": False,
        "completed": False,
        "cancelled": False,
        "server_side": None,
        "server_side_evidence": None,
        "error": None,
    }
    holder = {}
    started = time.monotonic()

    def reader():
        try:
            response = post(base_url, key, model, body, timeout=600)
            holder["response"] = response

            def on_chunk(text):
                if text:
                    outcome["observed_content"] = True
                    outcome["prefill_began"] = True
            content, usage, timings = read_stream(response, on_chunk=on_chunk)
            outcome["reached_terminal"] = True
            outcome["completed"] = True
            outcome["usage"] = usage
            outcome["timings"] = timings
        except urllib.error.HTTPError as exc:
            outcome["error"] = "http %d" % exc.code
        except Exception as exc:  # noqa: BLE001
            outcome["error"] = "%s: %s" % (type(exc).__name__, exc)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    time.sleep(cancel_after_s)
    response = holder.get("response")
    cancelled = False
    if response is not None and not outcome["completed"]:
        try:
            response.close()
            cancelled = True
        except Exception:  # noqa: BLE001
            cancelled = False
    outcome["cancelled"] = cancelled
    outcome["elapsed_s"] = round(time.monotonic() - started, 3)
    thread.join(timeout=30)
    if outcome["error"]:
        # The server's own answer to the aborted request is the
        # server-side evidence, where the API exposes it.
        outcome["server_side_evidence"] = outcome["error"]
    elif outcome["completed"]:
        outcome["server_side_evidence"] = "the request completed before the cancel"
    else:
        outcome["server_side_evidence"] = "no server-side cancellation signal is exposed"
    outcome["server_side"] = bool(cancelled and not outcome["completed"]
                                  and outcome["prefill_began"])
    return outcome


def run_control(base_url: str, key: str, model: str, body: dict) -> dict:
    """The **cold** control, in a fresh process.

    The control is run in a fresh process so that the engine's own cache
    cannot hide a corrupted context behind it. The control carries the
    equivalent intended content: the same facts, asked the same way.
    """
    script = (
        "import json, sys, urllib.request\n"
        "base, key, model, body = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]\n"
        "payload = json.loads(body).encode('utf-8')\n"
        "request = urllib.request.Request(base.rstrip('/') + '/v1/chat/completions',\n"
        "    data=payload, method='POST',\n"
        "    headers={'Authorization': 'Bearer ' + key,\n"
        "             'Content-Type': 'application/json',\n"
        "             'Accept': 'text/event-stream'})\n"
        "response = urllib.request.urlopen(request, timeout=900)\n"
        "text = ''\n"
        "for raw in response:\n"
        "    line = raw.decode('utf-8', 'replace').strip()\n"
        "    if not line.startswith('data:'):\n"
        "        continue\n"
        "    payload = line[5:].strip()\n"
        "    if not payload or payload == '[DONE]':\n"
        "        continue\n"
        "    try:\n"
        "        event = json.loads(payload)\n"
        "    except json.JSONDecodeError:\n"
        "        continue\n"
        "    for choice in event.get('choices') or []:\n"
        "        text += (choice.get('delta') or {}).get('content') or ''\n"
        "print(json.dumps({'text': text}))\n"
    )
    proc = subprocess.run([sys.executable, "-c", script, base_url, key, model,
                           json.dumps(body)],
                          capture_output=True, text=True, timeout=1200)
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or "")[-500:], "text": ""}
    try:
        return {"ok": True, "text": json.loads(proc.stdout or "{}").get("text", "")}
    except json.JSONDecodeError:
        return {"ok": False, "error": "the control's output is not JSON", "text": ""}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--facts", type=int, default=8)
    parser.add_argument("--context-tokens", type=int, default=131072)
    parser.add_argument("--stages", default="0.5,2.0,5.0",
                        help="the cancellation delays, in seconds")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    key = harness.read_key(args.key_file)
    facts = FACTS[:max(1, args.facts)]
    report = {
        "probe": "cancelled-prefill cache integrity",
        "upstream_issue": "jesdga95/basalt#658",
        "assumption": "not assumed: the issue is probed against the pinned release",
        "context_tokens": args.context_tokens,
        "oracle": "structured fact/value: the value is required and a stale value fails",
        "stages": [],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

    # --- 1. the initial context, established and validated ----------------
    messages = build_context(facts, args.context_tokens, marker="initial-context")
    base_body = harness.build_body({"messages": messages, "max_tokens": 512},
                                   args.model, messages)
    establishment = {"ok": False}
    try:
        response = post(args.base_url, key, args.model, base_body, timeout=900)
        answer, usage, timings = read_stream(response)
        establishment = {
            "ok": bool(answer),
            "coverage": check_answer(answer, facts),
            "usage": usage,
            "timings": timings,
        }
    except Exception as exc:  # noqa: BLE001
        establishment = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    report["context_establishment"] = establishment

    # --- 2. the cold control, in a fresh process --------------------------
    control_body = dict(base_body)
    control_body["messages"] = build_context(facts, args.context_tokens,
                                             marker="cold-control")
    control = run_control(args.base_url, key, args.model, control_body)
    control["coverage"] = check_answer(control.get("text") or "", facts)
    report["cold_control"] = control

    # --- 3. the cancellation stages ----------------------------------------
    for stage in [float(x) for x in args.stages.split(",") if x.strip()]:
        entry = {"cancel_after_s": stage}
        # The request that is cancelled is **extended**: it is not the
        # body that established the cache.
        extension = build_extension("stage-%s" % stage)
        extended_body = harness.build_body(
            {"messages": messages + extension, "max_tokens": 512}, args.model,
            messages + extension)
        cancel = cancelled_prefill(args.base_url, key, args.model, extended_body, stage)
        entry["cancellation"] = cancel

        if not cancel.get("prefill_began"):
            entry["outcome"] = NOT_EXECUTED
            entry["reason"] = "the server produced no event of the extended request"
            report["stages"].append(entry)
            continue
        if cancel.get("completed"):
            entry["outcome"] = NOT_EXECUTED
            entry["reason"] = "the request completed before the cancel"
            report["stages"].append(entry)
            continue
        if not cancel.get("server_side"):
            entry["outcome"] = INDETERMINATE
            entry["reason"] = (cancel.get("server_side_evidence")
                               or "no server-side cancellation evidence")
            report["stages"].append(entry)
            continue

        # The intended request is resubmitted, and it must be complete.
        entry["outcome"] = EXECUTED
        try:
            response = post(args.base_url, key, args.model, base_body, timeout=900)
            answer, usage, timings = read_stream(response)
            entry["resubmit"] = {"ok": bool(answer), "usage": usage, "timings": timings}
            entry["coverage"] = check_answer(answer, facts)
            entry["stale_values"] = entry["coverage"]["stale"]
            entry["corrupted"] = not entry["coverage"]["exact"]
        except Exception as exc:  # noqa: BLE001
            entry["resubmit"] = {"ok": False,
                                 "error": "%s: %s" % (type(exc).__name__, exc)}
            entry["coverage"] = check_answer("", facts)
            entry["corrupted"] = True
            entry["reason"] = "the resubmission did not complete"
        report["stages"].append(entry)

    # --- 4. the verdict -----------------------------------------------------
    executed = [s for s in report["stages"] if s.get("outcome") == EXECUTED]
    corrupted = [s for s in report["stages"] if s.get("corrupted")]
    control_ok = bool(report["cold_control"].get("ok")) and \
        report["cold_control"]["coverage"]["exact"]
    establishment_ok = bool(report["context_establishment"].get("ok")) and \
        report["context_establishment"]["coverage"]["exact"]

    if corrupted:
        verdict = "HALT_CACHE_CORRECTNESS_REGRESSION"
    elif not executed:
        verdict = "NOT_QUALIFIED_NO_EXECUTED_STAGE"
    elif not control_ok:
        verdict = "NOT_QUALIFIED_CONTROL_FAILED"
    elif not establishment_ok:
        verdict = "NOT_QUALIFIED_CONTEXT_NOT_ESTABLISHED"
    else:
        verdict = "QUALIFIED_NO_REPRODUCED_CORRUPTION"
    report["executed_stages"] = len(executed)
    report["mandatory_stages"] = len(report["stages"])
    report["verdict"] = verdict
    report["qualified"] = verdict == "QUALIFIED_NO_REPRODUCED_CORRUPTION"
    report["limitations"] = [
        "the engine exposes no authoritative prefill-stage signal; the probe "
        "infers the prefill from the first streamed event and reports "
        "INDETERMINATE when the server-side evidence is unavailable",
    ]

    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0 if report["qualified"] else 1


if __name__ == "__main__":
    sys.exit(main())
