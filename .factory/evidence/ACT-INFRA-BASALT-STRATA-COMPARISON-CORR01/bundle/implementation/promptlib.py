#!/usr/bin/env python3
"""The prompt rendering and token counting shared by the suite and the harness.

This module exists so that the *same* code path renders the prompt that the
suite froze and the prompt that the harness actually transmits. The
predecessor's harness hashed the case's original prompt and then modified the
message afterwards, so the recorded hash described a request that was never
sent.

What this module offers
------------------------

* :func:`load_tokenizer` -- the model's own vocabulary and merge table.
* :func:`render_chat_template` -- the model's own Jinja chat template.
* :func:`render_request` -- the rendered text of a whole message list.
* :func:`count_tokens` -- the rendered token count.
* :func:`common_prefix_tokens` -- the length, in tokens, of the longest common
  prefix of two rendered prompts. This is the measurement that decides whether
  a repetition is genuinely cold.
* :func:`apply_marker` -- the *correct* placement of the unique request
  marker: at the very beginning of the **first user message**, so the first
  differing token appears immediately after the chat template's own fixed
  prefix and the engine's prefix cache cannot serve the rest.

The predecessor appended its marker at the *end* of the user message
(``content + "\\n\\n[request marker: ...]"``) while documenting that it was
prepended. Everything after the marker was therefore byte-identical between
repetitions, and the engines reused the cached prefix. That defect is
reproduced deliberately by :func:`apply_marker_legacy` so that the corrective
harness can be shown to detect it.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys

DEFAULT_TOOLS = "/opt/basalt/src/basalt-0.5.7/tools"


def _upstream_tools() -> str:
    return os.environ.get("BASALT_TOOLS", DEFAULT_TOOLS)


def load_tokenizer(tokenizer_dir: str, gguf: str | None = None):
    """The model's own tokenizer.

    Preferred source is the GGUF's own tokenizer metadata, read with the
    upstream reader: that is the vocabulary the engine itself uses, and it
    carries the pre-tokenizer pattern and the special tokens as well. The
    pack's exported ``tokenizer/`` directory is the fallback.
    """
    sys.path.insert(0, _upstream_tools())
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


def _raise_exception(message: str):
    """The chat template's own error helper.

    The template calls ``raise_exception`` when it meets a message role or
    a content type it does not expect. The engine's own renderer provides
    the helper and aborts; here it aborts too, so that a prompt the engine
    would refuse is refused here as well, rather than counted.
    """
    raise ValueError("chat template: %s" % message)


def render_chat_template(tokenizer_dir: str, messages: list, enable_thinking: bool = False) -> str:
    """Render the messages with the model's own Jinja chat template.

    The template calls ``raise_exception`` on an unexpected role or an
    unexpected content type. The template is the model's own, and it is
    rendered exactly as the engine renders it, so the helper is provided
    rather than the template being modified: a modified template would
    count a different prompt than the engine counts.
    """
    from jinja2.sandbox import ImmutableSandboxedEnvironment

    template_text = open(
        os.path.join(tokenizer_dir, "chat_template.jinja"), "r", encoding="utf-8"
    ).read()
    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True)
    env.filters["tojson"] = lambda x, **k: json.dumps(x, ensure_ascii=False)
    env.globals["raise_exception"] = _raise_exception
    template = env.from_string(template_text)
    return template.render(
        messages=messages,
        add_generation_prompt=True,
        enable_thinking=enable_thinking,
    )


def render_request(tokenizer_dir: str, messages: list, enable_thinking: bool = False) -> str:
    """The rendered text of a whole message list."""
    return render_chat_template(tokenizer_dir, messages, enable_thinking=enable_thinking)


def count_tokens(tokenizer, rendered: str) -> int:
    """The number of tokens of a rendered request."""
    return len(tokenizer.encode(rendered, parse_special=True))


def common_prefix_tokens(tokenizer, left: str, right: str) -> int:
    """The length, in tokens, of the longest common prefix of two prompts.

    The two prompts are compared **token by token**, not byte by byte: a byte
    comparison would call two different tokenisations of the same text
    different, and it would call the same text different when the tokenizer
    merges differently. The measure is what decides whether a repetition
    shares a prefix with its predecessor.
    """
    a = tokenizer.encode(left, parse_special=True)
    b = tokenizer.encode(right, parse_special=True)
    limit = min(len(a), len(b))
    n = 0
    while n < limit and a[n] == b[n]:
        n += 1
    return n


def marker_prefix(marker: str) -> str:
    """The marker's own text, placed at the beginning of the user message."""
    return "[request marker: %s]\n\n" % marker


def apply_marker(messages: list, marker: str) -> list:
    """Place the marker at the **beginning** of the first user message.

    The marker is the only difference between two repetitions of a cold cell.
    It must appear before any shared text, otherwise the shared text stays in
    the engine's prefix cache and the repetition is not cold at all.
    """
    if not marker:
        return [dict(m) for m in messages]
    out = [dict(m) for m in messages]
    for message in out:
        if message.get("role") == "user":
            message["content"] = marker_prefix(marker) + (message.get("content") or "")
            break
    else:
        raise ValueError("the message list has no user message to mark")
    return out


def apply_marker_legacy(messages: list, marker: str) -> list:
    """The predecessor's placement: the marker is **appended**.

    Kept only so that the corrective harness can reproduce the predecessor's
    defect and demonstrate that it is detected. It must never be used for a
    measurement.
    """
    if not marker:
        return [dict(m) for m in messages]
    out = [dict(m) for m in messages]
    for message in out:
        if message.get("role") == "user":
            message["content"] = (message.get("content") or "") + "\n\n[request marker: " + marker + "]"
            break
    return out


def request_sha256(body: dict) -> str:
    """The SHA-256 of the request body that is actually transmitted."""
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
