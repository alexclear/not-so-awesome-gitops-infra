#!/usr/bin/env python3
"""Measure the inference service of the PolyStrata guest.

The script sends the requests of the performance comparison to the live
service and writes the results as JSON. Every case is sent once as a
warm-up and then the measured number of times, and the median of the
measured runs is reported beside the individual results.

The API key is read from the file that systemd hands to the service, so
the key never appears in an argument of a process and never in the
report.

    python benchmark.py --key-file /etc/polystrata-credentials/api-key \
        --output /var/lib/polystrata/benchmark.json

Two rules govern what the script reports.

The first is that a case is either *answered* or *correct*, and the report
never calls an answered reply a correct one. The long-context cases ask
the model for the number of the last paragraph of the prompt, and the
checker compares the answer against that number: a reply that carries an
answer but names the wrong paragraph is a failure, not a pass. The short
chat is checked against the exact expected text, and the tool call is
checked against the documented schema. The script exits non-zero when any
case fails its check, so that a wrong answer cannot be reported as a
successful benchmark.

The second is that the prompt path is reported from the raw counters of
the engine and not only from the rate the server computes. The server's
`timings.prompt_per_second` is `prompt_n / prompt_ms`, where `prompt_n`
is the number of prompt tokens the engine actually read and `prompt_ms`
is its own clock. When the conversation cache already held the prefix of
the prompt, `prompt_n` is small while `prompt_ms` still covers the whole
read, and the reported rate collapses. The script therefore records
`prompt_n`, `prompt_ms`, `cache_n`, `cached_tokens` and `prompt_read`
beside the wall time of every request, so that the reader can tell a
slow prefill from a prompt that was mostly served from the cache.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
import urllib.error
import urllib.request


def build_request(url: str, key: str, body: dict, timeout: int) -> dict:
    """Send one request and return its body and its wall-clock time."""
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    started = time.monotonic()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    elapsed = time.monotonic() - started
    return {"response": payload, "wall_seconds": elapsed}


def chat_body(model: str, prompt: str, max_tokens: int, tools=None) -> dict:
    """The body of a chat completion without the thinking of the model."""
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
        "stream": False,
    }
    if tools:
        body["tools"] = tools
    return body


def long_prompt(paragraphs: int) -> str:
    """A prompt of the requested number of paragraphs.

    The paragraphs are numbered from zero, and the question asks for the
    number of the last one, so that the checker of the case knows the
    answer that the prompt asks for.
    """
    body = "\n".join(
        f"Paragraph {index} of the long prompt. The PolyStrata inference "
        "server answers an OpenAI-compatible chat completion. The request "
        "carries the model name, the messages, the sampling settings and "
        "the generation limit. The server reads the prompt, keeps the "
        "attention cache for the length of the context and writes the answer "
        "token by token."
        for index in range(paragraphs)
    )
    return (
        f"{body}\n\nIn one sentence, what is the last paragraph number? "
        f"Reply with the number only."
    )


WEATHER_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get the current weather of a city.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string"},
                    "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]},
                },
                "required": ["city", "unit"],
            },
        },
    }
]



def raw_timings(response: dict) -> dict:
    """The raw counters of one request.

    The server's own fields are recorded beside the ones of the usage
    object, because the two count different things: `usage.prompt_tokens`
    is the whole prompt, `timings.prompt_n` is the part of it that the
    engine read, and `timings.cache_n` is the part that the conversation
    cache already held. A reader can only reconcile a prompt rate when all
    three of them are there.
    """
    timings = response.get("timings") or {}
    usage = response.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    prompt_n = timings.get("prompt_n")
    prompt_ms = timings.get("prompt_ms")
    effective = None
    if prompt_n and prompt_ms:
        effective = round(prompt_n / (prompt_ms / 1000), 1)
    return {
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "cached_tokens": details.get("cached_tokens"),
        "cache_n": timings.get("cache_n"),
        "prompt_n": prompt_n,
        "prompt_ms": prompt_ms,
        "prompt_read": timings.get("prompt_read"),
        "prompt_per_second": timings.get("prompt_per_second"),
        "prompt_per_second_from_raw": effective,
        "predicted_n": timings.get("predicted_n"),
        "predicted_ms": timings.get("predicted_ms"),
        "predicted_per_second": timings.get("predicted_per_second"),
        "draft_n": timings.get("draft_n"),
        "draft_n_accepted": timings.get("draft_n_accepted"),
    }


def summarise(case: str, runs: list[dict], correct: list[bool]) -> dict:
    """The median and the individual results of one case."""
    wall = [run["wall_seconds"] for run in runs]
    raw = [raw_timings(run["response"]) for run in runs]
    decode = [item["predicted_per_second"] or 0.0 for item in raw]
    prompt = [item["prompt_per_second"] or 0.0 for item in raw]
    # The prompt rate recomputed from the raw counters. It is the rate of
    # the tokens that the engine really read, so it is the figure that a
    # comparison against another engine has to use.
    prompt_from_raw = [item["prompt_per_second_from_raw"] or 0.0 for item in raw]
    return {
        "case": case,
        "runs": len(runs),
        "correct": sum(correct),
        "all_correct": all(correct),
        "wall_seconds_median": statistics.median(wall),
        "wall_seconds_each": wall,
        "decode_per_second_median": statistics.median(decode),
        "decode_per_second_each": decode,
        "prompt_per_second_median": statistics.median(prompt),
        "prompt_per_second_each": prompt,
        "prompt_per_second_from_raw_median": statistics.median(prompt_from_raw),
        "prompt_per_second_from_raw_each": prompt_from_raw,
        "raw_timings": raw,
        "prompt_tokens": [item["prompt_tokens"] for item in raw],
        "completion_tokens": [item["completion_tokens"] for item in raw],
        "cached_tokens": [item["cached_tokens"] for item in raw],
        "cache_n": [item["cache_n"] for item in raw],
        "prompt_n": [item["prompt_n"] for item in raw],
        "prompt_ms": [item["prompt_ms"] for item in raw],
        "prompt_read": [item["prompt_read"] for item in raw],
        "draft_accepted": [item["draft_n_accepted"] for item in raw],
        "draft_total": [item["draft_n"] for item in raw],
        "finish_reasons": [
            (run["response"].get("choices") or [{}])[0].get("finish_reason")
            for run in runs
        ],
    }


def tool_call_correct(response: dict) -> bool:
    """The call carries the documented name and both required fields."""
    choice = response["choices"][0]
    if choice.get("finish_reason") != "tool_calls":
        return False
    calls = choice["message"].get("tool_calls") or []
    if not calls:
        return False
    call = calls[0]
    if call["function"]["name"] != "get_weather":
        return False
    arguments = json.loads(call["function"]["arguments"])
    if set(arguments) != {"city", "unit"}:
        return False
    return isinstance(arguments["city"], str) and isinstance(arguments["unit"], str)


def content_of(response: dict) -> str:
    """The text of the first choice of a reply."""
    choices = response.get("choices") or []
    if not choices:
        return ""
    return (choices[0].get("message") or {}).get("content") or ""


def answered(response: dict) -> bool:
    """The reply carries an answer and was not cut short.

    This is the availability of the service, not the correctness of the
    model. It is reported under its own name, and it never stands in for a
    correctness check.
    """
    choices = response.get("choices") or []
    if not choices:
        return False
    if choices[0].get("finish_reason") != "stop":
        return False
    return bool(content_of(response).strip())


def exact_reply(expected: str):
    """The checker of a reply that has to carry the expected text.

    The comparison is exact: the reply is stripped of its surrounding
    whitespace and has to equal the expected text. A reply that carries
    the expected text among other words is not an exact reply, so it does
    not pass.
    """

    def check(response: dict) -> bool:
        if not answered(response):
            return False
        return content_of(response).strip() == expected.strip()

    return check


def names_number(expected: int):
    """The checker of a reply that has to name one number.

    The reply has to carry the expected number and no other number, so a
    reply that names a paragraph of the prompt instead of the last one
    fails. The numbers are read out of the reply as whole numbers and
    compared as a set.

    A reply that negates the expected number is not an answer that names
    it. The prompt asks for the number of the last paragraph, and a
    reply such as "Not 361" carries the number 361 as a *negative*
    answer, so it must not pass the check. Every number of the reply
    therefore has to be a positive one, and no word that denies it may
    stand next to it.
    """

    def check(response: dict) -> bool:
        if not answered(response):
            return False
        content = content_of(response)
        numbers = {int(match) for match in re.findall(r"-?\d+", content)}
        if numbers != {expected}:
            return False
        # A signed number is a negation of its magnitude, and a word
        # that denies the number denies the answer.
        if any(match.startswith("-") for match in re.findall(r"-?\d+", content)):
            return False
        return not re.search(
            r"\b(not|never|isn't|is not|n't)\b[^0-9]{0,12}" + str(expected),
            content,
            re.IGNORECASE,
        )

    return check


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--model", required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=3600)
    args = parser.parse_args()

    with open(args.key_file, encoding="utf-8") as handle:
        key = handle.read().strip()
    if not key:
        print("the API key file is empty", file=sys.stderr)
        return 2

    url = f"http://{args.host}:{args.port}/v1/chat/completions"
    # The long-context cases ask for the number of the last paragraph, and
    # the checker compares the answer against that number. The paragraphs
    # are numbered from zero, so the last paragraph of a prompt of N
    # paragraphs is N - 1.
    cases = [
        (
            "short_chat_256",
            chat_body(args.model, "Reply with exactly: PolyStrata P40 OK", 256),
            exact_reply("PolyStrata P40 OK"),
        ),
        (
            "tool_call",
            chat_body(
                args.model,
                "What is the weather in Saint Petersburg? Use the tool to find "
                "out. Use the unit celsius.",
                256,
                WEATHER_TOOL,
            ),
            tool_call_correct,
        ),
        ("prompt_4k", chat_body(args.model, long_prompt(60), 32), names_number(59)),
        ("prompt_16k", chat_body(args.model, long_prompt(241), 32), names_number(240)),
        (
            "agent_context_24k",
            chat_body(args.model, long_prompt(362), 32),
            names_number(361),
        ),
    ]

    report = {
        "model": args.model,
        "repetitions": args.repetitions,
        "cases": [],
        "failed_cases": [],
        "errored_cases": [],
    }
    for name, body, check in cases:
        try:
            build_request(url, key, body, args.timeout)
        except (urllib.error.URLError, OSError) as error:
            report["cases"].append({"case": name, "error": str(error)})
            report["errored_cases"].append(name)
            print(f"{name}: the request failed: {error}", file=sys.stderr)
            continue
        runs: list[dict] = []
        correct: list[bool] = []
        for _ in range(args.repetitions):
            run = build_request(url, key, body, args.timeout)
            runs.append(run)
            correct.append(bool(check(run["response"])))
        summary = summarise(name, runs, correct)
        report["cases"].append(summary)
        if not summary["all_correct"]:
            report["failed_cases"].append(name)
        print(
            f"{name}: median {summary['wall_seconds_median']:.2f}s, "
            f"decode {summary['decode_per_second_median']:.2f} tok/s, "
            f"prompt {summary['prompt_per_second_from_raw_median']:.2f} tok/s "
            f"(raw), correct {summary['correct']}/{summary['runs']}",
            file=sys.stderr,
        )

    report["all_correct"] = not report["failed_cases"] and not report["errored_cases"]
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
        handle.write("\n")
    if report["errored_cases"]:
        print(
            "the cases that could not be measured: "
            + ", ".join(report["errored_cases"]),
            file=sys.stderr,
        )
    if report["failed_cases"]:
        print(
            "the cases whose answers were wrong: " + ", ".join(report["failed_cases"]),
            file=sys.stderr,
        )
    # A benchmark that reports wrong answers as a pass is not a benchmark.
    # The script says so in its exit status, so that the caller cannot
    # mistake a wrong answer for a measurement.
    return 0 if report["all_correct"] else 1


if __name__ == "__main__":
    raise SystemExit(main())