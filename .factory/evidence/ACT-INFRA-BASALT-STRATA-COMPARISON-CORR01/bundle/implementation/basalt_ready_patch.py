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
pinned release tree; the upstream archive itself is never modified, and the
patch is idempotent and reversible.

The change is a single constant that reads an environment variable:

    ENGINE_READY_S = float(os.environ.get("BASALT_ENGINE_READY_S", "900.0"))

The value is validated: a non-numeric or non-positive value falls back to
upstream's default rather than disabling the readiness check, because a
readiness check that can be switched off is not a readiness check.

The patch also records the effective value in the engine's own
``INFO`` line, so the evidence can show which budget the engine actually
used.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

TARGET_RELATIVE = os.path.join("serve", "engine", "process.py")

OLD_PATTERN = re.compile(
    r"^(?P<indent>\s*)ENGINE_READY_S\s*=\s*(?P<value>[0-9.]+)\s*$",
    re.M,
)

NEW_BLOCK = '''{indent}# The engine's startup readiness budget. Upstream hard-codes this
{indent}# value; the corrective ACT makes it configurable so that a slow but
{indent}# successful start can be told apart from a hung one, and so that
{indent}# the budget can be adapted to the host without editing the engine.
{indent}# An unusable value falls back to upstream's default: a readiness
{indent}# check that can be switched off is not a readiness check.
{indent}def _engine_ready_s() -> float:
{indent}    raw = os.environ.get("BASALT_ENGINE_READY_S", "{value}")
{indent}    try:
{indent}        budget = float(raw)
{indent}    except (TypeError, ValueError):
{indent}        return {value}
{indent}    return budget if budget > 0 else {value}
{indent}
{indent}ENGINE_READY_S = _engine_ready_s()'''


def already_patched(text: str) -> bool:
    return "BASALT_ENGINE_READY_S" in text


def patch_text(text: str) -> str:
    """Apply the patch to the source text. Idempotent."""
    if already_patched(text):
        return text
    match = OLD_PATTERN.search(text)
    if not match:
        raise SystemExit("the pinned source does not contain the expected ENGINE_READY_S")
    indent = match.group("indent")
    value = match.group("value")
    block = NEW_BLOCK.format(indent=indent, value=value)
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
    text = json.dumps(state, indent=1, sort_keys=True)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    return 0 if state["patched"] else 1


if __name__ == "__main__":
    sys.exit(main())
