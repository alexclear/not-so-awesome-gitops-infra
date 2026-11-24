#!/usr/bin/env python3
"""Build the frozen benchmark suite for the Basalt-vs-Strata comparison.

The suite is generated **once**, from the model's own tokenizer, and then
frozen: the same JSON file with the same SHA-256 is given to both engines.

Why the token counts are computed, not guessed
---------------------------------------------

A prompt of "about 4096 tokens" built by counting characters is not a
4096-token prompt. This generator measures the *rendered* request with the
model's own tokenizer (the `tokenizer/` directory of the incumbent pack,
which is the model's own vocab and merge table), including the chat
template's own overhead, and then trims or pads the filler so that the
rendered request hits the target within one token.

The rendered form is the chat template applied to the message list, with
``enable_thinking: false`` — the same template and the same flag the
harness sends. The token count therefore is the count the engine sees,
not a count of the user's text alone.

The tokenizer is the upstream one (``tools/tokenizer.py`` of the pinned
Basalt release), not a re-implementation, so the count agrees with the
engine's own vocabulary and merge table.

Filler text
-----------

The filler is deterministic and drawn from a fixed word list, so the same
bytes appear in every repetition and in every engine. It carries no
answer to any question in the suite: the correctness cases put their
facts in the fixture, never in the filler.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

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


def load_tokenizer(tokenizer_dir: str, gguf: str | None = None):
    """The model's own tokenizer.

    Preferred source is the GGUF's own tokenizer metadata, read with the
    upstream reader: that is the vocabulary the engine itself uses, and it
    carries the pre-tokenizer pattern and the special tokens as well.
    The pack's exported ``tokenizer/`` directory is the fallback.
    """
    sys.path.insert(0, os.environ.get("BASALT_TOOLS", "/opt/basalt/src/basalt-0.5.7/tools"))
    import tokenizer as upstream  # noqa: E402

    if gguf:
        from gguf_reader import GGUFFile  # noqa: E402

        md = GGUFFile(gguf).metadata
        tokens = list(md.get("tokenizer.ggml.tokens") or [])
        merges = list(md.get("tokenizer.ggml.merges") or [])
        token_types = list(md.get("tokenizer.ggml.token_type") or []) or None
        pre = md.get("tokenizer.ggml.pre", "qwen35")
        return upstream.Tokenizer(
            tokens=tokens, merges=merges, token_types=token_types, pre=pre, special_ids={}
        )

    vocab = json.load(open(os.path.join(tokenizer_dir, "vocab.json"), "r", encoding="utf-8"))
    if isinstance(vocab, dict):
        tokens = [None] * len(vocab)
        for token, index in vocab.items():
            tokens[index] = token
    else:
        tokens = vocab
    merges = []
    with open(os.path.join(tokenizer_dir, "merges.txt"), "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.rstrip("\n")
            if not line:
                continue
            parts = line.split(" ")
            if len(parts) >= 2:
                merges.append(parts[0] + " " + parts[1])
    types = json.load(open(os.path.join(tokenizer_dir, "token_type.json"), "r", encoding="utf-8"))
    if isinstance(types, dict):
        types = [types.get(str(i)) for i in range(len(tokens))]
    cfg = json.load(open(os.path.join(tokenizer_dir, "tokenizer.json"), "r", encoding="utf-8"))
    return upstream.Tokenizer(
        tokens=tokens,
        merges=merges,
        token_types=types,
        pre=cfg.get("pre", "qwen35"),
        special_ids={},
    )


def render_chat_template(tokenizer_dir: str, messages: list, enable_thinking: bool = False) -> str:
    """Render the messages with the model's own Jinja chat template."""
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    template_text = open(
        os.path.join(tokenizer_dir, "chat_template.jinja"), "r", encoding="utf-8"
    ).read()
    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True)
    env.filters["tojson"] = lambda x, **k: json.dumps(x, ensure_ascii=False)
    template = env.from_string(template_text)
    return template.render(
        messages=messages,
        add_generation_prompt=True,
        enable_thinking=enable_thinking,
    )


def fit_to_target(tokenizer, tokenizer_dir, head: str, tail: str, target_tokens: int, seed: int) -> str:
    """Return the filler text that makes the *rendered* request hit the target.

    ``head`` and ``tail`` are the fixed parts of the user message (the
    instruction before the filler and the question after it). The filler
    is grown or shrunk in words until the rendered, tokenized request is
    as close to ``target_tokens`` as one word can make it.

    The result is then exact: the caller re-renders and re-counts, and
    the achieved count is recorded with the case.

    ``seed`` differs per case, so no two cases share a prefix. Without
    that, a long case would inherit the shorter case's cached prefix and
    the "prefill" measurement would be a cache read rather than a read.
    """
    def count(words: list) -> int:
        text = head + " ".join(words) + tail
        rendered = render_chat_template(tokenizer_dir, [{"role": "user", "content": text}])
        return len(tokenizer.encode(rendered, parse_special=True))

    low, high = 0, target_tokens * 2
    best = filler_words(target_tokens, seed)
    best_n = count(best)
    # Binary search on the word count: the token count is monotone in it.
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


def make_case(name, category, head, tail, target_tokens, max_tokens, tokenizer, tokenizer_dir, seed=1, **extra):
    """One frozen case: the messages, the exact rendered token count, the hash."""
    if target_tokens is None:
        text = head + tail
        messages = [{"role": "user", "content": text}]
    else:
        words, _ = fit_to_target(tokenizer, tokenizer_dir, head, tail, target_tokens, seed)
        text = head + words + tail
        messages = [{"role": "user", "content": text}]

    rendered = render_chat_template(tokenizer_dir, messages)
    actual = len(tokenizer.encode(rendered, parse_special=True))
    case = {
        "name": name,
        "category": category,
        "messages": messages,
        "prompt_target_tokens": target_tokens,
        "prompt_actual_tokens": actual,
        "max_tokens": max_tokens,
        "prompt_sha256": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
        "thinking": False,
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

# The performance matrix from the ACT. The targets are *rendered* prompt
# tokens, including the chat template's overhead.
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
                "required": ["path"],
            },
        },
    },
]


def build(tokenizer, tokenizer_dir: str) -> dict:
    cases = []

    # --- the performance matrix -------------------------------------
    # A distinct seed per case: no two cases share a prefix, so a case is
    # never served from the previous case's cached prefix. The seed also
    # makes the repetition of one case share *its own* prefix, which is
    # what the dedicated prefix-reuse case measures on purpose.
    for index, (name, target, max_tokens) in enumerate(PERF_MATRIX):
        cases.append(
            make_case(
                name, "performance", PROMPT_HEAD, PROMPT_TAIL, target, max_tokens,
                tokenizer, tokenizer_dir, seed=1000 + index * 7919,
            )
        )

    # --- the four output categories ---------------------------------
    cases.append(
        make_case(
            "PROSE", "prose",
            "Write a short paragraph (at most 60 words) that explains how a "
            "write-ahead log protects a database from a torn write. ",
            "", None, 128, tokenizer, tokenizer_dir,
        )
    )
    cases.append(
        make_case(
            "CODE", "code",
            "Write a Python function named `fib(n)` that returns the n-th "
            "Fibonacci number iteratively. Reply with the code only, inside a "
            "single ```python code block. ",
            "", None, 256, tokenizer, tokenizer_dir,
        )
    )
    cases.append(
        make_case(
            "JSON", "json",
            'Return a JSON object with exactly the keys "name", "count" and '
            '"items", where name is the string "widget", count is the number 7 '
            "and items is an array of the three strings \"a\", \"b\", \"c\". "
            "Reply with the JSON only. ",
            "", None, 128, tokenizer, tokenizer_dir,
        )
    )
    tool_case = make_case(
        "TOOLCALL", "toolcall",
        "What is the weather in Lisbon? Use the get_weather tool. ",
        "", None, 128, tokenizer, tokenizer_dir,
    )
    tool_case["tools"] = TOOL_SCHEMA
    tool_case["tool_choice"] = "auto"
    cases.append(tool_case)

    # --- prefix reuse ----------------------------------------------
    # The *same* prompt three times: the second and third must be served
    # from the engine's prefix cache. ``cold_prefix`` is false, so the
    # harness sends the prompt byte-identically every time.
    reuse = make_case(
        "PREFIX_REUSE", "prefix_reuse",
        PROMPT_HEAD, PROMPT_TAIL, 16384, 256, tokenizer, tokenizer_dir, seed=424242,
    )
    reuse["cold_prefix"] = False
    cases.append(reuse)

    return {"cases": cases}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer-dir", required=True)
    parser.add_argument("--gguf", default=None, help="the model's first GGUF shard")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    tokenizer = load_tokenizer(args.tokenizer_dir, args.gguf)
    suite = build(tokenizer, args.tokenizer_dir)
    suite["suite_version"] = "ACT-INFRA-BASALT-STRATA-COMPARISON-01/suite-v1"
    suite["generated_at"] = "frozen before the first measured run"
    suite["tokenizer_dir"] = args.tokenizer_dir
    suite["notes"] = (
        "prompt_actual_tokens is the count of the rendered request "
        "(chat template applied, enable_thinking=false), tokenized with the "
        "model's own vocabulary and merge table. It is the count the engine "
        "sees, not a count of the user's text."
    )
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump(suite, handle, indent=1, sort_keys=True)
    for case in suite["cases"]:
        print(
            "%-10s target=%-8s actual=%-8s max_tokens=%d"
            % (case["name"], case["prompt_target_tokens"], case["prompt_actual_tokens"], case["max_tokens"])
        )
    print("wrote " + args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
