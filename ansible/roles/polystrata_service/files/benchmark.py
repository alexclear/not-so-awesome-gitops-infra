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
"""

from __future__ import annotations

import argparse
import json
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
    """A prompt of the requested number of paragraphs."""
    body = "\n".join(
        f"Paragraph {index} of the long prompt. The PolyStrata inference "
        "server answers an OpenAI-compatible chat completion. The request "
        "carries the model name, the messages, the sampling settings and "
        "the generation limit. The server reads the prompt, keeps the "
        "attention cache for the length of the context and writes the answer "
        "token by token."
        for index in range(paragraphs)
    )
    return f"{body}\n\nIn one sentence, what is the last paragraph number?"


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



def summarise(case: str, runs: list[dict], correct: list[bool]) -> dict:
    """The median and the individual results of one case."""
    wall = [run["wall_seconds"] for run in runs]
    decode = [
        run["response"].get("timings", {}).get("predicted_per_second", 0.0)
        for run in runs
    ]
    prompt = [
        run["response"].get("timings", {}).get("prompt_per_second", 0.0)
        for run in runs
    ]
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
        "prompt_tokens": [
            run["response"].get("usage", {}).get("prompt_tokens", 0) for run in runs
        ],
        "completion_tokens": [
            run["response"].get("usage", {}).get("completion_tokens", 0)
            for run in runs
        ],
        "draft_accepted": [
            run["response"].get("timings", {}).get("draft_n_accepted", 0)
            for run in runs
        ],
        "draft_total": [
            run["response"].get("timings", {}).get("draft_n", 0) for run in runs
        ],
        "finish_reasons": [
            run["response"]["choices"][0].get("finish_reason") for run in runs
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


def answered(response: dict) -> bool:
    """The reply carries an answer and was not cut short."""
    choice = response["choices"][0]
    return choice.get("finish_reason") == "stop" and bool(
        (choice["message"].get("content") or "").strip()
    )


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
    cases = [
        (
            "short_chat_256",
            chat_body(args.model, "Reply with exactly: PolyStrata P40 OK", 256),
            lambda r: "PolyStrata P40 OK"
            in (r["choices"][0]["message"].get("content") or ""),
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
        ("prompt_4k", chat_body(args.model, long_prompt(60), 32), answered),
        ("prompt_16k", chat_body(args.model, long_prompt(241), 32), answered),
        ("agent_context_24k", chat_body(args.model, long_prompt(362), 32), answered),
    ]

    report = {"model": args.model, "repetitions": args.repetitions, "cases": []}
    for name, body, check in cases:
        try:
            build_request(url, key, body, args.timeout)
        except (urllib.error.URLError, OSError) as error:
            report["cases"].append({"case": name, "error": str(error)})
            continue
        runs: list[dict] = []
        correct: list[bool] = []
        for _ in range(args.repetitions):
            run = build_request(url, key, body, args.timeout)
            runs.append(run)
            correct.append(bool(check(run["response"])))
        summary = summarise(name, runs, correct)
        report["cases"].append(summary)
        print(
            f"{name}: median {summary['wall_seconds_median']:.2f}s, "
            f"decode {summary['decode_per_second_median']:.2f} tok/s, "
            f"correct {summary['correct']}/{summary['runs']}",
            file=sys.stderr,
        )

    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
        handle.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())