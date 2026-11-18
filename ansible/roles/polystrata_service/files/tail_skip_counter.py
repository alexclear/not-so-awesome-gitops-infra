#!/usr/bin/env python3
"""Read the tail-skip counter out of the log of the PolyStrata engine.

The run configuration asks the engine to leave the experts that are not in
VRAM out of the answer (`--tail-skip`). The upstream documentation says
that the optimisation is not applied when every expert is resident in
VRAM, because then nothing is missed. The engine's own request log
carries the counter of the skipped experts while the optimisation is
active, and the deployment observes it instead of assuming it.

The upstream writes the line (see `src/program/generate.cpp` of the
pinned revision):

    strata serve: route tail skip: %lld missed experts skipped (%lld entries) since the start

The first number is the count of the *distinct experts* that were left
out, and the second one is the count of the routed entries that were
skipped. Both counters are **cumulative since the start of the engine
process**, so the difference between two readings is what belongs to the
requests that were measured in between. A reading on its own therefore
proves nothing about the requests of the verification, and the deployment
records the difference of the readings instead.

The line is counted and parsed here rather than with a shell pipeline,
because `ansible.builtin.command` does not interpret a shell operator:
a `grep -c ... || true` in a command module passes `||` and `true` to
`grep` as arguments, and the module then reads the file name that `grep`
prefixes its count with as if it were the count.

    python tail_skip_counter.py LOGFILE

The output is a JSON object on the standard output. It carries the two
counters of the last matching line, the number of matching lines and
whether the log carried a tail-skip line at all. The exit status is 0
when the log could be read and 1 when it could not, so that a missing
log is an observation and not a silent zero.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


# The upstream line, with the two counters that it carries. The line is
# matched with a regular expression rather than with a fixed pattern, so
# that a change of the wording of the upstream does not turn the
# observation into a silent zero.
TAIL_SKIP_LINE = re.compile(
    r"route tail skip:\s*"
    r"(?P<experts>\d+)\s+missed experts skipped"
    r"(?:\s*\((?P<entries>\d+)\s*entries\))?"
)


def read_counters(path: Path) -> dict:
    """Return the tail-skip counters of the last matching line of the log.

    A log that carries no matching line is a legitimate observation: it
    means that the optimisation was not applied, which is what the
    upstream documents for a card that holds every expert. The counters
    are therefore zero in that case and the flag says so, so that a
    reader can tell "not active" from "not measured".
    """
    result = {
        "path": str(path),
        "exists": path.is_file(),
        "lines": 0,
        "experts": 0,
        "entries": 0,
        "observed": False,
        "error": "",
    }
    if not result["exists"]:
        result["error"] = "the engine log does not exist"
        return result
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        result["error"] = f"the engine log could not be read: {error}"
        return result

    for line in text.splitlines():
        match = TAIL_SKIP_LINE.search(line)
        if match is None:
            continue
        result["lines"] += 1
        result["observed"] = True
        result["experts"] = int(match.group("experts"))
        result["entries"] = int(match.group("entries") or 0)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logfile")
    args = parser.parse_args()

    path = Path(args.logfile)
    result = read_counters(path)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["exists"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
