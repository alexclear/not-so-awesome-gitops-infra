#!/usr/bin/env python3
"""Contract tests for the capacity guard of the NetFlow laboratory.

The guard is the last line of defence of the data filesystem, and it is
the component that ACT-NETFLOW-LAB-02 shipped broken. These tests
exercise the guard against a **fake** `systemctl`, a **fake** `docker
compose` and a **fake** `ss`, so that the scenarios that the review
demands -- 70 %, 80 %, 85 %, a missing mount, a failed stop, a failed
restart and a recovery -- are executed without touching the real disk and
without stopping the real receivers.

The guard is imported as a module, so the tests drive its `main()`
directly and read the state file that it writes.

**The fake models the three facts that the probe reads.** ACT-
NETFLOW-LAB-04 showed that the unit state alone is not enough: a
receiver can be `active (exited)` while it accepts no flow data at all.
The fake therefore models the containers of the Compose project and the
ownership of the ingestion listeners, and it lets a test kill a
container, start a unit without binding its listener, or leave a
container running behind a stopped unit.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD_PATH = (
    ROOT / "roles" / "flow_collector_observability" / "files" / "flow_capacity_guard.py"
)


def load_guard():
    """Import the guard as a module."""
    spec = importlib.util.spec_from_file_location("flow_capacity_guard", GUARD_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["flow_capacity_guard"] = module
    spec.loader.exec_module(module)
    return module


guard = load_guard()


class FakeSystemd:
    """A fake systemd manager that the guard drives.

    The fake records every action, answers the queries of the guard and
    can be told to fail a specific operation, which is how the failed
    stop and the failed restart are exercised.
    """

    def __init__(self) -> None:
        self.known_units: set[str] = set()
        self.active_units: set[str] = set()
        self.starting_units: set[str] = set()
        self.actions: list[tuple[str, str]] = []
        self.fail_stop: set[str] = set()
        self.fail_start: set[str] = set()
        # A stop that reports success but leaves the unit active: the
        # operation *looks* successful and is not.
        self.stubborn_units: set[str] = set()
        # A start that leaves the unit in the inactive state: the start
        # is accepted, but the unit never comes up.
        self.dead_start_units: set[str] = set()
        # The containers of the managed Compose project, as
        # `service -> (state, health)`.
        self.containers: dict[str, tuple[str, str]] = {}
        # The containers that survive the stop of their unit.
        self.surviving_containers: set[str] = set()
        # The ingestion listeners that are bound, as `port -> owner`.
        self.bound_listeners: dict[int, str] = {}
        # The receivers that the fake knows about: `unit -> [ports]`.
        self.receivers: dict[str, list[int]] = {}

    def install(self, case) -> None:
        """Route the systemd calls of the guard into this fake."""
        import unittest.mock

        for name, replacement in (
            ("systemctl", self.systemctl),
            ("unit_exists", self.unit_exists),
            ("unit_is_active", self.unit_is_active),
            ("unit_is_starting", self.unit_is_starting),
            ("listener_is_bound", self.listener_is_bound),
            ("compose_containers", self.compose_containers),
        ):
            patcher = unittest.mock.patch.object(guard, name, replacement)
            patcher.start()
            case.addCleanup(patcher.stop)

        # The guard waits for a receiver that accepted a start to leave
        # the inactive state. The wait is shortened for the tests, so
        # that a receiver that never comes up is observed in a second
        # and not in five minutes.
        patcher = unittest.mock.patch.object(guard, "STARTUP_ATTEMPTS", 2)
        patcher.start()
        case.addCleanup(patcher.stop)
        patcher = unittest.mock.patch.object(guard, "STARTUP_INTERVAL_SECONDS", 0)
        patcher.start()
        case.addCleanup(patcher.stop)

    def systemctl(self, action: str, *arguments: str) -> tuple[int, str]:
        # The guard calls `systemctl <action> [options...] <unit>`, so the
        # unit is the *last* argument and the options come before it.
        unit = arguments[-1]
        self.actions.append((action, unit))
        if action == "stop":
            if unit in self.fail_stop:
                return 1, f"Failed to stop {unit}: simulated failure"
            if unit not in self.known_units:
                return 5, f"Failed to stop {unit}: Unit {unit} not loaded."
            if unit not in self.stubborn_units:
                self.active_units.discard(unit)
                self.starting_units.discard(unit)
                # The stop of a receiver stops its containers and frees
                # its listeners, exactly like the real `ExecStop` of the
                # lifecycle unit does.
                self.stop_receiver_effects(unit)
            return 0, ""
        if action == "start":
            if unit in self.fail_start:
                return 1, f"Failed to start {unit}: simulated failure"
            if unit not in self.known_units:
                return 5, f"Failed to start {unit}: Unit {unit} not loaded."
            if unit in self.dead_start_units:
                # The start is accepted, but the unit never comes up.
                return 0, ""
            self.active_units.add(unit)
            self.starting_units.discard(unit)
            self.start_receiver_effects(unit)
            return 0, ""
        return 0, ""

    def start_receiver_effects(self, unit: str) -> None:
        """Bind the listeners of a receiver and start its containers.

        The real lifecycle unit of the analytics path starts the Compose
        project, and the Compose project binds the listener of the
        ingestion path. The archive path binds its own listener.
        """
        for port in self.receivers.get(unit, []):
            self.bound_listeners[port] = f"fake:{unit}"
        if unit == "akvorado-stack.service":
            for service in list(self.containers):
                self.containers[service] = ("running", "healthy")

    def stop_receiver_effects(self, unit: str) -> None:
        """Free the listeners of a receiver and stop its containers.

        A container that is in `surviving_containers` survives the stop
        of the unit. This is the scenario of control 4: the `systemctl
        stop` succeeds, the unit is inactive, and the container of the
        Compose project keeps running and keeps the published port.
        """
        for port in self.receivers.get(unit, []):
            self.bound_listeners.pop(port, None)
        if unit == "akvorado-stack.service":
            for service in list(self.containers):
                if service in self.surviving_containers:
                    continue
                self.containers[service] = ("exited", "")

    def unit_exists(self, unit: str) -> bool:
        return unit in self.known_units

    def unit_is_active(self, unit: str) -> bool:
        return unit in self.active_units

    def unit_is_starting(self, unit: str) -> bool:
        # A unit that has accepted the start and is on its way to becoming
        # active.
        return unit in self.starting_units

    def listener_is_bound(self, port: int) -> bool:
        return port in self.bound_listeners

    def compose_containers(self, compose_files, project) -> list[dict]:
        return [
            {
                "name": f"{project}-{service}-1",
                "service": service,
                "state": state,
                "health": health,
            }
            for service, (state, health) in sorted(self.containers.items())
        ]


class GuardTestCase(unittest.TestCase):
    """The common scaffolding of the guard tests."""

    # The receivers of the laboratory, with their ingestion listeners.
    ARCHIVE = "nfcapd-flow-archive.service"
    ANALYTICS = "akvorado-stack.service"

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.state_file = str(self.directory / "state" / "capacity-state.json")
        self.systemd = FakeSystemd()
        self.systemd.known_units = {
            self.ARCHIVE,
            self.ANALYTICS,
        }
        self.systemd.active_units = set(self.systemd.known_units)
        # The receivers and their ingestion listeners.
        self.systemd.receivers = {
            self.ARCHIVE: [9995],
            self.ANALYTICS: [2055],
        }
        # The managed Compose project, with eight healthy services.
        self.systemd.containers = {
            service: ("running", "healthy")
            for service in (
                "akvorado-console",
                "akvorado-inlet",
                "akvorado-orchestrator",
                "akvorado-outlet",
                "clickhouse",
                "kafka",
                "redis",
                "traefik",
            )
        }
        # The listeners of the two receivers are bound.
        self.systemd.bound_listeners = {
            9995: "fake:nfcapd",
            2055: "fake:docker-proxy",
        }

    def receiver_arguments(self) -> list[str]:
        """The arguments that declare the receivers to the guard."""
        arguments = []
        for unit, ports in self.systemd.receivers.items():
            arguments.append("--receiver")
            arguments.append(":".join([unit, *[str(port) for port in ports]]))
        arguments.extend(["--compose-project", "akvorado"])
        arguments.extend(["--compose-owner", self.ANALYTICS])
        return arguments

    def run_guard(self, *extra: str, mount: str | None = None) -> int:
        """Run the guard with the given extra arguments.

        The default mount point is the root filesystem, which is always a
        mount point. The thresholds are the ones that the tests drive
        with the `--suspend-percent` and the `--minimum-free-bytes`
        arguments, so the tests never depend on how full the disk that
        the tests run on happens to be.

        The receivers are declared on every run, because the probe is
        what makes the difference between a receiver that accepts flow
        data and a receiver that only *looks* like it does.
        """
        arguments = [
            "--mount-point",
            mount if mount is not None else "/",
            "--warning-percent",
            "100",
            "--critical-percent",
            "100",
            "--suspend-percent",
            "100",
            "--minimum-free-bytes",
            "1",
            "--state-file",
            self.state_file,
        ]
        arguments.extend(self.receiver_arguments())
        arguments.extend(extra)
        return guard.main(arguments)

    def state(self) -> dict:
        """Read the state file that the guard wrote."""
        with open(self.state_file, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def receiver_state(self, unit: str) -> str:
        """Return the state that the guard recorded for one receiver."""
        for observation in self.state().get("receivers", []):
            if observation["unit"] == unit:
                return observation["state"]
        raise AssertionError(f"the guard recorded no state for {unit}")

    def suspend_arguments(self) -> list[str]:
        """The arguments that declare **every** receiver to be suspended.

        The contract of the guard is two-sided: a suspension is only
        recorded when **no** receiver accepts flow data any more. A test
        that suspends one receiver and leaves the other one running
        therefore never observes a suspension, and that is the correct
        behaviour of the guard.
        """
        arguments = []
        for unit in self.systemd.receivers:
            arguments.extend(["--suspend-unit", unit])
        return arguments


class GuardThresholds(GuardTestCase):
    """The thresholds of the guard and the decisions that they produce."""

    def test_the_warning_threshold_only_warns(self) -> None:
        """At the warning threshold the guard warns and changes nothing."""
        self.systemd.install(self)
        # The threshold is set below the current utilization, so the
        # warning is crossed, and the suspension is set above it.
        self.assertEqual(self.run_guard("--warning-percent", "0"), 0)
        self.assertEqual(self.systemd.actions, [])
        self.assertEqual(self.state()["decision"], "warning")

    def test_the_critical_threshold_only_warns(self) -> None:
        """At the critical threshold the guard reports and stops nothing."""
        self.systemd.install(self)
        self.assertEqual(
            self.run_guard("--warning-percent", "0", "--critical-percent", "0"),
            0,
        )
        self.assertEqual(self.systemd.actions, [])
        self.assertEqual(self.state()["decision"], "critical")

    def test_the_suspension_threshold_stops_the_receivers(self) -> None:
        """At the suspension threshold the guard stops both receivers."""
        self.systemd.install(self)
        self.assertEqual(
            self.run_guard("--warning-percent", "0", "--critical-percent", "0",
                           "--suspend-percent", "0",
                           *self.suspend_arguments()),
            0,
        )
        self.assertIn(("stop", "nfcapd-flow-archive.service"), self.systemd.actions)
        self.assertIn(("stop", "akvorado-stack.service"), self.systemd.actions)
        self.assertEqual(self.state()["achieved"], "suspend")
        # The suspension is only recorded when no receiver accepts flow
        # data any more.
        self.assertEqual(self.receiver_state(self.ARCHIVE), "suspended")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "suspended")
        self.assertEqual(self.systemd.bound_listeners, {})

    def test_the_minimum_free_space_suspends_the_ingestion(self) -> None:
        """The independent free-space guard suspends the ingestion."""
        self.systemd.install(self)
        self.assertEqual(
            self.run_guard("--minimum-free-bytes", "999999999999999999",
                           *self.suspend_arguments()),
            0,
        )
        self.assertIn(("stop", "nfcapd-flow-archive.service"), self.systemd.actions)
        self.assertEqual(self.state()["achieved"], "suspend")


class GuardMissingMount(GuardTestCase):
    """The behaviour of the guard when the data filesystem is absent."""

    def test_a_missing_mount_suspends_and_reports_a_critical(self) -> None:
        """A path that is not a mount point is a visible failure."""
        self.systemd.install(self)
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            3,
        )
        self.assertIn(("stop", "nfcapd-flow-archive.service"), self.systemd.actions)
        self.assertEqual(self.state()["decision"], "missing-mount")
        self.assertEqual(self.state()["achieved"], "suspend")

    def test_a_missing_mount_does_not_record_a_suspension_it_failed_to_achieve(self) -> None:
        """A failed stop is not recorded as a suspension."""
        self.systemd.fail_stop.add("nfcapd-flow-archive.service")
        self.systemd.install(self)
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")


class GuardFailedOperations(GuardTestCase):
    """The behaviour of the guard when an operation fails.

    These are the tests that cover the defect that ACT-NETFLOW-LAB-02
    shipped: the guard recorded a suspension that it had not carried out,
    and the next run therefore never retried it.
    """

    def test_a_failed_stop_is_not_recorded_as_a_suspension(self) -> None:
        """The guard does not commit a suspension it could not perform."""
        self.systemd.fail_stop.add("akvorado-stack.service")
        self.systemd.install(self)
        self.assertEqual(
            self.run_guard("--warning-percent", "0", "--critical-percent", "0",
                           "--suspend-percent", "0",
                           *self.suspend_arguments()),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertIn("akvorado-stack.service", self.state()["failed_units"])

    def test_the_next_run_retries_the_failed_stop(self) -> None:
        """A failed stop is retried on the next run.

        This is the core of the defect: the guard used to write the
        `suspend` state even when the stop had failed, so the second run
        saw the same decision and did nothing at all.
        """
        self.systemd.fail_stop.add("akvorado-stack.service")
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0",
                     *self.suspend_arguments())
        self.assertEqual(self.run_guard(*arguments), 4)
        first = len([a for a in self.systemd.actions if a[0] == "stop"])

        # The failure is repaired, and the guard runs again.
        self.systemd.fail_stop.clear()
        self.assertEqual(self.run_guard(*arguments), 0)
        second = len([a for a in self.systemd.actions if a[0] == "stop"])
        self.assertGreater(second, first)
        self.assertEqual(self.state()["achieved"], "suspend")

    def test_a_unit_that_does_not_exist_is_not_a_suspension(self) -> None:
        """A receiver that is not loaded cannot be suspended.

        This is the exact defect of ACT-NETFLOW-LAB-02: the guard named
        `akvorado-stack.service`, the unit did not exist, and the guard
        recorded the suspension anyway.
        """
        self.systemd.known_units.discard("akvorado-stack.service")
        self.systemd.install(self)
        self.assertEqual(
            self.run_guard("--warning-percent", "0", "--critical-percent", "0",
                           "--suspend-percent", "0",
                           *self.suspend_arguments()),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertIn("akvorado-stack.service", self.state()["failed_units"])

    def test_a_stop_that_leaves_the_unit_active_is_a_failure(self) -> None:
        """A stop that does not take effect is not a suspension."""
        self.systemd.stubborn_units.add("akvorado-stack.service")
        self.systemd.install(self)
        self.assertEqual(
            self.run_guard("--warning-percent", "0", "--critical-percent", "0",
                           "--suspend-percent", "0",
                           *self.suspend_arguments()),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")

    def test_a_failed_restart_keeps_the_suspension(self) -> None:
        """A receiver that cannot be released stays suspended."""
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0",
                     *self.suspend_arguments())
        # The suspension is achieved.
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertEqual(self.state()["achieved"], "suspend")

        # The filesystem recovers, but the release fails. The recovery
        # threshold comes *after* the arguments, so that it is the one
        # that the guard uses.
        self.systemd.fail_start.add("akvorado-stack.service")
        self.assertEqual(self.run_guard(*arguments, "--suspend-percent", "100"), 4)
        self.assertEqual(self.state()["achieved"], "suspend")


class GuardRecovery(GuardTestCase):
    """The release of the receivers when the filesystem recovers."""

    def test_the_receivers_are_released_when_the_filesystem_recovers(self) -> None:
        """A suspension that was achieved is undone when the disk recovers."""
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0",
                     *self.suspend_arguments())
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertEqual(self.state()["achieved"], "suspend")

        # The filesystem recovers: the suspension threshold is no longer
        # crossed. The recovery threshold comes *after* the arguments, so
        # that it is the one that the guard uses.
        self.assertEqual(self.run_guard(*arguments, "--suspend-percent", "100"), 0)
        self.assertIn(("start", "nfcapd-flow-archive.service"), self.systemd.actions)
        self.assertIn(("start", "akvorado-stack.service"), self.systemd.actions)
        # The achieved state names the *healthy* receivers, and not the
        # bare "ok" of the guard of ACT-NETFLOW-LAB-03: the guard
        # distinguishes a healthy receiver from a degraded one.
        self.assertEqual(self.state()["achieved"], "healthy")

    def test_a_repeated_suspension_does_not_stop_the_receivers_again(self) -> None:
        """A repeated run in the same state is quiet."""
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0",
                     *self.suspend_arguments())
        self.assertEqual(self.run_guard(*arguments), 0)
        stops = len([a for a in self.systemd.actions if a[0] == "stop"])
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertEqual(len([a for a in self.systemd.actions if a[0] == "stop"]), stops)


class GuardStateLocation(GuardTestCase):
    """The location and the identity of the state of the guard."""

    def test_the_state_file_lives_outside_the_monitored_mount(self) -> None:
        """The state of the guard is not stored on the data filesystem.

        A state file on the data disk is lost exactly when it is needed
        most: when the filesystem is missing or full.
        """
        defaults = (
            ROOT / "roles" / "flow_collector_observability" / "defaults" / "main.yml"
        ).read_text(encoding="utf-8")
        declaration = [
            line
            for line in defaults.splitlines()
            if "capacity_state_file" in line and ":" in line
        ][-1]
        self.assertNotIn("/srv/flow-data", declaration)
        self.assertIn("/var/lib", declaration)

    def test_the_guard_verifies_the_identity_of_the_mount(self) -> None:
        """The guard refuses a filesystem that is not the declared one."""
        self.systemd.install(self)
        original = guard.filesystem_uuid
        try:
            guard.filesystem_uuid = lambda path: "aaaaaaaa-1111-2222-3333-444444444444"
            self.assertEqual(
                self.run_guard("--expected-filesystem-uuid",
                               "bbbbbbbb-1111-2222-3333-444444444444",
                               *self.suspend_arguments()),
                3,
            )
        finally:
            guard.filesystem_uuid = original


class GuardLock(GuardTestCase):
    """The lock of the guard against overlapping runs."""

    def test_a_run_that_finds_the_lock_taken_does_nothing(self) -> None:
        """Two overlapping runs must not fight over the state file.

        The guard is started by a timer *and* it can be started by hand.
        Two overlapping runs write the same temporary file, and the
        loser of the race fails when it renames the file that the winner
        has already renamed.
        """
        self.systemd.install(self)
        handle = guard.acquire_lock(self.state_file)
        self.assertIsNotNone(handle)
        self.addCleanup(handle.close)

        # The lock is taken, so this run does nothing at all.
        self.assertEqual(self.run_guard(*self.suspend_arguments()), 5)
        self.assertEqual(self.systemd.actions, [])


    def test_a_receiver_that_escapes_the_suspension_is_stopped_again(self) -> None:
        """A recorded suspension is verified on every run.

        A receiver that comes back on its own — the archive path
        restarts itself on a failure, and Docker restarts the containers
        of the stack — escapes a suspension that the guard recorded
        earlier. The guard therefore reads the state of every receiver on
        every run.
        """
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0",
                     *self.suspend_arguments())
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertEqual(self.state()["achieved"], "suspend")
        stops = len([a for a in self.systemd.actions if a[0] == "stop"])

        # The receiver comes back on its own.
        self.systemd.active_units.add("nfcapd-flow-archive.service")
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertGreater(len([a for a in self.systemd.actions if a[0] == "stop"]), stops)
        self.assertNotIn("nfcapd-flow-archive.service", self.systemd.active_units)

    def test_a_receiver_that_is_starting_counts_as_released(self) -> None:
        """A unit that is activating has accepted the start.

        The start-up of the analytics path waits for the health checks
        of its containers, and it therefore takes a long time. A unit
        that is *activating* has already accepted the start and finishes
        on its own, so the guard must not report a failure.
        """
        self.systemd.install(self)
        self.systemd.starting_units.add("akvorado-stack.service")
        self.systemd.active_units.discard("akvorado-stack.service")
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0",
                     *self.suspend_arguments())
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertEqual(self.state()["achieved"], "suspend")

        # The filesystem recovers, and the unit is still starting.
        self.assertEqual(self.run_guard(*arguments, "--suspend-percent", "100"), 0)
        # The achieved state names the *healthy* receivers, and not the
        # bare "ok" of the guard of ACT-NETFLOW-LAB-03: the guard
        # distinguishes a healthy receiver from a degraded one.
        self.assertEqual(self.state()["achieved"], "healthy")


class GuardFalsification(GuardTestCase):
    """The falsification controls of ACT-NETFLOW-LAB-04.

    Every control here is a scenario that the guard of ACT-NETFLOW-LAB-03
    got wrong, or that it could not even see. They are executed against
    the **fake** systemd, the fake Compose project and the fake
    listeners, so that the destructive ones never touch the real
    collector.
    """

    def test_control_1_the_unit_is_active_but_every_container_is_stopped(self) -> None:
        """Control 1: the unit is active, but no container runs.

        This is the state that the analytics path reaches when the
        Compose project was stopped by hand and the unit was left
        behind. The guard of ACT-NETFLOW-LAB-03 saw `active (exited)`
        and recorded `ok`. The guard of this ACT sees that no container
        of the project runs, and it reports the receiver as `degraded`.
        """
        self.systemd.install(self)
        for service in self.systemd.containers:
            self.systemd.containers[service] = ("exited", "")
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        self.assertNotEqual(self.state()["achieved"], "healthy")

    def test_control_2_a_required_container_exits_after_the_start(self) -> None:
        """Control 2: one required container exits after the start.

        The unit stays `active (exited)`, and the listener of the
        ingestion path disappears with the container. The guard has to
        see the missing container and the missing listener.
        """
        self.systemd.install(self)
        # The baseline is healthy.
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.state()["achieved"], "healthy")

        # The inlet container dies. The listener goes with it, because
        # the container owned the published port.
        self.systemd.containers["akvorado-inlet"] = ("exited", "")
        self.systemd.bound_listeners.pop(2055, None)
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        self.assertNotEqual(self.state()["achieved"], "healthy")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("akvorado-akvorado-inlet-1", analytics["containers_stopped"])

    def test_control_3_the_startup_remains_activating_and_then_fails(self) -> None:
        """Control 3: the start stays `activating` and then fails.

        The unit accepts the start, it never becomes active, and the
        guard has to report that the recovery **failed** instead of
        reporting a healthy receiver.
        """
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0", *self.suspend_arguments())
        # The suspension is achieved.
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertEqual(self.state()["achieved"], "suspend")

        # The filesystem recovers, but the unit never comes up.
        self.systemd.dead_start_units.add(self.ANALYTICS)
        self.assertEqual(self.run_guard(*arguments, "--suspend-percent", "100"), 4)
        # The achieved state stays at the suspension: the receivers were
        # never released.
        self.assertEqual(self.state()["achieved"], "suspend")
        self.assertIn(self.ANALYTICS, self.state()["failed_units"])

    def test_control_4_the_stop_succeeds_but_a_container_stays_running(self) -> None:
        """Control 4: the stop succeeds, but a container remains running.

        This is the scenario that ACT-NETFLOW-LAB-04 observed on the live
        collector with the four containers of the Compose project. The
        `systemctl stop` returns the status 0, and the ingestion is
        nevertheless still running. The suspension must **not** be
        recorded.
        """
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0", *self.suspend_arguments())
        # The stop of the analytics unit succeeds, but four containers of
        # the Compose project survive it.
        self.systemd.surviving_containers = {
            "akvorado-console",
            "akvorado-inlet",
            "akvorado-orchestrator",
            "akvorado-outlet",
        }
        self.assertEqual(self.run_guard(*arguments), 4)
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertIn(self.ANALYTICS, self.state()["failed_units"])
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")

    def test_control_5_an_unexpected_failure_while_the_achieved_state_is_ok(self) -> None:
        """Control 5: a receiver fails while the achieved state is `ok`.

        This is the exact defect that ACT-NETFLOW-LAB-04 found on the
        live collector: the guard recorded `ok`, the exit status was 0,
        and the laboratory accepted no flow data at all. The guard has
        to notice the failure and recover the receiver.
        """
        self.systemd.install(self)
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.state()["achieved"], "healthy")

        # The analytics path dies completely: the unit is inactive, the
        # containers are gone and the listener is gone.
        self.systemd.active_units.discard(self.ANALYTICS)
        self.systemd.starting_units.discard(self.ANALYTICS)
        for service in self.systemd.containers:
            self.systemd.containers[service] = ("exited", "")
        self.systemd.bound_listeners.pop(2055, None)

        # The guard notices the failure and recovers the receiver.
        self.assertEqual(self.run_guard(), 0)
        self.assertIn(("start", self.ANALYTICS), self.systemd.actions)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "healthy")
        self.assertEqual(self.state()["achieved"], "healthy")

    def test_control_6_the_guard_fails_with_the_exit_status_2(self) -> None:
        """Control 6: the guard fails with the exit status 2.

        The status 2 is the status of `argparse` when it refuses the
        arguments. ACT-NETFLOW-LAB-02 shipped exactly that failure, and
        the deployment masked it with `failed_when: false`.
        """
        with self.assertRaises(SystemExit) as raised:
            guard.main(
                [
                    "--mount-point",
                    "/",
                    "--warning-percent",
                    "70",
                    "--critical-percent",
                    "80",
                    "--suspend-percent",
                    "85",
                    "--minimum-free-bytes",
                    "1",
                    "--state-file",
                    self.state_file,
                    "SuccessExitStatus=0 3",
                ]
            )
        self.assertEqual(raised.exception.code, 2)
        # The guard wrote no state, because it never started.
        self.assertFalse(os.path.exists(self.state_file))

    def test_control_7_the_filesystem_uuid_differs_at_the_start(self) -> None:
        """Control 7: the filesystem carries another UUID.

        The guard refuses the filesystem that it was not told to expect,
        and it suspends the receivers.
        """
        self.systemd.install(self)
        original = guard.filesystem_uuid
        try:
            guard.filesystem_uuid = lambda path: "aaaaaaaa-1111-2222-3333-444444444444"
            self.assertEqual(
                self.run_guard("--expected-filesystem-uuid",
                               "bbbbbbbb-1111-2222-3333-444444444444",
                               *self.suspend_arguments()),
                3,
            )
        finally:
            guard.filesystem_uuid = original
        self.assertEqual(self.state()["decision"], "missing-mount")
        self.assertEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.systemd.bound_listeners, {})

    def test_control_8_repeated_cycles_do_not_drift(self) -> None:
        """Control 8: repeated suspend and recover cycles do not drift.

        The state file is the memory of the guard. A cycle that leaves a
        residue in it makes the next cycle behave differently, and the
        guard would stop converging.
        """
        self.systemd.install(self)
        suspend = ("--warning-percent", "0", "--critical-percent", "0",
                   "--suspend-percent", "0", *self.suspend_arguments())
        recover = (*suspend, "--suspend-percent", "100")

        states = []
        for _ in range(4):
            self.assertEqual(self.run_guard(*suspend), 0)
            self.assertEqual(self.state()["achieved"], "suspend")
            self.assertEqual(self.run_guard(*recover), 0)
            self.assertEqual(self.state()["achieved"], "healthy")
            states.append(
                (
                    self.state()["decision"],
                    self.state()["achieved"],
                    tuple(
                        sorted(
                            (o["unit"], o["state"])
                            for o in self.state()["receivers"]
                        )
                    ),
                )
            )
        # Every cycle ended in exactly the same state.
        self.assertEqual(len(set(states)), 1)


class GuardListenerProbe(GuardTestCase):
    """The reading of the ingestion listeners of the receivers."""

    def test_the_listener_is_read_with_the_process_owner(self) -> None:
        """`ss` has to be called with `-p`, or the owner is invisible.

        Without `-p`, `ss` prints the socket without its owner, and the
        check that looks for the owner reports every bound socket as
        unbound. The guard would then report a healthy receiver as
        `degraded` on every run. The first deployment of
        ACT-NETFLOW-LAB-04 did exactly that on the live collector.
        """
        import unittest.mock

        recorded = {}

        def fake_run(command, **kwargs):
            recorded["command"] = command
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=(
                    "State  Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
                    'UNCONN 0      0            0.0.0.0:9995      0.0.0.0:*  '
                    'users:(("nfcapd",pid=855478,fd=3))\n'
                ),
                stderr="",
            )

        with unittest.mock.patch.object(subprocess, "run", fake_run):
            self.assertTrue(guard.listener_is_bound(9995))
        # The owner of the socket is only printed when `ss` runs with the
        # `-p` option. The option is combined with the other ones, so the
        # check looks for the combined form and for the separate one.
        command = recorded["command"]
        options = [option for option in command if option.startswith("-")]
        self.assertTrue(
            "-p" in options
            or any("p" in option[1:] for option in options if option != "--numeric"),
            f"the listener is read without the process owner: {command}",
        )

    def test_a_socket_without_an_owner_is_not_bound(self) -> None:
        """A socket that no process owns does not accept datagrams."""
        import unittest.mock

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=(
                    "State  Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
                    "UNCONN 0      0            0.0.0.0:9995      0.0.0.0:*\n"
                ),
                stderr="",
            )

        with unittest.mock.patch.object(subprocess, "run", fake_run):
            self.assertFalse(guard.listener_is_bound(9995))

    def test_an_empty_socket_list_is_not_bound(self) -> None:
        """A port that no socket carries is not bound."""
        import unittest.mock

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess(
                command,
                0,
                stdout="State  Recv-Q Send-Q Local Address:Port Peer Address:Port\n",
                stderr="",
            )

        with unittest.mock.patch.object(subprocess, "run", fake_run):
            self.assertFalse(guard.listener_is_bound(9995))


class GuardLifecycleContract(GuardTestCase):
    """The contract of the lifecycle unit of the analytics path.

    The `ExecStop` of the unit has to **remove** the containers of the
    Compose project, and it must not only stop them. A stop that leaves
    the containers on the host lets the next start bring the
    dependencies of the project back, and an interruption of that start
    leaves them running behind a stopped unit.
    """

    def test_the_stop_of_the_analytics_path_removes_the_containers(self) -> None:
        """The `ExecStop` of the lifecycle unit removes the project."""
        template = (
            ROOT
            / "roles"
            / "flow_collector_lifecycle"
            / "templates"
            / "akvorado-stack.service.j2"
        ).read_text(encoding="utf-8")
        stop_lines = [
            line
            for line in template.splitlines()
            if "compose" in line or "ExecStop" in line or "down" in line
        ]
        stop_command = " ".join(stop_lines)
        self.assertIn("ExecStop", stop_command)
        self.assertIn("down", stop_command)
        # The volumes of the project carry the data of the laboratory and
        # have to survive the suspension.
        self.assertNotIn("--volumes", stop_command)

    def test_the_cleanup_runs_again_after_the_stop(self) -> None:
        """The cleanup runs after the stop of the unit.

        The `ExecStop` races with an `ExecStart` that is still in
        flight, and the race is not won by the stop. The `ExecStopPost`
        runs after the unit has been stopped, and it therefore removes
        whatever the interrupted start left behind.
        """
        template = (
            ROOT
            / "roles"
            / "flow_collector_lifecycle"
            / "templates"
            / "akvorado-stack.service.j2"
        ).read_text(encoding="utf-8")
        self.assertIn("ExecStopPost=", template)
        # The `ExecStopPost` has to remove the project as well.
        after = template.split("ExecStopPost=")[1]
        self.assertIn("down", after)
        self.assertNotIn("--volumes", after)

    def test_the_guard_does_not_trust_a_stop_that_leaves_a_container(self) -> None:
        """A container that survives the stop keeps the suspension unrecorded.

        This is the scenario that ACT-NETFLOW-LAB-04 observed on the live
        collector: the `systemctl stop` returned the status 0, four
        containers of the project were still running, and the guard
        refused to record a suspension that it had not achieved.
        """
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0", *self.suspend_arguments())
        self.systemd.surviving_containers = {"kafka", "clickhouse", "traefik", "redis"}
        self.assertEqual(self.run_guard(*arguments), 4)
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertIn(self.ANALYTICS, self.state()["failed_units"])


if __name__ == "__main__":
    unittest.main()