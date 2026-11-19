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

**The achieved state is verified in *both* directions.**
ACT-NETFLOW-LAB-04 found that the guard of ACT-NETFLOW-LAB-03 only
verified the *suspension* direction. It never checked whether the
receivers were actually **running**, and therefore:

* it recorded `achieved = "ok"` while the analytics path was still
  `activating`, with no container up and no listener bound — a state in
  which the laboratory accepted **no** flow data at all;
* it recorded `achieved = "ok"` after a required container had been
  killed, with the NetFlow listener of the analytics path gone and the
  systemd unit still reporting `active (exited)`.

Both are the same defect: the *unit state* was taken for the *receiver
state*. A systemd unit that owns a Compose project is `active (exited)`
as soon as `docker compose up` has returned, and it stays `active` when a
container of the project dies afterwards. The unit therefore says nothing
about whether the receiver accepts flow data.

The guard therefore **probes** every receiver, and it probes the three
things that together decide whether the receiver accepts flow data:

* the state of its systemd unit;
* the state of its Compose containers — running, and healthy where a
  health check exists;
* the ownership of its ingestion listener — the UDP port that the
  exporters send to.

The probe yields exactly one of five states, and the guard never
conflates them:

| State | Meaning |
| --- | --- |
| `starting` | the unit is activating, or a container is still passing its health check |
| `healthy` | the unit is active, every container runs and is healthy, and every listener is bound |
| `degraded` | the unit is active, but a container or a listener is missing |
| `suspended` | the unit is inactive, no container runs, and no listener is bound |
| `failed` | the unit could not be started, or a container is in a failed state |

`activating` is **not** a successful recovery. A unit that is still
activating has not bound its listener yet, and the guard reports the
receiver as `starting` and keeps it that way until the probe observes a
`healthy` receiver. The achieved state of the whole guard follows the
*weakest* receiver: one `degraded` receiver makes the guard `degraded`,
and one `failed` receiver makes it `failed`.

**The receiver states are ranked with their own vocabulary.** The states
of a receiver (`healthy`, `starting`, `degraded`, `failed`, `suspended`)
and the achieved states of the guard (`ok`, `suspend`) are two
different vocabularies. ACT-NETFLOW-LAB-04 ranked the receiver states
with the map of the guard states, and neither `healthy` nor
`suspended` was in that map: every unknown state was ranked as the
*strongest* one, and a healthy archive receiver together with a
suspended analytics receiver were aggregated into `healthy`. The guard
now ranks the receiver states with `RECEIVER_RANK`, and an unknown
state fails closed.

**The census of the containers is part of the probe.** A receiver that
owns the Compose project is only healthy when the project carries
**exactly** the declared services: no service is missing, no service is
duplicated and no service is unexpected. A missing container is
otherwise invisible to the probe, because the check for the broken
containers only sees the containers that are there. A Compose query
that fails or that cannot be parsed is **not** an empty project: the
receiver is `failed`, because the guard does not know which containers
run.

**A recovery cannot bypass a capacity suspension.** The release of the
receivers is driven by the *achieved* state and is only attempted when
the current decision is **not** a suspension. A guard that is suspended
because the filesystem is full therefore never starts a receiver, even
when a receiver died on its own in the meantime.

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

STATE_VERSION = 4

# The states that the guard distinguishes.
#
#   "ok"       the ingestion runs and the receivers are expected to run;
#   "suspend"  the ingestion must not run and the receivers must be stopped.
#
# The achieved state is what the guard has *verified*, never what it has
# merely intended.
STATE_OK = "ok"
STATE_SUSPEND = "suspend"

# The states of a **single receiver**, as the probe observes them.
#
# The guard distinguishes them, and it never reports `activating` as a
# successful recovery: a unit that is still activating has not bound its
# listener yet, so the receiver does not accept flow data.
#
#   "starting"  the unit is activating, or a container is still passing
#               its health check;
#   "healthy"   the unit is active, every container of the receiver runs
#               and is healthy where a health check exists, and every
#               ingestion listener of the receiver is bound;
#   "degraded"  the unit is active, but a container is missing, a
#               container is unhealthy, or a listener is not bound;
#   "suspended" the unit is inactive, no container runs, and no listener
#               is bound;
#   "failed"    the unit could not be started, or a container of the
#               receiver is in a failed state.
RECEIVER_STARTING = "starting"
RECEIVER_HEALTHY = "healthy"
RECEIVER_DEGRADED = "degraded"
RECEIVER_SUSPENDED = "suspended"
RECEIVER_FAILED = "failed"

# The states of the guard as a whole, derived from the states of its
# receivers. The achieved state of the guard is the **weakest** state of
# its receivers, so that one broken receiver is never hidden by the
# healthy ones.
#
#   "ok"       every receiver is healthy;
#   "starting" at least one receiver is starting and none is broken;
#   "degraded" at least one receiver is degraded;
#   "failed"   at least one receiver has failed;
#   "suspend"  every receiver is suspended.
ACHIEVED_OK = "ok"
ACHIEVED_STARTING = "starting"
ACHIEVED_DEGRADED = "degraded"
ACHIEVED_FAILED = "failed"
ACHIEVED_SUSPEND = "suspend"

# The order in which the achieved states of the guard are compared. A state
# that is further down the list is weaker than a state that is further up.
ACHIEVED_RANK = {
    ACHIEVED_OK: 0,
    ACHIEVED_STARTING: 1,
    ACHIEVED_DEGRADED: 2,
    ACHIEVED_FAILED: 3,
    ACHIEVED_SUSPEND: 4,
}

# The order in which the states of a **receiver** are compared. A state that
# is further down the list is weaker than a state that is further up.
#
# **This vocabulary is the one that the probe produces.** The achieved
# states of the guard (`ok`, `suspend`) and the states of a receiver
# (`healthy`, `suspended`) are two *different* vocabularies, and ACT-
# NETFLOW-LAB-04 ranked the receiver states with the map of the guard
# states. Neither `healthy` nor `suspended` was in that map, and every
# unknown state was therefore ranked as `ok` — the *strongest* state. A
# healthy archive receiver and a suspended analytics receiver were
# aggregated into `healthy`, and the laboratory reported an achieved
# state that it had never observed.
#
# The order below is the order of the states of the guard that they
# correspond to:
#
#   "healthy"   is the receiver that accepts flow data — it is the
#               receiver-level counterpart of the "ok" of the guard;
#   "starting"  is a receiver that is on its way;
#   "degraded"  is a receiver that accepts flow data only partially;
#   "failed"    is a receiver that is broken;
#   "suspended" is a receiver that accepts nothing at all — it is the
#               receiver-level counterpart of the "suspend" of the guard,
#               and it is the weakest state of all, because a suspended
#               receiver ingests nothing while a degraded one still
#               ingests part of the traffic.
RECEIVER_RANK = {
    RECEIVER_HEALTHY: 0,
    RECEIVER_STARTING: 1,
    RECEIVER_DEGRADED: 2,
    RECEIVER_FAILED: 3,
    RECEIVER_SUSPENDED: 4,
}

# The states of a container of the Docker Engine that **prove** that the
# container is stopped and that it will not come back by itself.
#
# The documentation of `docker container ls` gives the states of the
# daemon: `created`, `running`, `paused`, `restarting`, `exited`,
# `removing` and `dead`. Only two of them prove that a container is
# stopped:
#
#   * `exited` — the container is no longer running, and it was stopped
#     or it completed;
#   * `dead`  — a "defunct" container, whose resources were only
#     partially removed. The documentation says that it cannot be
#     (re)started, and only removed.
#
# Every other state is **not** proof that the container is stopped:
#
#   * `restarting` — it comes back by itself, under the restart policy
#     of the project, and the guard has not authorized anything;
#   * `paused` — the process of the container is still there;
#   * `removing` — the teardown has not finished;
#   * `created`  — it has never been started, and it has therefore never
#     been proven to complete its teardown.
#
# The set is **allow-list** and not a deny-list on purpose. A state that
# the guard does not know, and a response without a state at all, are
# observation failures, and the guard fails closed on them.
ENGINE_TERMINAL_STATES = frozenset({"exited", "dead"})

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
    """Start one receiver and report whether it really started.

    The start is **not** allowed to block the guard for a long time. The
    lifecycle unit of the analytics path runs `docker compose up`, which
    waits for the health checks of the containers and therefore takes a
    long time. A guard that waits for it holds its lock for the whole
    time, and the next run of the timer is rejected.

    The start is therefore issued with `--no-block`, and the guard only
    waits for the unit to *leave* the inactive state.

    **A unit that is still activating is a start, but not a recovery.**
    The distinction between "active" and "activating" is left to the
    probe, which is the only place that decides whether the receiver
    accepts flow data.
    """
    status, output = systemctl("start", "--no-block", unit)
    if status != 0:
        return False, output
    for _ in range(STARTUP_ATTEMPTS):
        if unit_is_active(unit) or unit_is_starting(unit):
            return True, output
        time.sleep(STARTUP_INTERVAL_SECONDS)
    return False, "the unit did not leave the inactive state after the start"


# --- The probe of a receiver ------------------------------------------------
#
# The probe reads the three facts that together decide whether a receiver
# accepts flow data. It is deliberately a separate layer from the
# operations, so that the guard can *verify* an operation instead of
# trusting its exit status.


def listener_is_bound(port: int) -> bool:
    """Return true when a process owns a listening socket on the port.

    The socket is read through `ss`, because the guard has to know that
    the socket is *owned*: a UDP socket of a process that is not
    listening does not accept datagrams.

    **`ss` is called with `-p`, and the check requires it.** Without
    `-p`, `ss` prints the socket without its owner, and a check that
    looks for the owner then reports every bound socket as unbound. The
    guard would then report a healthy receiver as `degraded` on every
    run, and the first deployment of ACT-NETFLOW-LAB-04 did exactly
    that on the live collector.
    """
    try:
        completed = subprocess.run(
            ["ss", "-lunp", "--numeric", f"sport = :{port}"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    if completed.returncode != 0:
        return False
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        # The first line is the header of `ss`.
        return False
    # Every remaining line is a bound socket. The `users:` part carries
    # the owner of the socket, and a socket without an owner is not
    # usable by a datagram.
    return all("users:" in line for line in lines[1:])


def compose_containers(compose_files: list[str], project: str) -> list[dict]:
    """Return the containers of a Compose project, with their state.

    The list is read through `docker compose ps`, because the Compose
    project is the owner of the containers and the label of the project
    is what makes a container a container *of that project*. A container
    of another project is never counted.

    Every entry carries the name, the service, the state and the health
    of one container. A container that is not running has no health, and
    the health is the empty string in that case.

    **An unsuccessful or unparseable query returns `None`, and not an
    empty list.** The two are different facts: an empty list is the
    observation that the project has no container at all, and `None` is
    the observation that the query itself did not answer. The guard
    failed open on this distinction in ACT-NETFLOW-LAB-04: a failing
    `docker compose ps` returned an empty list, the empty list was
    read as "no container is broken", and the receiver was reported as
    `healthy` while the laboratory ingested nothing. The distinction is
    therefore carried in the return value, and the probe fails closed on
    it.

    **An empty answer is not proof of an empty project.** The live
    collector of ACT-NETFLOW-LAB-04 found the second half of the same
    defect. `docker compose ps` resolves the project by its **name**
    when `COMPOSE_PROJECT_NAME` is set, and it then lists the containers
    of that name from the labels of the daemon — **without reading the
    Compose files at all**. When the files are absent or empty, the
    query therefore answers with the **status 0** and with **no output
    at all**, and the empty answer was read as "the project has no
    container".

    The census therefore verifies that the **configuration** of the
    project is readable before it trusts an empty answer, and it reads
    the configuration with `docker compose config --services`, which
    fails when the files cannot be parsed. An empty answer with a
    readable configuration is the observation that the project has no
    container, and an empty answer with an unreadable configuration is
    the observation that the query did not answer.
    """
    command = ["docker", "compose"]
    for compose_file in compose_files:
        command.extend(["--file", compose_file])
    command.extend(["ps", "--all", "--format", "json"])
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "COMPOSE_PROJECT_NAME": project},
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    containers = []
    for line in completed.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            # A line that is not a JSON object means that the output is
            # not the expected JSON Lines. The query is therefore
            # unparseable, and the guard must not read the containers
            # that it *did* understand as the whole census.
            return None
        if not isinstance(entry, dict):
            return None
        # The output of `docker compose ps` is a sequence of JSON objects,
        # one per line, and not a JSON array.
        containers.append(
            {
                "name": entry.get("Name", ""),
                "service": entry.get("Service", ""),
                "state": entry.get("State", ""),
                "health": entry.get("Health", "") or "",
            }
        )
    if not containers and not compose_configuration_is_readable(compose_files):
        # The query answered with **nothing**, and the configuration of
        # the project cannot be read. The two facts are not the same: the
        # first is the observation that the project has no container, and
        # the second is the observation that the query did not answer.
        # The census fails closed on it.
        return None
    return containers


def compose_configuration_is_readable(compose_files: list[str]) -> bool:
    """Return true when the Compose configuration of the project parses.

    The command is `docker compose config --services`, and it is the
    **configuration** that the container query does not need when it
    resolves the project by its name. The command lists the services that
    the configuration declares, and it fails when the files are absent,
    empty or malformed.

    The check is only meaningful for an **empty** container list: a
    non-empty list is the observation of the containers themselves, and
    it does not depend on the configuration.
    """
    command = ["docker", "compose"]
    for compose_file in compose_files:
        command.extend(["--file", compose_file])
    command.extend(["config", "--services"])
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return completed.returncode == 0


def engine_containers(project: str) -> list[dict] | None:
    """Return the containers of a Compose project, read from the Docker Engine.

    This is the **independent** census of the managed project. It reads
    the Docker Engine directly, through the label that the Compose
    project writes on every container that it owns, and it therefore
    does **not** need the Compose files.

    The Compose census of `compose_containers()` needs them: the
    `docker compose ps` command resolves the project from its
    configuration files, and the files of the laboratory live on the
    data disk. When the data disk is absent, the Compose census is
    unavailable **exactly** when the guard needs it.

    The Engine census is the fallback for that case, and it is the
    **only** evidence that may certify a suspension without a Compose
    census, because of the following.

    **A host socket does not prove that a container stopped.** The
    ingestion listener of the analytics path is published by Docker, and
    Docker publishes a port in more than one way: with a userspace proxy
    that owns a socket in the host namespace, or with kernel NAT rules
    that forward the traffic to the container. When the daemon runs with
    the userland proxy disabled, a container that is still running keeps
    the ingestion open while **no socket of the host is bound**, and a
    check that reads only `ss` would read the receiver as suspended while
    it still ingests.

    The census of the Engine does not depend on the mode of the
    publishing: it observes the containers themselves, and a container
    that is running is a container that is running.

    **An unsuccessful or unparseable query returns `None`, and not an
    empty list.** The distinction is the same as the one of the Compose
    census: an empty list is the observation that the project has no
    container, and `None` is the observation that the query did not
    answer. The guard fails closed on `None`.
    """
    command = [
        "docker",
        "container",
        "ls",
        "--all",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--format",
        "{{json .}}",
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    containers = []
    for line in completed.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            # An output that is not JSON Lines is an output that the
            # guard does not understand, and it must not read the
            # containers that it *did* understand as the whole census.
            return None
        if not isinstance(entry, dict):
            return None
        # The `docker container ls` output does not carry the service of
        # the Compose project, and it does not carry the health of the
        # container either. The **state** is what the fallback needs: it
        # tells whether a container of the project still runs.
        containers.append(
            {
                "name": entry.get("Names", ""),
                "service": entry.get("Names", ""),
                "state": entry.get("State", ""),
                "health": "",
            }
        )
    return containers


def container_census(
    containers: list[dict] | None,
    expected_services: list[str],
    owned: bool = True,
) -> dict:
    """Compare the observed containers with the expected service set.

    The census answers three questions about the managed Compose project:

    * is every **expected** service present?
    * does every service appear **exactly once**?
    * does the project carry a service that is **not expected**?

    A container that is missing is invisible to a check that only looks
    for broken containers: the eight-container baseline of the laboratory
    proves that all of them run, and it proves nothing about the case in
    which one of them is gone while the listener of the path stays bound
    by another process. The census therefore compares against the
    **declared** set of services, and not against the set of the
    containers that happen to be there.

    The result carries the services that are missing, the services that
    are duplicated and the services that are unexpected. The receiver is
    `degraded` when the census is not exact.

    **A receiver that does not own the project has no census at all.**
    The `owned` argument is false for it, and the census is then empty
    and it did not fail: the receiver owns no container, and the
    services of the project of another receiver are not its services.
    A census that reported them as missing would have been a false
    observation, and the persisted state of the guard would have carried
    it.
    """
    census = {
        "expected": sorted(expected_services),
        "missing": [],
        "duplicated": [],
        "unexpected": [],
        "observed": [],
        "owned": owned,
    }
    if not owned:
        # The receiver owns no container. There is nothing to census,
        # and the absence of a container is not a missing service.
        census["query_failed"] = False
        return census
    if containers is None:
        # The query did not answer. The census is *not* exact, and the
        # missing services are therefore unknown rather than empty.
        census["missing"] = sorted(expected_services)
        census["query_failed"] = True
        return census
    census["query_failed"] = False
    census["observed"] = sorted(c["service"] for c in containers)
    counts: dict[str, int] = {}
    for container in containers:
        service = container["service"]
        counts[service] = counts.get(service, 0) + 1
    census["missing"] = sorted(
        service for service in expected_services if counts.get(service, 0) == 0
    )
    census["duplicated"] = sorted(
        service for service, count in counts.items() if count > 1
    )
    census["unexpected"] = sorted(
        service
        for service in counts
        if service not in expected_services
    )
    return census


def probe_all(
    receivers: list[dict],
    compose_files: list[str],
    compose_project: str,
    expected_services: list[str] | None = None,
) -> list[dict]:
    """Probe every receiver and return the observations."""
    return [
        probe_receiver(
            receiver["unit"],
            receiver["listeners"],
            compose_files,
            compose_project,
            receiver.get("owns_compose", False),
            expected_services,
        )
        for receiver in receivers
    ]


def weakest_state(states: list[str]) -> str:
    """Return the weakest of the given states.

    The achieved state of the guard follows the **weakest** receiver, so
    that one broken receiver is never hidden by the healthy ones.

    **The states that are ranked are the states of a *receiver*,** and
    they are ranked with `RECEIVER_RANK`. They are not the achieved
    states of the guard, and the two vocabularies are not
    interchangeable: `healthy` and `suspended` are receiver states, and
    neither of them is in `ACHIEVED_RANK`.

    **The result is always one of the five receiver states.** An unknown
    state is **converted** into `failed`, and it is never returned as it
    was: the achieved state of the guard is persisted in the state file
    and it is read by the operator, and a state that the guard does not
    understand is not a state of the laboratory. `failed` is the
    conversion, because a receiver that the guard cannot classify is a
    receiver that it cannot certify.

    **The conversion happens before the selection, and not instead of
    it.** An unknown state is normalized into `failed`, and the weakest
    state is then selected among the normalized states. The observed
    states therefore keep their precedence: a receiver that the guard
    observed as `suspended` is weaker than a receiver that the guard
    could not classify, and the aggregate is `suspended`. Returning
    `failed` for the whole set would have hidden the observed
    suspension behind an observation that the guard did not understand.

    **An empty set of receivers is `failed`, and not `healthy`.** A
    guard that has no receiver to observe has certified nothing, and it
    must not report that everything is well. The empty set was the
    `ok` of the guard of ACT-NETFLOW-LAB-03, and it was the defect that
    let the guard record a healthy laboratory while it observed nothing.

    The aggregation is **order independent**: the same set of states
    always yields the same weakest state, whatever order the receivers
    are declared in.
    """
    if not states:
        # Nothing was observed. Nothing is certified.
        return RECEIVER_FAILED
    # The unknown states are normalized first, and the weakest state is
    # then selected among the normalized states.
    normalized = [
        state if state in RECEIVER_RANK else RECEIVER_FAILED for state in states
    ]
    return max(normalized, key=lambda state: RECEIVER_RANK[state])


def probe_receiver(
    unit: str,
    listeners: list[int],
    compose_files: list[str],
    compose_project: str,
    owns_compose: bool = False,
    expected_services: list[str] | None = None,
) -> dict:
    """Probe one receiver and return its observed state.

    The probe never changes anything. It only observes, so that the
    guard can compare the observation against the decision that it has
    taken.

    The returned dictionary carries the state of the receiver, the state
    of its unit, the containers of its Compose project and the listeners
    that it owns.

    **The containers belong to the receiver that owns the Compose
    project.** The archive path has no containers at all, and the
    analytics path owns the whole project. A receiver that does not own
    the project is therefore not judged by the state of the containers of
    the project, because they are not its containers.

    **The census of the containers is part of the probe.** A receiver
    that owns the Compose project is only healthy when the project
    carries **exactly** the expected services: no service is missing, no
    service is duplicated and no unexpected service is there. A missing
    container is otherwise invisible — the check for broken containers
    only sees the containers that are there, and the eight-container
    baseline of the laboratory proves nothing about the case in which
    one of them is gone while the listener stays bound.
    """
    loaded = unit_exists(unit)
    active = unit_is_active(unit)
    starting = unit_is_starting(unit)

    if owns_compose:
        containers = compose_containers(compose_files, compose_project)
        census = container_census(containers, list(expected_services or []))
    else:
        # **A receiver that does not own the Compose project has no
        # census.** The archive path owns no container at all, and the
        # services of the project of the analytics path are not its
        # services. Comparing them against the expected set reported
        # every service of the project as missing, and the persisted
        # observation of the archive path carried eight missing services
        # that were never its own.
        containers = []
        census = container_census(None, [], owned=False)
    running = [c for c in (containers or []) if c["state"] == "running"]
    stopped = [c for c in (containers or []) if c["state"] != "running"]
    # A container that carries a health check is healthy when the check
    # reports `healthy`. A container without a health check is healthy as
    # soon as it runs: there is nothing to wait for.
    unhealthy = [c for c in running if c["health"] and c["health"] != "healthy"]
    bound = {port: listener_is_bound(port) for port in listeners}

    observation = {
        "unit": unit,
        "unit_loaded": loaded,
        "unit_active": active,
        "unit_starting": starting,
        "containers_running": len(running),
        "containers_stopped": [c["name"] for c in stopped],
        "containers_unhealthy": [c["name"] for c in unhealthy],
        "containers_missing": census["missing"],
        "containers_duplicated": census["duplicated"],
        "containers_unexpected": census["unexpected"],
        "containers_query_failed": census["query_failed"],
        "containers_census_owned": census["owned"],
        "listeners": bound,
    }

    if not loaded:
        # A receiver whose unit is not loaded cannot be running, and it
        # cannot be suspended either. It is a failure of the deployment.
        observation["state"] = RECEIVER_FAILED
        observation["detail"] = "the unit is not loaded"
        return observation

    if not active:
        # The unit is stopped. The receiver is suspended only when no
        # listener is bound any more: a listener that survives the stop
        # of the unit is a receiver that still accepts flow data.
        surviving = [port for port, is_bound in bound.items() if is_bound]
        if surviving:
            observation["state"] = RECEIVER_DEGRADED
            observation["detail"] = (
                "the unit is stopped, but the listeners "
                + ", ".join(str(port) for port in surviving)
                + " are still bound"
            )
            return observation
        # A container of the Compose project that is **still running**
        # behind a stopped unit still holds the port of the host, and the
        # data that it receives never reaches the archive. The receiver is
        # therefore not suspended, and the suspension is not recorded.
        #
        # The containers that are *stopped* are the expected state of a
        # suspended receiver, and they are not a defect.
        still_running = [c["name"] for c in running]
        if still_running:
            observation["state"] = RECEIVER_DEGRADED
            observation["detail"] = (
                "the unit is stopped, but the containers "
                + ", ".join(still_running)
                + " are still running"
            )
            return observation
        # The unit is stopped and no listener is bound.
        #
        # **A host socket is not proof that the ingestion stopped.** The
        # listener of the analytics path is published by Docker, and
        # Docker publishes a port either with a userspace proxy that owns
        # a socket in the host namespace, or with kernel NAT rules that
        # forward the traffic to the container. With the userland proxy
        # disabled, a container that is still running keeps the ingestion
        # open while **no socket of the host is bound**, and a check that
        # reads only `ss` would read the receiver as suspended while it
        # still ingests.
        #
        # The listener is therefore a **necessary** condition of the
        # suspension and not a sufficient one, and the suspension is
        # certified by the census of the **containers**.
        #
        # When the Compose census is available, it is that census. When it
        # is not — and it is not exactly when the data disk is absent,
        # because the Compose files live on it — the **independent
        # census of the Docker Engine** is the fallback. It reads the
        # label of the project on the containers themselves, and it does
        # not need the Compose files.
        #
        # The fallback is bounded in three ways:
        #
        #   * a managed container that is still running is `degraded`,
        #     and the suspension is not recorded;
        #   * a census of the Engine that does not answer leaves the
        #     suspension **unverified**: the receiver is `failed`, and the
        #     guard does not certify what it cannot observe;
        #   * the failure of the Compose census is **not** dropped: it
        #     stays in the observation as `containers_query_failed`, and
        #     the detail names it.
        if owns_compose and census["query_failed"]:
            engine = engine_containers(compose_project)
            if engine is None:
                observation["state"] = RECEIVER_FAILED
                observation["detail"] = (
                    "the unit is stopped and no listener is bound, but "
                    "neither the Compose project nor the Docker Engine "
                    "could be read, so the containers of the receiver are "
                    "unknown and the suspension is not certified"
                )
                return observation
            # **Only an explicitly accepted terminal state certifies the
            # suspension.** The check is not "the container is not
            # running", and it is the opposite: every container of the
            # project has to be in a state that *proves* that it is
            # stopped and that it will not come back by itself.
            #
            # A check that excluded only `running` failed open on every
            # other state of the daemon. A container that is
            # `restarting` comes back by itself, under the restart policy
            # of the project, without the guard having authorized
            # anything; a container that is `paused` is a container whose
            # process is still there; a container that is `removing` is a
            # container whose teardown has not finished; and a container
            # that is `created` has never been proven to complete its
            # teardown. A response without a `State` field says nothing
            # at all.
            #
            # The two kinds of refusal carry two different meanings, and
            # the guard reports them apart:
            #
            #   * a container that is **running** is a known fact about
            #     the receiver, and the receiver is `degraded`;
            #   * a container whose state does **not prove** that it is
            #     stopped is a failure of the *observation*, and the
            #     receiver is `failed`.
            #
            # Neither of them certifies the suspension.
            running = [c for c in engine if c["state"] == "running"]
            if running:
                observation["state"] = RECEIVER_DEGRADED
                observation["detail"] = (
                    "the unit is stopped and no listener is bound, but the "
                    "containers "
                    + ", ".join(c["name"] for c in running)
                    + " of the Compose project are still running according "
                    "to the Docker Engine"
                )
                return observation
            unverified = [
                c for c in engine if c["state"] not in ENGINE_TERMINAL_STATES
            ]
            if unverified:
                observation["state"] = RECEIVER_FAILED
                observation["detail"] = (
                    "the unit is stopped and no listener is bound, but the "
                    "containers "
                    + ", ".join(
                        f"{c['name']} ({c['state'] or 'an unknown state'})"
                        for c in unverified
                    )
                    + " of the Compose project are not in a state that proves "
                    "that they are stopped, so the suspension is not certified"
                )
                return observation
            observation["state"] = RECEIVER_SUSPENDED
            observation["detail"] = (
                "the unit is stopped, no listener is bound, and every "
                "container of the Compose project is in a terminal state "
                "according to the Docker Engine; the Compose project could "
                "not be read, and the suspension is certified by the census "
                "of the Engine"
            )
            return observation
        observation["state"] = RECEIVER_SUSPENDED
        observation["detail"] = "the unit is stopped and no listener is bound"
        return observation

    if owns_compose and census["query_failed"]:
        # The Compose project could not be read, and the receiver is **not**
        # stopped. The guard does not know which containers run, and it
        # therefore does not know whether the receiver accepts flow data.
        # The receiver is `failed`: an unreadable project is a failure of
        # the observation, and the guard fails closed on it.
        #
        # The case above — a stopped unit and an absent listener — is
        # certified without a census, because it proves that the receiver
        # ingests nothing. Here the receiver may still be ingesting, and
        # the guard does not know it.
        observation["state"] = RECEIVER_FAILED
        observation["detail"] = (
            "the Compose project could not be read, so the containers of "
            "the receiver are unknown"
        )
        return observation

    if starting:
        # The unit is activating. It has accepted the start, but it has
        # not bound its listener yet. This is **not** a recovery.
        observation["state"] = RECEIVER_STARTING
        observation["detail"] = "the unit is activating"
        return observation

    # The unit is active. The receiver is only healthy when every
    # container of its project runs and is healthy, and when every
    # listener is bound.
    if owns_compose and census["missing"]:
        # A **missing** container is invisible to the checks below: they
        # only look at the containers that are there. The receiver is
        # therefore degraded, and the missing services are named.
        observation["state"] = RECEIVER_DEGRADED
        observation["detail"] = (
            "the services "
            + ", ".join(census["missing"])
            + " of the Compose project are missing"
        )
        return observation

    if owns_compose and census["duplicated"]:
        # A service that appears more than once is not the declared
        # project. The receiver is degraded: the guard cannot tell which
        # of the containers is the one that carries the ingestion.
        observation["state"] = RECEIVER_DEGRADED
        observation["detail"] = (
            "the services "
            + ", ".join(census["duplicated"])
            + " of the Compose project are duplicated"
        )
        return observation

    if owns_compose and census["unexpected"]:
        # A container of the project that is not expected belongs to a
        # service that the deployment does not know. The receiver is
        # degraded: the state of the declared project is not the state
        # that the guard believes it is.
        observation["state"] = RECEIVER_DEGRADED
        observation["detail"] = (
            "the services "
            + ", ".join(census["unexpected"])
            + " of the Compose project are not expected"
        )
        return observation

    if stopped:
        observation["state"] = RECEIVER_DEGRADED
        observation["detail"] = (
            "the containers "
            + ", ".join(c["name"] for c in stopped)
            + " are not running"
        )
        return observation

    if unhealthy:
        observation["state"] = RECEIVER_DEGRADED
        observation["detail"] = (
            "the containers "
            + ", ".join(c["name"] for c in unhealthy)
            + " are not healthy"
        )
        return observation

    missing = [port for port, is_bound in bound.items() if not is_bound]
    if missing:
        observation["state"] = RECEIVER_DEGRADED
        observation["detail"] = (
            "the listeners " + ", ".join(str(port) for port in missing) + " are not bound"
        )
        return observation

    observation["state"] = RECEIVER_HEALTHY
    observation["detail"] = "the unit is active and every listener is bound"
    return observation


def observations_differ(previous: list, current: list) -> bool:
    """Return true when the observation of the receivers has changed.

    The comparison is made on the **facts** that the probe observes, and
    not on the whole dictionaries: the order of the receivers is not a
    fact, and the name of a container is only a fact when it is broken.

    The facts are the state of every receiver, the number of the running
    containers, the containers that are stopped, the containers that are
    unhealthy, the containers that are missing, duplicated or unexpected,
    the failure of the query and the listeners that are bound. They are
    exactly the facts that the operator reads in the state file, and a
    change of any of them has to be persisted.
    """
    def facts(observations: list) -> list:
        summarised = []
        for observation in observations:
            summarised.append(
                (
                    observation.get("unit", ""),
                    observation.get("state", ""),
                    observation.get("containers_running", 0),
                    tuple(sorted(observation.get("containers_stopped", []))),
                    tuple(sorted(observation.get("containers_unhealthy", []))),
                    tuple(sorted(observation.get("containers_missing", []))),
                    tuple(sorted(observation.get("containers_duplicated", []))),
                    tuple(sorted(observation.get("containers_unexpected", []))),
                    observation.get("containers_query_failed", False),
                    tuple(sorted(
                        (port, is_bound)
                        for port, is_bound in (observation.get("listeners") or {}).items()
                    )),
                )
            )
        return sorted(summarised)

    return facts(previous) != facts(current)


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
        "--receiver",
        action="append",
        default=[],
        help=(
            "a receiver of the laboratory, declared as "
            "<unit>:<listener-port>[:<listener-port>...]. Every receiver "
            "is probed before the guard records an achieved state."
        ),
    )
    parser.add_argument(
        "--compose-file",
        action="append",
        default=[],
        help="a Compose file of the managed Compose project",
    )
    parser.add_argument(
        "--compose-project",
        default="",
        help="the name of the managed Compose project",
    )
    parser.add_argument(
        "--compose-owner",
        default="",
        help=(
            "the unit that owns the managed Compose project. The containers "
            "of the project belong to that receiver, and to no other."
        ),
    )
    parser.add_argument(
        "--expected-service",
        action="append",
        default=[],
        help=(
            "a service that the managed Compose project has to carry. Every "
            "expected service has to be present exactly once, and the "
            "receiver is degraded when it is not."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report the decision without changing any service",
    )
    arguments = parser.parse_args(argv)

    # The **expected services** of the managed Compose project. The
    # census of the containers is compared against this set, and not
    # against the set of the containers that happen to be there: a
    # missing container is invisible to a check that only looks for the
    # broken ones.
    expected_services = list(dict.fromkeys(arguments.expected_service))

    # The receivers are declared on the command line, because the guard
    # has to know the *ingestion listener* of every receiver, and not
    # only the unit that owns it. A receiver without a listener would be
    # probed on its unit alone, and the unit alone is exactly what
    # ACT-NETFLOW-LAB-04 proved to be insufficient.
    receivers = []
    for declaration in arguments.receiver:
        parts = declaration.split(":")
        unit = parts[0]
        ports = [int(port) for port in parts[1:] if port]
        receivers.append({"unit": unit, "listeners": ports})

    # The receiver that owns the Compose project is the one whose
    # containers the guard reads. The archive path has no containers, and
    # it must not be judged by the state of the containers of the
    # analytics path.
    if arguments.compose_project:
        for receiver in receivers:
            receiver["owns_compose"] = receiver["unit"] == arguments.compose_owner

    # The units that the guard suspends are the units of the receivers.
    # A unit that is named only as a `--suspend-unit` is still suspended,
    # but it is not probed, because the probe needs a listener.
    suspend_units = list(dict.fromkeys(arguments.suspend_unit))
    for receiver in receivers:
        if receiver["unit"] not in suspend_units:
            suspend_units.append(receiver["unit"])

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
        for unit in suspend_units:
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
            observations = probe_all(
                receivers,
                arguments.compose_file,
                arguments.compose_project,
                expected_services,
            )
            # The suspension is only recorded when the probe confirms
            # that **no** receiver accepts flow data any more. A unit
            # that is stopped but that still owns its listener, or a
            # container that survived the stop, keeps the achieved state
            # where it was, so that the next run retries.
            verified = all(
                observation["state"] == RECEIVER_SUSPENDED
                for observation in observations
            ) and bool(observations)
            if not verified:
                stopped = False
                print(
                    "flow_capacity_guard: the suspension is not recorded, "
                    "because a receiver still accepts flow data",
                    file=sys.stderr,
                )
            write_state(
                arguments.state_file,
                {
                    "version": STATE_VERSION,
                    "decision": "missing-mount",
                    "achieved": ACHIEVED_SUSPEND if (stopped and verified) else achieved,
                    "mount_uuid": observed_uuid,
                    "receivers": observations,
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
    # **Both directions of the contract are verified.**
    #
    #   SUSPENDED: no receiver accepts flow data. Every unit is stopped,
    #              every container of the managed Compose project is
    #              stopped, and no ingestion listener is bound. Only then
    #              is the achieved state moved to "suspend".
    #
    #   RUNNING:   every receiver accepts flow data. Every unit is active,
    #              every container of the managed Compose project runs and
    #              is healthy where a health check exists, and every
    #              ingestion listener is bound.
    #
    # The guard of ACT-NETFLOW-LAB-03 only verified the first direction,
    # and it therefore recorded `achieved = "ok"` while the analytics path
    # was still activating with no listener bound, and after a required
    # container had been killed.
    #
    # **The achieved state is verified on every run.** A receiver that
    # comes back on its own — the archive path restarts itself on a
    # failure, and Docker restarts the containers of the stack — escapes
    # a suspension that the guard recorded earlier. The guard therefore
    # reads the state of every receiver on every run and stops the ones
    # that a suspension requires to be stopped. A recorded suspension
    # that is no longer true is corrected, and not trusted.
    observations = probe_all(
        receivers,
        arguments.compose_file,
        arguments.compose_project,
        expected_services,
    )
    receiver_states = {o["unit"]: o["state"] for o in observations}
    failed = []

    if decision == STATE_SUSPEND:
        for unit in suspend_units:
            if not unit_exists(unit):
                failed.append(unit)
                print(
                    f"flow_capacity_guard: the unit {unit} is not loaded, so "
                    "the receiver cannot be suspended; the suspension is not "
                    "recorded",
                    file=sys.stderr,
                )
                continue
            if achieved == ACHIEVED_SUSPEND and not unit_is_active(unit):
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

        # The stop of the units is not the proof that the ingestion has
        # stopped. The probe is: a container that survived the stop, or a
        # listener that is still bound, still accepts flow data.
        observations = probe_all(
            receivers,
            arguments.compose_file,
            arguments.compose_project,
            expected_services,
        )
        receiver_states = {o["unit"]: o["state"] for o in observations}
        not_suspended = [
            o["unit"] for o in observations if o["state"] != RECEIVER_SUSPENDED
        ]
        if not_suspended:
            failed.extend(not_suspended)
            print(
                "flow_capacity_guard: the receivers "
                + ", ".join(not_suspended)
                + " still accept flow data; the suspension is not recorded",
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
                    "receivers": observations,
                    "timestamp": int(time.time()),
                },
            )
            return EXIT_UNREACHABLE
        achieved = ACHIEVED_SUSPEND

    elif decision != STATE_SUSPEND and achieved == ACHIEVED_SUSPEND:
        # The filesystem has recovered, so the receivers are released.
        # The release is **not** a verification: the guard starts the
        # units and then probes them, so that a unit that accepts the
        # start but that never binds its listener is reported as
        # `starting` and not as a healthy receiver.
        for unit in suspend_units:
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
        observations = probe_all(
            receivers,
            arguments.compose_file,
            arguments.compose_project,
            expected_services,
        )
        receiver_states = {o["unit"]: o["state"] for o in observations}
        if failed:
            # The achieved state stays at "suspend", so the next run tries
            # to release the receivers again.
            write_state(
                arguments.state_file,
                {
                    "version": STATE_VERSION,
                    "decision": decision,
                    "achieved": ACHIEVED_SUSPEND,
                    "percent": percent,
                    "free_bytes": free,
                    "mount_uuid": observed_uuid,
                    "failed_units": failed,
                    "receivers": observations,
                    "timestamp": int(time.time()),
                },
            )
            return EXIT_UNREACHABLE
        # The receivers have been released. Their real state is decided by
        # the probe, and not by the exit status of the start.
        achieved = weakest_state(list(receiver_states.values()))

    elif decision != STATE_SUSPEND:
        # --- The recovery of a receiver that died on its own -----------------
        #
        # The decision is not a suspension, so the ingestion has to run.
        # A receiver that is suspended is therefore released.
        #
        # **A recovery cannot bypass a capacity suspension.** The branch
        # is only reached when the decision is *not* a suspension, so a
        # full filesystem never releases a receiver here.
        for observation in observations:
            unit = observation["unit"]
            if observation["state"] == RECEIVER_SUSPENDED:
                ok, output = start_receiver(unit)
                if not ok:
                    failed.append(unit)
                    print(
                        f"flow_capacity_guard: the receiver {unit} could not "
                        f"be recovered: {output}",
                        file=sys.stderr,
                    )
        observations = probe_all(
            receivers,
            arguments.compose_file,
            arguments.compose_project,
            expected_services,
        )
        receiver_states = {o["unit"]: o["state"] for o in observations}
        achieved = weakest_state(list(receiver_states.values()))
        if failed:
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
                    "receivers": observations,
                    "timestamp": int(time.time()),
                },
            )
            return EXIT_UNREACHABLE

    # The state of the guard follows the weakest receiver, and it is
    # reported for every receiver so that the operator sees **which**
    # receiver is broken.
    for observation in observations:
        if observation["state"] not in (RECEIVER_HEALTHY, RECEIVER_SUSPENDED):
            print(
                f"flow_capacity_guard: WARNING: the receiver "
                f"{observation['unit']} is '{observation['state']}': "
                f"{observation['detail']}",
                file=sys.stderr,
            )

    # The state file is rewritten when the decision changes, when the
    # achieved state changes **or when the observation of a receiver
    # changes**.
    #
    # The third condition is the one that ACT-NETFLOW-LAB-04 missed: a
    # receiver that stays `degraded` while the *reason* of its
    # degradation changes — a different container is missing, a different
    # container is unhealthy — kept the persisted details of the older
    # observation. The state file then named a container that was healthy
    # and hid the one that was broken. The state file is the memory of
    # the guard, and a stale memory is worse than no memory.
    #
    # The comparison ignores the parts of the observation that change on
    # every run anyway — the timestamp of the state file is written
    # separately — so that a repeated run in the same state stays quiet.
    if (
        decision != previous_decision
        or achieved != state.get("achieved", STATE_OK)
        or observations_differ(state.get("receivers", []), observations)
    ):
        write_state(
            arguments.state_file,
            {
                "version": STATE_VERSION,
                "decision": decision,
                "achieved": achieved,
                "percent": percent,
                "free_bytes": free,
                "mount_uuid": observed_uuid,
                "receivers": observations,
                "timestamp": int(time.time()),
            },
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
