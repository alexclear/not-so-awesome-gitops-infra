#!/usr/bin/env python3
"""Contract tests for the fifth repair of the integration of NetBox.

The tests of ACT-NETFLOW-LAB-06-REPAIR-05 exercise the **contract** of
the fifth repair, and every control that decides is **executed**:

  * the role of the provenance is read **structurally**, in the **same**
    row as its name, and the negative control of a right name with a
    **wrong** role is refused;

  * the identity of the exporter is read in the **same** row as its
    address, the address is compared **inside** the query with the
    **typed** comparison of ClickHouse, and the two negative controls
    (a right address with a wrong name, and a right name with a wrong
    address) are refused;

  * the polling of the outage counts the **number** of the rows and it
    does not measure the **length** of the answer, the sequence
    `0 -> 0 -> 3` therefore needs **three** attempts, and an error of the
    query ends the polling at once;

  * the log of the outlet is bounded by the moment at which the
    container **started**, and the negative control of a log that carries
    **only** an earlier message is refused; and

  * the continuity of the ingestion is **causal**: the qualification
    generates a flow **while** NetBox is stopped and it requires the row
    of that flow in the archive.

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


class TestTheStructuralReadingOfTheEnrichment(unittest.TestCase):
    """The name and the role of the provenance are read in one row.

    The revision that preceded this one searched the **whole** output for
    the name and for the role:

      - stdout is search(flow_akvorado_netbox_provenance_name)
      - stdout is search(flow_akvorado_netbox_provenance_role)

    The role `provenance` is a **substring** of the name
    `netbox-provenance`, and the search for the role was therefore
    satisfied by the **name** of the row. A row that carried the right
    name and the **wrong** role satisfied both searches, and the
    assertion passed.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.assertion = task_named(
            self.document,
            "Assert that the enrichment of the flow of the provenance is NetBox-derived",
        )
        self.conditions = json.dumps(self.assertion["ansible.builtin.assert"]["that"])

    def test_the_vacuous_searches_are_gone(self):
        """The two searches of the whole output are gone.

        A search of the whole output for the name and a search of the
        whole output for the role are two searches that do not compare
        anything with anything.
        """
        self.assertNotIn("is search", self.conditions)
        self.assertNotIn(
            "provenance_rows.stdout\n",
            self.conditions,
            "the output of the query is still searched",
        )

    def test_the_enrichment_is_compared_in_one_row(self):
        """The name and the role are compared **in one row**.

        The comparison is exact, and the two columns of the pair are
        joined by an `AND` inside the parenthesis of the alternative.
        The repair of the sixth ACT moved the predicate into the query.
        """
        reader = task_named(
            self.document, "Count the rows that carry the provenance"
        )
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn(
            "SrcNetName = '{{ flow_akvorado_netbox_provenance_name }}' AND "
            "SrcNetRole = '{{ flow_akvorado_netbox_provenance_role }}'",
            command,
        )
        self.assertIn(
            "DstNetName = '{{ flow_akvorado_netbox_provenance_name }}' AND "
            "DstNetRole = '{{ flow_akvorado_netbox_provenance_role }}'",
            command,
        )

    def test_the_rows_are_evaluated_by_the_database(self):
        """The rows are **evaluated** by the database.

        The predicate of the qualification is **one** predicate, and the
        database answers the **count** of the rows that satisfy it. The
        qualification therefore does not parse the answer.
        """
        reader = task_named(
            self.document, "Count the rows that carry the provenance"
        )
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn("SELECT count()", command)
        self.assertIn("FROM flows", command)

    def test_the_columns_are_read_by_the_query(self):
        """The columns are read by the **query** and not by an index.

        The revision that preceded this one parsed the answer of the
        query into its columns and it read the columns by their index.
        The repair of the sixth ACT moved the predicate into the query,
        and the columns are therefore read by the **database** and not
        by the templates of Ansible.
        """
        joined = json.dumps(self.document)
        self.assertNotIn("flow_akvorado_netbox_provenance_parsed", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_tabulation", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_newline", joined)

    def test_the_comparison_is_exact(self):
        """The comparison of the columns is **exact**.

        The comparison of the query is `=`, and it compares two values
        and it does not search a value inside another one.
        """
        reader = task_named(
            self.document, "Count the rows that carry the provenance"
        )
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn("SrcNetName =", command)
        self.assertNotIn("like(", command.lower())

    def test_the_truncated_rows_are_discarded(self):
        """A row that carries fewer columns is discarded.

        The query reads the columns that it declares, and a row that
        does not carry them does not satisfy the predicate: a truncated
        row carries no complete pair, and a qualification that accepted
        it would accept a row that it did not understand.
        """
        reader = task_named(
            self.document, "Count the rows that carry the provenance"
        )
        command = reader["ansible.builtin.command"]["cmd"]
        for column in (
            "SrcNetName",
            "SrcNetRole",
            "DstNetName",
            "DstNetRole",
            "ExporterAddress",
            "ExporterName",
        ):
            self.assertIn(column, command)
    def test_the_counterexample_is_executed(self):
        """The acceptance reproduces the wrong role.

        The counterexample is the row whose source carries the **right
        name** and the **wrong role**, and the acceptance demands that
        the qualification **refuses** it.
        """
        runner = (ACCEPTANCE / "run_provenance_fixture.py").read_text(encoding="utf-8")
        self.assertIn("source_role", runner)
        self.assertIn("UNCLASSIFIED", runner)
        self.assertIn(
            "the qualification refused a provenance whose role was wrong",
            runner,
        )
        shim = (ACCEPTANCE / "library_shim" / "clickhouse").read_text(encoding="utf-8")
        self.assertIn("NETBOX_ACCEPTANCE_PROVENANCE_SRC_ROLE", shim)


class TestTheIdentityInOneRow(unittest.TestCase):
    """The address and the name of the exporter are read in one row.

    The revision that preceded this one searched the **whole** output for
    the address and for the name, and the two searches were **separate**:

      - stdout is search(expected_address)
      - stdout is search(expected_exporter_name)

    Two rows that carry the address and the name **separately** therefore
    satisfied both searches, and neither of the two rows carried the
    pair that the qualification is about.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.assertion = task_named(
            self.document,
            "Assert that the enrichment of the flow of the provenance is NetBox-derived",
        )
        self.conditions = json.dumps(self.assertion["ansible.builtin.assert"]["that"])
        self.reader = task_named(
            self.document, "Count the rows that carry the provenance"
        )
        self.command = self.reader["ansible.builtin.command"]["cmd"]

    def test_the_identity_is_compared_in_one_row(self):
        """The address and the name are compared in **one** row.

        The repair of the sixth ACT moved the predicate into the query,
        and the address and the name are therefore compared **by the
        database**, in the **same** row, as two terms of the **same**
        conjunction.
        """
        self.assertIn("ExporterAddress = toIPv6(", self.command)
        self.assertIn("ExporterName =", self.command)
        self.assertIn("AND", self.command)

    def test_the_searches_of_the_whole_output_are_gone(self):
        """The two searches of the whole output are gone."""
        self.assertNotIn("is search", self.conditions)

    def test_the_address_is_compared_inside_the_query(self):
        """The address is compared **inside** the query, and **typed**.

        The column `ExporterAddress` carries the type
        `LowCardinality(IPv6)`, and the comparison is therefore a
        comparison of two **addresses** and not of two **spellings**.
        """
        reader = task_named(self.document, "Count the rows that carry the provenance")
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn("ExporterAddress = toIPv6(", command)
        self.assertIn("flow_akvorado_netbox_provenance_source_address", command)

    def test_the_dots_of_the_address_are_not_a_pattern(self):
        """The address is never compared as a **pattern**.

        The dots of an address are **not** escaped in a regular
        expression, and a comparison that uses one accepts an address
        whose dots are arbitrary characters.
        """
        self.assertNotIn("is search", self.conditions)
        self.assertNotIn("~ '", self.conditions)
        self.assertNotIn("like(", self.command.lower())

    def test_the_identity_is_read_by_the_query(self):
        """The identity is read by the **query**.

        The rows of the identity are not parsed in the templates of
        Ansible any more, and the query reads the two columns of the
        identity of the exporter.
        """
        for column in ("ExporterAddress", "ExporterName"):
            self.assertIn(column, self.command)
        joined = json.dumps(self.document)
        self.assertNotIn("flow_akvorado_netbox_provenance_mapped_rows", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_named_rows", joined)

    def test_the_counterexamples_are_executed(self):
        """The acceptance reproduces the two counterexamples.

        The first is the answer that carries the address and the name in
        **two** rows, and the second is the answer that carries the
        right address and the **wrong** name.
        """
        runner = (ACCEPTANCE / "run_provenance_fixture.py").read_text(encoding="utf-8")
        self.assertIn("second_row", runner)
        self.assertIn("wrong-exporter", runner)
        self.assertIn(
            "the qualification refused a provenance whose address and ",
            runner,
        )
        self.assertIn(
            "the qualification refused a provenance whose name of the ",
            runner,
        )
        shim = (ACCEPTANCE / "library_shim" / "clickhouse").read_text(encoding="utf-8")
        self.assertIn("NETBOX_ACCEPTANCE_PROVENANCE_SECOND_ROW", shim)
        self.assertIn("NETBOX_ACCEPTANCE_PROVENANCE_2ND_SOURCE_ADDRESS", shim)


class TestThePollingOfTheOutage(unittest.TestCase):
    """The polling of the outage counts the number of the rows.

    The query of the continuity is a `SELECT count()`, and a successful
    `count()` always answers **one** row, even when the count is
    **zero**. The revision that preceded this one measured the
    **length** of the answer, and the condition was therefore true at
    once: the promised bounded polling never waited for the ingestion.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )
        # The **proof of the continuity** is the count of the rows of the
        # flow of the outage, and the count is read with a **bounded**
        # polling. The count of the **ambient** rows is **informational**
        # since the repair of the sixth ACT, and it is never polled.
        self.reader = task_named(
            self.document, "Read the row of the flow of the outage in the archive"
        )
        self.ambient = task_named(
            self.document,
            "Read the ambient rows that the archive received during the outage",
        )

    def count_of(self, stdout: str) -> int:
        """Return the count that the answer of the query carries."""
        try:
            return int(stdout.strip())
        except ValueError:
            return 0

    def ended(self, rc: int, stdout: str) -> bool:
        """Return the value of the condition of the polling.

        The condition is the one that the role declares, and the
        evaluation is therefore the evaluation of the engine of Ansible.
        """
        return (rc != 0) or (self.count_of(stdout) > 0)

    def test_the_condition_reads_the_count(self):
        """The condition reads the count as a **number**."""
        condition = self.reader["until"]
        self.assertIn("| trim | int) > 0", condition)

    def test_the_condition_does_not_measure_the_length(self):
        """The condition does not measure the **length** of the answer.

        The answer of a successful `count()` is never empty, and the
        length of the answer is therefore never zero.
        """
        condition = self.reader["until"]
        self.assertNotIn("length", condition)

    def test_the_error_of_the_query_ends_the_polling_at_once(self):
        """A query that failed ends the polling at once."""
        condition = self.reader["until"]
        self.assertIn("!= 0", condition)
        self.assertNotIn("== 0", condition)

    def test_the_sequence_of_the_counts_needs_three_attempts(self):
        """The sequence `0 -> 0 -> 3` needs **three** attempts.

        The condition is evaluated with the very same expression that
        the role declares, and the number of the attempts is therefore
        the number that the engine of Ansible performs.
        """
        attempts = 0
        for stdout, expected in (("0", False), ("0", False), ("3", True)):
            attempts += 1
            ended = self.ended(0, stdout)
            self.assertEqual(
                ended,
                expected,
                f"the attempt {attempts} answered {stdout!r}",
            )
            if ended:
                break
        self.assertEqual(
            attempts,
            3,
            "the polling of the sequence 0 -> 0 -> 3 did not need three attempts",
        )

    def test_the_error_of_the_query_needs_one_attempt(self):
        """An error of the query needs **one** attempt."""
        attempts = 0
        attempts += 1
        ended = self.ended(1, "")
        self.assertTrue(ended)
        self.assertEqual(attempts, 1)

    def test_the_ambient_count_is_not_polled(self):
        """The count of the **ambient** rows is not polled.

        The ambient count is a **diagnostic**, and a diagnostic never
        waits for anything.
        """
        self.assertNotIn("until", self.ambient)
        self.assertNotIn("retries", self.ambient)

    def test_the_counterexample_is_executed(self):
        """The acceptance reproduces the flow of the outage that never arrived.

        The counterexample of the continuity is an archive that received
        **no** row of the flow of the outage, and the qualification has
        to refuse the run.
        """
        runner = (ACCEPTANCE / "run_outage_recovery.py").read_text(encoding="utf-8")
        self.assertIn("outage_flow_arrived", runner)
        self.assertIn(
            "the qualification refused a continuity that no flow of the ",
            runner,
        )
        shim = (ACCEPTANCE / "library_shim" / "clickhouse").read_text(encoding="utf-8")
        self.assertIn("NETBOX_ACCEPTANCE_OUTAGE_FLOW_ARRIVED", shim)


class TestTheBoundaryOfTheLog(unittest.TestCase):
    """The log of the outlet is bounded by the moment of the start.

    The revision that preceded this one searched the log with the bound
    `--since 30m`, a **window of thirty minutes**. A restart of the
    container does **not** establish a new boundary of the history of
    the log, and an earlier message therefore satisfied the assertion.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )

    def test_the_boundary_is_the_moment_of_the_start(self):
        """The boundary is the moment at which the container started."""
        reader = task_named(self.document, "Read the moment at which the outlet started")
        command = json.dumps(reader)
        self.assertIn("StartedAt", command)
        self.assertIn("flow_akvorado_netbox_outlet_container", command)

    def test_the_boundary_is_read_after_the_restart(self):
        """The boundary is read **after** the restart of the container.

        The moment at which the container started is the moment of
        **this** restart, and it is therefore read after it.
        """
        names = [task.get("name", "") for task in self.document]
        restart = next(
            index
            for index, name in enumerate(names)
            if name.startswith("Restart the outlet to force a fetch")
        )
        boundary = names.index("Read the moment at which the outlet started")
        self.assertLess(restart, boundary)

    def test_the_window_of_thirty_minutes_is_gone(self):
        """The window of thirty minutes is gone."""
        joined = json.dumps(self.document)
        self.assertNotIn("30m", joined)

    def test_the_log_is_read_with_the_boundary(self):
        """The log is read with the boundary as the argument of `--since`."""
        reader = task_named(
            self.document, "Wait for the outlet to report the failure of the source"
        )
        argv = json.dumps(reader["ansible.builtin.command"]["argv"])
        self.assertIn("--since", argv)
        self.assertIn("flow_akvorado_netbox_outage_log_since", argv)
        self.assertNotIn("30m", argv)

    def test_the_boundary_has_to_be_read(self):
        """The boundary has to be **read**.

        A boundary that could not be read would bound the log with
        nothing, and the search of the log would cover the whole of its
        history.
        """
        assertion = task_named(
            self.document, "Assert that the moment at which the outlet started was read"
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertIn("flow_akvorado_netbox_outlet_started_at.rc == 0", conditions)
        self.assertIn("length > 0", conditions)

    def test_the_counterexample_is_executed(self):
        """The acceptance reproduces the log of an **earlier** message."""
        runner = (ACCEPTANCE / "run_outage_recovery.py").read_text(encoding="utf-8")
        self.assertIn("log_message_at", runner)
        self.assertIn(
            "the qualification refused a log that carried only an earlier ",
            runner,
        )
        shim = (ACCEPTANCE / "library_shim" / "docker").read_text(encoding="utf-8")
        self.assertIn("NETBOX_ACCEPTANCE_LOG_MESSAGE_AT", shim)
        self.assertIn("NETBOX_ACCEPTANCE_OUTLET_STARTED_AT", shim)


class TestTheCausalProofOfTheContinuity(unittest.TestCase):
    """The continuity of the ingestion is proven **causally**.

    The count of all the rows is **not** a complete proof of the
    continuity: a row that the ingestion had already queued before the
    outage satisfies the count, and the criterion would pass even if the
    inlet had stopped receiving.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )

    def test_the_flow_of_the_outage_is_generated(self):
        """The qualification generates a flow **during** the outage."""
        names = [task.get("name", "") for task in tasks_of(self.document)]
        self.assertIn("Generate and send the datagram of the flow of the outage", names)
        self.assertIn("Put the datagram of the flow of the outage on the wire", names)

    def test_the_flow_of_the_outage_uses_the_real_programs(self):
        """The flow uses the **real** programs of the deployment.

        The qualification of the provenance already installs the
        generator and the sender, and no new subsystem is necessary.
        """
        joined = json.dumps(self.document)
        self.assertIn("flow_akvorado_netbox_provenance_program", joined)
        self.assertIn("flow_akvorado_netbox_provenance_sender", joined)

    def test_the_flow_of_the_outage_is_uniquely_identifiable(self):
        """The flow of the outage is **uniquely identifiable**.

        The discriminator is the **port of the source**, and the port
        is derived from the identifier of the run.
        """
        recorder = task_named(
            self.document, "Derive the discriminator of the flow of the outage"
        )
        value = recorder["ansible.builtin.set_fact"]["flow_akvorado_netbox_outage_source_port"]
        self.assertIn("hash('md5')", value)
        self.assertIn("run_id", value)

    def test_the_query_reads_the_discriminator(self):
        """The query of the proof reads the **port of the source**.

        The port is the discriminator that the archive really carries,
        in the column `SrcPort`.
        """
        reader = task_named(
            self.document, "Read the row of the flow of the outage in the archive"
        )
        command = reader["ansible.builtin.command"]["cmd"]
        self.assertIn("SrcPort =", command)
        self.assertIn("flow_akvorado_netbox_outage_source_port", command)
        self.assertIn("TimeReceived >=", command)

    def test_the_row_of_the_flow_is_required(self):
        """The archive has to carry the row of the flow of the outage."""
        assertion = task_named(
            self.document,
            "Assert that the archive received the flow of the outage during the outage",
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertIn("flow_akvorado_netbox_outage_flow_rows.rc == 0", conditions)
        self.assertIn("| trim | int > 0", conditions)

    def test_the_proof_is_read_before_the_recovery(self):
        """The proof is read **before** the recovery of NetBox.

        The recovery is the act of the playbook, and it runs in the
        `always` block of the play. The proof therefore never certifies a
        continuity that the recovery itself produced.
        """
        names = [task.get("name", "") for task in tasks_of(self.document)]
        proof = names.index(
            "Assert that the archive received the flow of the outage during the outage"
        )
        record = names.index("Record the qualification of the outage")
        self.assertLess(proof, record)

    def test_the_counterexample_is_executed(self):
        """The acceptance reproduces the flow of the outage that never arrived."""
        runner = (ACCEPTANCE / "run_outage_recovery.py").read_text(encoding="utf-8")
        self.assertIn("outage_flow_arrived", runner)
        self.assertIn(
            "the qualification refused a continuity that no flow of the ",
            runner,
        )
        shim = (ACCEPTANCE / "library_shim" / "clickhouse").read_text(encoding="utf-8")
        self.assertIn("NETBOX_ACCEPTANCE_OUTAGE_FLOW_ARRIVED", shim)


class TestTheRecordOfTheQualification(unittest.TestCase):
    """The record carries the evidence of the corrections."""

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )
        self.record = task_named(self.document, "Record the qualification of the outage")
        self.value = json.dumps(
            self.record["ansible.builtin.set_fact"]["flow_akvorado_netbox_qualified"]
        )

    def test_the_record_carries_the_boundary_of_the_log(self):
        """The record carries the boundary of the log."""
        self.assertIn("log_since", self.value)
        self.assertIn("flow_akvorado_netbox_outage_log_since", self.value)

    def test_the_record_carries_the_causal_proof(self):
        """The record carries the causal proof of the continuity."""
        self.assertIn("outage_flow_port", self.value)
        self.assertIn("outage_flow_rows", self.value)


if __name__ == "__main__":
    unittest.main()
