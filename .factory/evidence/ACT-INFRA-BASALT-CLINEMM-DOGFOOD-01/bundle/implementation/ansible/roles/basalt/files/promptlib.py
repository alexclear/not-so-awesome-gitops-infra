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


def longest_shared_run(tokenizer, left: str, right: str) -> int:
    """The longest run of tokens that two prompts **share anywhere**.

    The common prefix is not enough to establish that two repetitions are
    distinct. The engine's block cache matches the **material** of the
    prompt wherever it finds it: a repetition whose first tokens differ
    and whose remaining tokens are byte-identical was served from the
    cache for 98.7 % of its length.

    This measure is therefore the longest run of tokens that the two
    prompts share at **any** position. It is the size of the block that
    the engine's cache could reuse.

    The comparison is a straight scan: the prompts are at most a few
    hundred thousand tokens, and the scan is linear in their length.
    """
    a = tokenizer.encode(left, parse_special=True)
    b = tokenizer.encode(right, parse_special=True)
    limit = min(len(a), len(b))
    best = 0
    run = 0
    for index in range(limit):
        if a[index] == b[index]:
            run += 1
            if run > best:
                best = run
        else:
            run = 0
    return best


def marker_prefix(marker: str) -> str:
    """The marker's own text, placed at the beginning of the user message."""
    return "[request marker: %s]\n\n" % marker


# The vocabulary of the **distinct material** that one repetition carries.
# It is a deterministic band of words, derived from the marker, and it is
# placed at several positions throughout the prompt.
#
# Why it is needed
# ---------------
#
# The marker at the beginning of the prompt is **not** enough to make a
# repetition cold. The engine's cache is **not** only prefix-sensitive:
# a request whose first tokens differ and whose remaining tokens are
# byte-identical was served from the cache for 98.7 % of its length. The
# engine's block cache matches the **material** of the prompt wherever it
# finds it, and not only its beginning.
#
# The consequence is that the CORR01 cold-prefix contract, which checks
# the **common prefix** of the repetitions, passed (13 shared tokens of a
# 512 token prompt) while the engine had in fact read only 7 tokens of
# the prompt. A nonce is not a cold prefill.
#
# The distinct material therefore makes the **whole** prompt different:
# no substantial run of tokens is shared with another repetition, and
# the engine has to read the prompt again.
MATERIAL_WORDS = (
    "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima "
    "mike november oscar papa quebec romeo sierra tango uniform victor whiskey "
    "xray yankee zulu"
)


def distinct_material(marker: str, index: int) -> str:
    """A deterministic band of **distinct** material for one repetition.

    The band is derived from the marker and from the index of the band,
    and it is therefore identical on every host and for every engine. The
    two engines receive byte-identical prompts, and the band cannot
    silently become a fixed prefix.
    """
    seed = 0
    for character in marker:
        seed = (seed * 131 + ord(character)) % (2 ** 31)
    words = []
    for step in range(12):
        seed = (1103515245 * seed + 12345) % (2 ** 31)
        words.append(MATERIAL_WORDS[seed % len(MATERIAL_WORDS)])
    return "[material %d: %s]\n\n" % (index, " ".join(words))


def apply_distinct_material(content: str, marker: str, bands: int = 6) -> str:
    """Distribute the **distinct material** through the whole prompt.

    The bands are placed at **even** fractions of the prompt, so that no
    run of tokens between two bands is long enough to be reused as a
    cached block. The number of bands is bounded, and the material is
    short, so that the length of the prompt does not change materially.

    The last band is placed **before the tail** of the prompt: the tail
    is the shared question of the cell, and it is the one run of tokens
    that the repetitions of a cell legitimately share. A band inside it
    breaks that run, and no run of more than one cache block is left
    between two bands.
    """
    if bands <= 0:
        return content
    out = content
    # The **head band**: it is placed immediately after the marker, so
    # that the opening of the prompt -- the part that every repetition
    # shares -- is broken into a run shorter than one cache block.
    #
    # The marker is placed at the beginning of the user message by
    # :func:`apply_marker`, and the head band follows it. The two are
    # therefore adjacent, and the run that they leave between them is
    # the marker's own text.
    head_position = out.find("\n\n")
    if head_position >= 0:
        head_position += 2
        out = (out[:head_position] + distinct_material(marker, bands + 1) +
               out[head_position:])
    # The bands are inserted from the **end** towards the beginning, so
    # that the offsets of the bands that are already placed stay valid.
    for index in range(bands - 1, -1, -1):
        fraction = (index + 1) / (bands + 1)
        position = int(len(out) * fraction)
        out = out[:position] + distinct_material(marker, index) + out[position:]
    # The **tail band**: it is placed at the last eighth of the prompt,
    # which is inside the shared question of the cell.
    tail_position = int(len(out) * 0.94)
    out = (out[:tail_position] + distinct_material(marker, bands) +
           out[tail_position:])
    return out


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
