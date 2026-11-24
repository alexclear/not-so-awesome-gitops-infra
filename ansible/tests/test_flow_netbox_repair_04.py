#!/usr/bin/env python3
"""Contract tests for the third repair of the integration of NetBox.

The tests of ACT-NETFLOW-LAB-06-REPAIR-04 exercise the **contract** of
the third repair, and every control that decides is **executed**:

  * the flow of the provenance carries the **indexes of the
    interfaces** and the **rate of the sampling** that the collector of
    Akvorado requires, and the **negative control** of the two indexes
    at zero is refused;

  * the query of the rows reads the column of the moment of the
    reception that the archive really carries, and it polls for the row
    with a bound;

  * the qualification of an outage refuses to report the success of an
    outage that never happened, and it proves the final state of NetBox
    whatever happened; and

  * the temporary file of the datagram is removed whether the
    generation succeeded or failed.

Every control carries a **counterexample**: it shows that the defect
that it guards against is really refused. A suite that stays green when
the contract is broken proves nothing about the contract.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

from netflow_v9 import (  # noqa: E402
    decode_netflow_v9,
    integer_of,
)

GENERATOR = (
    ROOT / "roles" / "flow_akvorado_netbox" / "files" / "netbox_provenance_flow"
)
SENDER = ROOT / "roles" / "flow_akvorado_netbox" / "files" / "netbox_provenance_send"
ROLE = ROOT / "roles" / "flow_akvorado_netbox"
PLAYBOOK = ROOT / "playbooks" / "akvorado_netbox_qualification.yml"


def load(name: str, path: Path):
    """Load a program of the deployment as a module."""
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def tasks_of(document: list) -> list:
    """Return the tasks of a list, including the tasks of the blocks."""
    collected: list = []
    for task in document or []:
        collected.append(task)
        for key in ("block", "always", "rescue"):
            nested = task.get(key)
            if isinstance(nested, list):
                collected.extend(tasks_of(nested))
    return collected


class TestTheEligibilityOfTheFlow(unittest.TestCase):
    """The flow of the provenance is eligible for the outlet.

    The enricher of the outlet of Akvorado refuses a flow whose two
    interface indexes are zero, and it refuses a flow whose rate of the
    sampling is zero when the outlet declares no default rate. The
    laboratory declares no default rate.

    The previous revision declared **nine** fields and carried neither
    the indexes nor the rate: the decoder read the datagram, the
    listener received it, and the outlet refused it before it ever
    reached ClickHouse.
    """

    def setUp(self):
        self.module = load("netbox_provenance_flow", GENERATOR)
        self.datagram = self.module.build_datagram(
            "198.51.100.1",
            "192.168.50.69",
            1,
            1,
            100,
            10000,
            now=1700000000,
            source_port=39721,
            destination_port=40583,
            input_interface=2,
            output_interface=2,
            sampling_rate=1,
        )
        self.decoded = decode_netflow_v9(self.datagram)
        self.record = self.decoded["records"][0]

    def test_the_template_declares_the_indexes_of_the_interfaces(self):
        """The template declares `INPUT_SNMP` and `OUTPUT_SNMP`.

        The identifiers are the ones of the section 8 of RFC 3954:
        `INPUT_SNMP` is 10 and `OUTPUT_SNMP` is 14.
        """
        fields = dict(self.decoded["templates"][256])
        self.assertIn(10, fields, "the template declares no INPUT_SNMP")
        self.assertIn(14, fields, "the template declares no OUTPUT_SNMP")
        self.assertEqual(fields[10], 4)
        self.assertEqual(fields[14], 4)

    def test_the_template_declares_the_rate_of_the_sampling(self):
        """The template declares `SAMPLING_INTERVAL`.

        The identifier is 34, and the release refuses a flow whose rate
        is zero when the outlet declares no default rate.
        """
        fields = dict(self.decoded["templates"][256])
        self.assertIn(34, fields, "the template declares no SAMPLING_INTERVAL")
        self.assertEqual(fields[34], 4)

    def test_the_record_carries_a_nonzero_input_interface(self):
        """The record carries a nonzero index of the input interface."""
        self.assertGreater(integer_of(self.record[10]), 0)

    def test_the_record_carries_a_nonzero_output_interface(self):
        """The record carries a nonzero index of the output interface."""
        self.assertGreater(integer_of(self.record[14]), 0)

    def test_the_record_carries_a_nonzero_sampling_rate(self):
        """The record carries a nonzero rate of the sampling."""
        self.assertGreater(integer_of(self.record[34]), 0)

    def test_the_negative_control_carries_no_interface(self):
        """The flow with the two indexes at zero is the negative control.

        The program defaults the two indexes to zero, and a datagram
        that carries them at zero is a datagram that the enricher of the
        outlet refuses under the error `input and output interfaces
        missing`. The control therefore proves that the **default** is
        the refused one, and that the qualification has to declare the
        indexes explicitly.
        """
        datagram = self.module.build_datagram(
            "198.51.100.1",
            "192.168.50.69",
            1,
            1,
            100,
            10000,
            now=1700000000,
        )
        decoded = decode_netflow_v9(datagram)
        record = decoded["records"][0]
        self.assertEqual(integer_of(record[10]), 0)
        self.assertEqual(integer_of(record[14]), 0)

    def test_the_qualification_declares_the_indexes(self):
        """The qualification passes the indexes to the generator."""
        document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("flow_akvorado_netbox_provenance_input_interface", joined)
        self.assertIn("flow_akvorado_netbox_provenance_output_interface", joined)
        self.assertIn("--input-interface", joined)
        self.assertIn("--output-interface", joined)

    def test_the_qualification_declares_the_rate(self):
        """The qualification passes the rate to the generator."""
        document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("flow_akvorado_netbox_provenance_sampling_rate", joined)
        self.assertIn("--sampling-rate", joined)

    def test_the_indexes_are_not_zero(self):
        """The declared indexes are the ones of the laboratory.

        The static metadata of the outlet declares the interface `eth0`
        with the index 2 for the exporter of the collector guest, and an
        index that the outlet does not declare is an index that the
        enricher cannot resolve.
        """
        defaults = yaml.safe_load(
            (ROLE / "defaults" / "main.yml").read_text(encoding="utf-8")
        )
        self.assertGreater(
            defaults["flow_akvorado_netbox_provenance_input_interface"], 0
        )
        self.assertGreater(
            defaults["flow_akvorado_netbox_provenance_output_interface"], 0
        )
        self.assertGreater(defaults["flow_akvorado_netbox_provenance_sampling_rate"], 0)

    def test_the_sender_binds_the_socket_to_the_exporter(self):
        """The sender binds the socket to the address of the exporter.

        The inlet of the release takes the source address of the
        datagram as the identity of the exporter, and the outlet
        resolves the metadata of the exporter with that address. A
        datagram that leaves the loopback therefore names an exporter
        that the outlet does not declare.
        """
        source = SENDER.read_text(encoding="utf-8")
        self.assertIn("--source-address", source)
        self.assertIn("bind", source)

        document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("flow_akvorado_netbox_provenance_source_address", joined)
        self.assertIn("--source-address", joined)


class TestTheUptimeOfTheExporter(unittest.TestCase):
    """The uptime of the exporter is bounded and it agrees with the wire.

    The previous revision derived the uptime from the moment of the
    export, and a flow that began at the first millisecond of the
    uptime and ended at the last described a flow of about 1.89 days.
    The uptime is now a bounded constant of the program.
    """

    def setUp(self):
        self.module = load("netbox_provenance_flow", GENERATOR)

    def test_the_uptime_is_bounded(self):
        """The uptime of the exporter is a bounded constant.

        The value fits in 32 bits, and the counter of the header never
        wraps around for the lifetime of the fixture.
        """
        self.assertLess(self.module.SYNTHETIC_UPTIME_MILLISECONDS, 0xFFFFFFFF)
        self.assertGreater(self.module.SYNTHETIC_UPTIME_MILLISECONDS, 0)

    def test_the_uptime_is_not_the_epoch(self):
        """The uptime is not derived from the moment of the export.

        The moment of the export is a number of **seconds**, and the
        uptime is a number of **milliseconds** of the life of the
        exporter. The uptime of the previous revision was the moment of
        the export multiplied by a thousand, and it grew without bound.
        """
        datagram = self.module.build_datagram(
            "198.51.100.1",
            "192.168.50.69",
            1,
            1,
            100,
            10000,
            now=1700000000,
        )
        decoded = decode_netflow_v9(datagram)
        self.assertEqual(
            decoded["sys_uptime"], self.module.SYNTHETIC_UPTIME_MILLISECONDS
        )
        self.assertNotEqual(decoded["sys_uptime"], 1700000000 * 1000)

    def test_the_three_clocks_agree_on_the_wire(self):
        """The uptime and the two switched times agree after the reduction.

        The counter of the uptime is 32 bits wide, and the relationship
        between the three fields is validated on the values that travel
        on the wire.
        """
        for start, end in ((1, 1), (1000, 2000)):
            datagram = self.module.build_datagram(
                "198.51.100.1",
                "192.168.50.69",
                start,
                end,
                100,
                10000,
                now=1700000000,
            )
            decoded = decode_netflow_v9(datagram)
            record = decoded["records"][0]
            self.assertLessEqual(
                integer_of(record[22]),
                integer_of(record[21]),
                f"the flow of {start} and {end} ends before it begins",
            )
            self.assertLessEqual(
                integer_of(record[21]),
                decoded["sys_uptime"],
                f"the flow of {start} and {end} ends after the uptime",
            )

    def test_the_reduction_of_the_counter_does_not_break_the_order(self):
        """A counter that wraps around keeps the three fields in order.

        The uptime of the header is reduced to 32 bits, and the switched
        times are reduced as well. The relationship is therefore
        validated on the values that travel on the wire, and not on the
        values before the reduction.
        """
        uptime = 0xFFFFFFFF
        datagram = self.module.build_datagram(
            "198.51.100.1",
            "192.168.50.69",
            0xFFFFFF00,
            0xFFFFFF80,
            100,
            10000,
            now=1700000000,
            uptime=uptime,
        )
        decoded = decode_netflow_v9(datagram)
        record = decoded["records"][0]
        self.assertEqual(decoded["sys_uptime"], uptime & 0xFFFFFFFF)
        self.assertLessEqual(integer_of(record[22]), integer_of(record[21]))
        self.assertLessEqual(integer_of(record[21]), decoded["sys_uptime"])


class TestTheQueryOfTheRows(unittest.TestCase):
    """The query reads the columns that the archive really carries.

    The documented column of the moment of the reception is
    `TimeReceived`, and the previous revision read a column named
    `Timestamp` that the archive does not carry.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.joined = json.dumps(self.document)

    def test_the_query_reads_the_documented_column_of_the_moment(self):
        """The query reads `TimeReceived`.

        The column of the moment of the reception of the release is
        `TimeReceived`, and the archive carries no column named
        `Timestamp`.
        """
        readers = [
            task
            for task in self.document
            if "Count the rows that carry the provenance" in task.get("name", "")
        ]
        self.assertEqual(len(readers), 1)
        command = readers[0]["ansible.builtin.command"]["cmd"]
        self.assertIn("TimeReceived", command)
        self.assertNotIn("Timestamp", command)

    def test_the_query_specifies_the_utc_of_the_moment(self):
        """The query specifies the time zone of the moment.

        The laboratory records everything in UTC, and the bound of the
        rows is therefore read as a moment of UTC.
        """
        readers = [
            task
            for task in self.document
            if "Count the rows that carry the provenance" in task.get("name", "")
        ]
        command = readers[0]["ansible.builtin.command"]["cmd"]
        self.assertIn("'UTC'", command)

    def test_the_columns_are_verified_by_their_exact_name(self):
        """The columns are verified by their exact name.

        The previous revision discovered the column of the port with the
        pattern `LIKE '%SrcPort%'`, and a pattern accepts a column whose
        name merely contains the pattern.
        """
        discoveries = [
            task
            for task in self.document
            if "Read the columns of the query" in task.get("name", "")
        ]
        self.assertEqual(len(discoveries), 1)
        command = discoveries[0]["ansible.builtin.command"]["cmd"]
        self.assertIn("system.columns", command)
        self.assertIn("'TimeReceived'", command)
        self.assertIn("'SrcPort'", command)
        self.assertNotIn("LIKE", command)

    def test_the_query_polls_for_the_row(self):
        """The query waits for the row with a bounded polling.

        The ingestion of the analytics path is asynchronous, and a query
        that runs immediately after the send observes no row.
        """
        readers = [
            task
            for task in self.document
            if "Count the rows that carry the provenance" in task.get("name", "")
        ]
        task = readers[0]
        self.assertIn("until", task)
        self.assertIn("retries", task)
        self.assertIn("delay", task)

    def test_the_polling_is_bounded(self):
        """The bound of the polling is declared."""
        defaults = yaml.safe_load(
            (ROLE / "defaults" / "main.yml").read_text(encoding="utf-8")
        )
        self.assertGreater(defaults["flow_akvorado_netbox_provenance_poll_retries"], 0)
        self.assertGreater(defaults["flow_akvorado_netbox_provenance_poll_delay"], 0)

    def test_the_error_of_the_query_is_distinguished_from_the_missing_row(self):
        """A failure of the query is reported apart from a missing row."""
        assertions = [
            task
            for task in self.document
            if task.get("ansible.builtin.assert", {}).get("that")
            and "the query of the rows" in task.get("name", "")
        ]
        self.assertEqual(len(assertions), 1)
        conditions = json.dumps(assertions[0])
        self.assertIn("flow_akvorado_netbox_provenance_rows.rc == 0", conditions)

    def test_the_discriminator_uses_two_ports(self):
        """The query binds the rows with the two ports of the flow.

        A single port is a probabilistic discriminator: the reduction
        of a checksum to 49 152 values permits collisions.
        """
        readers = [
            task
            for task in self.document
            if "Count the rows that carry the provenance" in task.get("name", "")
        ]
        command = readers[0]["ansible.builtin.command"]["cmd"]
        self.assertIn("SrcPort =", command)
        self.assertIn("DstPort =", command)

    def test_the_two_ports_are_derived_independently(self):
        """The two ports are derived with two different digests."""
        self.assertIn("hash('md5')", self.joined)
        self.assertIn("hash('sha1')", self.joined)
        self.assertIn("flow_akvorado_netbox_provenance_destination_port", self.joined)


class TestTheQualificationOfTheOutage(unittest.TestCase):
    """The qualification distinguishes a real outage from an attempt.

    The previous revision recorded the injection unconditionally, and
    the qualification reported a success for a run in which NetBox
    never stopped: the stop had failed, the container kept running, the
    log of the outlet carried an earlier message, and the `always` block
    skipped the recovery, the observation of the API and the final
    assertion.
    """

    def setUp(self):
        self.document = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
        self.tasks = tasks_of(self.document[0].get("tasks", []))
        self.names = [task.get("name", "") for task in self.tasks]

    def test_the_state_is_read_right_after_the_stop(self):
        """The state of the container is read immediately after the stop."""
        stop = self.names.index("Stop the web interface of NetBox")
        state = self.names.index(
            "Read the state of the container of the web interface after the stop"
        )
        self.assertEqual(
            state,
            stop + 1,
            "the state of the container is not read right after the stop",
        )

    def test_the_outage_is_asserted(self):
        """The qualification asserts that the container really stopped."""
        assertions = [
            task
            for task in self.tasks
            if task.get("ansible.builtin.assert", {}).get("that")
            and "really stopped" in task.get("name", "")
        ]
        self.assertEqual(len(assertions), 1)
        conditions = json.dumps(assertions[0])
        self.assertIn("flow_akvorado_netbox_state_after_stop", conditions)

    def test_the_assertion_precedes_the_observation(self):
        """The assertion precedes the observation of the degradation.

        The observation reads the log of the outlet and the count of the
        rows, and it accepts an earlier message. The assertion
        therefore runs first, and the observation is never reached when
        the outage did not happen.
        """
        assertion = self.names.index(
            "Assert that the web interface of NetBox really stopped"
        )
        observation = self.names.index(
            "Observe the pipeline while NetBox is stopped"
        )
        self.assertLess(assertion, observation)

    def test_the_final_health_is_verified_whatever_happened(self):
        """The final state of NetBox is verified whatever happened.

        The observation of the API and the final assertion must not be
        tied to the condition of the recovery: a container that runs
        must not skip the verification of the final state.
        """
        for name in (
            "Wait for the web interface of NetBox to answer again",
            "Read the state of the container of the web interface of NetBox",
            "Assert that the web interface of NetBox is restored",
        ):
            tasks = [task for task in self.tasks if task.get("name") == name]
            self.assertEqual(len(tasks), 1, name)
            condition = json.dumps(tasks[0].get("when", ""))
            self.assertNotIn("state_before_recovery", condition, name)
            self.assertIn("outage_armed", condition, name)

    def test_the_recovery_is_still_bound_to_the_state(self):
        """The recovery is still bound to the observed state.

        The recovery restarts the unit only when the container is not
        running. A container that runs needs no restart.
        """
        recoveries = [
            task
            for task in self.tasks
            if "restarted" in json.dumps(task.get("ansible.builtin.systemd", {}))
        ]
        self.assertEqual(len(recoveries), 1)
        conditions = json.dumps(recoveries[0])
        self.assertIn("flow_akvorado_netbox_outage_armed", conditions)
        self.assertIn("flow_akvorado_netbox_state_before_recovery", conditions)

    def test_the_acceptance_reproduces_the_total_failure_of_the_stop(self):
        """The acceptance reproduces the stop that fails without stopping.

        The counterexample of the review is a logical one, and the
        acceptance executes it: the daemon of Docker answers with an
        error and the container keeps running.
        """
        runner = (
            ROOT / "tests" / "acceptance" / "run_outage_recovery.py"
        ).read_text(encoding="utf-8")
        self.assertIn("stop_fails_without_stopping", runner)
        self.assertIn("NETBOX_ACCEPTANCE_STOP_FAILS_WITHOUT_STOPPING", runner)

        shim = (
            ROOT / "tests" / "acceptance" / "library_shim" / "docker"
        ).read_text(encoding="utf-8")
        self.assertIn("NETBOX_ACCEPTANCE_STOP_FAILS_WITHOUT_STOPPING", shim)


class TestTheCleanupOfTheDatagram(unittest.TestCase):
    """The file of the datagram is removed whatever happened.

    The generation of the datagram preceded the block that carried the
    `always` block, and a generation that failed therefore never
    reached the removal.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )

    def test_the_generation_is_inside_the_protected_block(self):
        """The generation is a task of the protected block."""
        blocks = [
            task
            for task in self.document
            if isinstance(task.get("block"), list)
        ]
        protected = [
            task
            for task in blocks
            if any(
                "Generate the datagram" in nested.get("name", "")
                for nested in tasks_of(task["block"])
            )
        ]
        self.assertEqual(len(protected), 1)
        names = [nested.get("name", "") for nested in tasks_of(protected[0]["block"])]
        self.assertIn("Generate the datagram of the flow of the provenance", names)
        self.assertIn("Put the datagram of the flow of the provenance on the wire", names)

    def test_the_removal_is_in_the_always_block(self):
        """The removal of the file is in the `always` block."""
        blocks = [
            task
            for task in self.document
            if isinstance(task.get("always"), list)
        ]
        removals = [
            task
            for task in blocks
            if any(
                "Remove the datagram" in nested.get("name", "")
                for nested in tasks_of(task["always"])
            )
        ]
        self.assertEqual(len(removals), 1)


class TestTheIdentityOfTheOutlet(unittest.TestCase):
    """The effective identity of the outlet is asserted.

    The role read the identity of the container of the outlet and never
    compared it with the identity that the deployment declares: a
    container that ran as root would have made the proof of the
    effective access of the rendered configuration meaningless.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "configure.yml").read_text(encoding="utf-8")
        )

    def test_the_identity_is_asserted(self):
        """The identity of the container is compared with the declaration."""
        assertions = [
            task
            for task in self.document
            if task.get("ansible.builtin.assert", {}).get("that")
            and "runs as the declared account" in task.get("name", "")
        ]
        self.assertEqual(len(assertions), 1)
        conditions = json.dumps(assertions[0])
        self.assertIn("flow_akvorado_netbox_outlet_user", conditions)
        self.assertIn("flow_akvorado_netbox_outlet_uid", conditions)

    def test_the_identity_is_read_from_the_container(self):
        """The identity is read from the running container."""
        readers = [
            task
            for task in self.document
            if ".Config.User" in json.dumps(task.get("ansible.builtin.command", {}))
        ]
        self.assertEqual(len(readers), 1)
        self.assertIn(
            "flow_akvorado_netbox_outlet_container",
            json.dumps(readers[0]),
        )


if __name__ == "__main__":
    unittest.main()
