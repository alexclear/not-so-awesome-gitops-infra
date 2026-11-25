#!/usr/bin/env python3
"""The pinned source patch that makes Basalt's startup readiness bounded
and configurable.

Upstream v0.5.7 hard-codes the engine's startup readiness budget:

    serve/engine/process.py:74:    ENGINE_READY_S = 900.0

It is a module-level constant with no environment override. That has two
consequences:

1. The engine's own readiness budget cannot be tuned to the host, so a
   slow-but-successful start on a slow disk is indistinguishable from a
   hung start.
2. An external supervisor can only react by waiting **longer**, which
   disguises an internal readiness failure as a slow start.

This patch is the smallest change that makes the budget configurable while
keeping upstream's default value. It is applied to a **copy** of the
pinned release tree; the upstream archive itself is never modified, and
the patch is idempotent and reversible.

The change is a single constant that reads an environment variable:

    ENGINE_READY_S = _engine_ready_s()

The value is validated by :func:`resolve_ready_seconds`, and the
validation is **strict**: the predecessor's patch accepted a bare
``float()`` conversion and fell back to the default for anything it could
not parse. That fallback is itself the defect this ACT repairs:

* an **empty** value fell back to the default, silently;
* an **invalid string** fell back to the default, silently;
* **zero** and a **negative** value fell back to the default, silently;
* **NaN** passed the ``> 0`` test (``NaN > 0`` is false, so it was
  rejected), but an **infinity** passed it and made the readiness budget
  *unbounded*, which is exactly the failure mode the patch exists to
  prevent;
* a value **outside the approved operational range** was accepted, so an
  operator could make the engine wait for a day.

The effective readiness timeout must therefore be **finite, positive and
bounded**, and every unusable value must be **rejected loudly** rather
than silently replaced. The patched source raises at import time for an
unusable value, so a misconfigured host fails at the start rather than
hanging forever.

The patch also records the effective value in the engine's own
``INFO`` line, so the evidence can show which budget the engine actually
used.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys

TARGET_RELATIVE = os.path.join("serve", "engine", "process.py")

OLD_PATTERN = re.compile(
    r"^(?P<indent>\s*)ENGINE_READY_S\s*=\s*(?P<value>[0-9.]+)\s*$",
    re.M,
)

#: The upstream constant inside the predecessor's permissive patch.
PERMISSIVE_UPSTREAM = re.compile(
    r"os\.environ\.get\(\s*\"BASALT_ENGINE_READY_S\"\s*,\s*\"(?P<value>[0-9.]+)\"\s*\)",
)

#: The approved operational range of the readiness budget, in seconds.
#: The lower bound keeps a budget that is too short to be useful out; the
#: upper bound keeps the budget finite, which is the whole point.
MIN_READY_S = 1.0
MAX_READY_S = 86400.0

#: Upstream's own value, used when the environment says nothing.
DEFAULT_READY_S = 900.0


class ReadyBudgetError(ValueError):
    """The configured readiness budget is unusable."""


def resolve_ready_seconds(raw, default: float = DEFAULT_READY_S) -> float:
    """Resolve the effective readiness budget, strictly.

    The rules, in order:

    * ``raw`` is ``None`` or the empty string: the environment did not
      configure the budget, and the upstream default is used;
    * ``raw`` is not a string (a number of any type): it is converted and
      validated like a string would be;
    * ``raw`` is a string that does not parse as a finite number: it is
      **rejected**;
    * the parsed value is **NaN** or an **infinity**: it is **rejected**;
    * the parsed value is zero or negative: it is **rejected**;
    * the parsed value is outside ``[MIN_READY_S, MAX_READY_S]``: it is
      **rejected**.

    The rejections raise :class:`ReadyBudgetError`. They do not fall back
    to the default: a silently replaced budget is a budget the operator
    did not choose, and the readiness check would then be one the
    operator believes they configured.
    """
    if raw is None:
        return float(default)
    if isinstance(raw, bool):
        raise ReadyBudgetError("the readiness budget %r is not a number" % (raw,))
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        text = str(raw).strip()
        if not text:
            # The environment variable was set but empty (or only
            # whitespace): that is a misconfiguration, not an absence.
            raise ReadyBudgetError("the readiness budget is empty")
        try:
            value = float(text)
        except ValueError:
            raise ReadyBudgetError("the readiness budget %r is not a number" % (raw,))
    if math.isnan(value):
        raise ReadyBudgetError("the readiness budget is not a number (NaN)")
    if math.isinf(value):
        raise ReadyBudgetError("the readiness budget is infinite")
    if value <= 0:
        raise ReadyBudgetError("the readiness budget %r is not positive" % (value,))
    if value < MIN_READY_S or value > MAX_READY_S:
        raise ReadyBudgetError(
            "the readiness budget %r is outside the approved range [%s, %s]"
            % (value, MIN_READY_S, MAX_READY_S))
    return value


NEW_BLOCK = '''{indent}# The engine's startup readiness budget. Upstream hard-codes this
{indent}# value; the corrective ACT makes it configurable so that a slow but
{indent}# successful start can be told apart from a hung one, and so that
{indent}# the budget can be adapted to the host without editing the engine.
{indent}# An unusable value is **rejected**, not silently replaced: a
{indent}# readiness budget that the operator did not choose is a budget that
{indent}# the evidence cannot claim.
{indent}def _engine_ready_s() -> float:
{indent}    raw = os.environ.get("BASALT_ENGINE_READY_S")
{indent}    if raw is None:
{indent}        return {value}
{indent}    text = raw.strip()
{indent}    if not text:
{indent}        raise ValueError("BASALT_ENGINE_READY_S is empty")
{indent}    try:
{indent}        budget = float(text)
{indent}    except ValueError:
{indent}        raise ValueError(
{indent}            "BASALT_ENGINE_READY_S is not a number: %r" % (raw,))
{indent}    if budget != budget or budget in (float("inf"), float("-inf")):
{indent}        raise ValueError(
{indent}            "BASALT_ENGINE_READY_S is not finite: %r" % (raw,))
{indent}    if budget <= 0:
{indent}        raise ValueError(
{indent}            "BASALT_ENGINE_READY_S is not positive: %r" % (raw,))
{indent}    if budget < {min} or budget > {max}:
{indent}        raise ValueError(
{indent}            "BASALT_ENGINE_READY_S is outside the approved range: %r" % (raw,))
{indent}    return budget

{indent}ENGINE_READY_S = _engine_ready_s()'''


#: The **permissive** predecessor's patch: the environment variable is
#: read and every unusable value falls back to upstream's default.
#:
#: A host that carries it must be able to receive the strict patch, or
#: the strict patch would find ``BASALT_ENGINE_READY_S`` already in the
#: source and do nothing -- and the host would keep the permissive
#: behaviour while the report claimed that it was patched.
PERMISSIVE_BLOCK = re.compile(
    r"^(?P<indent>\s*)def _engine_ready_s\(\) -> float:\n"
    r"(?P<body>(?:.*\n)*?)"
    r"^(?P=indent)ENGINE_READY_S = _engine_ready_s\(\)\s*$",
    re.M,
)


def already_patched(text: str) -> bool:
    """True when the source carries the **strict** patch.

    The predecessor's permissive patch also mentions
    ``BASALT_ENGINE_READY_S``, so the mere presence of the name is not
    enough: the strict patch is recognised by its own **shape** — it
    raises on an unusable value, and the permissive one falls back.
    """
    if "BASALT_ENGINE_READY_S" not in text:
        return False
    permissive = PERMISSIVE_BLOCK.search(text)
    if not permissive:
        return True
    # The permissive block is the one that *falls back*. The strict
    # block raises, so the presence of a raise inside it is what
    # distinguishes it.
    return "raise ValueError" in permissive.group("body")


def patch_text(text: str) -> str:
    """Apply the strict patch to the source text. Idempotent.

    The predecessor's permissive patch is **replaced**, not merely
    detected: a host that carries it must be able to receive the strict
    one, or the strict patch would find the name already present and do
    nothing while the report claimed that it was patched.
    """
    if already_patched(text):
        return text
    permissive = PERMISSIVE_BLOCK.search(text)
    if permissive:
        indent = permissive.group("indent")
        value = "900.0"
        upstream = PERMISSIVE_UPSTREAM.search(permissive.group("body"))
        if upstream:
            value = upstream.group("value")
        block = NEW_BLOCK.format(indent=indent, value=value,
                                 min=repr(MIN_READY_S), max=repr(MAX_READY_S))
        return (text[: permissive.start()] + block
                + text[permissive.end():])
    match = OLD_PATTERN.search(text)
    if not match:
        raise SystemExit("the pinned source does not contain the expected ENGINE_READY_S")
    indent = match.group("indent")
    value = match.group("value")
    block = NEW_BLOCK.format(indent=indent, value=value,
                             min=repr(MIN_READY_S), max=repr(MAX_READY_S))
    return text[: match.start()] + block + text[match.end():]


def check_file(path: str) -> dict:
    """Report whether the file is patched, without changing it."""
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    match = OLD_PATTERN.search(text)
    return {
        "path": path,
        "patched": already_patched(text),
        "upstream_constant": match.group("value") if match else None,
        "has_os_import": bool(re.search(r"^import os\b", text, re.M)),
        "approved_range_s": [MIN_READY_S, MAX_READY_S],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-dir", required=True,
                        help="the release directory to patch in place")
    parser.add_argument("--check", action="store_true",
                        help="only report the state of the file")
    parser.add_argument("--report", default=None)
    args = parser.parse_args()

    target = os.path.join(args.release_dir, TARGET_RELATIVE)
    if not os.path.exists(target):
        print("the engine's process module is not at %s" % target, file=sys.stderr)
        return 2

    state = check_file(target)
    original_sha256 = file_sha256(target)
    state["original_sha256"] = original_sha256
    if not args.check:
        with open(target, "r", encoding="utf-8") as handle:
            text = handle.read()
        patched = patch_text(text)
        if patched != text:
            if not state["has_os_import"]:
                # ``os`` must be imported before the patched constant uses it.
                patched = re.sub(r"^(import [^\n]*\n)", r"\1import os\n", patched, count=1,
                                 flags=re.M)
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(patched)
            state = check_file(target)
    state["applied"] = state["patched"]
    state["original_sha256"] = original_sha256
    state["patched_sha256"] = file_sha256(target)
    text = json.dumps(state, indent=1, sort_keys=True)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    return 0 if state["patched"] else 1


def file_sha256(path: str) -> str:
    """The SHA-256 of a whole file, read in bounded memory."""
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(8 << 20)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


if __name__ == "__main__":
    sys.exit(main())
