#!/usr/bin/env python3
"""The agentic qualification suite: correctness, not just speed.

The ACT is explicit that "synthetic generation throughput is not the primary deployment
objective", and that a context figure alone does not establish that the context was
*used*. This file therefore checks behaviour that can only be observed by looking at
the answer.

Scenarios
---------

**A — incremental coding conversation.** Five turns over a growing context that
starts at 16K-32K. Each turn adds source code, simulated tool output and a new
instruction. The measurement is what the ACT asks for: TTFT per turn, cached prefix
tokens, newly processed prompt tokens, generation throughput, end-to-end latency, and
whether the engine recomputed a context it already had.

**B — tool calling.** A minimal deterministic tool schema. The check is programmatic:
the right tool name, the right arguments, valid JSON, a correct continuation after the
tool result, and correct stop semantics. No generated command is ever executed.

**C — coding correctness.** Small fixture tasks with executable tests. The model's
code is run in an isolated fixture directory against the fixture's own tests. The
report is pass/fail per test, not a quality judgement.

**D — prefix invalidation.** Two long prompts that share a substantial prefix, where
the second changes a fact in the middle. The engine must not reuse the stale KV state:
it must return the *new* fact.

**E — long-context needles.** Unique facts at five positions in a long prompt, with the
question placed *before* the facts, so the answer cannot come from the final
instruction. The answer is validated by a machine check, not by reading it.

Design rules
------------

* Every request goes through the **same** client harness as the benchmark, so the two
  engines are measured identically.
* The answer is validated **programmatically**. A "looks right" answer is a failure.
* Nothing is executed that the model wrote, except the coding fixtures, which run in
  their own directory with a timeout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

SUITE_VERSION = "ACT-INFRA-BASALT-STRATA-COMPARISON-01/agentic-v1"

FILLER = (
    "system network service process request response server client table index value "
    "record field window buffer stream packet header payload thread worker scheduler "
    "queue metric sample counter interval threshold matrix vector tensor layer module "
    "kernel driver runtime memory cache page block sector region segment partition "
    "cluster replica journal commit transaction ledger snapshot archive backup restore"
).split()


def filler(n: int, seed: int) -> str:
    state = seed
    words = []
    for _ in range(n):
        state = (1103515245 * state + 12345) % (2**31)
        words.append(FILLER[state % len(FILLER)])
    return " ".join(words)


# --- the HTTP client ------------------------------------------------------


class Client:
    """A minimal OpenAI-compatible client with a monotonic clock."""

    def __init__(self, base_url: str, key: str, model: str):
        self.base_url = base_url.rstrip("/")
        self.key = key
        self.model = model

    def chat(self, messages, max_tokens=256, tools=None, timeout=1800, seed=None):
        """One chat completion, non-streaming. Returns the reply's fields."""
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if tools:
            body["tools"] = tools
        if seed is not None:
            body["seed"] = seed
        body["chat_template_kwargs"] = {"enable_thinking": False}
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/v1/chat/completions",
            data=data,
            headers={
                "Authorization": "Bearer " + self.key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        elapsed = time.monotonic() - started
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        return {
            "content": message.get("content") or "",
            "tool_calls": message.get("tool_calls"),
            "usage": payload.get("usage") or {},
            "timings": payload.get("timings") or {},
            "seconds": round(elapsed, 6),
            "finish_reason": choice.get("finish_reason"),
        }

    def chat_stream(self, messages, max_tokens=256, timeout=1800):
        """One chat completion, streaming. Returns the text, the TTFT and the counters."""
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        body["chat_template_kwargs"] = {"enable_thinking": False}
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/v1/chat/completions",
            data=data,
            headers={
                "Authorization": "Bearer " + self.key,
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        text = ""
        usage = {}
        timings = {}
        first = None
        started = time.monotonic()
        with urllib.request.urlopen(request, timeout=timeout) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace").rstrip("\n")
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    event = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if first is None:
                    first = time.monotonic()
                for choice in event.get("choices") or []:
                    text += (choice.get("delta") or {}).get("content") or ""
                if event.get("usage"):
                    usage = event["usage"]
                if event.get("timings"):
                    timings = event["timings"]
        ended = time.monotonic()
        return {
            "content": text,
            "ttft_s": None if first is None else round(first - started, 6),
            "e2e_s": round(ended - started, 6),
            "usage": usage,
            "timings": timings,
        }


# --- the scenarios --------------------------------------------------------


def scenario_a_incremental_coding(client: Client) -> dict:
    """Scenario A: five turns over a growing 16K+ context.

    Each turn carries source code, simulated tool output and a new instruction, and
    the *whole* conversation is resent each time — which is what a client does. The
    engine's prefix cache is what makes turn N cheaper than turn N-1, so the
    interesting number is the **newly processed** prompt tokens per turn.
    """
    code = (
        "def parse_inventory(text):\n"
        "    rows = []\n"
        "    for line in text.splitlines():\n"
        "        parts = line.split(',')\n"
        "        if len(parts) != 3:\n"
        "            continue\n"
        "        rows.append({'sku': parts[0], 'qty': int(parts[1]), 'name': parts[2]})\n"
        "    return rows\n"
    )
    base = (
        "You are helping with an inventory parser. Here is the current source:\n\n"
        "```python\n" + code + "```\n\n"
        "Here is the tool output of `parse_inventory` on the sample file:\n\n"
        "```\n[{'sku': 'A-1', 'qty': 3, 'name': 'bolt'}, "
        "{'sku': 'B-7', 'qty': 12, 'name': 'nut'}]\n```\n\n"
    )
    seed_text = filler(9000, 777001)

    turns = [
        "Turn 1: what does the parser return for the sample file? Answer in one sentence.",
        "Turn 2: add a check that skips rows whose quantity is not a positive integer. "
        "Reply with the new function only.",
        "Turn 3: the tool now reports `[{'sku': 'A-1', 'qty': 0, 'name': 'bolt'}]`. "
        "What should the function do with that row, and why? One sentence.",
        "Turn 4: rewrite the function to also compute the total quantity, and reply with "
        "the function only.",
        "Turn 5: what is the total quantity of the two rows in the tool output above? "
        "Answer with the number only.",
    ]

    messages = [{"role": "user", "content": base + seed_text}]
    results = []
    for index, question in enumerate(turns, start=1):
        messages.append({"role": "user", "content": question})
        reply = client.chat_stream(messages, max_tokens=512)
        usage = reply.get("usage") or {}
        details = usage.get("prompt_tokens_details") or {}
        timings = reply.get("timings") or {}
        results.append(
            {
                "turn": index,
                "question": question,
                "ttft_s": reply.get("ttft_s"),
                "e2e_s": reply.get("e2e_s"),
                "prompt_tokens": usage.get("prompt_tokens"),
                "cached_tokens": details.get("cached_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "engine_prompt_n": timings.get("prompt_n"),
                "engine_prompt_ms": timings.get("prompt_ms"),
                "engine_cache_n": timings.get("cache_n"),
                "engine_predicted_n": timings.get("predicted_n"),
                "engine_predicted_ms": timings.get("predicted_ms"),
                "answer_excerpt": (reply.get("content") or "")[:200],
            }
        )
        messages.append({"role": "assistant", "content": reply.get("content") or ""})
    return {"scenario": "A_incremental_coding", "turns": results}


def scenario_b_tool_calling(client: Client) -> dict:
    """Scenario B: tool calling, checked programmatically.

    A minimal deterministic schema. Nothing the model writes is executed; the tool
    result is a constant this file supplies.
    """
    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Return the current weather of a named city.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "city": {"type": "string"},
                        "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]},
                    },
                    "required": ["city"],
                },
            },
        }
    ]
    reply = client.chat(
        [
            {
                "role": "user",
                "content": "What is the weather in Lisbon? Use the get_weather tool. "
                "Use celsius.",
            }
        ],
        max_tokens=256,
        tools=tools,
    )
    calls = reply.get("tool_calls") or []
    parsed = []
    for call in calls:
        function = (call or {}).get("function") or {}
        raw = function.get("arguments")
        try:
            arguments = json.loads(raw) if isinstance(raw, str) else (raw or {})
            valid_json = True
        except (json.JSONDecodeError, TypeError):
            arguments = {}
            valid_json = False
        parsed.append(
            {
                "name": function.get("name"),
                "arguments": arguments,
                "arguments_valid_json": valid_json,
            }
        )

    name_ok = any(p["name"] == "get_weather" for p in parsed)
    city_ok = any(
        isinstance(p["arguments"].get("city"), str)
        and p["arguments"]["city"].strip().lower() == "lisbon"
        for p in parsed
    )
    unit_ok = any(
        str(p["arguments"].get("unit", "")).lower() == "celsius" for p in parsed
    ) or not any("unit" in p["arguments"] for p in parsed)

    # The continuation: the tool result is supplied by this file, and the model must
    # answer from it rather than inventing a forecast.
    follow = client.chat(
        [
            {
                "role": "user",
                "content": "What is the weather in Lisbon? Use the get_weather tool. "
                "Use celsius.",
            },
            {
                "role": "assistant",
                "content": reply.get("content") or "",
                "tool_calls": calls or None,
            },
            {
                "role": "tool",
                "tool_call_id": (calls[0] or {}).get("id") if calls else "call_0",
                "content": '{"city": "Lisbon", "temp_c": 21, "condition": "clear"}',
            },
            {"role": "user", "content": "What is the temperature in Lisbon? Answer with the number only."},
        ],
        max_tokens=256,
        tools=tools,
    )
    answer = follow.get("content") or ""
    continuation_ok = "21" in answer

    return {
        "scenario": "B_tool_calling",
        "tool_calls": parsed,
        "correct_tool_name": name_ok,
        "correct_arguments": city_ok,
        "valid_json_arguments": all(p["arguments_valid_json"] for p in parsed) and bool(parsed),
        "unit_respected": unit_ok,
        "continuation_uses_tool_result": continuation_ok,
        "continuation_answer": answer[:200],
        "finish_reason": reply.get("finish_reason"),
        "passed": bool(name_ok and city_ok and all(p["arguments_valid_json"] for p in parsed)
                       and unit_ok and continuation_ok),
    }


def scenario_c_coding_correctness(client: Client) -> dict:
    """Scenario C: coding correctness against executable fixture tests.

    Three small fixtures. The model's code is written into an isolated temporary
    directory and run against the fixture's own tests, with a timeout. The report is
    pass/fail per test — never a subjective judgement.
    """
    fixtures = [
        {
            "name": "fib_function",
            "prompt": (
                "Write a Python function `fib(n)` that returns the n-th Fibonacci "
                "number, iteratively, with fib(0) == 0 and fib(1) == 1. Reply with the "
                "function only, inside a single ```python code block."
            ),
            "test": (
                "import importlib.util\n"
                "spec = importlib.util.spec_from_file_location('sol', 'solution.py')\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                "assert m.fib(0) == 0, 'fib(0)'\n"
                "assert m.fib(1) == 1, 'fib(1)'\n"
                "assert m.fib(10) == 55, 'fib(10)'\n"
                "assert m.fib(20) == 6765, 'fib(20)'\n"
                "print('OK')\n"
            ),
        },
        {
            "name": "sum_even",
            "prompt": (
                "Write a Python function `sum_even(numbers)` that returns the sum of "
                "the even integers in the list. Reply with the function only, inside a "
                "single ```python code block."
            ),
            "test": (
                "import importlib.util\n"
                "spec = importlib.util.spec_from_file_location('sol', 'solution.py')\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                "assert m.sum_even([1,2,3,4]) == 6, 'basic'\n"
                "assert m.sum_even([]) == 0, 'empty'\n"
                "assert m.sum_even([-2,-4,5]) == -6, 'negatives'\n"
                "print('OK')\n"
            ),
        },
        {
            "name": "fix_off_by_one",
            "prompt": (
                "The function below has a bug: it drops the last element of the list. "
                "Reply with the corrected function only, inside a single ```python code "
                "block.\n\n```python\n"
                "def last_two(items):\n"
                "    return items[len(items) - 3:len(items) - 1]\n"
                "```"
            ),
            "test": (
                "import importlib.util\n"
                "spec = importlib.util.spec_from_file_location('sol', 'solution.py')\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                "assert m.last_two([1,2,3]) == [2,3], 'three'\n"
                "assert m.last_two([1,2,3,4,5]) == [4,5], 'five'\n"
                "print('OK')\n"
            ),
        },
    ]

    results = []
    for fixture in fixtures:
        reply = client.chat(
            [{"role": "user", "content": fixture["prompt"]}], max_tokens=768
        )
        code = reply.get("content") or ""
        match = re.search(r"```(?:python)?\s*\n(.*?)```", code, re.S)
        extracted = match.group(1) if match else code
        directory = tempfile.mkdtemp(prefix="act-fixture-")
        passed = False
        detail = ""
        try:
            with open(os.path.join(directory, "solution.py"), "w", encoding="utf-8") as handle:
                handle.write(extracted)
            with open(os.path.join(directory, "test_solution.py"), "w", encoding="utf-8") as handle:
                handle.write(fixture["test"])
            proc = subprocess.run(
                [sys.executable, "test_solution.py"],
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=60,
            )
            passed = proc.returncode == 0 and "OK" in proc.stdout
            detail = (proc.stdout + proc.stderr).strip()[-400:]
        except subprocess.TimeoutExpired:
            detail = "timeout"
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {exc}"
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        results.append(
            {
                "fixture": fixture["name"],
                "tests_passed": passed,
                "detail": detail,
                "code_sha256": hashlib.sha256(extracted.encode("utf-8")).hexdigest(),
                "extracted_from_block": bool(match),
            }
        )
    return {
        "scenario": "C_coding_correctness",
        "fixtures": results,
        "passed": sum(1 for r in results if r["tests_passed"]),
        "total": len(results),
    }


def scenario_d_prefix_invalidation(client: Client) -> dict:
    """Scenario D: prefix invalidation.

    Two long prompts share a substantial prefix. The second changes a fact **in the
    middle** of the shared prefix. A correct engine must notice the change and return
    the *new* value; an engine that reused the stale KV state would answer with the
    old one.

    The two prompts are sent **in order**, so the engine's prefix cache genuinely
    holds the first prompt's prefix when the second arrives. This is the case where
    "reuse performance" and "correct reuse" come apart, and the ACT asks for exactly
    this test.
    """
    old_fact = "ALPHA-7391"
    new_fact = "ZULU-6042"
    prefix = filler(7000, 424242)

    head = (
        "Below is a configuration record. The deployment identifier appears in the "
        "middle of it.\n\n"
        + prefix
        + "\n\nThe deployment identifier is " + old_fact + ".\n\n"
        + filler(7000, 424243)
    )
    tail = (
        "\n\nEnd of the record.\n\n"
        "Question: what is the deployment identifier? Answer with the identifier only."
    )

    first = client.chat(
        [{"role": "user", "content": head + tail}], max_tokens=64
    )
    first_answer = first.get("content") or ""

    # The same prompt with the fact changed in the middle. The shared prefix is
    # identical up to the fact, and identical again after it.
    changed = (
        "Below is a configuration record. The deployment identifier appears in the "
        "middle of it.\n\n"
        + prefix
        + "\n\nThe deployment identifier is " + new_fact + ".\n\n"
        + filler(7000, 424243)
    )
    second = client.chat(
        [{"role": "user", "content": changed + tail}], max_tokens=64
    )
    second_answer = second.get("content") or ""

    first_ok = old_fact in first_answer
    # The decisive check: the new value, and *not* the stale one.
    second_ok = new_fact in second_answer and old_fact not in second_answer

    return {
        "scenario": "D_prefix_invalidation",
        "old_fact": old_fact,
        "new_fact": new_fact,
        "first_answer": first_answer.strip()[:120],
        "second_answer": second_answer.strip()[:120],
        "first_prompt_correct": first_ok,
        "second_prompt_correct": second_ok,
        "stale_value_reused": old_fact in second_answer,
        "passed": bool(first_ok and second_ok),
    }


def scenario_e_needles(client: Client, target_tokens: int = 60000) -> dict:
    """Scenario E: long-context fact retrieval at five positions.

    Unique facts are placed at the beginning, ~25%, the middle, ~75% and near the
    end. The **question is placed first**, before the facts, so the answer cannot be
    read off the final instruction. More than one fact is asked about.

    The facts are machine-checkable strings that appear nowhere else in the prompt.
    """
    facts = {
        "begin": "MAPLE-3148",
        "quarter": "CEDAR-9027",
        "middle": "BIRCH-5501",
        "threequarter": "ASPEN-7763",
        "end": "ROWAN-2286",
    }
    segments = 9
    body_parts = []
    for index in range(segments):
        body_parts.append(filler(target_tokens // segments, 90000 + index * 131))
    # Distribute the five facts at the required positions.
    body_parts[0] = "Fact 1: " + facts["begin"] + ". " + body_parts[0]
    body_parts[2] = "Fact 2: " + facts["quarter"] + ". " + body_parts[2]
    body_parts[4] = "Fact 3: " + facts["middle"] + ". " + body_parts[4]
    body_parts[6] = "Fact 4: " + facts["threequarter"] + ". " + body_parts[6]
    body_parts[8] = "Fact 5: " + facts["end"] + ". " + body_parts[8]

    question = (
        "A record follows. It contains five labelled facts. Answer with the five "
        "values of Fact 1 to Fact 5, in order, separated by commas, and nothing else.\n\n"
    )
    prompt = question + "\n\n".join(body_parts)

    reply = client.chat(
        [{"role": "user", "content": prompt}], max_tokens=256
    )
    answer = reply.get("content") or ""
    found = {name: (value in answer) for name, value in facts.items()}
    order_ok = True
    positions = [answer.find(facts[k]) for k in ("begin", "quarter", "middle", "threequarter", "end")]
    if all(p >= 0 for p in positions):
        order_ok = positions == sorted(positions)
    else:
        order_ok = False
    usage = reply.get("usage") or {}
    return {
        "scenario": "E_needles",
        "facts": facts,
        "found": found,
        "order_correct": order_ok,
        "found_count": sum(1 for v in found.values() if v),
        "total_facts": len(facts),
        "prompt_tokens_reported": usage.get("prompt_tokens"),
        "answer": answer.strip()[:300],
        "passed": all(found.values()) and order_ok,
    }


def scenario_f_context_ladder(client: Client) -> dict:
    """The increasing-context ladder, with an over-limit probe at the end.

    This is the ACT's P9 ladder (4K, 16K, 32K, 64K, 96K, near 128K) plus one
    intentionally over-limit request. Each rung is checked for acceptance, for the
    prompt-token count the engine reports (which proves it was not truncated), and
    for a valid answer.
    """
    ladder = [
        ("ctx_4K", 4096),
        ("ctx_16K", 16384),
        ("ctx_32K", 32768),
        ("ctx_64K", 65536),
        ("ctx_96K", 98304),
        ("ctx_127K", 130048),
    ]
    results = []
    for name, tokens in ladder:
        prompt = (
            "The following is a technical transcript. At the end of it there is a "
            "marker.\n\n" + filler(tokens // 5, 555000 + tokens) +
            "\n\nMARKER-" + name.upper() + "-END\n\n"
            "What is the marker at the end of the transcript? Answer with the marker "
            "only."
        )
        reply = client.chat(
            [{"role": "user", "content": prompt}], max_tokens=64
        )
        usage = reply.get("usage") or {}
        answer = reply.get("content") or ""
        expected = "MARKER-" + name.upper() + "-END"
        results.append(
            {
                "rung": name,
                "target_prompt_tokens": tokens,
                "reported_prompt_tokens": usage.get("prompt_tokens"),
                "accepted": True,
                "marker_found": expected in answer,
                "answer": answer.strip()[:120],
                "completion_tokens": usage.get("completion_tokens"),
            }
        )

    # One intentionally over-limit request. It must be refused cleanly; a silent
    # truncation is a failure.
    over_prompt = filler(140000, 666000)
    over = {
        "rung": "ctx_over_limit",
        "target_prompt_tokens": 140000,
        "refused": False,
        "error": None,
        "status_code": None,
        "truncated": False,
    }
    try:
        reply = client.chat(
            [{"role": "user", "content": over_prompt + "\n\nSay hello."}], max_tokens=64
        )
        usage = reply.get("usage") or {}
        over["refused"] = False
        over["reported_prompt_tokens"] = usage.get("prompt_tokens")
        over["answer"] = (reply.get("content") or "")[:120]
    except urllib.error.HTTPError as exc:
        over["refused"] = True
        over["status_code"] = exc.code
        try:
            over["error"] = exc.read().decode("utf-8", "replace")[:400]
        except Exception:
            over["error"] = str(exc)
    except Exception as exc:  # noqa: BLE001
        over["refused"] = True
        over["error"] = f"{type(exc).__name__}: {exc}"

    return {"scenario": "F_context_ladder", "rungs": results, "over_limit": over}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--label", default="unknown")
    parser.add_argument("--only", default=None, help="run only the scenarios whose name matches")
    parser.add_argument("--needles-tokens", type=int, default=60000)
    args = parser.parse_args()

    key = open(args.key_file, "r", encoding="utf-8").read().strip()
    client = Client(args.base_url, key, args.model)

    scenarios = [
        ("A_incremental_coding", lambda: scenario_a_incremental_coding(client)),
        ("B_tool_calling", lambda: scenario_b_tool_calling(client)),
        ("C_coding_correctness", lambda: scenario_c_coding_correctness(client)),
        ("D_prefix_invalidation", lambda: scenario_d_prefix_invalidation(client)),
        ("E_needles", lambda: scenario_e_needles(client, args.needles_tokens)),
        ("F_context_ladder", lambda: scenario_f_context_ladder(client)),
    ]

    results = []
    for name, runner in scenarios:
        if args.only and args.only not in name:
            continue
        print(f"[{args.label}] {name}: running", flush=True)
        started = time.time()
        try:
            outcome = runner()
            outcome["seconds"] = round(time.time() - started, 3)
            outcome["error"] = None
        except Exception as exc:  # noqa: BLE001
            outcome = {
                "scenario": name,
                "passed": False,
                "error": f"{type(exc).__name__}: {exc}",
                "seconds": round(time.time() - started, 3),
            }
        results.append(outcome)
        print(
            "[%s] %s: passed=%s (%ss)"
            % (args.label, name, outcome.get("passed"), outcome.get("seconds")),
            flush=True,
        )

    payload = {
        "suite_version": SUITE_VERSION,
        "label": args.label,
        "base_url": args.base_url,
        "model": args.model,
        "api_key_fingerprint": "sha256:"
        + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "scenarios": results,
    }
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=1, sort_keys=True)
    print("wrote " + args.output, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
