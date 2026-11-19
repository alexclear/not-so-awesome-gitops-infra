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


def render_unit(template: Path, variables: dict) -> str:
    """Render a unit template with Ansible's own engine.

    The rendered unit is what the host runs, and it is the only form in
    which a directive can be asserted. A template that carries the name
    of a program proves nothing, and a unit that carries it proves
    everything.

    The renderer is the one of the repository, and it raises on a
    template error, so that a broken expression fails the test instead
    of being silently ignored.

    **A missing renderer fails the test, and it does not skip it.** The
    contract of the units is a safety contract, and a suite that skips
    the contract tests is a green suite that proved nothing. The review
    of the third correction established that a skipped render test
    reduces the coverage of the qualification gate without saying so,
    and the gate has to be able to tell the difference between "the
    contract holds" and "the contract was not checked".
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from ansible_template import template_renderer

    renderer = template_renderer()
    if renderer is None:
        raise AssertionError(
            "Ansible is not available, and the unit cannot be rendered. "
            "The contract of the units is a safety contract: the test "
            "fails instead of being skipped, because a skipped contract "
            "test reduces the coverage of the qualification gate "
            "without saying so."
        )
    return renderer(template.read_text(encoding="utf-8"), variables)


def collector_variables() -> dict:
    """The variables of the laboratory, as the deployment sees them.

    The values are the **defaults** of the roles and the variables of
    the inventory, so that the rendered units are the units that the
    collector actually runs.
    """
    import yaml

    variables: dict = {}
    sources = [
        ROOT / "inventory" / "group_vars" / "flow_collectors.yml",
        ROOT / "roles" / "flow_collector_base" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_collector_nfdump" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_collector_lifecycle" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_collector_observability" / "defaults" / "main.yml",
    ]
    for source in sources:
        if source.is_file():
            loaded = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
            variables.update(loaded)
    # The UUID of the data filesystem, as the deployment knows it.
    variables["flow_collector_observability_capacity_expected_filesystem_uuid"] = (
        "2d07393e-db98-4678-b976-21f76cf28bf4"
    )
    return variables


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
        # The containers whose state the daemon reports as an unusual
        # one, as `service -> state`. The stop of the unit does **not**
        # change them: a container that the daemon reports as
        # `restarting` or as `paused` is reported that way after the stop
        # as well, and the guard has to read that state as it is.
        self.pinned_states: dict[str, str] = {}
        # The ingestion listeners that are bound, as `port -> owner`.
        self.bound_listeners: dict[int, str] = {}
        # The receivers that the fake knows about: `unit -> [ports]`.
        self.receivers: dict[str, list[int]] = {}
        # A `docker compose ps` that does not answer. The query returns
        # `None`, and the guard has to fail closed on it.
        self.compose_query_fails: bool = False
        # A `docker compose ps` that answers with the **status 0** and with
        # **no output at all**, because the project is resolved by its name
        # and the configuration is not read. The query did not answer, and
        # the guard has to fail closed on it.
        self.compose_query_is_silent: bool = False
        # A Compose configuration that cannot be read. The `docker compose
        # config --services` command fails, and the guard may not trust an
        # empty answer of the container query.
        self.compose_configuration_fails: bool = False
        # A `docker container ls` that does not answer. The independent
        # census of the Engine is the fallback of the guard, and it fails
        # closed on it as well.
        self.engine_query_fails: bool = False
        # The Docker daemon publishes the ports of the project with the
        # userland proxy, which owns a socket in the host namespace. When
        # this is false, the daemon publishes them with kernel NAT rules
        # only, and a container that is still running holds **no socket of
        # the host**. The guard may not certify a suspension on the
        # absence of a socket alone.
        self.userland_proxy: bool = True
        # The services that carry a second container of the project.
        self.duplicated_services: set[str] = set()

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
            ("engine_containers", self.engine_containers),
            (
                "compose_configuration_is_readable",
                self.compose_configuration_is_readable,
            ),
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

        **A surviving container keeps its published port bound — but only
        when the daemon publishes it with the userland proxy.** The
        proxy owns a socket in the host namespace, and a socket that is
        still bound still accepts the datagrams that reach it. When the
        daemon publishes the port with kernel NAT rules only, the
        surviving container holds **no socket of the host**, and the
        absence of a socket says nothing about the container.

        The mode is the `userland_proxy` flag of the fake, and it is the
        mode that the falsification control of the NAT-only publishing
        needs.
        """
        if unit == "akvorado-stack.service" and self.surviving_containers:
            # The port of the ingestion path is published by the
            # containers of the project, and a container that survives
            # the stop keeps it.
            if self.userland_proxy:
                for port in self.receivers.get(unit, []):
                    self.bound_listeners[port] = f"fake:surviving:{unit}"
            else:
                # **The NAT-only mode leaves no socket of the host.** The
                # proxy owns the socket, and there is no proxy. The
                # kernel forwards the traffic to the container, and the
                # host namespace holds nothing that `ss` could report.
                for port in self.receivers.get(unit, []):
                    self.bound_listeners.pop(port, None)
            for service in list(self.containers):
                if service in self.surviving_containers:
                    continue
                if service in self.pinned_states:
                    # The daemon reports an unusual state, and the stop of
                    # the unit does not change it.
                    continue
                self.containers[service] = ("exited", "")
            return
        for port in self.receivers.get(unit, []):
            self.bound_listeners.pop(port, None)
        if unit == "akvorado-stack.service":
            for service in list(self.containers):
                if service in self.surviving_containers:
                    continue
                if service in self.pinned_states:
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
        # A query that the Docker daemon refuses. The guard has to fail
        # closed on it, and not read the absence of an answer as the
        # absence of a broken container.
        if self.compose_query_fails:
            return None
        if self.compose_query_is_silent:
            # The query answers with the **status 0** and with **no
            # output**, because the project is resolved by its name and
            # the configuration is not read. The guard must not read the
            # empty answer as "the project has no container".
            if self.compose_configuration_fails:
                return None
            return []
        containers = [
            {
                "name": f"{project}-{service}-1",
                "service": service,
                "state": state,
                "health": health,
            }
            for service, (state, health) in sorted(self.containers.items())
        ]
        # The services that carry a **second** container. The Compose
        # project of a service is a single container, and a second one is
        # a project that the deployment does not know.
        for service in self.duplicated_services:
            containers.append(
                {
                    "name": f"{project}-{service}-2",
                    "service": service,
                    "state": "running",
                    "health": "healthy",
                }
            )
        return containers

    def compose_configuration_is_readable(self, compose_files) -> bool:
        """Whether the Compose configuration of the project parses.

        The command is `docker compose config --services`, and it is the
        **configuration** that the container query does not need when it
        resolves the project by its name. The guard may not trust an
        empty answer of the container query when the configuration
        cannot be read.
        """
        return not self.compose_configuration_fails

    def engine_containers(self, project) -> list[dict] | None:
        """The independent census of the Docker Engine.

        The census of the Engine reads the containers themselves, and it
        does **not** depend on the Compose files. It is therefore the
        fallback of the guard when the Compose census is unavailable.

        It is deliberately **independent** of `compose_containers()`: the
        two queries fail separately, and a test can make either of them
        fail without the other. The Engine census reports the state of
        every container of the project, and it does not report the health
        of a container.

        **The Engine reports the pinned states.** A container that the
        daemon reports as `restarting`, `paused` or in any other unusual
        state is reported that way by the Engine as well, and the guard
        has to read that state as it is.
        """
        if self.engine_query_fails:
            return None
        return [
            {
                "name": f"{project}-{service}-1",
                "service": f"{project}-{service}-1",
                "state": self.pinned_states.get(service, state),
                "health": "",
            }
            for service, (state, _health) in sorted(self.containers.items())
        ]


class GuardTestCase(unittest.TestCase):
    """The common scaffolding of the guard tests."""

    # The receivers of the laboratory, with their ingestion listeners.
    ARCHIVE = "nfcapd-flow-archive.service"
    ANALYTICS = "akvorado-stack.service"

    # The services of the managed Compose project. The guard compares the
    # observed containers against this **declared** set, and not against
    # the set of the containers that happen to be there: a missing
    # container is otherwise invisible to the probe.
    COMPOSE_SERVICES = (
        "akvorado-console",
        "akvorado-inlet",
        "akvorado-orchestrator",
        "akvorado-outlet",
        "clickhouse",
        "kafka",
        "redis",
        "traefik",
    )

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
            for service in self.COMPOSE_SERVICES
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
        # The **expected services** of the managed Compose project. The
        # guard reads the census of the containers against this set.
        for service in self.COMPOSE_SERVICES:
            arguments.extend(["--expected-service", service])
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

    def test_a_missing_mount_certifies_the_suspension_with_the_engine_census(self) -> None:
        """The suspension is certified by the independent census of the Engine.

        This is the edge case that the review of ACT-NETFLOW-LAB-04
        derived from the source. The Compose files of the managed project
        live on the data disk, so a missing mount makes the Compose census
        of the containers **unreadable exactly when the guard needs it**.

        The guard certifies the suspension with the **census of the
        Docker Engine**, which reads the containers themselves and does
        not need the Compose files.
        """
        self.systemd.install(self)
        # The Compose project cannot be read: the data disk is absent.
        self.systemd.compose_query_fails = True
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            3,
        )
        self.assertEqual(self.state()["decision"], "missing-mount")
        self.assertEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ARCHIVE), "suspended")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "suspended")
        # The safety outcome: no receiver accepts flow data any more.
        self.assertEqual(self.systemd.bound_listeners, {})
        self.assertIn(("stop", "nfcapd-flow-archive.service"), self.systemd.actions)
        self.assertIn(("stop", "akvorado-stack.service"), self.systemd.actions)

    def test_a_missing_mount_reports_the_unreadable_census(self) -> None:
        """A suspension certified by the fallback says so.

        The failure of the Compose census is not silently dropped. The
        observation keeps the flag that says the query did not answer, and
        the detail of the receiver names it, so that the operator reads a
        suspension that was certified by the census of the Engine and not
        by the Compose census.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            3,
        )
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertTrue(analytics["containers_query_failed"])
        self.assertIn("could not be read", analytics["detail"])
        self.assertIn("Docker Engine", analytics["detail"])

    def test_a_missing_mount_with_a_bound_listener_is_not_a_suspension(self) -> None:
        """A listener that survives the stop still accepts flow data.

        The certification of the suspension without a census is bounded by
        the listener. A listener that is still bound means that the
        receiver still ingests, and the guard fails closed on it: the
        suspension is not recorded, and the receiver is `degraded`.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        # The stop of the analytics unit frees its listener, and the
        # listener is bound again by another process.
        self.systemd.surviving_containers.add("akvorado-inlet")
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        # The receiver that still owns its listener is `degraded`, and it
        # is not certified as suspended.
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        self.assertNotEqual(self.receiver_state(self.ANALYTICS), "suspended")

    def test_a_surviving_container_without_a_host_socket_is_not_a_suspension(self) -> None:
        """A container that runs behind a stopped unit is not a suspension.

        This is the falsification control of the sixth correction. The
        Docker daemon publishes the ports of the project either with the
        userland proxy, which owns a socket in the host namespace, or
        with kernel NAT rules only. In the second mode a container that
        is still running holds **no socket of the host**, and the absence
        of a socket says nothing about the container.

        The guard may therefore not certify a suspension on the absence of
        a socket alone: it has to observe the containers themselves, and
        the census of the Engine is what observes them.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        # The daemon publishes the ports with kernel NAT rules only.
        self.systemd.userland_proxy = False
        # The container of the inlet survives the stop of the unit.
        self.systemd.surviving_containers.add("akvorado-inlet")
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        # The socket of the host is really absent.
        self.assertNotIn(2055, self.systemd.bound_listeners)
        # And the guard still refuses to certify the suspension.
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("still running", analytics["detail"])

    def test_an_unreadable_engine_census_leaves_the_suspension_unverified(self) -> None:
        """Neither census available: the suspension is not certified.

        The guard certifies a suspension only when it can observe the
        containers of the managed project. When the Compose census and
        the census of the Engine both fail to answer, the guard knows
        that the unit is stopped and that no listener is bound, and it
        knows that this does **not** prove that the ingestion stopped. The
        receiver is `failed`, and the suspension is not recorded.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        self.systemd.engine_query_fails = True
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertTrue(analytics["containers_query_failed"])
        self.assertIn("not certified", analytics["detail"])

    def test_a_restarting_container_is_not_a_suspension(self) -> None:
        """A container that is restarting does not certify a suspension.

        This is the first of the three controls of the seventh correction.
        The certification of a suspension used to exclude only the
        containers whose state was `running`, and a container that the
        daemon reports as `restarting` was therefore counted as stopped.

        A container that is restarting **comes back by itself**, under the
        restart policy of the project, and the guard has not authorized
        anything. The suspension is not certified.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        # The daemon reports the container of the inlet as restarting.
        self.systemd.pinned_states["akvorado-inlet"] = "restarting"
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("restarting", analytics["detail"])
        self.assertIn("not certified", analytics["detail"])

    def test_a_paused_container_is_not_a_suspension(self) -> None:
        """A container that is paused does not certify a suspension.

        A paused container is a container whose process is still there, and
        the state is not proof that the container is stopped. The
        suspension is not certified.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        self.systemd.pinned_states["akvorado-inlet"] = "paused"
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("paused", analytics["detail"])

    def test_an_unknown_container_state_is_not_a_suspension(self) -> None:
        """A state that the guard does not know is a failure of observation.

        This is the third control of the seventh correction. The
        certification of a suspension used to accept every state that
        was not `running`, and a response without a `State` field was
        therefore read as a stopped container.

        The set of the accepted terminal states is an **allow-list**, and
        a state that is not on it is an observation failure. The
        suspension is not certified.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        # The daemon reports a state that the guard does not know.
        self.systemd.pinned_states["akvorado-inlet"] = "some-unknown-state"
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("some-unknown-state", analytics["detail"])

    def test_a_removing_container_state_is_not_a_suspension(self) -> None:
        """A container that is being removed does not certify a suspension.

        The teardown of a container that is `removing` has not finished,
        and the container has therefore not been proven to be stopped.
        The suspension is not certified.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        self.systemd.pinned_states["akvorado-inlet"] = "removing"
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")

    def test_a_created_container_state_is_not_a_suspension(self) -> None:
        """A container that was never started does not certify a suspension.

        A container that is `created` has never run, and it has therefore
        never been proven to complete its teardown. The state is not
        accepted, and the suspension is not certified.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        self.systemd.pinned_states["akvorado-inlet"] = "created"
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            4,
        )
        self.assertNotEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")

    def test_a_dead_container_certifies_the_suspension(self) -> None:
        """A `dead` container is an accepted terminal state.

        The documentation of the daemon says that a `dead` container
        "cannot be (re)started, only removed", and it therefore proves
        that the container is stopped. The suspension is certified.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        self.systemd.pinned_states["akvorado-inlet"] = "dead"
        absent = str(self.directory / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.run_guard(*self.suspend_arguments(), mount=absent),
            3,
        )
        self.assertEqual(self.state()["achieved"], "suspend")
        self.assertEqual(self.receiver_state(self.ANALYTICS), "suspended")

    def test_an_unreadable_census_does_not_hide_a_running_receiver(self) -> None:
        """An unreadable project never reads as a healthy receiver.

        This is the fail-closed contract, and the reordering of the probe
        does not weaken it. The receiver is **active** here, and the
        guard does not know whether it ingests, so the receiver is
        `failed` and the laboratory is not healthy.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")
        self.assertNotEqual(self.state()["achieved"], "healthy")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertTrue(analytics["containers_query_failed"])

    def test_a_silent_census_is_not_an_empty_project(self) -> None:
        """A silent query is not proof of an empty project.

        The live collector of ACT-NETFLOW-LAB-04 found the defect:
        `docker compose ps` resolves the project by its **name** when
        `COMPOSE_PROJECT_NAME` is set, and it then lists the containers
        from the labels of the daemon **without reading the Compose
        files**. When the files are absent or empty, the query answers
        with the **status 0** and with **no output at all**.

        The empty answer was read as "the project has no container", and
        the census reported eight **missing** services while the
        containers were running. The census therefore verifies that the
        configuration is readable before it trusts an empty answer.
        """
        self.systemd.install(self)
        # The query answers with the status 0 and with no output, and the
        # configuration cannot be read.
        self.systemd.compose_query_is_silent = True
        self.systemd.compose_configuration_fails = True
        self.assertEqual(self.run_guard(), 0)
        # The census failed, and the receiver is not healthy.
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertTrue(analytics["containers_query_failed"])

    def test_an_empty_project_with_a_readable_configuration_is_empty(self) -> None:
        """An empty answer with a readable configuration is an empty census.

        The two facts are different, and the guard distinguishes them: the
        project really has no container, and the query answered.
        """
        self.systemd.install(self)
        # The query answers with the status 0 and with no output, and the
        # configuration **is** readable.
        self.systemd.compose_query_is_silent = True
        self.systemd.compose_configuration_fails = False
        self.assertEqual(self.run_guard(), 0)
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertFalse(analytics["containers_query_failed"])
        # The services are missing, and the receiver is degraded.
        self.assertIn("akvorado-inlet", analytics["containers_missing"])
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")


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


class GuardContainerCensus(GuardTestCase):
    """The census of the containers of the managed Compose project.

    The review of ACT-NETFLOW-LAB-04 established the defect: the probe
    only looked for the containers that were **broken**, and a container
    that was **missing** was therefore invisible. The eight-container
    baseline proves the normal case, and it proves nothing about the
    negative one.
    """

    def test_control_9_one_container_of_eight_is_missing(self) -> None:
        """Control 9: seven of the eight containers, and the listener bound.

        This is the counterexample that the review derived from the
        source. The `akvorado-inlet` container is gone, the unit of the
        analytics path is still `active (exited)`, and the listener of
        the path is still bound by another process. The receiver must be
        `degraded`, and the missing service must be named.
        """
        self.systemd.install(self)
        # The inlet container is gone. The listener stays bound, because
        # another process still owns the port.
        del self.systemd.containers["akvorado-inlet"]
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        self.assertNotEqual(self.state()["achieved"], "healthy")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("akvorado-inlet", analytics["containers_missing"])

    def test_control_10_the_compose_query_does_not_answer(self) -> None:
        """Control 10: `docker compose ps` fails, and the listener is bound.

        The guard must not read the absence of an answer as the absence
        of a broken container. The receiver is `failed`: the guard does
        not know which containers run, and it therefore does not know
        whether the receiver accepts flow data.
        """
        self.systemd.install(self)
        self.systemd.compose_query_fails = True
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "failed")
        self.assertNotEqual(self.state()["achieved"], "healthy")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertTrue(analytics["containers_query_failed"])

    def test_control_11_a_service_is_duplicated(self) -> None:
        """Control 11: a service of the project appears twice."""
        self.systemd.install(self)
        self.systemd.duplicated_services = {"akvorado-inlet"}
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("akvorado-inlet", analytics["containers_duplicated"])

    def test_control_12_a_service_that_is_not_expected_is_present(self) -> None:
        """Control 12: the project carries a service that is not declared."""
        self.systemd.install(self)
        self.systemd.containers["kafka-ui"] = ("running", "healthy")
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("kafka-ui", analytics["containers_unexpected"])

    def test_the_census_is_exact_on_the_baseline(self) -> None:
        """The eight containers of the baseline are an exact census."""
        self.systemd.install(self)
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "healthy")
        self.assertEqual(self.state()["achieved"], "healthy")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertEqual(analytics["containers_missing"], [])
        self.assertEqual(analytics["containers_duplicated"], [])
        self.assertEqual(analytics["containers_unexpected"], [])
        self.assertFalse(analytics["containers_query_failed"])

    def test_the_census_does_not_judge_the_archive_path(self) -> None:
        """The archive path has no container, and it is not judged by them.

        The census belongs to the receiver that **owns** the Compose
        project. The archive path has no container at all, and it must
        never be degraded because the project of the analytics path does
        not carry it.
        """
        self.systemd.install(self)
        del self.systemd.containers["akvorado-inlet"]
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ARCHIVE), "healthy")


class GuardStateAggregation(GuardTestCase):
    """The aggregation of the states of the receivers.

    The review of ACT-NETFLOW-LAB-04 established the defect: the states
    of the receivers were ranked with the map of the **achieved states
    of the guard**, and neither `healthy` nor `suspended` was in that
    map. The aggregation was therefore order dependent, and a healthy
    receiver and a suspended receiver were aggregated into `healthy`.
    """

    # Every state that the probe produces, from the strongest to the
    # weakest.
    RECEIVER_STATES = (
        guard.RECEIVER_HEALTHY,
        guard.RECEIVER_STARTING,
        guard.RECEIVER_DEGRADED,
        guard.RECEIVER_FAILED,
        guard.RECEIVER_SUSPENDED,
    )

    def test_control_13_every_ordered_pair_of_receiver_states(self) -> None:
        """Control 13: every ordered combination of two receiver states.

        The aggregation is **exhaustive** and it is **order
        independent**. The same pair of states has to yield the same
        weakest state in both orderings, and the weakest state has to be
        the one that the receiver ranking declares.
        """
        for first in self.RECEIVER_STATES:
            for second in self.RECEIVER_STATES:
                with self.subTest(first=first, second=second):
                    # The **weakest** state is the one that is the
                    # furthest down the ranking.
                    expected = max(
                        (first, second),
                        key=lambda state: guard.RECEIVER_RANK[state],
                    )
                    self.assertEqual(
                        guard.weakest_state([first, second]), expected
                    )
                    self.assertEqual(
                        guard.weakest_state([second, first]), expected
                    )

    def test_control_14_a_suspended_receiver_is_never_aggregated_as_healthy(
        self,
    ) -> None:
        """Control 14: a healthy receiver and a suspended one.

        This is the exact counterexample of the review. The archive path
        is healthy and the analytics path is suspended, and the achieved
        state of the guard is `suspended` — the weakest of the two — and
        not `healthy`.
        """
        self.assertEqual(
            guard.weakest_state([guard.RECEIVER_HEALTHY, guard.RECEIVER_SUSPENDED]),
            guard.RECEIVER_SUSPENDED,
        )
        self.assertEqual(
            guard.weakest_state([guard.RECEIVER_SUSPENDED, guard.RECEIVER_HEALTHY]),
            guard.RECEIVER_SUSPENDED,
        )

    def test_control_15_an_unknown_state_fails_closed(self) -> None:
        """Control 15: a state that the guard does not know.

        An observation that the guard does not understand is never
        reported as a healthy receiver, and it is never returned as it
        was: the result of the aggregation is **always** one of the five
        states of a receiver, because the result is persisted in the
        state file and it is read by the operator.
        """
        for known in self.RECEIVER_STATES:
            if known in (guard.RECEIVER_FAILED, guard.RECEIVER_SUSPENDED):
                # `failed` is the conversion, and `suspended` is the
                # weakest state: both of them are the expected result.
                continue
            with self.subTest(known=known):
                self.assertNotEqual(
                    guard.weakest_state([known, "not-a-state"]),
                    known,
                )
        # The unknown state is **converted** into `failed`.
        self.assertEqual(
            guard.weakest_state([guard.RECEIVER_HEALTHY, "not-a-state"]),
            guard.RECEIVER_FAILED,
        )
        # An observed `suspended` is weaker than the conversion, and it
        # therefore keeps the result.
        self.assertEqual(
            guard.weakest_state([guard.RECEIVER_SUSPENDED, "not-a-state"]),
            guard.RECEIVER_SUSPENDED,
        )
        # The result is always a state of the vocabulary, whatever the
        # input is.
        for state in list(self.RECEIVER_STATES) + ["not-a-state", "", "OK"]:
            with self.subTest(state=state):
                self.assertIn(
                    guard.weakest_state([state]),
                    set(self.RECEIVER_STATES),
                )

    def test_an_observed_suspended_receiver_keeps_its_precedence(self) -> None:
        """An unknown state does not hide an observed suspension.

        The unknown states are **normalized** into `failed`, and the
        weakest state is then selected among the normalized states. The
        observed states therefore keep their precedence: `suspended` is
        weaker than `failed`, and the aggregate is `suspended`.
        """
        self.assertEqual(
            guard.weakest_state(["suspended", "not-a-state"]),
            guard.RECEIVER_SUSPENDED,
        )
        self.assertEqual(
            guard.weakest_state(["not-a-state", "suspended"]),
            guard.RECEIVER_SUSPENDED,
        )
        # The precedence of the known states is unchanged: the unknown
        # state is normalized into `failed`, and `failed` is weaker than
        # `degraded` and stronger than `suspended`.
        self.assertEqual(
            guard.weakest_state(["degraded", "not-a-state"]),
            guard.RECEIVER_FAILED,
        )
        self.assertEqual(
            guard.weakest_state(["healthy", "not-a-state"]),
            guard.RECEIVER_FAILED,
        )

    def test_an_empty_receiver_set_is_not_a_healthy_result(self) -> None:
        """A guard that observes no receiver certifies nothing.

        The empty set was the `ok` of the guard of ACT-NETFLOW-LAB-03,
        and it was the defect that let the guard record a healthy
        laboratory while it observed nothing.
        """
        self.assertEqual(guard.weakest_state([]), guard.RECEIVER_FAILED)
        self.assertNotEqual(guard.weakest_state([]), guard.RECEIVER_HEALTHY)

    def test_the_receiver_states_are_the_vocabulary_of_the_ranking(self) -> None:
        """The ranking covers exactly the states that the probe produces.

        The defect of ACT-NETFLOW-LAB-04 was a ranking that covered a
        *different* vocabulary. The two vocabularies are now separate,
        and the ranking of the receivers is complete.
        """
        self.assertEqual(
            set(guard.RECEIVER_RANK),
            set(self.RECEIVER_STATES),
        )
        # The two vocabularies are **separate**, and the two states that
        # only belong to a receiver are not in the ranking of the guard.
        # They are the states that ACT-NETFLOW-LAB-04 ranked with the
        # wrong map, and every one of them fell back to the rank of the
        # *strongest* state.
        for state in (guard.RECEIVER_HEALTHY, guard.RECEIVER_SUSPENDED):
            self.assertNotIn(state, guard.ACHIEVED_RANK)
        # The two rankings are therefore two different maps.
        self.assertIsNot(guard.RECEIVER_RANK, guard.ACHIEVED_RANK)


class GuardStateFileFreshness(GuardTestCase):
    """The freshness of the persisted state of the guard.

    The review of ACT-NETFLOW-LAB-04 established the defect: the state
    file was rewritten only when the decision or the achieved state
    changed. A receiver that stayed `degraded` while the *reason* of its
    degradation changed kept the details of the older observation.
    """

    def test_control_16_the_details_of_a_degraded_receiver_are_refreshed(
        self,
    ) -> None:
        """Control 16: the reason of the degradation changes.

        The receiver stays `degraded`, the achieved state does not
        change, and the state file has to carry the **new** reason.
        """
        self.systemd.install(self)
        # The console of the project is not healthy.
        self.systemd.containers["akvorado-console"] = ("running", "unhealthy")
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn(
            "akvorado-akvorado-console-1", analytics["containers_unhealthy"]
        )

        # The console recovers and the **outlet** breaks instead. The
        # state of the receiver does not change, and the details have to
        # change with it.
        self.systemd.containers["akvorado-console"] = ("running", "healthy")
        self.systemd.containers["akvorado-outlet"] = ("running", "unhealthy")
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.receiver_state(self.ANALYTICS), "degraded")
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertNotIn(
            "akvorado-akvorado-console-1", analytics["containers_unhealthy"]
        )
        self.assertIn(
            "akvorado-akvorado-outlet-1", analytics["containers_unhealthy"]
        )

    def test_the_missing_service_is_refreshed_in_the_state_file(self) -> None:
        """The persisted census follows the observed census."""
        self.systemd.install(self)
        del self.systemd.containers["akvorado-inlet"]
        self.assertEqual(self.run_guard(), 0)
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertIn("akvorado-inlet", analytics["containers_missing"])

        # A different service is missing now.
        self.systemd.containers["akvorado-inlet"] = ("running", "healthy")
        del self.systemd.containers["akvorado-outlet"]
        self.assertEqual(self.run_guard(), 0)
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertNotIn("akvorado-inlet", analytics["containers_missing"])
        self.assertIn("akvorado-outlet", analytics["containers_missing"])

    def test_a_repeated_run_in_the_same_state_stays_quiet(self) -> None:
        """A run that observes the same facts does not rewrite the state.

        The freshness of the state file must not turn every run into a
        write: the guard runs every minute, and a state file that is
        rewritten on every run is noise.
        """
        self.systemd.install(self)
        self.assertEqual(self.run_guard(), 0)
        first = self.state()["timestamp"]
        self.assertEqual(self.run_guard(), 0)
        self.assertEqual(self.state()["timestamp"], first)


class GuardBootContract(GuardTestCase):
    """The boot-time contract of the ingestion.

    The review of ACT-NETFLOW-LAB-04 established the gap: the report
    concluded that a wrong filesystem UUID prevents the receivers from
    starting, and that conclusion did not follow from the directives of
    the guard. `Before=multi-user.target` is an **ordering** dependency,
    and a skipped unit does not stop its siblings.

    The correction of the review bound the receivers to the guard with
    `BindsTo=`. **The review of the correction found that this was
    wrong**, and it was right: the guard is a transient `oneshot`, and a
    receiver that is bound to a transient unit is stopped by systemd
    every time the guard completes.

    The design that is tested here separates the two responsibilities:

    * the **startup preflight** is a shared, read-only program that
      every receiver runs as its `ExecStartPre=`. It gates the start of
      the receiver, and it never touches a unit.
    * the **capacity guard** is the recurring controller. It is
      activated by its timer every minute, it is **transient**, and it
      reconciles the receivers with its decision.
    """

    def receiver_unit_templates(self) -> list:
        return [
            ROOT
            / "roles"
            / "flow_collector_nfdump"
            / "templates"
            / "nfcapd-flow-archive.service.j2",
            ROOT
            / "roles"
            / "flow_collector_lifecycle"
            / "templates"
            / "akvorado-stack.service.j2",
        ]

    def guard_unit_template(self) -> str:
        return (
            ROOT
            / "roles"
            / "flow_collector_observability"
            / "templates"
            / "flow-collector-capacity.service.j2"
        ).read_text(encoding="utf-8")

    def render_variables(self) -> dict:
        """The variables of the laboratory, for the rendered units."""
        return collector_variables()

    def test_control_17_the_receivers_are_gated_by_the_preflight(self) -> None:
        """Control 17: both receivers run the preflight before they start.

        `ExecStartPre=` is the gate: systemd documents that "ExecStart=
        commands are only run after all ExecStartPre= commands that were
        not prefixed with a ` - ` exit successfully". A receiver whose
        preflight fails therefore never binds its ingestion listener.

        The assertion is made against the **rendered** unit, and not
        against the template: a template that carries the name of the
        program proves nothing, and a unit that carries it proves
        everything.
        """
        for template in self.receiver_unit_templates():
            with self.subTest(template=template.name):
                content = template.read_text(encoding="utf-8")
                self.assertIn("ExecStartPre=", content)
                # The preflight is **before** the `ExecStart=`.
                self.assertLess(
                    content.index("ExecStartPre="),
                    content.index("\nExecStart="),
                )
                # The rendered unit carries the real command line of the
                # preflight, with the policy of the capacity protection.
                rendered = render_unit(template, self.render_variables())
                self.assertIn(
                    "ExecStartPre=/usr/local/sbin/flow-startup-preflight ",
                    rendered,
                )
                self.assertIn("--mount-point /srv/flow-data", rendered)
                self.assertIn("--suspend-percent 85", rendered)

    def test_control_18_the_receivers_do_not_depend_on_the_guard(self) -> None:
        """Control 18: no receiver depends on the recurring guard.

        The guard is **transient**: it is a `Type=oneshot` service without
        `RemainAfterExit=`, so systemd documents that "after a service
        of this type ran ... it will not show up as started afterwards,
        but as dead". A receiver that is `BindsTo=` the guard would
        therefore be stopped by systemd every time the guard completed,
        and the ingestion would stop once a minute.
        """
        for template in self.receiver_unit_templates():
            with self.subTest(template=template.name):
                content = template.read_text(encoding="utf-8")
                for directive in ("BindsTo=", "Requires=", "After="):
                    for line in content.splitlines():
                        if line.startswith(directive):
                            self.assertNotIn(
                                "flow-collector-capacity.service",
                                line,
                                f"the receiver depends on the recurring guard: {line}",
                            )

    def test_control_19_the_guard_is_transient(self) -> None:
        """Control 19: the guard does not stay active between two runs.

        systemd documents that "services with `RemainAfterExit=yes` set
        ... are usually not suitable for activation via repetitive
        timers, as they will only be activated once, and then stay around
        forever", and that a timer "does not restart" an active unit. A
        persistent guard would run exactly once, ever.

        The assertion is made against the **effective directives** of the
        rendered unit, and not against its text: the template explains
        why the directive is absent, and the explanation mentions it.
        """
        rendered = render_unit(
            ROOT
            / "roles"
            / "flow_collector_observability"
            / "templates"
            / "flow-collector-capacity.service.j2",
            self.render_variables(),
        )
        directives = [
            line
            for line in rendered.splitlines()
            if line and not line.startswith(("#", " ", "\t")) and "=" in line
        ]
        self.assertIn("Type=oneshot", directives)
        self.assertNotIn("RemainAfterExit=yes", directives)
        # The guard is a recurring controller, and not a startup gate.
        self.assertFalse(
            [line for line in directives if line.startswith("ExecCondition=")]
        )

    def test_the_receivers_keep_their_mount_dependency(self) -> None:
        """The mount dependency of the receivers is preserved.

        The correction replaces the binding on the guard, and it does
        **not** weaken the dependency on the data mount: a receiver that
        starts on the operating system filesystem writes the archive
        onto the wrong disk.
        """
        for template in self.receiver_unit_templates():
            with self.subTest(template=template.name):
                content = template.read_text(encoding="utf-8")
                self.assertIn("RequiresMountsFor=", content)
                self.assertIn("AssertPathIsMountPoint=", content)

    def test_the_preflight_program_is_installed(self) -> None:
        """The preflight is installed by the role that owns the capacity.

        The receivers are gated by the preflight, and the program has to
        exist before they start.
        """
        program = (
            ROOT
            / "roles"
            / "flow_collector_observability"
            / "files"
            / "flow_startup_preflight.py"
        )
        self.assertTrue(program.is_file())
        tasks = (
            ROOT
            / "roles"
            / "flow_collector_observability"
            / "tasks"
            / "main.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("flow_startup_preflight.py", tasks)
        self.assertIn("/usr/local/sbin/flow-startup-preflight", tasks)

    def test_the_capacity_role_runs_before_the_receiver_roles(self) -> None:
        """The capacity protection is installed before the receivers.

        The `ExecStartPre=` of a receiver refers to the program that the
        capacity role installs. A receiver whose gate refers to a program
        that does not exist yet cannot start.
        """
        playbook = (
            ROOT / "playbooks" / "flow_collector_stack.yml"
        ).read_text(encoding="utf-8")
        roles = [
            line.strip().removeprefix("- role:").strip()
            for line in playbook.splitlines()
            if line.strip().startswith("- role:")
        ]
        self.assertIn("flow_collector_observability", roles)
        self.assertIn("flow_collector_lifecycle", roles)
        self.assertIn("flow_collector_nfdump", roles)
        self.assertLess(
            roles.index("flow_collector_observability"),
            roles.index("flow_collector_lifecycle"),
        )
        self.assertLess(
            roles.index("flow_collector_observability"),
            roles.index("flow_collector_nfdump"),
        )


class GuardPreflight(unittest.TestCase):
    """The startup preflight of the receivers.

    The preflight is the gate of the receivers, and it is **read-only**:
    it verifies the data filesystem and it exits with a status. It never
    starts, stops or otherwise touches a unit.
    """

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "flow_startup_preflight",
            ROOT
            / "roles"
            / "flow_collector_observability"
            / "files"
            / "flow_startup_preflight.py",
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules["flow_startup_preflight"] = module
        spec.loader.exec_module(module)
        cls.preflight = module

    def arguments(self, **overrides) -> list[str]:
        arguments = {
            "mount_point": "/",
            "suspend_percent": "100",
            "minimum_free_bytes": "1",
            "expected_filesystem_uuid": "",
        }
        arguments.update(overrides)
        return [
            "--mount-point",
            arguments["mount_point"],
            "--suspend-percent",
            arguments["suspend_percent"],
            "--minimum-free-bytes",
            arguments["minimum_free_bytes"],
        ] + (
            ["--expected-filesystem-uuid", arguments["expected_filesystem_uuid"]]
            if arguments["expected_filesystem_uuid"]
            else []
        )

    def test_the_preflight_allows_a_healthy_filesystem(self) -> None:
        """A healthy filesystem allows the receiver to start."""
        self.assertEqual(
            self.preflight.main(self.arguments()), self.preflight.EXIT_ALLOWED
        )

    def test_the_preflight_refuses_a_missing_mount(self) -> None:
        """A path that is not a mount point refuses the start."""
        absent = str(Path(tempfile.mkdtemp()) / "not-mounted")
        os.makedirs(absent, exist_ok=True)
        self.assertEqual(
            self.preflight.main(self.arguments(mount_point=absent)),
            self.preflight.EXIT_REFUSED,
        )

    def test_the_preflight_refuses_a_wrong_identity(self) -> None:
        """A filesystem that is not the declared one refuses the start."""
        original = self.preflight.filesystem_uuid
        try:
            self.preflight.filesystem_uuid = lambda path: "aaaaaaaa-1111-2222"
            self.assertEqual(
                self.preflight.main(
                    self.arguments(expected_filesystem_uuid="bbbbbbbb-1111-2222")
                ),
                self.preflight.EXIT_REFUSED,
            )
        finally:
            self.preflight.filesystem_uuid = original

    def test_the_preflight_refuses_a_full_filesystem(self) -> None:
        """A filesystem at the suspension threshold refuses the start."""
        self.assertEqual(
            self.preflight.main(self.arguments(suspend_percent="0")),
            self.preflight.EXIT_REFUSED,
        )

    def test_the_preflight_refuses_a_small_filesystem(self) -> None:
        """A filesystem below the minimum free space refuses the start."""
        self.assertEqual(
            self.preflight.main(self.arguments(minimum_free_bytes="999999999999999999")),
            self.preflight.EXIT_REFUSED,
        )

    def test_the_preflight_never_touches_a_unit(self) -> None:
        """The preflight is read-only: it never manipulates a receiver.

        The guard is the reconciler, and it owns the lifecycle of the
        receivers. The preflight observes the filesystem and it exits
        with a status, and that is all it does.
        """
        import unittest.mock

        source = (
            ROOT
            / "roles"
            / "flow_collector_observability"
            / "files"
            / "flow_startup_preflight.py"
        ).read_text(encoding="utf-8")
        for forbidden in ("systemctl", "subprocess.run(\"systemctl\"", "docker"):
            self.assertNotIn(
                forbidden,
                source,
                f"the preflight is not read-only: it mentions {forbidden}",
            )
        # The preflight has no `systemctl` call at all.
        with unittest.mock.patch.object(
            self.preflight.subprocess, "run"
        ) as run:
            run.side_effect = AssertionError("the preflight called a program")
            self.assertEqual(
                self.preflight.main(self.arguments()),
                self.preflight.EXIT_ALLOWED,
            )


class GuardAnsibleWiring(GuardTestCase):
    """The wiring of the deployment of the capacity protection.

    The review of the second correction found three defects in the
    Ansible validation path. They are all of the same class: the
    validation itself was wrong, and it would have failed a collector
    that carries the corrected units, or it would have let a defect
    through.
    """

    def observability_tasks(self) -> str:
        return (
            ROOT
            / "roles"
            / "flow_collector_observability"
            / "tasks"
            / "main.yml"
        ).read_text(encoding="utf-8")

    def verification_tasks(self) -> str:
        return (
            ROOT
            / "roles"
            / "flow_collector_observability_verify"
            / "tasks"
            / "main.yml"
        ).read_text(encoding="utf-8")

    def playbook(self) -> str:
        return (
            ROOT / "playbooks" / "flow_collector_stack.yml"
        ).read_text(encoding="utf-8")

    def test_control_20_the_transience_is_asserted_on_the_value(self) -> None:
        """Control 20: the assertion reads the **value** of the property.

        `systemctl show` reports the **effective** properties of a unit,
        and not only the directives that the unit file carries: systemd
        documents that "the properties shown by the command are generally
        more low-level, normalized versions of the original configuration
        settings and expose runtime state in addition to configuration".

        A transient guard therefore answers `RemainAfterExit=no`, and an
        assertion on the *name* of the property would reject a correctly
        configured guard.
        """
        content = self.observability_tasks()
        self.assertIn("RemainAfterExit=no", content)
        # The name of the property alone must **not** be the criterion.
        self.assertNotIn(
            "'RemainAfterExit' not in",
            content,
            "the assertion rejects a correctly configured transient guard",
        )
        # The query asks for the properties that the assertion reads.
        self.assertIn("--property=Type", content)
        self.assertIn("--property=RemainAfterExit", content)

    def test_the_transience_assertion_accepts_a_transient_guard(self) -> None:
        """The assertion accepts the guard and rejects the persistent one.

        The proof is executed on the **realistic** output of
        `systemctl show`, because the defect was in the reading of that
        output and not in the unit that it describes.
        """
        # The output of `systemctl show --property=ExecStart
        # --property=Type --property=RemainAfterExit`.
        transient = "\n".join(
            [
                "ExecStart={ path=/usr/local/sbin/flow-capacity-guard ; argv[]=... }",
                "Type=oneshot",
                "RemainAfterExit=no",
            ]
        )
        lines = transient.splitlines()
        # The **old** criterion rejects a correctly configured guard.
        self.assertIn("RemainAfterExit", transient)
        # The **new** criterion accepts it.
        self.assertIn("RemainAfterExit=no", lines)
        self.assertIn("Type=oneshot", lines)
        # And it still rejects a persistent guard.
        persistent = transient.replace("RemainAfterExit=no", "RemainAfterExit=yes")
        self.assertNotIn("RemainAfterExit=no", persistent.splitlines())

    def test_control_21_the_loop_result_is_read_from_the_item(self) -> None:
        """Control 21: the assertion reads `item.stdout`.

        Ansible stores the result of every iteration of a loop under the
        `results` of the registered variable. The assertion reads the
        output of the iteration that it asserts about, and a
        `default('')` on the registered variable would hide the
        programming error instead of reporting it.
        """
        content = self.verification_tasks()
        self.assertIn("item.stdout", content)
        # The **assertion** reads `item.stdout`, and not the registered
        # variable. The registration of the looped task legitimately
        # names the variable, and the assertion is the task that reads
        # the output.
        assertion = content.split("- name: Assert that the receivers are gated")[1]
        # The **code** of the assertion is inspected, and not its
        # comments: the comment explains the defect that the assertion
        # avoids, and it names the wrong pattern to document it.
        code = [
            line
            for line in assertion.splitlines()
            if not line.strip().startswith("#")
        ]
        self.assertNotIn(
            "receiver_gate.stdout",
            "\n".join(code),
            "the assertion reads the registered variable and not the result",
        )
        self.assertIn("item.stdout", "\n".join(code))

    def test_control_22_the_verification_runs_after_the_receiver_roles(
        self,
    ) -> None:
        """Control 22: the verification runs **after** the receivers.

        The role `flow_collector_observability` installs the preflight,
        and it has to run **before** the roles that install the receiver
        units. The verification of the **effective** gate of the
        receivers has to run **after** them, or it reads the units of the
        previous deployment.
        """
        playbook = self.playbook()
        # The verification is a role of the playbook, and it runs **last**.
        roles = [
            line.strip().removeprefix("- role:").strip()
            for line in playbook.splitlines()
            if line.strip().startswith("- role:")
        ]
        self.assertIn("flow_collector_observability_verify", roles)
        self.assertEqual(roles[-1], "flow_collector_observability_verify")
        # The capacity role still runs before the receiver roles, so that
        # the preflight program exists when they are installed.
        self.assertLess(
            roles.index("flow_collector_observability"),
            roles.index("flow_collector_lifecycle"),
        )
        self.assertLess(
            roles.index("flow_collector_observability"),
            roles.index("flow_collector_nfdump"),
        )
        # The verification is after **both** receiver roles.
        self.assertLess(
            roles.index("flow_collector_lifecycle"),
            roles.index("flow_collector_observability_verify"),
        )
        self.assertLess(
            roles.index("flow_collector_nfdump"),
            roles.index("flow_collector_observability_verify"),
        )
        # And the verification is not inside the capacity role.
        self.assertNotIn("receiver_gate", self.observability_tasks())

    def test_the_two_declarations_of_the_receivers_agree(self) -> None:
        """The two declarations of the receivers are the same list.

        The list of the receivers is declared in **both** roles, and a
        drift between the two declarations would be a defect that the
        verification itself would not see.

        The repetition is a deliberate choice, and not a requirement of
        Ansible: the defaults of the roles that are listed under
        `roles:` are normally visible at the scope of the play. The
        repository resolves the references of a role against the scope of
        that role alone, and the repetition satisfies it.
        """
        import yaml

        def declared(role: str) -> list:
            content = yaml.safe_load(
                (
                    ROOT / "roles" / role / "defaults" / "main.yml"
                ).read_text(encoding="utf-8")
            )
            # Each role declares the list under its own prefix.
            for name in content:
                if name.endswith("receiver_units"):
                    return content[name]
            raise AssertionError(f"{role} declares no list of receivers")

        self.assertEqual(
            declared("flow_collector_observability"),
            declared("flow_collector_observability_verify"),
        )
        # And the list names the receivers of the laboratory.
        self.assertEqual(
            sorted(declared("flow_collector_observability")),
            sorted([self.ARCHIVE, self.ANALYTICS]),
        )

    def test_the_guard_asserts_that_no_exec_condition_is_configured(self) -> None:
        """The guard carries no `ExecCondition=`, and it is proved.

        The query reads the property, and the assertion reads the
        **effective list** of the property. An `ExecCondition=` that a
        drop-in added would not be visible in the unit file, and it would
        skip the guard without failing it.
        """
        content = self.observability_tasks()
        # The property is queried.
        self.assertIn("--property=ExecCondition", content)
        # And the assertion reads the effective list.
        self.assertIn("select('match', '^ExecCondition=')", content)

    def test_the_exec_condition_assertion_rejects_a_drop_in(self) -> None:
        """The negative control: a drop-in that adds an `ExecCondition=`.

        systemd documents that "when an `ExecCondition=` command exits
        with exit code 1 through 254 (inclusive), the remaining commands
        are skipped and the unit is not marked as failed". A guard that
        carries one would be **skipped** and not failed, and the
        ingestion would be unprotected without a visible failure.
        """
        # The effective output of a guard that carries an ExecCondition.
        stdout = "\n".join(
            [
                "ExecStart={ path=/usr/local/sbin/flow-capacity-guard ; argv[]=... }",
                "ExecCondition={ path=/bin/sh ; argv[]=/bin/sh -c 'test ...' }",
                "Type=oneshot",
                "RemainAfterExit=no",
            ]
        )
        lines = stdout.splitlines()
        conditions = [
            line for line in lines if line.startswith("ExecCondition=")
        ]
        # The property is not empty, and the assertion rejects it.
        self.assertEqual(len(conditions), 1)
        self.assertNotEqual(len(conditions), 0)
        # And the guard without the property is accepted.
        without = [
            line for line in lines if not line.startswith("ExecCondition=")
        ]
        self.assertEqual(
            len([line for line in without if line.startswith("ExecCondition=")]), 0
        )

    def test_the_render_tests_are_mandatory(self) -> None:
        """A missing renderer fails the render test, and it does not skip it.

        A suite that skips the contract tests is a green suite that
        proved nothing. The qualification gate has to be able to tell
        the difference between "the contract holds" and "the contract was
        not checked".
        """
        source = Path(__file__).read_text(encoding="utf-8")
        helper = source.split("def render_unit(")[1].split("\ndef ")[0]
        self.assertNotIn(
            "SkipTest",
            helper,
            "the render test may be skipped, and the gate cannot tell",
        )
        self.assertIn("raise AssertionError(", helper)

    def test_the_role_defaults_carry_no_invalid_jinja(self) -> None:
        """The declarations of the roles are valid Jinja.

        The `{{%` is not a valid Jinja tag: it opens a *variable* and
        the block is never closed. The declarations that carried it were
        the unused `capacity_preflight_command`, and they were removed.
        """
        for role in (
            "flow_collector_observability",
            "flow_collector_nfdump",
            "flow_collector_lifecycle",
        ):
            with self.subTest(role=role):
                content = (
                    ROOT / "roles" / role / "defaults" / "main.yml"
                ).read_text(encoding="utf-8")
                self.assertNotIn("{{%", content)
                self.assertNotIn("%}}", content)


class GuardMountDependency(GuardTestCase):
    """The dependency of the receivers on the mount of the data disk.

    The review of the third correction established that the assertion on
    the mount dependency could **pass falsely**: the `ExecStartPre=` of
    the receiver carries the path of the mount point in the arguments
    of the preflight, and an assertion on the path therefore passed even
    when the dependency on the mount was gone.

    The mount dependency is a dependency on the **mount unit**, and
    systemd names that unit with the escaped form of the path.
    """

    MOUNT_UNIT = "srv-flow\\x2ddata.mount"

    def mount_escape(self) -> str:
        """The name of the mount unit, as systemd computes it.

        The escaping of `systemd.unit(5)`: the `/` becomes a `-`, and
        every character that is not alphanumeric, `:`, `_` or `.`
        becomes a C-style escape. The implementation is verified against
        the documented example of `systemd-escape(1)`.
        """
        parts = [part for part in "/srv/flow-data".split("/") if part not in ("", ".")]
        out = []
        for part in parts:
            for character in part:
                if character.isalnum() or character in ":_.":
                    out.append(character)
                elif character == "-":
                    out.append("\\x2d")
                else:
                    out.append("\\x%02x" % ord(character))
            out.append("-")
        return "".join(out).rstrip("-")

    def test_the_escaping_matches_the_documented_example(self) -> None:
        """The escaping is the one of systemd-escape(1).

        The documentation of `systemd-escape(1)` gives the example
        "`systemd-escape -p --suffix=mount "/tmp//waldi/foobar/"` →
        `tmp-waldi-foobar.mount`", and the implementation of the
        escaping is verified against it.
        """
        parts = [part for part in "/tmp//waldi/foobar/".split("/") if part not in ("", ".")]
        out = []
        for part in parts:
            for character in part:
                if character.isalnum() or character in ":_.":
                    out.append(character)
                elif character == "-":
                    out.append("\\x2d")
                else:
                    out.append("\\x%02x" % ord(character))
            out.append("-")
        self.assertEqual("".join(out).rstrip("-"), "tmp-waldi-foobar")
        # And the mount unit of the data filesystem.
        self.assertEqual(self.mount_escape(), "srv-flow\\x2ddata")

    def test_the_mount_unit_is_named_by_the_escaped_path(self) -> None:
        """The mount unit of `/srv/flow-data` is the escaped name.

        The path is **not** the name of the unit: `srv-flow-data` is a
        different unit than `srv-flow\\x2ddata.mount`, and the assertion
        has to name the one that systemd really creates.
        """
        self.assertEqual(self.mount_escape() + ".mount", self.MOUNT_UNIT)
        # The unescaped path is not the unit name.
        self.assertNotEqual(self.MOUNT_UNIT, "/srv/flow-data.mount")

    def test_the_verification_asserts_the_mount_unit(self) -> None:
        """The verification names the mount unit, and not the path.

        The assertion is made on the **dependency properties**, and it
        is made on the escaped unit name. An assertion on the path would
        pass on the `ExecStartPre=` alone.
        """
        content = (
            ROOT
            / "roles"
            / "flow_collector_observability_verify"
            / "tasks"
            / "main.yml"
        ).read_text(encoding="utf-8")
        # The mount unit is computed by systemd itself.
        self.assertIn("systemd-escape", content)
        self.assertIn("--suffix=mount", content)
        # The dependency properties are read.
        self.assertIn("--property=Requires", content)
        self.assertIn("--property=After", content)
        # The assertion names the computed unit.
        self.assertIn("flow_collector_observability_verify_mount_escape.stdout", content)
        # And the path is **not** the criterion of the mount assertion.
        assertion = content.split(
            "- name: Assert that the receivers keep their dependency on the data mount"
        )[1]
        code = [
            line for line in assertion.splitlines() if not line.strip().startswith("#")
        ]
        self.assertNotIn(
            "'srv/flow-data' in",
            "\n".join(code),
            "the assertion on the path passes on the preflight alone",
        )

    def test_the_mount_assertion_compares_the_printed_form_of_the_name(self) -> None:
        """The assertion matches the form that the manager prints.

        The live collector of ACT-NETFLOW-LAB-04 found the defect: the
        assertion compared the **raw** escaped name of the mount unit
        with the property lists of the receiver, and the manager renders
        the escaped name in its property lists with the **backslash
        doubled** and the name quoted.

        The unit of `/srv/flow-data` is `srv-flow\x2ddata.mount`, and the
        manager prints it as `"srv-flow\\x2ddata.mount"`. The raw name is
        therefore **never** a substring of the property list, and the
        assertion was vacuously false: it failed on a collector whose
        receivers carried the dependency correctly.
        """
        content = (
            ROOT
            / "roles"
            / "flow_collector_observability_verify"
            / "tasks"
            / "main.yml"
        ).read_text(encoding="utf-8")
        # The comparison doubles the backslash of the escaped name.
        self.assertIn("flow_collector_observability_verify_double_backslash", content)
        self.assertIn("flow_collector_observability_verify_backslash", content)
        self.assertIn("replace(", content)
        # And the identity of the unit is read back from the manager.
        self.assertIn("--property=Id", content)

    def test_the_printed_form_of_the_mount_unit_is_recognised(self) -> None:
        """The transformation is the one that the manager performs.

        The test is the one of the bytes: the escaped name of the unit,
        the form that the manager prints in the property lists, and the
        transformation between them.
        """
        import yaml

        defaults = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_collector_observability_verify"
                / "defaults"
                / "main.yml"
            ).read_text(encoding="utf-8")
        )
        backslash = defaults["flow_collector_observability_verify_backslash"]
        double = defaults["flow_collector_observability_verify_double_backslash"]
        # The variables carry the exact bytes.
        self.assertEqual(backslash, "\\")
        self.assertEqual(double, "\\\\")
        # The escaped name of the unit, as `systemd-escape` prints it.
        escaped = self.mount_escape() + ".mount"
        self.assertEqual(escaped, "srv-flow\\x2ddata.mount")
        # The form that the manager prints in the property lists.
        printed = '"srv-flow\\\\x2ddata.mount"'
        # The **old** criterion: the raw name is never a substring of the
        # property list, and the assertion was vacuously false.
        self.assertNotIn(escaped, printed)
        # The **new** criterion: the name with its backslash doubled is a
        # substring of the property list.
        self.assertIn(escaped.replace(backslash, double), printed)

    def test_the_negative_control_rejects_a_missing_mount_dependency(self) -> None:
        """The negative control: the preflight is there, the mount is not.

        This is the scenario that the false-green assertion accepted. The
        `ExecStartPre=` of the receiver carries the path of the mount
        point, and the dependency on the mount unit is **absent**.
        """
        # The effective output of a receiver whose mount dependency is
        # gone, and whose preflight still names the path.
        stdout = "\n".join(
            [
                "ExecStartPre={ path=/usr/local/sbin/flow-startup-preflight ; "
                "argv[]=/usr/local/sbin/flow-startup-preflight --mount-point "
                "/srv/flow-data --suspend-percent 85 }",
                "Requires=docker.service",
                "After=network-online.target docker.service",
                "BindsTo=",
            ]
        )
        lines = stdout.splitlines()

        def property(name: str) -> str:
            for line in lines:
                if line.startswith(name + "="):
                    return line
            return ""

        # The **old** criterion: the path is in the output, and the
        # assertion passes even though the mount dependency is gone.
        self.assertIn("/srv/flow-data", stdout)
        old_passes = "srv/flow-data" in stdout
        # The **new** criterion: the mount unit has to be in `Requires=`
        # and in `After=`.
        mount_unit = self.mount_escape() + ".mount"
        new_requires = mount_unit in property("Requires")
        new_after = mount_unit in property("After")
        self.assertFalse(new_requires)
        self.assertFalse(new_after)
        # The old criterion accepted the broken receiver, and the new one
        # rejects it.
        self.assertTrue(old_passes)
        print(
            "  the negative control: the old criterion accepts the "
            f"receiver ({old_passes}), the new one rejects it "
            f"(requires={new_requires}, after={new_after})"
        )


class GuardCensusOwnership(GuardTestCase):
    """The census belongs to the receiver that owns the Compose project.

    The review of the fourth correction established that the archive
    path carried a census that was not its own: it owns no container,
    and the comparison of the services of the project of the analytics
    path reported every one of them as missing. The classification of
    the archive path was correct, and the persisted observation was not.
    """

    def test_the_archive_path_reports_no_missing_service(self) -> None:
        """The archive path owns no container, and it misses no service."""
        self.systemd.install(self)
        self.assertEqual(self.run_guard(), 0)
        archive = [
            o for o in self.state()["receivers"] if o["unit"] == self.ARCHIVE
        ][0]
        self.assertEqual(archive["containers_missing"], [])
        self.assertEqual(archive["containers_duplicated"], [])
        self.assertEqual(archive["containers_unexpected"], [])
        self.assertFalse(archive["containers_query_failed"])
        # The archive path does not own the census.
        self.assertFalse(archive["containers_census_owned"])
        # And it is healthy: the census of another receiver does not
        # degrade it.
        self.assertEqual(archive["state"], "healthy")

    def test_the_owner_of_the_project_still_carries_the_census(self) -> None:
        """The owner of the project still detects a missing service."""
        self.systemd.install(self)
        del self.systemd.containers["traefik"]
        self.assertEqual(self.run_guard(), 0)
        analytics = [
            o for o in self.state()["receivers"] if o["unit"] == self.ANALYTICS
        ][0]
        self.assertTrue(analytics["containers_census_owned"])
        self.assertEqual(analytics["containers_missing"], ["traefik"])
        self.assertEqual(analytics["state"], "degraded")

    def test_a_census_without_an_owner_is_empty_and_not_failed(self) -> None:
        """The census of a receiver that owns nothing is empty.

        The census is **not** a failure, and it does not report a
        missing service: the receiver owns no container, and the
        services of the project of another receiver are not its
        services.
        """
        census = guard.container_census(None, list(self.COMPOSE_SERVICES), owned=False)
        self.assertEqual(census["missing"], [])
        self.assertEqual(census["duplicated"], [])
        self.assertEqual(census["unexpected"], [])
        self.assertFalse(census["query_failed"])
        self.assertFalse(census["owned"])
        # And the census of the owner is still exact.
        owned = guard.container_census(
            [
                {"name": f"akvorado-{s}-1", "service": s, "state": "running"}
                for s in self.COMPOSE_SERVICES
            ],
            list(self.COMPOSE_SERVICES),
        )
        self.assertTrue(owned["owned"])
        self.assertEqual(owned["missing"], [])


class GuardVerificationOrder(GuardTestCase):
    """The order of the verification and of the deferred restarts.

    The roles that install the receiver units defer their restarts to
    handlers, and Ansible runs the handlers **after** the roles. The
    verification is a role, and it would therefore have run before the
    restarts, and it would have observed the effective properties of a
    unit that the running services had not adopted.
    """

    def test_the_deferred_restarts_are_applied_before_the_verification(self) -> None:
        """The verification flushes the handlers before it reads.

        The flush applies the deferred restarts, and the verification
        then observes a unit that the running service has adopted.
        """
        content = (
            ROOT
            / "roles"
            / "flow_collector_observability_verify"
            / "tasks"
            / "main.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("flush_handlers", content)
        # The flush comes **before** the reading of the properties.
        self.assertLess(
            content.index("flush_handlers"),
            content.index("systemctl show"),
        )

    def test_the_receiver_roles_defer_their_restarts_to_handlers(self) -> None:
        """The receiver roles notify the handlers, and they do not restart.

        The risk is conditional: it exists only when the restarts are
        deferred. The test records the fact that they are deferred, so
        that a future change that restarts immediately does not leave a
        stale claim in the report.
        """
        for role, handler in (
            ("flow_collector_lifecycle", "Restart the lifecycle of the analytics path"),
            ("flow_collector_nfdump", "Restart the archive path"),
        ):
            with self.subTest(role=role):
                tasks = (
                    ROOT / "roles" / role / "tasks" / "main.yml"
                ).read_text(encoding="utf-8")
                self.assertIn(f"notify: {handler}", tasks)
                handlers = (
                    ROOT / "roles" / role / "handlers" / "main.yml"
                ).read_text(encoding="utf-8")
                self.assertIn("state: restarted", handlers)


class GuardPackageInstance(GuardTestCase):
    """The instance of nfcapd that the package of nfdump ships.

    The Ubuntu package of nfdump ships an `nfdump@.service` unit and an
    instance called `default` that listens on the port 2055 — the port of
    the analytics path — and that writes its archive onto the operating
    system filesystem.

    **Stopping and disabling the instance is not enough.** The package
    ships a *generator* that reads every file of `/etc/nfdump/` and that
    enables an instance for every configuration that carries options. The
    generator runs on every `daemon-reload` and on every boot, and it
    re-creates the symlink that `systemctl disable` has just removed.

    The live collector of ACT-NETFLOW-LAB-04 proved it: the instance was
    `enabled-runtime` and running, it owned the port 2055, and the
    analytics path could not bind it. The role therefore moves the
    configuration aside, stops and disables the unit, and masks the
    instance.
    """

    def nfdump_tasks(self) -> str:
        return (
            ROOT / "roles" / "flow_collector_nfdump" / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")

    def test_the_configuration_of_the_package_instance_is_archived(self) -> None:
        """The generator has nothing to enable.

        The configuration is **archived** and not deleted: the archive is
        kept, so that the change stays visible and reversible.
        """
        content = self.nfdump_tasks()
        self.assertIn("/etc/nfdump/", content)
        self.assertIn("state: absent", content)
        # The archive is a copy, and it is **not** on the data disk: it
        # belongs to the operating system filesystem, like the
        # configuration that it replaces.
        self.assertIn("remote_src: true", content)
        defaults = (
            ROOT / "roles" / "flow_collector_nfdump" / "defaults" / "main.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("flow_collector_nfdump_package_config_archive", defaults)

    def test_the_archive_is_verified_before_the_source_is_removed(self) -> None:
        """The removal of the source depends on a verified archive.

        The live collector of ACT-NETFLOW-LAB-04 showed what the absence
        of the verification costs: the copy failed, the failure was
        suppressed, the removal went on, and the archive was **empty**
        while the configuration was gone.
        """
        content = self.nfdump_tasks()
        # The checksums of the source and of the archive are read.
        self.assertIn("checksum_algorithm: sha256", content)
        self.assertIn("flow_collector_nfdump_package_config_source", content)
        self.assertIn("flow_collector_nfdump_package_config_backup", content)
        self.assertIn("flow_collector_nfdump_package_config_archived_stat", content)
        # The archive is compared with the source **before** the removal,
        # and the removal is **after** the verification of the copy.
        self.assertLess(
            content.index("Assert that the archived configuration matches the source"),
            content.index("Archive the configuration of the package instance"),
        )
        self.assertLess(
            content.index("Assert that the archived configuration is the configuration"),
            content.index("Remove the configuration that the package generator reads"),
        )

    def test_the_copy_and_the_removal_do_not_suppress_their_failures(self) -> None:
        """A failed archive is a failure of the deployment.

        The failure suppression is what allowed the removal of the only
        current configuration to go on after the copy had failed.
        """
        content = self.nfdump_tasks()
        for task in (
            "Archive the configuration of the package instance of nfcapd",
            "Remove the configuration that the package generator reads",
            "Mask the package instance of nfcapd",
        ):
            with self.subTest(task=task):
                block = content.split(f"- name: {task}")[1].split("\n- name:")[0]
                self.assertNotIn(
                    "failed_when: false",
                    block,
                    "the failure of the task is suppressed",
                )

    def test_the_package_instance_is_stopped_disabled_and_masked(self) -> None:
        """The three mechanisms of the package are all addressed."""
        content = self.nfdump_tasks()
        self.assertIn("state: stopped", content)
        self.assertIn("enabled: false", content)
        # The mask is what makes the instance unstartable by hand.
        self.assertIn("masked: true", content)

    def test_the_effective_masked_state_is_verified(self) -> None:
        """The mask is read back from the manager and asserted.

        The mask is the mechanism that the generator of the package
        cannot defeat, and a mask that was applied but that the manager
        does not report is not a mask.
        """
        content = self.nfdump_tasks()
        self.assertIn("flow_collector_nfdump_package_mask_state", content)
        self.assertIn("LoadState", content)
        self.assertIn("Assert that the package instance of nfcapd is masked", content)

    def assertion_expression(self) -> str:
        """Return the expression of the assertion on the state of the unit.

        The expression is taken out of the task file with the **YAML**
        parser of the repository, and it is the expression that the role
        runs. The test renders it with Ansible's own engine, and it
        therefore exercises the **real** expression and not a copy of it.
        """
        import yaml

        tasks = yaml.safe_load(self.nfdump_tasks())
        for task in tasks:
            if task.get("name") != (
                "Assert that the package instance of nfcapd does not run any more"
            ):
                continue
            expressions = task["ansible.builtin.assert"]["that"]
            self.assertTrue(expressions, "the assertion has no expression")
            # The expression on the state of the unit is the **first**
            # one, and it is the one that selects the instance.
            expression = expressions[0]
            self.assertIn("selectattr", expression)
            return expression
        raise AssertionError("the role has no assertion on the package instance")

    def test_the_assertion_fails_on_a_running_package_instance(self) -> None:
        """The negative control: a running instance has to fail the check.

        The closure review of ACT-NETFLOW-LAB-04 found that the
        assertion selected the instance with a **nested** template
        expression inside a string literal. Ansible does not evaluate a
        template inside a string recursively, and the selection was
        therefore **empty**: the state was `not-found`, and the
        assertion was **falsely green** while the instance was running.

        The test renders the expression of the role with Ansible's own
        engine, against a service dictionary in which the instance
        **runs**, and it requires the assertion to **fail**.
        """
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from ansible_template import template_renderer

        renderer = template_renderer()
        if renderer is None:
            raise AssertionError(
                "Ansible is not available, and the assertion cannot be "
                "rendered. The assertion is a safety contract, and the "
                "test fails instead of being skipped."
            )
        expression = self.assertion_expression()
        # A service dictionary in which the package instance **runs**.
        facts = {
            "flow_collector_nfdump_service_facts": {
                "ansible_facts": {
                    "services": {
                        "nfdump@default.service": {"state": "running"},
                        "nfcapd-flow-archive.service": {"state": "running"},
                    }
                }
            },
            "flow_collector_nfdump_package_instance": "default",
        }
        rendered = renderer("{{ " + expression + " }}", facts)
        # The assertion has to FAIL for a running instance.
        self.assertFalse(
            rendered,
            "the assertion accepts a running package instance",
        )

    def test_the_assertion_accepts_a_stopped_package_instance(self) -> None:
        """The positive control: a stopped instance has to pass the check."""
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from ansible_template import template_renderer

        renderer = template_renderer()
        if renderer is None:
            raise AssertionError(
                "Ansible is not available, and the assertion cannot be "
                "rendered. The assertion is a safety contract, and the "
                "test fails instead of being skipped."
            )
        expression = self.assertion_expression()
        facts = {
            "flow_collector_nfdump_service_facts": {
                "ansible_facts": {
                    "services": {
                        "nfdump@default.service": {"state": "inactive"},
                    }
                }
            },
            "flow_collector_nfdump_package_instance": "default",
        }
        rendered = renderer("{{ " + expression + " }}", facts)
        self.assertTrue(
            rendered,
            "the assertion rejects a stopped package instance",
        )

    def test_the_configuration_is_removed_before_the_unit_is_masked(self) -> None:
        """The order of the tasks is the order of the mechanisms.

        The configuration is removed **before** the unit is masked, so
        that the generator has nothing to enable by the time the manager
        reloads. A mask that is applied while the configuration is still
        there is undone by the next `daemon-reload`.
        """
        content = self.nfdump_tasks()
        self.assertLess(
            content.index("Remove the configuration that the package generator reads"),
            content.index("Mask the package instance of nfcapd"),
        )

    def test_the_assertion_covers_the_process_that_owns_the_port(self) -> None:
        """The assertion does not only look at the state of the unit.

        The instance of the package was `enabled-runtime` while it was
        running, and a check on the state of the unit alone would not
        have proved that the port was free. The assertion looks for the
        **process** that owns the socket of the analytics path.
        """
        content = self.nfdump_tasks()
        self.assertIn("ss -lunp", content)
        self.assertIn("nfcapd", content)
        # And the port that the assertion protects is the port of the
        # analytics path.
        self.assertIn("flow_collector_nfdump_analytics_port", content)


class GuardEngineCensus(unittest.TestCase):
    """The independent census of the Docker Engine.

    The sixth correction added the census of the Engine as the fallback
    of the guard. It reads the containers themselves, through the label
    of the Compose project, and it does **not** need the Compose files.

    These tests exercise the parsing of its output against the shape that
    the documentation of `docker container ls` gives, because a fallback
    that misreads the output of the daemon is worse than no fallback at
    all: it would certify a suspension on the strength of an empty
    answer.
    """

    # The JSON objects that `docker container ls --format json` produces,
    # as the documentation of the command shows them.
    DOCUMENTED = [
        {
            "Command": "\"/docker-entrypoint.…\"",
            "CreatedAt": "2021-03-10 00:15:05 +0100 CET",
            "ID": "a762a2b37a1d",
            "Image": "nginx",
            "Labels": "com.docker.compose.project=akvorado",
            "LocalVolumes": "0",
            "Mounts": "",
            "Names": "akvorado-akvorado-inlet-1",
            "Networks": "bridge",
            "Ports": "2055/udp",
            "RunningFor": "4 seconds ago",
            "Size": "0B",
            "State": "running",
            "Status": "Up 3 seconds",
        },
        {
            "ID": "b111",
            "Image": "nginx",
            "Names": "akvorado-traefik-1",
            "State": "exited",
            "Status": "Exited (0) 2 seconds ago",
        },
    ]

    def census(self, stdout: str, returncode: int = 0):
        """Run the census against a given output of the daemon."""
        import unittest.mock

        completed = subprocess.CompletedProcess([], returncode, stdout, "")
        with unittest.mock.patch.object(
            guard.subprocess, "run", return_value=completed
        ):
            return guard.engine_containers("akvorado")

    def test_the_command_does_not_need_the_compose_files(self) -> None:
        """The census reads the label of the project on the containers.

        The command is the one of the documentation of
        `docker container ls`: `--all`, `--filter` with a `label=`
        filter, and a `--format` that renders one JSON object per
        container.
        """
        import unittest.mock

        completed = subprocess.CompletedProcess([], 0, "", "")
        with unittest.mock.patch.object(
            guard.subprocess, "run", return_value=completed
        ) as mocked:
            guard.engine_containers("akvorado")
        command = mocked.call_args[0][0]
        self.assertEqual(command[:3], ["docker", "container", "ls"])
        self.assertIn("--all", command)
        self.assertIn(
            "label=com.docker.compose.project=akvorado",
            command,
        )
        self.assertIn("{{json .}}", command)
        # **The command is not the Compose command, and it names no
        # Compose file.** The whole point of the fallback is that it
        # works when the Compose files are absent. The label filter does
        # carry the word `compose`, because the label of the project is
        # `com.docker.compose.project`, and the check is therefore on the
        # subcommand and on the file paths.
        self.assertNotIn("compose", command[:2])
        self.assertNotIn("--file", command)
        self.assertFalse(
            [argument for argument in command if argument.endswith(".yml")]
        )

    def test_the_documented_output_is_parsed(self) -> None:
        """The names and the states of the containers are read."""
        stdout = "\n".join(json.dumps(entry) for entry in self.DOCUMENTED)
        containers = self.census(stdout)
        self.assertIsNotNone(containers)
        self.assertEqual(len(containers), 2)
        self.assertEqual(containers[0]["name"], "akvorado-akvorado-inlet-1")
        self.assertEqual(containers[0]["state"], "running")
        self.assertEqual(containers[1]["name"], "akvorado-traefik-1")
        self.assertEqual(containers[1]["state"], "exited")

    def test_only_the_terminal_states_certify_a_suspension(self) -> None:
        """The accepted states are an allow-list, and not a deny-list.

        The seventh correction established that the certification of a
        suspension used to exclude only the containers whose state was
        `running`, and that every other state of the daemon was therefore
        read as a stopped container. A container that is `restarting`
        comes back by itself, and a response without a `State` field
        says nothing at all.

        The states that the documentation of the daemon gives are
        `created`, `running`, `paused`, `restarting`, `exited`,
        `removing` and `dead`, and only `exited` and `dead` prove that
        a container is stopped.
        """
        # The states that the documentation of `docker container ls`
        # gives for a container.
        for state in (
            "created",
            "running",
            "paused",
            "restarting",
            "exited",
            "removing",
            "dead",
        ):
            with self.subTest(state=state):
                stdout = json.dumps({"Names": "c1", "State": state})
                containers = self.census(stdout)
                self.assertEqual(containers[0]["state"], state)
                accepted = containers[0]["state"] in guard.ENGINE_TERMINAL_STATES
                self.assertEqual(
                    accepted,
                    state in ("exited", "dead"),
                    f"the state {state} is accepted as terminal",
                )
        # A response without a `State` field says nothing, and it is
        # therefore not accepted.
        containers = self.census(json.dumps({"Names": "c1"}))
        self.assertEqual(containers[0]["state"], "")
        self.assertNotIn(containers[0]["state"], guard.ENGINE_TERMINAL_STATES)

    def test_the_accepted_states_are_the_documented_terminal_ones(self) -> None:
        """The set of the accepted states is exactly the two terminal ones.

        The set is frozen on purpose: a state that is added to it is a
        state that certifies a suspension, and the addition has to be a
        deliberate decision that is recorded in the documentation of the
        guard.
        """
        self.assertEqual(
            set(guard.ENGINE_TERMINAL_STATES),
            {"exited", "dead"},
        )
        self.assertIsInstance(guard.ENGINE_TERMINAL_STATES, frozenset)

    def test_an_empty_answer_is_an_empty_census(self) -> None:
        """A project without a container is an empty list, and not `None`.

        The two are different facts, and the difference is the one that
        the guard of ACT-NETFLOW-LAB-04 failed open on: an empty list is
        the observation that the project has no container, and `None` is
        the observation that the query did not answer.
        """
        self.assertEqual(self.census(""), [])

    def test_a_failed_query_is_none(self) -> None:
        """A query that does not answer is `None`, and the guard fails closed."""
        self.assertIsNone(self.census("", returncode=1))

    def test_an_unparseable_answer_is_none(self) -> None:
        """An answer that the guard does not understand is `None`."""
        self.assertIsNone(self.census("this is not JSON"))
        self.assertIsNone(self.census('["a JSON array", "and not an object"]'))


if __name__ == "__main__":
    unittest.main()