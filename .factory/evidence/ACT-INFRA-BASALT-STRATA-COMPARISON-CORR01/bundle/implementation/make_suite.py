#!/usr/bin/env python3
"""Build the frozen benchmark suite for the Basalt-vs-Strata comparison.

The suite is generated **once**, from the model's own tokenizer, and then
frozen: the same JSON file with the same SHA-256 is given to both engines.

This is the corrective generator of
``ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01``.

What changed against the predecessor's generator
-------------------------------------------------

* Each case declares an explicit **workload mode**:
  ``COLD_PREFILL``, ``WARM_EXACT_REUSE`` or ``INCREMENTAL_PREFILL``.
* The cold cells carry a **frozen marker seed** and a **frozen nonce**, so
  the same repetition of the same cell produces the same marker on every
  host and for every engine. The two engines therefore receive
  byte-identical prompts, and the markers cannot silently become a fixed
  prefix.
* The decode cells were rewritten. The predecessor asked the model for "one
  short sentence" and measured 17-21 generated tokens under a 256-token
  budget; that does not characterise a steady-state decode. The new decode
  cells ask for sustained output and the sustained classification requires
  at least 512 actually generated tokens.
* An incremental-conversation cell was added: the previous turn is kept and
  a new turn is appended, which is the workload the predecessor's
  contaminated benchmark actually measured.

Why the token counts are computed, not guessed
-----------------------------------------------

A prompt of "about 4096 tokens" built by counting characters is not a
4096-token prompt. This generator measures the *rendered* request with the
model's own tokenizer (including the chat template's own overhead), and then
trims or pads the filler so that the rendered request hits the target
within one token.

The rendering and the counting live in :mod:`promptlib`, the **same module
the harness uses**, so the prompt the suite froze and the prompt the
harness transmits are produced by one code path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import promptlib  # noqa: E402

COLD_PREFILL = "COLD_PREFILL"
WARM_EXACT_REUSE = "WARM_EXACT_REUSE"
INCREMENTAL_PREFILL = "INCREMENTAL_PREFILL"

# A deterministic filler vocabulary. Common English words only, so the
# token count is stable and the text is not accidentally a needle.
WORDS = (
    "system network service process request response server client table "
    "index value record field window buffer stream packet header payload "
    "thread worker scheduler queue metric sample counter interval threshold "
    "matrix vector tensor layer module kernel driver runtime memory cache "
    "page block sector region segment partition cluster replica journal "
    "commit transaction ledger snapshot archive backup restore checksum "
    "digest token prompt context template session profile policy rule "
    "report document paragraph chapter section appendix figure listing "
    "summary overview analysis method result conclusion limitation note "
    "reference baseline comparison measurement observation"
).split()


def filler_words(count: int, seed: int = 20261124) -> list:
    """``count`` filler words, deterministic given ``seed``."""
    out = []
    state = seed
    for _ in range(count):
        state = (1103515245 * state + 12345) % (2**31)
        out.append(WORDS[state % len(WORDS)])
    return out


def fit_to_target(tokenizer, tokenizer_dir, head: str, tail: str, target_tokens: int, seed: int):
    """Return the filler text that makes the *rendered* request hit the target."""
    def count(words: list) -> int:
        text = head + " ".join(words) + tail
        rendered = promptlib.render_chat_template(tokenizer_dir, [{"role": "user", "content": text}])
        return promptlib.count_tokens(tokenizer, rendered)

    low, high = 0, target_tokens * 2
    best = filler_words(target_tokens, seed)
    best_n = count(best)
    while low <= high:
        mid = (low + high) // 2
        words = filler_words(mid, seed)
        n = count(words)
        if n < target_tokens:
            low = mid + 1
        else:
            best, best_n = words, n
            high = mid - 1
    return " ".join(best), best_n


def make_case(name, category, head, tail, target_tokens, max_tokens, tokenizer,
              tokenizer_dir, seed=1, mode=COLD_PREFILL, **extra):
    """One frozen case: the messages, the exact rendered token count, the hash."""
    if target_tokens is None:
        text = head + tail
    else:
        words, _ = fit_to_target(tokenizer, tokenizer_dir, head, tail, target_tokens, seed)
        text = head + words + tail
    messages = [{"role": "user", "content": text}]

    rendered = promptlib.render_chat_template(tokenizer_dir, messages)
    actual = promptlib.count_tokens(tokenizer, rendered)
    case = {
        "name": name,
        "category": category,
        "mode": mode,
        "messages": messages,
        "prompt_target_tokens": target_tokens,
        "prompt_actual_tokens": actual,
        "max_tokens": max_tokens,
        "prompt_sha256": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
        "thinking": False,
        # The frozen marker identity. The marker of a repetition is derived
        # from these two values, so it is identical for both engines and
        # identical on every run of the suite.
        "marker_seed": name,
        "marker_nonce": "20261124",
    }
    case.update(extra)
    return case


PROMPT_HEAD = (
    "The following is a transcript of an unrelated technical document. "
    "Read it, then answer the question at the end.\n\n"
)
PROMPT_TAIL = (
    "\n\nQuestion: in one short sentence, what does the document describe? "
    "Answer with the sentence only."
)

# The performance matrix. The targets are *rendered* prompt tokens,
# including the chat template's overhead.
PERF_MATRIX = [
    ("PP512", 512, 256),
    ("PP4K", 4096, 256),
    ("PP16K", 16384, 256),
    ("PP32K", 32768, 256),
    ("PP64K", 65536, 256),
    ("PP96K", 98304, 256),
    ("PP127K", 130048, 512),
]

TOOL_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Return the current weather of a named city.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "The city name."},
                    "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]},
                },
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List the files of a directory.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
            },
        },
    },
]

# The sustained-decode prompts. Each one asks for output that cannot
# reasonably finish inside 512 tokens, so that a completion which *does*
# produce 512 tokens is evidence of a sustained decode.
SUSTAINED_PROSE = (
    "Write a detailed technical explanation, of at least six paragraphs, of how a "
    "write-ahead log protects a database from a torn write during a power failure. "
    "Cover the intent log, the commit record, the checkpoint, the recovery scan and "
    "the difference between a redo log and an undo log. Write the explanation only, "
    "with no preamble and no closing remark."
)

SUSTAINED_CODE = (
    "Write a complete, runnable Python program of at least 120 lines that implements "
    "a small in-memory key-value store with a write-ahead log. It must support put, "
    "get, delete, compaction of the log, and recovery after a simulated crash. "
    "Include type hints, docstrings for every public function, and a command-line "
    "interface. Reply with the code only, inside a single ```python code block, and "
    "no explanation."
)

SUSTAINED_JSON = (
    "Return a single JSON object describing a fictional observability platform. It "
    "must have the keys \"name\", \"version\", \"services\", \"alerts\" and \"owners\". "
    "The \"services\" value must be an array of at least 12 objects, each with the "
    "keys \"name\", \"owner\", \"tier\" and \"slo\"; the \"alerts\" value must be an "
    "array of at least 15 objects, each with the keys \"id\", \"metric\", \"threshold\" "
    "and \"severity\"; and \"owners\" must be an object with at least 6 keys. Reply "
    "with the JSON only, with no commentary and no code block."
)

SUSTAINED_AGENTIC = (
    "You are an engineer with access to four tools: read_file, list_directory, "
    "run_tests and search_code. A colleague asked you to find out why the test "
    "suite of a project called 'orion' fails. Work through it step by step: plan "
    "what you would do, name each tool call you would make with its arguments, "
    "describe the result you expect, and reason about what to do next. Write at "
    "least 1200 words of that reasoning. Do not invent file contents; describe "
    "your plan and the calls you would make."
)


def build(tokenizer, tokenizer_dir: str) -> dict:
    cases = []

    # --- the cold performance matrix --------------------------------
    # A distinct seed per case: no two cases share a prefix. The marker
    # of every repetition goes at the **beginning** of the first user
    # message, so the repetitions of one case share only the chat
    # template's own fixed prefix.
    for index, (name, target, max_tokens) in enumerate(PERF_MATRIX):
        cases.append(
            make_case(
                name, "performance", PROMPT_HEAD, PROMPT_TAIL, target, max_tokens,
                tokenizer, tokenizer_dir, seed=1000 + index * 7919,
                mode=COLD_PREFILL,
            )
        )

    # --- the sustained decode cells ----------------------------------
    cases.append(
        make_case(
            "DECODE_PROSE", "decode",
            SUSTAINED_PROSE, "", None, 1536, tokenizer, tokenizer_dir,
            mode=COLD_PREFILL, sustained=True, min_sustained_tokens=512,
        )
    )
    cases.append(
        make_case(
            "DECODE_CODE", "decode",
            SUSTAINED_CODE, "", None, 2048, tokenizer, tokenizer_dir,
            mode=COLD_PREFILL, sustained=True, min_sustained_tokens=512,
        )
    )
    cases.append(
        make_case(
            "DECODE_JSON", "decode",
            SUSTAINED_JSON, "", None, 2048, tokenizer, tokenizer_dir,
            mode=COLD_PREFILL, sustained=True, min_sustained_tokens=512,
        )
    )
    cases.append(
        make_case(
            "DECODE_AGENTIC", "decode",
            SUSTAINED_AGENTIC, "", None, 2048, tokenizer, tokenizer_dir,
            mode=COLD_PREFILL, sustained=True, min_sustained_tokens=512,
        )
    )

    # --- the functional tool call -------------------------------------
    tool_case = make_case(
        "TOOLCALL", "toolcall",
        "What is the weather in Lisbon? Use the get_weather tool. ",
        "", None, 256, tokenizer, tokenizer_dir,
        mode=COLD_PREFILL, sustained=False,
    )
    tool_case["tools"] = TOOL_SCHEMA
    tool_case["tool_choice"] = "auto"
    cases.append(tool_case)

    # --- the exact prefix reuse ---------------------------------------
    # The *same* prompt three times: the second and third are expected to
    # be served from the engine's prefix cache. The marker is empty, so
    # the transmitted request is byte-identical every time.
    cases.append(
        make_case(
            "WARM_REUSE_16K", "prefix_reuse",
            PROMPT_HEAD, PROMPT_TAIL, 16384, 256, tokenizer, tokenizer_dir,
            seed=424242, mode=WARM_EXACT_REUSE,
        )
    )

    # --- the incremental conversation ----------------------------------
    # The workload the predecessor's contaminated benchmark really
    # measured: the conversation grows by one turn, and the engine is
    # expected to reuse the prefix of the earlier turns.
    incremental = make_case(
        "INCREMENTAL_16K", "incremental",
        PROMPT_HEAD, PROMPT_TAIL, 16384, 256, tokenizer, tokenizer_dir,
        seed=777001, mode=INCREMENTAL_PREFILL,
    )
    incremental["incremental_turns"] = [
        {"role": "user", "content": "Follow-up question: name one of the words the document repeats."},
    ]
    cases.append(incremental)

    return {"cases": cases}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer-dir", required=True)
    parser.add_argument("--gguf", default=None, help="the model's first GGUF shard")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    tokenizer = promptlib.load_tokenizer(args.tokenizer_dir, args.gguf)
    suite = build(tokenizer, args.tokenizer_dir)
    suite["suite_version"] = "ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01/suite-v2"
    suite["generated_at"] = "frozen before the first measured run"
    suite["tokenizer_dir"] = args.tokenizer_dir
    suite["notes"] = (
        "prompt_actual_tokens is the count of the rendered request "
        "(chat template applied, enable_thinking=false), tokenized with the "
        "model's own vocabulary and merge table. It is the count the engine "
        "sees, not a count of the user's text. Each case declares a workload "
        "mode. The marker of a repetition is derived from marker_seed and "
        "marker_nonce and is placed at the beginning of the first user "
        "message, so the repetitions of a cold cell share only the chat "
        "template's own fixed prefix."
    )
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(suite, handle, indent=1, sort_keys=True)
    for case in suite["cases"]:
        print(
            "%-16s mode=%-19s target=%-8s actual=%-8s max_tokens=%d"
            % (case["name"], case["mode"], case["prompt_target_tokens"],
               case["prompt_actual_tokens"], case["max_tokens"])
        )
    print("wrote " + args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
