#!/usr/bin/env python3
"""A fake `iptables` that models the part of the kernel that the policy uses.

The model is the **executable** counterpart of the string assertions of
the suite. The tests of the conservation of the rules that the
laboratory does not own render the policy of the laboratory, they
replace the binary of `iptables` by this program, and they execute the
script against it. The tests therefore observe the *effect* of the real
script, and not a restatement of it.

The model keeps the rules of every chain of the table, it honours the
order of the rules, and it implements the operations that the policy
performs:

* `-S` prints the listing of a chain, and it prints the rules with the
  name of the chain, exactly as the kernel prints them;
* `-I` inserts a rule at a position, and `-A` appends one;
* `-D` removes a rule, and it **fails** when the rule is absent; and
* `-N` creates a chain.

The environment variable `FAKE_IPTABLES_FAIL_DELETION` names the
deletion that has to fail. It is the way that the suite proves that a
deletion that fails is **not** swallowed by the policy.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_IPTABLES_STATE"])
FAIL_AT = int(os.environ.get("FAKE_IPTABLES_FAIL_DELETION", "0"))
COUNTER = Path(str(STATE) + ".deletions")


def load() -> dict:
    """Return the state of the simulated kernel."""
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {}


def save(data: dict) -> None:
    """Write the state of the simulated kernel."""
    STATE.write_text(json.dumps(data), encoding="utf-8")


def main(argv: list[str]) -> int:
    """Run one invocation of the simulated `iptables`."""
    if argv and argv[0] == "--version":
        sys.stdout.write("iptables v1.8.10 (nf_tables)\n")
        return 0

    if "-m" in argv and "conntrack" in argv and "-h" in argv:
        sys.stdout.write(
            "conntrack match options:\n\t--ctorigdst\n\t--ctorigdstport\n\t--ctdir\n"
        )
        return 0

    table = "filter"
    arguments: list[str] = []
    index = 0
    while index < len(argv):
        if argv[index] == "-t":
            index += 1
            table = argv[index]
        else:
            arguments.append(argv[index])
        index += 1

    data = load()
    chains = data.setdefault(table, {})

    if not arguments:
        sys.stderr.write("fake-iptables: no operation\n")
        return 1

    operation = arguments[0]
    chain = arguments[1] if len(arguments) > 1 else ""

    if operation == "-nL":
        if chain not in chains:
            sys.stderr.write("iptables: No chain/target/match by that name.\n")
            return 1
        sys.stdout.write(f"Chain {chain} ({table})\n")
        return 0

    if operation == "-N":
        if chain in chains:
            sys.stderr.write("iptables: Chain already exists.\n")
            return 1
        chains[chain] = []
        save(data)
        return 0

    if operation == "-S":
        if chain not in chains:
            sys.stderr.write("iptables: No chain/target/match by that name.\n")
            return 1
        sys.stdout.write(f"-N {chain}\n")
        for rule in chains[chain]:
            sys.stdout.write(f"-A {chain} " + " ".join(rule) + "\n")
        return 0

    if operation == "-I":
        position = int(arguments[2])
        chains.setdefault(chain, []).insert(position - 1, arguments[3:])
        save(data)
        return 0

    if operation == "-A":
        chains.setdefault(chain, []).append(arguments[2:])
        save(data)
        return 0

    if operation == "-D":
        count = 0
        if COUNTER.exists():
            count = int(COUNTER.read_text(encoding="utf-8") or "0")
        count += 1
        COUNTER.write_text(str(count), encoding="utf-8")
        if FAIL_AT and count == FAIL_AT:
            sys.stderr.write(
                "iptables: Bad rule (does a matching rule exist in that chain?).\n"
            )
            return 1
        rule = arguments[2:]
        for position, existing in enumerate(chains.get(chain, [])):
            if existing == rule:
                del chains[chain][position]
                save(data)
                return 0
        sys.stderr.write(
            "iptables: Bad rule (does a matching rule exist in that chain?).\n"
        )
        return 1

    sys.stderr.write(f"fake-iptables: unsupported operation {operation}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
