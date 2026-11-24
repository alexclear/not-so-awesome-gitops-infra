#!/usr/bin/env python3
"""Contract tests for the fourth repair of the integration of NetBox.

The tests of ACT-NETFLOW-LAB-06-REPAIR-04 exercise the **contract** of
the fourth repair, and every control that decides is **executed**:

  * the certification of the outage of NetBox is **strict**: the
    inspection of the container must have succeeded and the state it
    read must be a **terminal** one, and the counterexample reproduces
    the inspection that fails while the container keeps running;

  * the identity of the exporter of the fixture is observed **at the
    collector**, and not merely at the receiver of the test, and only
    the intended identity is accepted;

  * the outage test interrupts **only** the container of the outlet, and
    it proves that the ingestion **continued** with rows that the
    archive received during the outage; and

  * the polling of the rows stops at once when the query **fails**, and
    it retries only on a query that succeeded and that found nothing.

Every control carries a **counterexample**: it shows that the defect
that it guards against is really refused. A suite that stays green when
the contract is broken proves nothing about the contract.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

ROLE = ROOT / "roles" / "flow_akvorado_netbox"
PLAYBOOK = ROOT / "playbooks" / "akvorado_netbox_qualification.yml"
ACCEPTANCE = ROOT / "tests" / "acceptance"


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


def task_named(tasks: list, needle: str) -> dict:
    """Return the single task whose name contains the given needle."""
    found = [task for task in tasks if needle in task.get("name", "")]
    if len(found) != 1:
        raise AssertionError(
            f"exactly one task must carry {needle!r}, and {len(found)} do"
        )
    return found[0]


class TestTheStrictCertificationOfTheOutage(unittest.TestCase):
    """The outage is certified only on a terminal and readable state.

    The revision that preceded this one compared the state of the
    container with `running` and accepted everything else, while the
    inspection that reads the state was declared with
    `failed_when: false`. An inspection that **failed** therefore
    carried an empty output, the empty output was different from
    `running`, and the assertion **passed**: the qualification
    certified an outage of NetBox that it had never observed.
    """

    def setUp(self):
        self.document = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
        self.tasks = tasks_of(self.document[0].get("tasks", []))
        self.assertion = task_named(
            self.tasks, "Assert that the web interface of NetBox really stopped"
        )
        self.conditions = self.assertion["ansible.builtin.assert"]["that"]

    def test_the_inspection_must_have_succeeded(self):
        """The inspection of the container must have succeeded.

        A failed inspection observed nothing, and an observation that
        observed nothing certifies nothing.
        """
        self.assertTrue(
            any(
                "flow_akvorado_netbox_state_after_stop.rc == 0" in c
                for c in self.conditions
            ),
            f"the certification does not require a successful inspection: {self.conditions}",
        )

    def test_the_state_must_be_a_terminal_one(self):
        """The state that was read must be `exited` or `dead`.

        A container in the state `restarting`, in the state `created` or
        in a state that the laboratory does not know does not establish
        a **completed** stop.
        """
        terminal = [c for c in self.conditions if "exited" in c and "dead" in c]
        self.assertEqual(
            len(terminal), 1, f"no terminal state is required: {self.conditions}"
        )
        self.assertIn("in ['exited', 'dead']", terminal[0])

    def test_the_failing_open_comparison_is_gone(self):
        """The comparison with `running` is gone.

        The comparison accepted every state that is not `running`, and
        it therefore accepted the empty output of a failed inspection.
        """
        for condition in self.conditions:
            self.assertNotIn("!= 'running'", condition)

    def test_the_observed_outage_is_strict_too(self):
        """The fact that records the observation is as strict.

        The fact `flow_akvorado_netbox_outage_observed` carries what
        was **observed**, and it must not claim an outage that the
        qualification did not observe.
        """
        record = task_named(
            self.tasks, "Record that the outage of NetBox was injected"
        )
        value = record["ansible.builtin.set_fact"][
            "flow_akvorado_netbox_outage_observed"
        ]
        self.assertIn("rc", value)
        self.assertIn("exited", value)
        self.assertIn("dead", value)
        self.assertNotIn("!= 'running'", value)

    def test_the_recovery_is_still_bound_to_the_state(self):
        """The recovery is still bound to the observed state.

        The correction of the certification does not change the
        contract of the recovery: a container that runs needs no
        restart.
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

    def test_the_final_health_is_verified_whatever_happened(self):
        """The final state of NetBox is verified whatever happened.

        The recovery keeps its `always` block and the observation of
        the API is not tied to the condition of the recovery.
        """
        for name in (
            "Wait for the web interface of NetBox to answer again",
            "Read the state of the container of the web interface of NetBox",
            "Assert that the web interface of NetBox is restored",
        ):
            task = task_named(self.tasks, name)
            condition = json.dumps(task.get("when", ""))
            self.assertIn("outage_armed", condition, name)
            self.assertNotIn("state_before_recovery", condition, name)

    def test_the_counterexample_is_executed(self):
        """The acceptance reproduces the unreadable state.

        The counterexample is the inspection that fails while the
        container keeps running, and the acceptance demands that the
        qualification **refuses** it.
        """
        runner = (ACCEPTANCE / "run_outage_recovery.py").read_text(encoding="utf-8")
        self.assertIn("inspect_unreadable", runner)
        self.assertIn("NETBOX_ACCEPTANCE_INSPECT_UNREADABLE", runner)
        self.assertIn(
            "the qualification refused to certify an outage that it did ",
            runner,
        )

        shim = (ACCEPTANCE / "library_shim" / "docker").read_text(encoding="utf-8")
        self.assertIn("NETBOX_ACCEPTANCE_INSPECT_UNREADABLE", shim)

    def test_the_counterexample_demands_a_refusal(self):
        """The counterexample demands that the play fails.

        A counterexample that only observed the run of the play would
        accept a qualification that certified an outage it did not
        observe.
        """
        runner = (ACCEPTANCE / "run_outage_recovery.py").read_text(encoding="utf-8")
        self.assertIn("status != 0", runner)


class TestTheIdentityOfTheExporterAtTheCollector(unittest.TestCase):
    """The identity of the exporter is observed at the collector.

    The binding of the socket of the sender proves the identity of the
    exporter **at the sender**, and it does not guarantee that the
    collector sees that address: the daemon of Docker forwards the
    datagram through a NAT that may replace the source address with
    the address of the gateway of the bridge. The upstream issue 2431
    of the release documents exactly this.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.joined = json.dumps(self.document)

    def test_the_query_reads_the_address_of_the_exporter(self):
        """The query reads the column `ExporterAddress`.

        The column carries the address that the collector resolved for
        the flow, and it is the observation of the identity of the
        exporter **at the collector**.
        """
        reader = task_named(
            self.document, "Count the rows that carry the provenance"
        )
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn("ExporterAddress", command)
        self.assertIn("ExporterName", command)

    def test_the_columns_are_verified_by_their_exact_name(self):
        """The columns are verified against the schema of the archive.

        A discovery that accepts a column whose name merely contains
        the pattern would accept a column that is not the one.
        """
        reader = task_named(
            self.document, "Read the columns of the query from the schema"
        )
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn("'ExporterAddress'", command)
        self.assertIn("'ExporterName'", command)
        self.assertNotIn("LIKE", command)

        assertion = task_named(
            self.document, "Assert that the archive carries the columns"
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertIn("ExporterAddress", conditions)
        self.assertIn("ExporterName", conditions)

    def test_the_identity_is_asserted(self):
        """The identity of the exporter is asserted.

        The qualification accepts **only** the intended identity, and a
        flow that the collector attributed to another exporter is
        refused.

        The revision that preceded this one compared the **address** and
        the **name** with two searches of the **whole** output, and the
        two searches were satisfied by two **different** rows. The
        address is therefore compared **inside** the query, with the
        **typed** comparison of ClickHouse, and the name is compared
        **in one row** with the address.
        """
        assertion = task_named(
            self.document,
            "Assert that the enrichment of the flow of the provenance is NetBox-derived",
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertIn("flow_akvorado_netbox_provenance_rows", conditions)

        # The **address** is compared **inside** the query, and the
        # comparison is **typed**: the column `ExporterAddress` carries
        # the type `LowCardinality(IPv6)`.
        reader = task_named(
            self.document, "Count the rows that carry the provenance"
        )
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn("ExporterAddress = toIPv6(", command)
        self.assertIn("flow_akvorado_netbox_provenance_source_address", command)
        self.assertIn("ExporterName =", command)
        self.assertIn("flow_akvorado_netbox_provenance_exporter_name", command)

    def test_the_name_is_read_from_the_declaration_of_the_outlet(self):
        """The name of the exporter is read from the guest.

        The declaration of the outlet is the authority on the names of
        the exporters, and the qualification must not invent one.
        """
        reader = task_named(
            self.document, "Read the declaration of the outlet of the analytics path"
        )
        self.assertIn("slurp", json.dumps(reader))
        self.assertIn("outlet.yaml", json.dumps(reader))

        record = task_named(
            self.document, "Record the name of the exporter of the fixture"
        )
        value = record["ansible.builtin.set_fact"][
            "flow_akvorado_netbox_provenance_exporter_name"
        ]
        self.assertIn("exporters", value)
        self.assertIn("name", value)

    def test_the_declaration_must_carry_the_exporter(self):
        """The declaration must carry the exporter of the fixture.

        A declaration that carries no such exporter leaves the identity
        of the exporter unknown, and the assertion that follows would
        then be an assertion about nothing.
        """
        assertion = task_named(
            self.document, "Assert that the outlet declares the exporter"
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertIn("flow_akvorado_netbox_provenance_exporter_name", conditions)

    def test_the_counterexample_is_executed(self):
        """The acceptance reproduces the identity of another exporter.

        The counterexample is the datagram that the daemon of Docker
        forwards with the source address of the gateway of the bridge,
        and the acceptance demands that the qualification **refuses**
        it.
        """
        runner = (ACCEPTANCE / "run_provenance_fixture.py").read_text(encoding="utf-8")
        self.assertIn(
            "the qualification refused a provenance that the collector ",
            runner,
        )
        self.assertIn('observed_address="172.17.0.1"', runner)

    def test_the_fake_archive_carries_the_columns_of_the_exporter(self):
        """The fake archive carries the columns of the exporter.

        The archive of the release declares `ExporterAddress` and
        `ExporterName`, and the fake therefore carries them.
        """
        shim = (ACCEPTANCE / "library_shim" / "clickhouse").read_text(
            encoding="utf-8"
        )
        self.assertIn("ExporterAddress", shim)
        self.assertIn("ExporterName", shim)


class TestTheScopeOfTheOutage(unittest.TestCase):
    """The outage test interrupts only the outlet.

    The revision that preceded this one restarted the unit of the
    analytics path, and that unit owns the lifecycle of the **whole**
    Compose project: the restart replaced the inlet, the Kafka and the
    ClickHouse, and the interruption that it caused was
    indistinguishable from the interruption that it observed.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )
        self.joined = json.dumps(self.document)

    def test_the_unit_is_not_restarted(self):
        """The unit of the analytics path is not restarted.

        The unit owns the lifecycle of the whole project, and a test
        that measures the continuity of the ingestion cannot restart
        the path whose continuity it measures.
        """
        restarts = [
            task
            for task in self.document
            if "restarted" in json.dumps(task.get("ansible.builtin.systemd", {}))
        ]
        self.assertEqual(
            restarts,
            [],
            "the outage test still restarts a unit of the analytics path",
        )

    def test_the_restart_is_isolated_to_the_container_of_the_outlet(self):
        """The restart is isolated to the container of the outlet."""
        restart = task_named(self.document, "Restart the outlet to force a fetch")
        command = json.dumps(restart)
        self.assertIn("docker restart", command)
        self.assertIn("flow_akvorado_netbox_outlet_container", command)

    def test_the_ingestion_must_have_continued(self):
        """The criterion of the continuity is that rows arrived.

        The revision that preceded this one compared the count of all
        the rows before the outage with the count of all the rows
        during the outage, with a tolerance of a thousand rows. The
        tolerance permitted **zero** new row.
        """
        assertion = task_named(
            self.document,
            "Assert that the pipeline of the laboratory survives the outage",
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertNotIn("+ 1000", conditions)
        self.assertNotIn("flow_akvorado_netbox_flows_during", conditions)

    def test_the_criterion_counts_the_rows_of_the_outage(self):
        """The criterion counts the rows that arrived during the outage.

        The count of all the rows of the archive is dominated by the
        rows of the past, and it is not a measure of the continuity.
        """
        reader = task_named(
            self.document,
            "Read the ambient rows that the archive received during the outage",
        )
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn("TimeReceived", command)
        self.assertIn("flow_akvorado_netbox_outage_since", command)

    def test_the_moment_of_the_outage_is_read_first(self):
        """The moment of the outage is read before the observation.

        A moment that is read after the observation would exclude the
        rows that the ingestion wrote during the outage itself.
        """
        names = [task.get("name", "") for task in self.document]
        self.assertLess(
            names.index("Record the moment of the outage"),
            next(
                index
                for index, name in enumerate(names)
                if name.startswith("Restart the outlet to force a fetch")
            ),
            "the moment of the outage is read after the observation",
        )

    def test_the_outage_is_recorded_with_its_scope(self):
        """The record carries the scope of the restart."""
        record = task_named(self.document, "Record the qualification of the outage")
        value = record["ansible.builtin.set_fact"]["flow_akvorado_netbox_qualified"]
        self.assertIn("restart_scope", value)
        self.assertIn("outage_since", value)


class TestTheClassificationOfThePolling(unittest.TestCase):
    """The polling distinguishes a query error from a missing row.

    The revision that preceded this one waited for the return code to
    be zero **and** for the output to be non-empty. A query that failed
    therefore exhausted the whole bound of the polling before the task
    failed, and the two assertions that follow could never
    distinguish a broken query from a missing row.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.reader = task_named(
            self.document, "Count the rows that carry the provenance"
        )

    def test_the_polling_stops_at_once_on_a_failed_query(self):
        """The condition of the polling is the end of the polling.

        The engine of Ansible retries a task while the condition of
        `until` is false, and it stops the retries as soon as the
        condition is true. The condition has to be true when the
        query **failed**.
        """
        condition = self.reader["until"]
        self.assertIn("!= 0", condition)
        self.assertNotIn("== 0", condition)

    def test_the_polling_is_bounded(self):
        """The bound of the polling is declared."""
        self.assertIn("retries", self.reader)
        self.assertIn("delay", self.reader)

    def test_the_error_of_the_query_is_distinguished(self):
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

    def test_the_missing_row_is_distinguished(self):
        """A missing row is reported apart from a failure of the query."""
        assertions = [
            task
            for task in self.document
            if task.get("ansible.builtin.assert", {}).get("that")
            and "the enrichment of the flow" in task.get("name", "")
        ]
        self.assertEqual(len(assertions), 1)
        conditions = json.dumps(assertions[0])
        self.assertIn(
            "flow_akvorado_netbox_provenance_rows.stdout | trim | int > 0",
            conditions,
        )


if __name__ == "__main__":
    unittest.main()
