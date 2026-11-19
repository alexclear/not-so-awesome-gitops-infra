#!/usr/bin/env python3
"""The startup preflight of the receivers of the NetFlow laboratory.

The preflight answers one question: **may the receiver start now?**

It is the *startup* half of the capacity protection, and it is
deliberately separate from the *recurring* half — the capacity guard
of `flow_capacity_guard.py`:

* the **preflight** is a **read-only** check of the data filesystem. It
  verifies the identity of the filesystem, the presence of the mount and
  the free-space policy. It never starts, stops or otherwise touches a
  unit, and it never writes a state file.
* the **guard** is the **reconciler**. It runs every minute, it decides
  whether the ingestion has to be suspended, and it acts on the
  receivers.

The two are separate because they are two different responsibilities,
and because a recurring job and a persistent readiness dependency cannot
be the same systemd service. The review of ACT-NETFLOW-LAB-04
established that:

* the guard is a `Type=oneshot` service that the timer activates every
  minute, and it is **transient**: systemd documents that "after a
  service of this type ran (and which has `RemainAfterExit=` not set)
  it will not show up as started afterwards, but as dead";
* a receiver that is `BindsTo=` the guard is therefore stopped by
  systemd every time the guard completes, and the ingestion of the
  laboratory would stop once a minute.

The preflight removes that conflict. The receivers depend on nothing but
their own `ExecStartPre=`, and the preflight is a **gate**: systemd
documents that "ExecStart= commands are only run after all ExecStartPre=
commands that were not prefixed with a ` - ` exit successfully". A
receiver whose preflight fails does not start its `ExecStart=` at all.

**The preflight shares the policy of the guard.** The thresholds and
the identity of the filesystem come from the same declaration, so that
the two halves of the protection cannot disagree. The preflight reads
the same arguments as the guard, and it applies them in the same way:

* the mount point has to be a mount point;
* the UUID of the filesystem that carries it has to be the declared one;
* the utilization and the free space have to be below the thresholds of
  the suspension.

**The preflight is read-only.** It observes the filesystem and it exits
with a status. It never acts on a receiver: the receiver that is not
allowed to start is the receiver whose own `ExecStartPre=` failed, and
not a receiver that some other unit stopped.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

# The exit status of a preflight that **allows** the receiver to start.
EXIT_ALLOWED = 0

# The exit status of a preflight that **refuses** the receiver to start.
#
# The status is distinct from the status of a failure of the preflight
# itself, so that the operator reads the two cases apart: a refusal is
# the protection acting, and a failure is a defect of the check.
EXIT_REFUSED = 3

# The exit status of a preflight that could not carry out its check.
EXIT_UNREACHABLE = 4


def is_mount_point(mount_point: str) -> bool:
    """Return true when the path is the root of a mounted filesystem."""
    return os.path.ismount(mount_point)


def filesystem_uuid(mount_point: str) -> str:
    """Return the UUID of the filesystem that is mounted at the path.

    The UUID is the identity of the filesystem. It is read through
    `findmnt`, because `os.statvfs` does not carry it and the device
    name of the disk is not stable across reboots.
    """
    try:
        completed = subprocess.run(
            ["findmnt", "--noheadings", "--output", "UUID", "--target", mount_point],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    if completed.returncode != 0:
        return ""
    lines = completed.stdout.strip().splitlines()
    return lines[0].strip() if lines else ""


def filesystem_usage(mount_point: str) -> tuple[int, int, int]:
    """Return the total, the used and the free bytes of the filesystem."""
    result = os.statvfs(mount_point)
    total = result.f_blocks * result.f_frsize
    free = result.f_bavail * result.f_frsize
    used = total - (result.f_bfree * result.f_frsize)
    return total, used, free


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check that the data filesystem allows a receiver to start. "
            "The check is read-only: it never touches a unit."
        )
    )
    parser.add_argument("--mount-point", required=True)
    parser.add_argument(
        "--suspend-percent",
        type=int,
        required=True,
        help="the utilization at which the ingestion is suspended",
    )
    parser.add_argument(
        "--minimum-free-bytes",
        type=int,
        required=True,
        help="the free space below which the ingestion is suspended",
    )
    parser.add_argument(
        "--expected-filesystem-uuid",
        default="",
        help=(
            "the UUID of the filesystem that the mount point has to carry. "
            "The check is skipped when it is empty."
        ),
    )
    arguments = parser.parse_args(argv)

    # --- The presence of the mount ------------------------------------------
    #
    # A directory that exists but that is not a mount point means that
    # the data disk is absent and that the operating system filesystem is
    # underneath it. The receiver must not start in that case: it would
    # write the archive onto the operating system filesystem.
    if not is_mount_point(arguments.mount_point):
        print(
            f"flow_startup_preflight: CRITICAL: the data filesystem "
            f"{arguments.mount_point} is not mounted; the receiver is not "
            f"started",
            file=sys.stderr,
        )
        return EXIT_REFUSED

    # --- The identity of the filesystem --------------------------------------
    #
    # The presence of the directory is not the presence of the data disk:
    # the wrong disk is mounted at the right path. The identity of the
    # filesystem is the only thing that tells them apart.
    if arguments.expected_filesystem_uuid:
        observed = filesystem_uuid(arguments.mount_point)
        if observed != arguments.expected_filesystem_uuid:
            print(
                f"flow_startup_preflight: CRITICAL: the data filesystem "
                f"{arguments.mount_point} carries the filesystem "
                f"{observed or 'an unknown filesystem'}, while the declared "
                f"filesystem is {arguments.expected_filesystem_uuid}; the "
                f"receiver is not started",
                file=sys.stderr,
            )
            return EXIT_REFUSED

    # --- The capacity policy -------------------------------------------------
    #
    # The same policy as the guard, with the same arguments: a receiver
    # that starts on a filesystem that is already at the suspension
    # threshold would fill it up while it ingests.
    try:
        total, used, free = filesystem_usage(arguments.mount_point)
    except OSError as error:
        print(
            f"flow_startup_preflight: CRITICAL: the data filesystem "
            f"{arguments.mount_point} could not be measured: {error}; the "
            f"receiver is not started",
            file=sys.stderr,
        )
        return EXIT_UNREACHABLE
    percent = int(round(used * 100.0 / total)) if total else 100
    if percent >= arguments.suspend_percent or free < arguments.minimum_free_bytes:
        print(
            f"flow_startup_preflight: CRITICAL: the data filesystem "
            f"{arguments.mount_point} is at {percent} % ({used} of {total} "
            f"bytes used, {free} bytes free); the ingestion is suspended at "
            f"{arguments.suspend_percent} % and at less than "
            f"{arguments.minimum_free_bytes} free bytes; the receiver is not "
            f"started",
            file=sys.stderr,
        )
        return EXIT_REFUSED

    print(
        f"flow_startup_preflight: OK: the data filesystem "
        f"{arguments.mount_point} is at {percent} % ({used} of {total} bytes "
        f"used, {free} bytes free); the receiver may start"
    )
    return EXIT_ALLOWED


if __name__ == "__main__":
    sys.exit(main())
