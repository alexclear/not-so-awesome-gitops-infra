#!/usr/bin/env python3
"""The capacity guard of the NetFlow laboratory collector.

The guard watches the utilization of the data filesystem and protects the
laboratory against a full filesystem. It is deliberately a *separate*, small
program with its own unit, because it has to run even when the receivers are
in trouble.

The decisions, in the order in which they are taken:

* below the warning threshold: nothing happens.
* at or above the warning threshold: the operator is told that the retention
  will start to expire files earlier than the target.
* at or above the critical threshold: the operator is told that the
  ingestion is at risk.
* at or above the suspension threshold, or when the free space of the
  filesystem falls below the minimum: the **pilot ingestion is suspended**.

The suspension stops the *receivers*, not the exporters. The exporters keep
sending, so the receivers catch up when the suspension is lifted, and the
data is not lost while the filesystem is full.

**The guard never deletes anything.** It does not truncate an archive, it
does not remove a file that is newer than the retention target, and it does
not touch the Kafka log or the ClickHouse data. The retention cleanup
(`nfexpire`) is the only thing that removes archive files, and it only
removes the files whose age exceeds the retention target.

The decision is recorded in a state file, so that a repeated run does not
restart a service that is already suspended and does not log the same alarm
over and over.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

STATE_VERSION = 1


def filesystem_usage(mount_point: str) -> tuple[int, int, int]:
    """Return the total, the used and the free bytes of the filesystem."""
    result = os.statvfs(mount_point)
    total = result.f_blocks * result.f_frsize
    free = result.f_bavail * result.f_frsize
    used = total - (result.f_bfree * result.f_frsize)
    return total, used, free


def is_mount_point(mount_point: str) -> bool:
    """Return true when the path is the root of a mounted filesystem."""
    return os.path.ismount(mount_point)


def systemctl(action: str, unit: str) -> tuple[int, str]:
    """Run a systemctl action and return its exit status and its output."""
    completed = subprocess.run(
        ["systemctl", action, unit],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, (completed.stdout + completed.stderr).strip()


def read_state(path: str) -> dict:
    """Read the recorded state. A missing or unreadable state is empty."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    return state


def write_state(path: str, state: dict) -> None:
    """Record the state, atomically."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    temporary = os.path.join(directory, f".{os.path.basename(path)}.tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(state, handle, sort_keys=True)
        handle.write("\n")
    os.replace(temporary, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Watch the data filesystem of the NetFlow laboratory."
    )
    parser.add_argument("--mount-point", required=True)
    parser.add_argument("--warning-percent", type=int, required=True)
    parser.add_argument("--critical-percent", type=int, required=True)
    parser.add_argument("--suspend-percent", type=int, required=True)
    parser.add_argument("--minimum-free-bytes", type=int, required=True)
    parser.add_argument("--state-file", required=True)
    parser.add_argument(
        "--suspend-unit",
        action="append",
        default=[],
        help="the unit that is suspended when the threshold is crossed",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report the decision without changing any service",
    )
    arguments = parser.parse_args(argv)

    # A missing mount is a visible failure, not a reason to write into the
    # root filesystem.
    if not is_mount_point(arguments.mount_point):
        message = (
            f"the data filesystem {arguments.mount_point} is not mounted; "
            "the pilot ingestion is suspended and the receiver services are "
            "not started"
        )
        print(f"flow_capacity_guard: CRITICAL: {message}", file=sys.stderr)
        if not arguments.dry_run:
            for unit in arguments.suspend_unit:
                systemctl("stop", unit)
            write_state(
                arguments.state_file,
                {
                    "version": STATE_VERSION,
                    "decision": "missing-mount",
                    "timestamp": int(time.time()),
                },
            )
        return 3

    total, used, free = filesystem_usage(arguments.mount_point)
    percent = int(round(used * 100.0 / total)) if total else 100

    state = read_state(arguments.state_file)
    previous = state.get("decision", "ok")

    if percent >= arguments.suspend_percent or free < arguments.minimum_free_bytes:
        decision = "suspend"
        severity = "CRITICAL"
    elif percent >= arguments.critical_percent:
        decision = "critical"
        severity = "CRITICAL"
    elif percent >= arguments.warning_percent:
        decision = "warning"
        severity = "WARNING"
    else:
        decision = "ok"
        severity = "OK"

    print(
        f"flow_capacity_guard: {severity}: the data filesystem "
        f"{arguments.mount_point} is at {percent} % "
        f"({used} of {total} bytes used, {free} bytes free); the decision is "
        f"'{decision}' (warning at {arguments.warning_percent} %, critical at "
        f"{arguments.critical_percent} %, suspend at "
        f"{arguments.suspend_percent} % and at less than "
        f"{arguments.minimum_free_bytes} free bytes)"
    )


    if decision != previous:
        if decision == "suspend" and not arguments.dry_run:
            for unit in arguments.suspend_unit:
                status, output = systemctl("stop", unit)
                if status != 0:
                    print(
                        f"flow_capacity_guard: the unit {unit} could not be "
                        f"suspended: {output}",
                        file=sys.stderr,
                    )
        elif previous == "suspend" and not arguments.dry_run:
            # The filesystem recovered: the receivers are released again.
            for unit in arguments.suspend_unit:
                status, output = systemctl("start", unit)
                if status != 0:
                    print(
                        f"flow_capacity_guard: the unit {unit} could not be "
                        f"released: {output}",
                        file=sys.stderr,
                    )
        if not arguments.dry_run:
            write_state(
                arguments.state_file,
                {
                    "version": STATE_VERSION,
                    "decision": decision,
                    "percent": percent,
                    "free_bytes": free,
                    "timestamp": int(time.time()),
                },
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())
