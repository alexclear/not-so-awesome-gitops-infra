#!/usr/bin/env python3
"""Contract tests for the capacity guard of the NetFlow laboratory.

The guard is the last line of defence of the data filesystem, and it is
the component that ACT-NETFLOW-LAB-02 shipped broken. These tests
exercise the guard against a **fake** `systemctl`, so that the scenarios
that the review demands -- 70 %, 80 %, 85 %, a missing mount, a failed
stop, a failed restart and a recovery -- are executed without touching
the real disk and without stopping the real receivers.

The guard is imported as a module, so the tests drive its `main()`
directly and read the state file that it writes.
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

    def install(self, case) -> None:
        """Route the systemd calls of the guard into this fake."""
        import unittest.mock

        for name, replacement in (
            ("systemctl", self.systemctl),
            ("unit_exists", self.unit_exists),
            ("unit_is_active", self.unit_is_active),
            ("unit_is_starting", self.unit_is_starting),
        ):
            patcher = unittest.mock.patch.object(guard, name, replacement)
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
            return 0, ""
        if action == "start":
            if unit in self.fail_start:
                return 1, f"Failed to start {unit}: simulated failure"
            if unit not in self.known_units:
                return 5, f"Failed to start {unit}: Unit {unit} not loaded."
            self.active_units.add(unit)
            return 0, ""
        return 0, ""

    def unit_exists(self, unit: str) -> bool:
        return unit in self.known_units

    def unit_is_active(self, unit: str) -> bool:
        return unit in self.active_units

    def unit_is_starting(self, unit: str) -> bool:
        # A unit that has accepted the start and is on its way to becoming
        # active.
        return unit in self.starting_units


class GuardTestCase(unittest.TestCase):
    """The common scaffolding of the guard tests."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.state_file = str(self.directory / "state" / "capacity-state.json")
        self.systemd = FakeSystemd()
        self.systemd.known_units = {
            "nfcapd-flow-archive.service",
            "akvorado-stack.service",
        }
        self.systemd.active_units = set(self.systemd.known_units)

    def run_guard(self, *extra: str, mount: str | None = None) -> int:
        """Run the guard with the given extra arguments.

        The default mount point is the root filesystem, which is always a
        mount point. The thresholds are the ones that the tests drive
        with the `--suspend-percent` and the `--minimum-free-bytes`
        arguments, so the tests never depend on how full the disk that
        the tests run on happens to be.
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
        arguments.extend(extra)
        return guard.main(arguments)

    def state(self) -> dict:
        """Read the state file that the guard wrote."""
        with open(self.state_file, "r", encoding="utf-8") as handle:
            return json.load(handle)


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
                           "--suspend-unit", "nfcapd-flow-archive.service",
                           "--suspend-unit", "akvorado-stack.service"),
            0,
        )
        self.assertIn(("stop", "nfcapd-flow-archive.service"), self.systemd.actions)
        self.assertIn(("stop", "akvorado-stack.service"), self.systemd.actions)
        self.assertEqual(self.state()["achieved"], "suspend")

    def test_the_minimum_free_space_suspends_the_ingestion(self) -> None:
        """The independent free-space guard suspends the ingestion."""
        self.systemd.install(self)
        self.assertEqual(
            self.run_guard("--minimum-free-bytes", "999999999999999999",
                           "--suspend-unit", "nfcapd-flow-archive.service"),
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
            self.run_guard("--suspend-unit", "nfcapd-flow-archive.service",
                           mount=absent),
            3,
        )
        self.assertIn(("stop", "nfcapd-flow-archive.service"), self.systemd.actions)
        self.assertEqual(self.state()["decision"], "missing-mount")

    def test_a_missing_mount_does_not_record_a_suspension_it_failed_to_achieve(self) -> None:
        """A failed stop is not recorded as a suspension."""
        self.systemd.fail_stop.add("nfcapd-flow-archive.service")
        self.systemd.install(self)
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard("--suspend-unit", "nfcapd-flow-archive.service",
                           mount=absent),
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
                           "--suspend-unit", "nfcapd-flow-archive.service",
                           "--suspend-unit", "akvorado-stack.service"),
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
                     "--suspend-unit", "nfcapd-flow-archive.service",
                     "--suspend-unit", "akvorado-stack.service")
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
                           "--suspend-unit", "nfcapd-flow-archive.service",
                           "--suspend-unit", "akvorado-stack.service"),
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
                           "--suspend-unit", "akvorado-stack.service"),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")

    def test_a_failed_restart_keeps_the_suspension(self) -> None:
        """A receiver that cannot be released stays suspended."""
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0",
                     "--suspend-unit", "akvorado-stack.service")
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
                     "--suspend-unit", "nfcapd-flow-archive.service",
                     "--suspend-unit", "akvorado-stack.service")
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertEqual(self.state()["achieved"], "suspend")

        # The filesystem recovers: the suspension threshold is no longer
        # crossed. The recovery threshold comes *after* the arguments, so
        # that it is the one that the guard uses.
        self.assertEqual(self.run_guard(*arguments, "--suspend-percent", "100"), 0)
        self.assertIn(("start", "nfcapd-flow-archive.service"), self.systemd.actions)
        self.assertIn(("start", "akvorado-stack.service"), self.systemd.actions)
        self.assertEqual(self.state()["achieved"], "ok")

    def test_a_repeated_suspension_does_not_stop_the_receivers_again(self) -> None:
        """A repeated run in the same state is quiet."""
        self.systemd.install(self)
        arguments = ("--warning-percent", "0", "--critical-percent", "0",
                     "--suspend-percent", "0",
                     "--suspend-unit", "nfcapd-flow-archive.service")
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
                               "--suspend-unit", "nfcapd-flow-archive.service"),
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
        self.assertEqual(self.run_guard("--suspend-unit", "nfcapd-flow-archive.service"), 5)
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
                     "--suspend-unit", "nfcapd-flow-archive.service")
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
                     "--suspend-unit", "akvorado-stack.service")
        self.assertEqual(self.run_guard(*arguments), 0)
        self.assertEqual(self.state()["achieved"], "suspend")

        # The filesystem recovers, and the unit is still starting.
        self.assertEqual(self.run_guard(*arguments, "--suspend-percent", "100"), 0)
        self.assertEqual(self.state()["achieved"], "ok")


if __name__ == "__main__":
    unittest.main()
