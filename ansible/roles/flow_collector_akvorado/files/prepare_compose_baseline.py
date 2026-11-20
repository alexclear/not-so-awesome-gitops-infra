#!/usr/bin/env python3
"""Prepare the upstream Compose file of the laboratory as its baseline.

The upstream Compose file of the Akvorado release publishes three ports that
this laboratory must not expose:

* the **IPFIX** listener of the inlet on port 4739, on every interface;
* the **sFlow** listener of the inlet on port 6343, on every interface; and
* the **console** of Traefik on port 8081, on every interface.

A Compose *override* cannot remove them: Compose **merges** the published
ports of an override with the published ports of the baseline, so an entry
that is absent from the override is still published. The `!reset` directive
exists for exactly this case, but it applies to a mapping key and not to an
element of a list, and the ports of the upstream file are a list.

The script therefore prepares the baseline itself: it reads the upstream
Compose file, removes the published ports that the laboratory does not want,
and writes the result. The override of the laboratory then publishes exactly
the ports that it wants, and the merge of the two files produces exactly the
published set of the laboratory.

The script is idempotent: it removes the entries that it is asked to remove,
and it never touches an entry that it is not asked to remove.
"""

from __future__ import annotations

import argparse
import re
import sys

# A published port entry of a Compose file. The forms that occur in the
# upstream file are `2055:2055/udp`, `4739:4739/udp`, `6343:6343/udp` and
# `10179:10179/tcp`.
PORT_ENTRY = re.compile(
    r"""^\s*-\s*["']?(\d+):(\d+)(?:/(udp|tcp|sctp))?["']?\s*$""",
    re.IGNORECASE,
)

# The key of a list of published ports. The key is at the indentation of the
# service that declares it, and the entries of the list are deeper.
PORTS_KEY = re.compile(r"""^(\s*)ports:\s*$""", re.IGNORECASE)


def _host_port_of(entry: str) -> int | None:
    """Return the host port of a published port entry, or None."""
    match = PORT_ENTRY.match(entry)
    if not match:
        return None
    return int(match.group(1))


def remove_published_ports(lines: list[str], host_ports: set[int]) -> tuple[list[str], list[str]]:
    """Remove the published port entries with the given host ports.

    The function returns the remaining lines and the list of the entries that
    it removed. An entry is only removed when it is a published port entry
    with one of the given host ports; every other line is preserved, with its
    original formatting.

    A `ports:` key whose **last** entry is removed leaves the key without a
    value, and the Compose schema rejects a key that carries no list. The
    helper therefore removes the key as well when the removal emptied it.

    The list of the published ports is recognised by its **indentation**:
    the entries of the list are indented deeper than the key itself, and the
    list ends at the first line that is not indented deeper.
    """
    remaining: list[str] = []
    removed: list[str] = []
    # The index in `remaining` of the `ports:` key of the list that is being
    # read, and the indentation of that key.
    ports_key_index: int | None = None
    ports_key_indent = 0
    # The number of the entries of the list that survived the removal.
    ports_key_entries = 0
    for line in lines:
        host_port = _host_port_of(line)
        if host_port is not None and host_port in host_ports:
            removed.append(line.strip())
            continue
        indent = len(line) - len(line.lstrip())
        if ports_key_index is not None:
            if line.strip() and indent > ports_key_indent:
                # The line is an entry of the list, or a comment that
                # documents it.
                ports_key_entries += 1
                remaining.append(line)
                continue
            # The list is over. The key is removed when the removal emptied
            # it.
            if ports_key_entries == 0:
                del remaining[ports_key_index]
            ports_key_index = None
            ports_key_entries = 0
        if PORTS_KEY.match(line):
            # A new list of published ports begins.
            ports_key_index = len(remaining)
            ports_key_indent = indent
            ports_key_entries = 0
        remaining.append(line)
    if ports_key_index is not None and ports_key_entries == 0:
        del remaining[ports_key_index]
    return remaining, removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prepare the upstream Compose file of the laboratory."
    )
    parser.add_argument("--source", required=True, help="the upstream Compose file")
    parser.add_argument("--destination", required=True, help="the baseline to write")
    parser.add_argument(
        "--remove-published-port",
        action="append",
        default=[],
        type=int,
        help="a host port whose published entry is removed",
    )
    arguments = parser.parse_args(argv)

    try:
        with open(arguments.source, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError as error:
        print(f"prepare_compose_baseline: {error}", file=sys.stderr)
        return 2

    remaining, removed = remove_published_ports(
        lines, set(arguments.remove_published_port)
    )

    with open(arguments.destination, "w", encoding="utf-8") as handle:
        handle.writelines(remaining)

    print(
        "prepare_compose_baseline: the baseline "
        f"{arguments.destination} was written; the published entries "
        f"{', '.join(removed) if removed else '(none)'} were removed"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
