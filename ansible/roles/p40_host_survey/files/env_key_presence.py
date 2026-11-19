#!/usr/bin/env python3
"""Report the *presence* of the allowlisted environment keys of a process.

The survey needs to know whether the engine's process carries a
diagnostic switch, and whether it carries the API key at all. It does
**not** need to know what any of them carries.

The environment of a process lives in `/proc/<pid>/environ`, and every
entry is `NAME=VALUE`. Reading that file returns the *whole* environment,
including the value of the secret. The value therefore never reaches the
controller: this script reads the file **on the guest**, keeps only the
names of the allowlisted keys, and prints the presence of each one.

The output is one `NAME=present` or `NAME=absent` line per allowlisted
key, and nothing else. The names are printed in the order of the
allowlist, so that the output is stable across runs.

The script takes the allowlist as its arguments and the process as its
first argument:

    env_key_presence.py <pid> <name> [<name> ...]

A process that does not exist, or whose environment cannot be read, is
reported as `absent` for every key. That is the honest answer: the key
is not *set* in a process that cannot be read.
"""

from __future__ import annotations

import sys


def key_names(pid: str) -> set[str]:
    """Return the names of the environment variables of a process.

    The file is read as bytes, because the entries are NUL-separated and
    the *values* may hold arbitrary bytes. Only the part of every entry
    that precedes the first `=` is kept; the value is discarded inside
    this function and never leaves the guest.
    """
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            raw = handle.read()
    except OSError:
        return set()
    names: set[str] = set()
    for entry in raw.split(b"\x00"):
        name, separator, _value = entry.partition(b"=")
        if separator and name:
            names.add(name.decode("utf-8", "replace"))
    return names


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(
            "usage: env_key_presence.py <pid> <name> [<name> ...]",
            file=sys.stderr,
        )
        return 2
    pid = argv[1]
    wanted = argv[2:]
    present = key_names(pid)
    for name in wanted:
        state = "present" if name in present else "absent"
        print(f"{name}={state}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
