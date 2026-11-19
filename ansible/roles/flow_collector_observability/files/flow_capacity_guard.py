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

The suspension stops the *receivers*, not the exporters.

**The suspension causes data loss, and it is reported as data loss.**
NetFlow v9 is carried over UDP. A datagram that reaches a host whose
listener is not running is discarded by the network stack: there is no
buffer that holds it and replays it later. The exporters keep sending, so
the ingestion resumes by itself when the suspension is lifted, but the
flows that the receivers missed during the suspension are **gone**. The
guard therefore never claims that the receivers "catch up".

**The guard never deletes anything.** It does not truncate an archive, it
does not remove a file that is newer than the retention target, and it does
not touch the Kafka log or the ClickHouse data. The retention cleanup
(`nfexpire`) is the only thing that removes archive files, and it only
removes the files whose age exceeds the retention target.

The decision is recorded in a state file, so that a repeated run does not
restart a service that is already suspended and does not log the same alarm
over and over.

**The state file records what was *achieved*, not what was *intended*.**
This distinction is the core of the guard's correctness:

* the *decision* is what the current filesystem state demands;
* the *achieved* state is what the guard has actually managed to do.

The two are separate, and the guard acts on the difference between them.
A receiver that could not be stopped does **not** move the achieved state
to "suspended", so the next run tries again. The guard never records a
suspension that it did not verify, because a recorded suspension that never
happened is indistinguishable from a recorded suspension that did happen,
and the second one would stop the retry.

The state file lives **outside** the monitored data filesystem. A state
file on the data disk would be lost exactly when it is needed most: when
the filesystem is missing or full.

The mount is verified by its **filesystem identity**, not by the presence
of the directory. A directory that exists but that is not a mount point
means the data disk is absent and the operating system filesystem is
underneath it, which is the failure mode that this guard exists to
prevent.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

STATE_VERSION = 2

# The states that the guard distinguishes.
#
#   "ok"       the ingestion runs and the receivers are expected to run;
#   "suspend"  the ingestion must not run and the receivers must be stopped.
#
# The achieved state is what the guard has *verified*, never what it has
# merely intended.
STATE_OK = "ok"
STATE_SUSPEND = "suspend"

# The exit status of a run that could not carry out its decision. It is
# distinct from the exit status of a missing mount, so that a failed
# operation is distinguishable from a missing filesystem.
EXIT_UNREACHABLE = 4

# The exit status of a run that found the lock of the guard taken by
# another run. It is not a failure: the other run is doing the work.
EXIT_LOCKED = 5

# How long the guard waits for a receiver to become active after it has
# issued the start, and how often it looks.
#
# The start itself is issued with `--no-block`, so that the guard does
# not wait for the whole start-up of the analytics path — which waits
# for the health checks of its containers. The unit of the analytics
# path is a `oneshot` that remains active, so it only becomes active
# when its `ExecStart` has finished, which is *after* the containers
# have passed their health checks.
#
# The window is therefore wider than the start-up of the stack. A window
# that is too short makes the guard report a failure that is not one,
# and the next run of the timer retries it anyway.
STARTUP_ATTEMPTS = 300
STARTUP_INTERVAL_SECONDS = 1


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


def filesystem_uuid(mount_point: str) -> str:
    """Return the UUID of the filesystem that is mounted at the path.

    The UUID is the identity of the filesystem. It is read through
    `findmnt`, because `os.statvfs` does not carry it and the device name
    of the disk is not stable across reboots.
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


def systemctl(action: str, *arguments: str) -> tuple[int, str]:
    """Run a systemctl action and return its exit status and its output.

    The action is followed by the options and by the unit, which is the
    order that `systemctl` itself expects: `systemctl stop --no-block
    <unit>`.
    """
    completed = subprocess.run(
        ["systemctl", action, *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, (completed.stdout + completed.stderr).strip()


def unit_exists(unit: str) -> bool:
    """Return true when the unit is known to the systemd manager.

    A unit that is not loaded cannot be stopped. The guard refuses to
    pretend that it suspended a receiver that does not exist, because
    that is exactly the failure that ACT-NETFLOW-LAB-02 shipped: the
    guard named `akvorado-stack.service`, the unit did not exist, and
    the guard recorded a suspension that never happened.
    """
    try:
        completed = subprocess.run(
            ["systemctl", "show", "--property=LoadState", "--value", unit],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    if completed.returncode != 0:
        return False
    return completed.stdout.strip() not in ("", "not-found")


def unit_is_active(unit: str) -> bool:
    """Return true when the unit is currently active."""
    try:
        completed = subprocess.run(
            ["systemctl", "is-active", "--quiet", unit],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return completed.returncode == 0


def unit_is_starting(unit: str) -> bool:
    """Return true when the unit is on its way to becoming active.

    A unit that is *activating* has already accepted the start, and it
    finishes on its own. The guard treats it as a success of the start,
    so that a slow start-up of the analytics path is not reported as a
    failure that would block the ingestion for a whole timer interval.
    """
    try:
        completed = subprocess.run(
            ["systemctl", "is-active", unit],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return completed.stdout.strip() == "activating"


def stop_receiver(unit: str) -> tuple[bool, str]:
    """Stop one receiver and report whether it is really stopped.

    The stop is *verified*: the unit is stopped and it is then read back
    from the systemd manager. A `systemctl stop` that returns an error,
    or that returns without the unit leaving the active state, is a
    failure, and the caller retries it on the next run.
    """
    status, output = systemctl("stop", unit)
    if status != 0:
        return False, output
    if unit_is_active(unit):
        return False, "the unit is still active after the stop"
    return True, output


def start_receiver(unit: str) -> tuple[bool, str]:
    """Start one receiver and report whether it is really running.

    The start is **not** allowed to block the guard for a long time. The
    lifecycle unit of the analytics path runs `docker compose up --wait`,
    which waits for the health checks of the containers and therefore
    takes a long time. A guard that waits for it holds its lock for the
    whole time, and the next run of the timer is rejected.

    The start is therefore issued with `--no-block`, and the guard only
    waits for the unit to *leave* the inactive state. A unit that is
    still activating is reported as a success of the start: the start
    itself has succeeded, and the unit finishes on its own. The next run
    of the guard verifies the result.
    """
    status, output = systemctl("start", "--no-block", unit)
    if status != 0:
        return False, output
    for _ in range(STARTUP_ATTEMPTS):
        if unit_is_active(unit) or unit_is_starting(unit):
            return True, output
        time.sleep(STARTUP_INTERVAL_SECONDS)
    return False, "the unit did not leave the inactive state after the start"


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


def acquire_lock(path: str):
    """Take the lock of the guard, so that two runs cannot overlap.

    The guard is started by a timer *and* it can be started by hand, and
    the two can overlap. Two overlapping runs write the same temporary
    file, and the loser of the race fails with "No such file or
    directory" when it renames the file that the winner has already
    renamed.

    The lock is an exclusive lock on a dedicated file, and it is
    released when the process ends — also when the process is killed.
    """
    import fcntl

    lock_path = f"{path}.lock"
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    handle = open(lock_path, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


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
        "--expected-filesystem-uuid",
        default="",
        help=(
            "the UUID of the filesystem that the mount point has to carry. "
            "The guard refuses to act on a filesystem that is not the "
            "declared one."
        ),
    )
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

    # The guard takes its lock before it reads the state and before it
    # touches a receiver. A run that finds the lock taken reports the
    # fact and exits without doing anything, because another run is
    # already doing the work.
    lock = acquire_lock(arguments.state_file)
    if lock is None:
        print(
            "flow_capacity_guard: WARNING: another run of the guard holds "
            "the lock; this run does nothing",
            file=sys.stderr,
        )
        return 5

    state = read_state(arguments.state_file)
    achieved = state.get("achieved", STATE_OK)
    previous_decision = state.get("decision", STATE_OK)

    # --- The identity of the mount ------------------------------------------
    #
    # A missing mount is a visible failure, not a reason to write into the
    # root filesystem. The check has two parts: the path has to be a mount
    # point at all, and the filesystem that carries it has to be the
    # declared one.
    mount_missing = not is_mount_point(arguments.mount_point)
    observed_uuid = ""
    uuid_mismatch = False
    if not mount_missing:
        observed_uuid = filesystem_uuid(arguments.mount_point)
        if arguments.expected_filesystem_uuid:
            uuid_mismatch = observed_uuid != arguments.expected_filesystem_uuid

    if mount_missing or uuid_mismatch:
        if mount_missing:
            message = (
                f"the data filesystem {arguments.mount_point} is not mounted; "
                "the pilot ingestion is suspended and the receiver services are "
                "not started"
            )
        else:
            message = (
                f"the data filesystem {arguments.mount_point} carries the "
                f"filesystem {observed_uuid or 'an unknown filesystem'}, while "
                f"the declared filesystem is "
                f"{arguments.expected_filesystem_uuid}; the pilot ingestion is "
                "suspended and the receiver services are not started"
            )
        print(f"flow_capacity_guard: CRITICAL: {message}", file=sys.stderr)

        # The receivers are stopped, and a failure to stop one of them is
        # *not* recorded as a suspension: the achieved state stays at what
        # it was, so the next run retries.
        stopped = True
        for unit in arguments.suspend_unit:
            if arguments.dry_run:
                continue
            ok, output = stop_receiver(unit)
            if not ok:
                stopped = False
                print(
                    f"flow_capacity_guard: the unit {unit} could not be "
                    f"suspended: {output}",
                    file=sys.stderr,
                )
        if not arguments.dry_run:
            write_state(
                arguments.state_file,
                {
                    "version": STATE_VERSION,
                    "decision": "missing-mount",
                    "achieved": STATE_SUSPEND if stopped else achieved,
                    "mount_uuid": observed_uuid,
                    "timestamp": int(time.time()),
                },
            )
        return 3 if stopped else EXIT_UNREACHABLE

    total, used, free = filesystem_usage(arguments.mount_point)
    percent = int(round(used * 100.0 / total)) if total else 100

    if percent >= arguments.suspend_percent or free < arguments.minimum_free_bytes:
        decision = STATE_SUSPEND
        severity = "CRITICAL"
    elif percent >= arguments.critical_percent:
        decision = "critical"
        severity = "CRITICAL"
    elif percent >= arguments.warning_percent:
        decision = "warning"
        severity = "WARNING"
    else:
        decision = STATE_OK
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


    if arguments.dry_run:
        return 0

    # --- The convergence of the receivers ------------------------------------
    #
    # The guard acts on the difference between the decision and the
    # *achieved* state, and it verifies every operation. A failed operation
    # leaves the achieved state untouched, so the next run retries it.
    #
    # The transition out of a suspension is driven by the *achieved* state
    # and not by the previous decision, so a suspension that was recorded
    # but never carried out is still undone when the filesystem recovers.
    #
    # The receivers are released as soon as the decision is **not** a
    # suspension. A warning or a critical condition does not stop the
    # ingestion: it reports the condition and leaves the collection
    # running. Only the suspension threshold, and the missing mount, stop
    # the receivers.
    #
    # **The achieved state is verified on every run.** A receiver that
    # comes back on its own — the archive path restarts itself on a
    # failure, and Docker restarts the containers of the stack — escapes
    # a suspension that the guard recorded earlier. The guard therefore
    # reads the state of every receiver on every run and stops the ones
    # that a suspension requires to be stopped. A recorded suspension
    # that is no longer true is corrected, and not trusted.
    if decision == STATE_SUSPEND:
        failed = []
        for unit in arguments.suspend_unit:
            if not unit_exists(unit):
                failed.append(unit)
                print(
                    f"flow_capacity_guard: the unit {unit} is not loaded, so "
                    "the receiver cannot be suspended; the suspension is not "
                    "recorded",
                    file=sys.stderr,
                )
                continue
            if achieved == STATE_SUSPEND and not unit_is_active(unit):
                # The receiver is already stopped, and the suspension was
                # already recorded: there is nothing to do.
                continue
            ok, output = stop_receiver(unit)
            if not ok:
                failed.append(unit)
                print(
                    f"flow_capacity_guard: the unit {unit} could not be "
                    f"suspended: {output}",
                    file=sys.stderr,
                )
        if failed:
            # The achieved state is deliberately **not** moved to
            # "suspend". The guard records the failure, and the next run
            # tries again.
            write_state(
                arguments.state_file,
                {
                    "version": STATE_VERSION,
                    "decision": decision,
                    "achieved": achieved,
                    "percent": percent,
                    "free_bytes": free,
                    "mount_uuid": observed_uuid,
                    "failed_units": failed,
                    "timestamp": int(time.time()),
                },
            )
            return EXIT_UNREACHABLE
        achieved = STATE_SUSPEND

    elif decision != STATE_SUSPEND and achieved == STATE_SUSPEND:
        failed = []
        for unit in arguments.suspend_unit:
            if not unit_exists(unit):
                failed.append(unit)
                print(
                    f"flow_capacity_guard: the unit {unit} is not loaded, so "
                    "the receiver cannot be released",
                    file=sys.stderr,
                )
                continue
            ok, output = start_receiver(unit)
            if not ok:
                failed.append(unit)
                print(
                    f"flow_capacity_guard: the unit {unit} could not be "
                    f"released: {output}",
                    file=sys.stderr,
                )
        if failed:
            # The achieved state stays at "suspend", so the next run tries
            # to release the receivers again.
            write_state(
                arguments.state_file,
                {
                    "version": STATE_VERSION,
                    "decision": decision,
                    "achieved": STATE_SUSPEND,
                    "percent": percent,
                    "free_bytes": free,
                    "mount_uuid": observed_uuid,
                    "failed_units": failed,
                    "timestamp": int(time.time()),
                },
            )
            return EXIT_UNREACHABLE
        achieved = STATE_OK

    if decision != previous_decision or achieved != state.get("achieved", STATE_OK):
        write_state(
            arguments.state_file,
            {
                "version": STATE_VERSION,
                "decision": decision,
                "achieved": achieved,
                "percent": percent,
                "free_bytes": free,
                "mount_uuid": observed_uuid,
                "timestamp": int(time.time()),
            },
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
