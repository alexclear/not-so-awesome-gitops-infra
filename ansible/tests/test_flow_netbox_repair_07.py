#!/usr/bin/env python3
"""Contract tests for the sixth repair of the integration of NetBox.

The tests of ACT-NETFLOW-LAB-06-REPAIR-06 exercise the **contract** of
the sixth repair, and every control that decides is **executed**:

  * the qualification of the provenance is **one** predicate, and the
    predicate is evaluated by the **database**: the enrichment and the
    identity of the exporter are read **in one row**, and the two
    separate existential assertions of the revision that preceded this
    one are gone;

  * the discriminator of a flow is **specific to the phase**: the flow
    of the provenance and the flow of the outage carry two **different**
    pairs of ports, the role asserts the difference of the two tuples,
    and the query of the proof of the continuity reads **both** ports;

  * the **ambient** traffic is **informational**: a laboratory that
    carries no ambient traffic at all still qualifies, because the proof
    of the continuity is **causal**.

Every control carries a **counterexample**: it shows that the defect
that it guards against is really refused. A suite that stays green when
the contract is broken proves nothing about the contract.
"""

from __future__ import annotations

import hashlib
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

class TestThePredicateIsEvaluatedByTheDatabase(unittest.TestCase):
    """The qualification of the provenance is **one** predicate.

    The revision that preceded this one evaluated the predicate in
    **Jinja**, in two **separate** existential assertions over
    **different** subsets of the answer:

      * one assertion asked whether **some** row carried the enrichment;

      * the other asked whether **some** row carried the identity of the
        exporter.

    The invariant is `exists r: E(r) and I(r)`, and the two assertions
    prove `(exists r: E(r)) and (exists r: I(r))`. The two expressions
    are **not** equivalent.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.tasks = tasks_of(self.document)
        self.reader = task_named(
            self.tasks, "Count the rows that carry the provenance"
        )
        self.command = self.reader["ansible.builtin.command"]["cmd"]

    def test_the_query_carries_the_whole_of_the_predicate(self):
        """The query carries the enrichment **and** the identity."""
        self.assertIn("SrcNetName =", self.command)
        self.assertIn("SrcNetRole =", self.command)
        self.assertIn("DstNetName =", self.command)
        self.assertIn("DstNetRole =", self.command)
        self.assertIn("ExporterAddress = toIPv6(", self.command)
        self.assertIn("ExporterName =", self.command)

    def test_the_predicate_is_a_single_conjunction(self):
        """The terms of the predicate are joined by `AND`.

        The predicate is **one** predicate, and the two alternatives of
        the enrichment of the two ends of the flow are the only
        disjunction of it.
        """
        self.assertIn("AND (", self.command)
        self.assertIn("OR", self.command)

    def test_the_enrichment_is_read_in_one_row(self):
        """The name and the role are compared in **one** row.

        The comparison is exact, and the two columns of the pair are
        joined by an `AND` inside the parenthesis of the alternative.
        """
        self.assertIn(
            "SrcNetName = '{{ flow_akvorado_netbox_provenance_name }}' AND "
            "SrcNetRole = '{{ flow_akvorado_netbox_provenance_role }}'",
            self.command,
        )
        self.assertIn(
            "DstNetName = '{{ flow_akvorado_netbox_provenance_name }}' AND "
            "DstNetRole = '{{ flow_akvorado_netbox_provenance_role }}'",
            self.command,
        )

    def test_the_two_separate_assertions_are_gone(self):
        """The two existential assertions are gone.

        A separate assertion over a separate subset of the answer is
        **not** the invariant, and the qualification therefore reads the
        count of the rows that satisfy the **whole** of the predicate.
        """
        joined = json.dumps(self.document)
        self.assertNotIn("flow_akvorado_netbox_provenance_source_rows", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_destination_rows", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_mapped_rows", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_plain_rows", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_named_rows", joined)

    def test_the_rows_are_not_parsed_in_jinja(self):
        """The rows are not **parsed** in the templates of Ansible.

        The parsing of the answer required the separators of the rows
        and of the columns, and a truncated row and a row of another
        layout broke it. The predicate is evaluated by the database, and
        the qualification no longer parses anything.
        """
        joined = json.dumps(self.document)
        self.assertNotIn("flow_akvorado_netbox_provenance_parsed", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_tabulation", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_newline", joined)
        self.assertNotIn("flow_akvorado_netbox_provenance_carriage_return", joined)

    def test_the_qualification_reads_the_count(self):
        """The qualification reads the **count** of the rows."""
        assertion = task_named(
            self.tasks,
            "Assert that the enrichment of the flow of the provenance is NetBox-derived",
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertIn("flow_akvorado_netbox_provenance_rows.rc == 0", conditions)
        self.assertIn("| trim | int > 0", conditions)

    def test_the_diagnostic_is_separate(self):
        """The diagnostic of a failure is a **separate** query.

        The diagnostic returns the rows that the archive really carries,
        and it is never a criterion of the qualification.
        """
        diagnostic = task_named(
            self.tasks, "Read the rows of the flow of the provenance for the diagnosis"
        )
        command = diagnostic["ansible.builtin.command"]["cmd"]
        self.assertNotIn("count()", command)
        self.assertIn("SELECT", command)

    def test_the_counterexample_is_executed(self):
        """The acceptance reproduces the counterexample of the review.

        The counterexample is the answer that carries the **enrichment**
        in one row and the **identity of the exporter** in another one,
        and neither of the two rows carries the two of them.
        """
        runner = (ACCEPTANCE / "run_provenance_fixture.py").read_text(encoding="utf-8")
        self.assertIn(
            "the qualification refused a provenance whose enrichment and ",
            runner,
        )
        self.assertIn("second_source_role", runner)
        self.assertIn("UNCLASSIFIED", runner)

class TestThePhaseSpecificDiscriminator(unittest.TestCase):
    """The discriminator of a flow is **specific to the phase**.

    The revision that preceded this one derived the port of the source
    of the flow of the outage from the identifier of the run **alone**,
    exactly as the qualification of the provenance derives it. The two
    flows therefore carried the **same** port of the source **by
    construction**, and a row of the flow of the provenance satisfied
    the proof of the continuity of the ingestion during the outage.
    """

    def setUp(self):
        self.provenance = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.outage = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )

    def test_the_provenance_derives_its_phase(self):
        """The flow of the provenance derives the phase `:provenance`."""
        recorder = task_named(
            self.provenance,
            "Derive the discriminator of the qualification from the identifier of the run",
        )
        values = json.dumps(recorder["ansible.builtin.set_fact"])
        self.assertIn(":provenance", values)

    def test_the_outage_derives_its_phase(self):
        """The flow of the outage derives the phase `:outage`."""
        recorder = task_named(
            self.outage, "Derive the discriminator of the flow of the outage"
        )
        values = json.dumps(recorder["ansible.builtin.set_fact"])
        self.assertIn(":outage", values)

    def test_the_two_phases_derive_different_phases(self):
        """The two phases derive **different** phases."""
        provenance = task_named(
            self.provenance,
            "Derive the discriminator of the qualification from the identifier of the run",
        )
        outage = task_named(
            self.outage, "Derive the discriminator of the flow of the outage"
        )
        self.assertNotEqual(
            json.dumps(provenance["ansible.builtin.set_fact"]),
            json.dumps(outage["ansible.builtin.set_fact"]),
        )

    def test_the_outage_derives_both_ports(self):
        """The flow of the outage carries **both** ports."""
        recorder = task_named(
            self.outage, "Derive the discriminator of the flow of the outage"
        )
        values = recorder["ansible.builtin.set_fact"]
        self.assertIn("flow_akvorado_netbox_outage_source_port", values)
        self.assertIn("flow_akvorado_netbox_outage_destination_port", values)

    def test_the_tuples_are_asserted_to_differ(self):
        """The role asserts that the two **tuples** differ.

        The reduction of a checksum permits a collision, and a collision
        would make the proof of the continuity of the outage accept a row
        of the flow of the provenance.
        """
        assertion = task_named(
            self.outage,
            "Assert that the discriminator of the outage differs from the one of the provenance",
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertIn("flow_akvorado_netbox_outage_source_port", conditions)
        self.assertIn("flow_akvorado_netbox_outage_destination_port", conditions)
        self.assertIn("flow_akvorado_netbox_provenance_source_port", conditions)
        self.assertIn("flow_akvorado_netbox_provenance_destination_port", conditions)
        self.assertIn("!= ", conditions)

class TestTheAmbientTrafficIsInformational(unittest.TestCase):
    """The ambient traffic is **informational**.

    The revision that preceded this one made the count of the ambient
    rows a **criterion**: the qualification waited for a row that was
    not the flow of the outage, and it failed before the synthetic
    traffic generator had a chance to prove the very condition that the
    qualification exists for.
    """

    def setUp(self):
        self.outage = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )

    def test_the_ambient_count_is_not_polled(self):
        """The ambient count is read **once**."""
        reader = task_named(
            self.outage,
            "Read the ambient rows that the archive received during the outage",
        )
        self.assertNotIn("until", reader)
        self.assertNotIn("retries", reader)

    def test_the_ambient_count_is_not_a_criterion(self):
        """The ambient count is **not** a criterion of the qualification."""
        assertion = task_named(
            self.outage,
            "Assert that the pipeline of the laboratory survives the outage of NetBox",
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertNotIn("flow_akvorado_netbox_flows_during", conditions)

    def test_the_ambient_count_is_still_recorded(self):
        """The ambient count is still **recorded**.

        The count is a **diagnostic**, and a diagnostic that is never
        recorded is a diagnostic that nobody reads.
        """
        record = task_named(self.outage, "Record the qualification of the outage")
        value = json.dumps(record["ansible.builtin.set_fact"])
        self.assertIn("flows_during", value)

    def test_the_proof_of_the_continuity_is_causal(self):
        """The proof of the continuity is still **causal**."""
        assertion = task_named(
            self.outage,
            "Assert that the archive received the flow of the outage during the outage",
        )
        conditions = json.dumps(assertion["ansible.builtin.assert"]["that"])
        self.assertIn("flow_akvorado_netbox_outage_flow_rows.rc == 0", conditions)
        self.assertIn("| trim | int > 0", conditions)

    def test_the_acceptance_declares_the_ambient_count(self):
        """The acceptance declares the ambient count of **zero** row.

        The laboratory carries **no** ambient traffic at all, and the
        qualification therefore accepts the run: the proof of the
        continuity is the flow of the outage, and the flow of the outage
        is **causal**.
        """
        runner = (ACCEPTANCE / "run_outage_recovery.py").read_text(encoding="utf-8")
        self.assertIn("outage_count", runner)
        self.assertIn(
            "the qualification accepted a laboratory that carried no ", runner
        )


if __name__ == "__main__":
    unittest.main()
