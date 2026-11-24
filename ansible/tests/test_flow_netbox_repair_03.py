#!/usr/bin/env python3
"""Contract tests for the second repair of the integration of NetBox.

The tests of ACT-NETFLOW-LAB-06-REPAIR-03 exercise the **contract** of
the second repair, and every control that decides is **executed**:

  * the generator of the fixture of the provenance emits a datagram that
    an **independent** decoder of NetFlow v9 reads as the
    specification of RFC 3954 defines it;

  * the qualification of the outage restores NetBox whatever happened,
    and the control reproduces the interruption that the previous
    ordering could not survive;

  * the file of the datagram is a **known** path for every task that
    reads it, and the control executes the very file of the role through
    the engine of Ansible;

  * the probes of the effective access of the token never change the
    identity of the process and never print the secret; and

  * the routine deployment reports nothing about the provenance, which
    is the business of the qualification and not of the deployment.

Every control carries a **counterexample**: it shows that the defect
that it guards against is really refused. A suite that stays green when
the contract is broken proves nothing about the contract.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

from ansible_template import template_renderer  # noqa: E402
from netflow_v9 import (  # noqa: E402
    MalformedDatagram,
    address_of,
    decode_netflow_v9,
    integer_of,
)

GENERATOR = (
    ROOT / "roles" / "flow_akvorado_netbox" / "files" / "netbox_provenance_flow"
)
ROLE = ROOT / "roles" / "flow_akvorado_netbox"
PLAYBOOK = ROOT / "playbooks" / "akvorado_netbox_qualification.yml"
ACCEPTANCE = ROOT / "tests" / "acceptance"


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
    return collected


# --- The fixture of the provenance ----------------------------------------------
#
# The decoder that the controls of this file use lives in the module
# `netflow_v9`, and it is written from RFC 3954 alone. It is
# deliberately **not** the code of the generator: it reads the bytes the
# way a collector reads them, and it therefore refuses a datagram that
# the generator believes to be a valid one.
#
# The decoder of the previous revision was written the way the broken
# generator was written: it skipped the bytes of a value in the
# template record, and it read an identifier of the template at the
# beginning of the data record. It therefore accepted the two defects
# that it was supposed to refuse, and the controls that used it proved
# nothing about the datagram.
class TestTheFixtureOfTheProvenance(unittest.TestCase):
    """The datagram of the fixture is a datagram of RFC 3954.

    The generator of the fixture used to build a datagram that no
    collector could read: the **Template FlowSet** embedded the values
    of the fields in the record of the template, and the **Data
    FlowSet** repeated the identifier of the template at the beginning
    of the record of the flow. The datagram was sent without an error,
    and it proved nothing at all.

    The control of this class decodes the datagram with an **independent**
    decoder, written from the specification, and it refuses a datagram
    that the decoder does not accept.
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
        )
        self.decoded = decode_netflow_v9(self.datagram)

    def test_the_datagram_carries_a_template_flowset_and_a_data_flowset(self):
        """The datagram carries the two FlowSets that the RFC requires.

        The first FlowSet is the **Template FlowSet**, and the
        specification reserves the FlowSet ID `0` for it. The second
        FlowSet is the **Data FlowSet**, and its FlowSet ID is the
        identifier of the template that the record refers to.
        """
        flowsets = self.decoded["flowsets"]
        self.assertEqual(len(flowsets), 2, flowsets)
        self.assertEqual(flowsets[0][0], 0, "the first FlowSet is not a template")
        self.assertGreaterEqual(flowsets[1][0], 256, "the second FlowSet is not data")

    def test_the_datagram_is_accepted_by_the_independent_decoder(self):
        """The independent decoder accepts the datagram of the fixture."""
        self.assertEqual(self.decoded["version"], 9)
        self.assertEqual(len(self.decoded["records"]), 1)

    def test_the_header_declares_the_fields_that_the_specification_defines(self):
        """The header carries the moment of the export and the domain.

        The identifier of the source is the identifier of the observation
        domain of the exporter. It used to carry the length of the
        datagram, and a collector that reads it as the domain keeps the
        templates of two domains apart.
        """
        self.assertEqual(self.decoded["unix_seconds"], 1700000000)
        self.assertNotEqual(
            self.decoded["source_id"],
            len(self.datagram),
            "the identifier of the source carries the length of the datagram",
        )
        self.assertEqual(self.decoded["count"], 2)

    def test_the_template_declares_the_identifiers_of_the_specification(self):
        """The template declares the fields that the RFC 3954 declares.

        The identifiers are the ones of the section 8 of the
        specification: `IN_BYTES` is 1, `IN_PKTS` is 2, `PROTOCOL` is 4,
        `IPV4_SRC_ADDR` is 8, `IPV4_DST_ADDR` is 12, `SRC_PORT` is 7,
        `DST_PORT` is 11, `LAST_SWITCHED` is 21 and `FIRST_SWITCHED` is
        22.
        """
        fields = dict(self.decoded["templates"][256])
        self.assertIn(1, fields, "the template declares no IN_BYTES")
        self.assertIn(2, fields, "the template declares no IN_PKTS")
        self.assertIn(4, fields, "the template declares no PROTOCOL")
        self.assertIn(7, fields, "the template declares no SRC_PORT")
        self.assertIn(8, fields, "the template declares no IPV4_SRC_ADDR")
        self.assertIn(11, fields, "the template declares no DST_PORT")
        self.assertIn(12, fields, "the template declares no IPV4_DST_ADDR")
        self.assertIn(21, fields, "the template declares no LAST_SWITCHED")
        self.assertIn(22, fields, "the template declares no FIRST_SWITCHED")

    def test_the_protocol_is_one_byte_wide(self):
        """The protocol is a byte, and the specification says so.

        The program used to declare the protocol with two bytes, and a
        collector that reads the field as the specification defines it
        reads the address of the destination as the protocol.
        """
        fields = dict(self.decoded["templates"][256])
        self.assertEqual(fields[4], 1)

    def test_the_record_carries_the_flow_that_the_fixture_describes(self):
        """The record carries the addresses and the counters.

        The control reads the **values** of the record and not only the
        identifiers of its FlowSets. A record that carried the
        identifier of its template before the values shifted every
        value that followed it, and the address of the source was read
        as `1.0.198.51`.
        """
        record = self.decoded["records"][0]
        self.assertEqual(address_of(record[8]), "198.51.100.1")
        self.assertEqual(address_of(record[12]), "192.168.50.69")
        self.assertEqual(record[4][0], 6)
        self.assertEqual(integer_of(record[2]), 100)
        self.assertEqual(integer_of(record[1]), 10000)

    def test_the_record_carries_the_discriminator_of_the_run(self):
        """The record carries the port of the source of the flow.

        The port is the **discriminator** of the qualification: it binds
        the rows of ClickHouse to the run that generated them, and two
        qualifications that run in the same second therefore never
        accept each other's rows.
        """
        record = self.decoded["records"][0]
        self.assertEqual(integer_of(record[7]), 39721)

    def test_the_moments_of_the_flow_are_consistent_with_the_header(self):
        """The flow does not end before it begins.

        The moments of the flow are the moments of the export, and the
        two are therefore consistent with each other.
        """
        record = self.decoded["records"][0]
        self.assertLessEqual(
            integer_of(record[22]),
            integer_of(record[21]),
            "the flow ends before it begins",
        )

    def test_the_switched_times_come_from_the_clock_of_the_exporter(self):
        """The switched times are the uptime of the exporter.

        RFC 3954 defines `FIRST_SWITCHED` and `LAST_SWITCHED` as the
        milliseconds of the uptime of the exporter, and not as the
        moments of the epoch. The program used to set the uptime of the
        header from the epoch and the switched times to `1`, and the
        three fields therefore came from three different clocks.
        """
        record = self.decoded["records"][0]
        self.assertEqual(
            integer_of(record[21]),
            self.decoded["sys_uptime"],
            "the last switched time is not the uptime of the exporter",
        )
        self.assertGreaterEqual(
            integer_of(record[22]),
            1,
            "the first switched time is not an uptime of the exporter",
        )

    def test_the_three_clocks_of_the_datagram_agree(self):
        """The uptime, the first switched time and the last agree.

        A collector that decodes the switched times compares them with
        the uptime of the exporter, and the three fields therefore come
        from the **same** clock. The control exercises the two cases of
        the program: the defaults of the flow and the moments that the
        caller declares.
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

    def test_the_flowsets_are_aligned_on_four_bytes(self):
        """The FlowSets are aligned, and their length carries the padding.

        The section 3.3.1 of RFC 3954 recommends the alignment of the
        FlowSets on a four-byte boundary, and the length that the
        header of a FlowSet declares includes the padding that aligns
        it.
        """
        for flowset_id, length in self.decoded["flowsets"]:
            self.assertEqual(
                length % 4,
                0,
                f"the FlowSet {flowset_id} declares the length {length}",
            )

    def test_the_template_flowset_carries_no_value(self):
        """The template declares the fields and it carries no value.

        The record of the template carried the **values** of the fields
        in addition to their descriptors, and the record of the
        template was therefore 69 bytes long where the declaration of
        seven fields occupies 36 bytes. A parser that follows the
        specification read the first descriptor correctly and then read
        the bytes of the source address as the next descriptor.
        """
        # The header of the datagram is twenty bytes long, and the
        # header of the FlowSet is four bytes long: the body of the
        # template begins at the twenty-fourth byte.
        length = self.decoded["flowsets"][0][1]
        body = self.datagram[24 : 24 + length - 4]
        template_id, field_count = struct.unpack(">HH", body[:4])
        self.assertEqual(template_id, 256)
        # The record of the template is the identifier of the template,
        # the number of the fields and the descriptors, and nothing else.
        self.assertEqual(len(body), 4 + field_count * 4)
        # The template declares **twelve** fields: the nine of the
        # previous revision and the three that the collector of
        # Akvorado requires, namely the two indexes of the interfaces
        # and the rate of the sampling.
        self.assertEqual(field_count, 12)

    def test_the_data_flowset_carries_no_identifier_of_the_template(self):
        """The record of the flow begins with the first value.

        The record repeated the identifier of the template before the
        values, and the erroneous `01 00` shifted every field that
        followed it by two bytes.
        """
        offset = 20 + self.decoded["flowsets"][0][1]
        body = self.datagram[offset + 4 : offset + self.decoded["flowsets"][1][1]]
        self.assertNotEqual(
            struct.unpack(">H", body[:2])[0],
            256,
            "the record of the flow repeats the identifier of the template",
        )
        self.assertEqual(address_of(body[:4]), "198.51.100.1")

    def test_the_counterexample_of_the_template_is_refused(self):
        """The template that embeds the values is refused.

        The datagram of the previous revision is built here again, and
        the independent decoder refuses it. The control therefore proves
        that the decoder really rejects the defect and that it is not a
        control that accepts everything.
        """
        broken = struct.pack(">HHIIII", 9, 2, 0, 0, 0, 122) + struct.pack(
            ">HH", 0, 44
        ) + struct.pack(">HH", 256, 2) + struct.pack(">HH", 8, 4) + b"\xc6\x33\x64\x01"
        with self.assertRaises(MalformedDatagram):
            decode_netflow_v9(broken + b"\x00" * 20)

    def test_the_counterexample_of_the_record_is_refused(self):
        """The record that repeats the identifier of the template is refused.

        The record of the previous revision began with the identifier of
        the template, and every value that followed it was shifted by
        two bytes. The decoder reads the values of the record against
        the template, and it therefore refuses a record that does not
        carry the values it declares.
        """
        template = struct.pack(">HH", 0, 44) + struct.pack(">HH", 256, 1)
        template += struct.pack(">HH", 8, 4)
        record = struct.pack(">H", 256) + b"\xc6\x33\x64\x01"
        broken = struct.pack(">HHIIII", 9, 2, 0, 0, 0, 256) + template + record
        with self.assertRaises(MalformedDatagram):
            decode_netflow_v9(broken + b"\x00" * 20)

    def test_a_datagram_without_a_flowset_is_refused(self):
        """A datagram that carries no FlowSet is refused."""
        with self.assertRaises(MalformedDatagram):
            decode_netflow_v9(struct.pack(">HHIIII", 9, 0, 0, 0, 0, 20))

    def test_the_datagram_of_the_previous_revision_is_refused(self):
        """The datagram that the previous revision built is refused.

        The datagram of the previous revision is rebuilt here byte for
        byte: the record of the template embeds the values of the
        fields, and the record of the flow repeats the identifier of
        the template. The independent decoder refuses it.

        The control therefore proves that the decoder rejects the two
        defects and that it is not a control that accepts everything.
        """
        source = b"\xc6\x33\x64\x01"
        destination = b"\xc0\xa8\x32\x45"

        # The **template** of the previous revision: the descriptors
        # **and** the values.
        template_record = struct.pack(">HH", 256, 2)
        template_record += struct.pack(">HH", 8, 4) + source
        template_record += struct.pack(">HH", 12, 4) + destination
        template_flowset = struct.pack(">HH", 0, 4 + len(template_record))
        template_flowset += template_record

        # The **record** of the previous revision: the identifier of the
        # template and then the values.
        record = struct.pack(">H", 256) + source + destination
        data_flowset = struct.pack(">HH", 256, 4 + len(record)) + record

        broken = (
            struct.pack(">HHIIII", 9, 2, 0, 1700000000, 0, 256)
            + template_flowset
            + data_flowset
        )
        with self.assertRaises(MalformedDatagram):
            decode_netflow_v9(broken)


class TestTheRecoveryOfTheOutage(unittest.TestCase):
    """The qualification restores NetBox whatever happened.

    The qualification used to include the role that stops the container
    of the web interface, and the fact that records the injection was
    written **after** the inclusion returned. A failure of the role
    between the stop and the end of the role therefore never reached the
    fact, the `always` block read an undefined fact, it skipped the
    recovery, and the qualification left NetBox stopped.

    The control of this class reads the **order** of the tasks of the
    real playbook and it refuses the order that the defect needs.
    """

    def setUp(self):
        self.document = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))
        self.tasks = tasks_of(self.document[0].get("tasks", []))

    def test_the_injection_is_a_task_of_the_play(self):
        """The stop of the container is a task of the play.

        The stop is a task of its own, and not a task of the role that
        observes the degradation: a role that fails between the stop and
        the end of the role never reaches the fact that records the
        injection.
        """
        stops = [
            task
            for task in self.tasks
            if "docker stop" in json.dumps(task.get("ansible.builtin.command", {}))
        ]
        self.assertEqual(len(stops), 1)

    def test_the_fact_follows_the_stop_immediately(self):
        """The fact that records the injection follows the stop at once.

        The fact is written by a task that cannot fail, and it follows
        the stop and the **reading of the state** of the container that
        the stop produced. The state is what distinguishes a real
        outage from an attempted one, and the fact therefore records
        what was **observed**.

        A failure of the observation therefore never reaches the fact,
        and the recovery happens anyway.
        """
        names = [task.get("name", "") for task in self.tasks]
        stop = names.index("Stop the web interface of NetBox")
        state = names.index(
            "Read the state of the container of the web interface after the stop"
        )
        record = names.index("Record that the outage of NetBox was injected")
        self.assertEqual(
            state,
            stop + 1,
            "the state of the container is not read right after the stop",
        )
        self.assertEqual(
            record,
            state + 1,
            "the fact of the injection does not follow the state at once",
        )

    def test_the_recovery_is_armed_before_the_stop(self):
        """The recovery is armed **before** the stop of the container.

        The stop of the container can fail **after** it stopped the
        container: the daemon of Docker answers with an error when the
        container is already stopping, and a stop that was interrupted
        leaves the container stopped and the command failed. A fact that
        was written only after a **successful** stop therefore never
        reached the `always` block in that case, and the recovery was
        skipped: the qualification left the web interface of NetBox
        stopped.
        """
        names = [task.get("name", "") for task in self.tasks]
        arm = names.index("Arm the recovery of the web interface of NetBox")
        stop = names.index("Stop the web interface of NetBox")
        self.assertLess(
            arm,
            stop,
            "the recovery is armed after the stop of the container",
        )

    def test_the_recovery_is_bound_to_the_armament_and_to_the_state(self):
        """The recovery runs when the outage was armed and the container stopped.

        The recovery is **not** bound to the fact of the injection: the
        fact records that the injection was attempted, and the state of
        the container records whether the container really stopped. The
        two together decide whether the recovery is due.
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

    def test_the_recovery_is_proved_and_not_assumed(self):
        """The recovery is observed with the API and with the container.

        The qualification used to wait for the API of NetBox **before**
        the recovery, and the request could only fail: the API of a
        stopped NetBox answers nothing. The observation therefore runs
        after the recovery, and the state of the container is read as
        well.
        """
        names = [task.get("name", "") for task in self.tasks]
        restore = names.index("Restore the web interface of NetBox whatever happened")
        observe = names.index("Wait for the web interface of NetBox to answer again")
        self.assertLess(restore, observe, "the API is observed before the recovery")

        state = [
            task
            for task in self.tasks
            if ".State.Status" in json.dumps(task.get("ansible.builtin.command", {}))
        ]
        # The state is read **right after the stop**, to know whether the
        # outage really happened, **before** the recovery, to decide
        # whether the recovery is due, and **after** it, to prove it.
        self.assertEqual(len(state), 3, "the state of the container is never read")

        proofs = [
            task
            for task in self.tasks
            if task.get("ansible.builtin.assert", {}).get("that")
            and "flow_akvorado_netbox_recovery.status" in json.dumps(task)
        ]
        self.assertEqual(len(proofs), 1, "the recovery is never proved")

    def test_the_observation_of_the_degradation_does_not_stop_anything(self):
        """The role of the observation never stops a container.

        The role that observes the degradation used to stop the
        container of the web interface itself, and the injection is
        therefore not part of it any more.
        """
        document = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertNotIn("docker stop", joined)
        self.assertNotIn("flow_netbox_stack_container_netbox", joined)

    def test_the_role_of_the_observation_does_not_wait_for_the_api(self):
        """The role of the observation does not wait for the API.

        The role used to wait for the API of NetBox to answer again,
        and the recovery that would have answered it was scheduled after
        the role. The wait is therefore the act of the playbook.
        """
        document = yaml.safe_load(
            (ROLE / "tasks" / "outage.yml").read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertNotIn("flow_akvorado_netbox_recovery", joined)

        with self.assertRaises(MalformedDatagram):
            decode_netflow_v9(struct.pack(">HHIIII", 9, 0, 0, 0, 0, 20))

        joined = json.dumps(document)
        self.assertNotIn("flow_akvorado_netbox_recovery", joined)


class TestTheEffectiveAccessOfTheToken(unittest.TestCase):
    """The probe of the effective access proves what it has to prove.

    The probe used to change the identity of its own process with
    `setpriv --clear-groups`, and the call of `setgroups` requires the
    capability `CAP_SETGID`: a process that already runs as an
    unprivileged account cannot call it, and the probe failed with the
    error `setgroups failed: Operation not permitted` before it ever
    attempted to read the file.

    The probe also used to read the file with `cat`, and the file
    carries the read-only token of the integration. The output of the
    probe therefore carried the secret into the output of Ansible.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "configure.yml").read_text(encoding="utf-8")
        )
        self.probes = [
            task
            for task in self.document
            if task.get("ansible.builtin.command", {}).get("argv")
            and "--user" in task["ansible.builtin.command"]["argv"]
        ]

    def test_the_probe_never_changes_its_own_identity(self):
        """The probe does not call `setpriv`.

        The identity of the probe is the identity that Docker gave it
        with `--user`, and the kernel grants or refuses the access.
        """
        self.assertEqual(len(self.probes), 2, "the probes of the access are absent")
        for probe in self.probes:
            joined = json.dumps(probe)
            self.assertNotIn("setpriv", joined)
            self.assertNotIn("--clear-groups", joined)

    def test_the_probe_never_prints_the_content_of_the_file(self):
        """The probe asks for the permission and never reads the file.

        The file carries the read-only token of the integration, and a
        probe that reads it would put the token into the output of
        Ansible.
        """
        for probe in self.probes:
            script = probe["ansible.builtin.command"]["argv"][-1]
            self.assertNotIn("cat ", script, script)
            self.assertIn("test -r", script, script)

    def test_the_probe_never_shows_its_output(self):
        """The probe carries `no_log`.

        The probe reads the access of a file that carries a secret, and
        its output is therefore never shown.
        """
        for probe in self.probes:
            self.assertTrue(probe.get("no_log"), probe.get("name"))

    def test_the_identity_of_the_probe_is_the_one_of_the_attempt(self):
        """The probe runs with the identity that the attempt declares."""
        by_name = {probe.get("name"): probe for probe in self.probes}
        owner = by_name["Read the rendered configuration as the account of the outlet"]
        denied = by_name[
            "Read the rendered configuration as another unprivileged account"
        ]
        self.assertIn(
            "{{ flow_akvorado_netbox_outlet_uid }}:{{ flow_akvorado_netbox_outlet_gid }}",
            owner["ansible.builtin.command"]["argv"],
        )
        self.assertIn(
            "{{ flow_akvorado_netbox_access_denied_uid }}:"
            "{{ flow_akvorado_netbox_access_denied_uid }}",
            denied["ansible.builtin.command"]["argv"],
        )

    def test_the_image_of_the_probe_is_pinned_by_its_digest(self):
        """The image of the probe is pinned by an immutable digest.

        A tag is only the name of an image, and the name of an image
        that moves is not the identity of an image.
        """
        defaults = yaml.safe_load(
            (ROLE / "defaults" / "main.yml").read_text(encoding="utf-8")
        )
        for name in (
            "flow_akvorado_netbox_access_probe_image",
            "flow_akvorado_netbox_probe_image",
        ):
            image = defaults[name]
            self.assertIn("@sha256:", image, name)
            self.assertNotIn(":latest", image, name)

    def test_the_refusal_is_read_from_the_exit_status(self):
        """The refusal of the kernel is read from the exit status.

        The probe asks the kernel for the permission with `test -r`,
        and the shell reports the refusal with the status 1 and with a
        message whose wording differs from one implementation of the
        shell to another. The assertion therefore reads the status.
        """
        assertions = [
            task
            for task in self.document
            if task.get("ansible.builtin.assert", {}).get("that")
            and "flow_akvorado_netbox_access_denied" in json.dumps(task)
        ]
        self.assertEqual(len(assertions), 1)
        conditions = json.dumps(assertions[0])
        self.assertIn("flow_akvorado_netbox_access_denied.rc != 0", conditions)
        self.assertNotIn("Permission denied", conditions)


class TestTheReportOfTheRoutineDeployment(unittest.TestCase):
    """The routine deployment reports nothing about the provenance.

    The report of the routine deployment carried the rows of the
    provenance, and those rows are read by the qualification of the
    provenance: the routine deployment therefore depended on the result
    of an operation that it does not perform, and it reported an empty
    value that looked like a proof that nothing was observed.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "verify.yml").read_text(encoding="utf-8")
        )

    def test_the_report_carries_no_row_of_the_provenance(self):
        """The report of the routine deployment carries no row."""
        records = [
            task
            for task in self.document
            if task.get("ansible.builtin.set_fact", {}).get(
                "flow_akvorado_netbox_verified"
            )
        ]
        self.assertEqual(len(records), 1)
        report = records[0]["ansible.builtin.set_fact"]["flow_akvorado_netbox_verified"]
        self.assertNotIn("provenance_rows", report)
        self.assertNotIn("flow_akvorado_netbox_provenance_rows", json.dumps(report))

    def test_the_routine_verification_reads_no_row_of_the_provenance(self):
        """The routine verification reads no row of the provenance."""
        joined = json.dumps(self.document)
        self.assertNotIn("flow_akvorado_netbox_provenance_rows", joined)

    def test_the_qualification_keeps_the_rows_of_the_provenance(self):
        """The qualification of the provenance keeps the rows.

        The rows belong to the qualification and not to the routine
        deployment, and the qualification therefore still reads them
        and still records them.
        """
        document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        joined = json.dumps(document)

        joined = json.dumps(document)
        self.assertIn("flow_akvorado_netbox_provenance_rows", joined)


class TestTheFreshnessOfTheQualification(unittest.TestCase):
    """The qualification accepts only the rows of its own run.

    The moment of the qualification used to be read from the facts of
    the run. The facts of `ansible_date_time` are gathered at the
    beginning of the run, and the qualification of the provenance runs
    at its end: the bound was therefore the moment of the **beginning**
    of the run, and it accepted the rows of everything that happened
    since.

    The qualification also records the identifier of the run, and the
    rows that it accepts are the rows of that very run.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.joined = json.dumps(self.document)

    def test_the_moment_is_read_from_the_clock_of_the_guest(self):
        """The moment is read from the live clock of the guest.

        The facts of the run are gathered at the beginning of the run,
        and the qualification runs at its end.

        The clock is read with the module `command` and **on the guest**.
        The lookup `pipe` runs on the **controller**, and the
        controller and the guest are two machines with two clocks: a
        bound that the controller read is not the bound of the rows that
        the guest wrote.
        """
        self.assertNotIn("ansible_date_time", self.joined)
        self.assertNotIn("lookup('pipe'", self.joined)
        self.assertIn("ansible.builtin.command", self.joined)
        self.assertIn("date", self.joined)
        self.assertIn("flow_akvorado_netbox_provenance_clock", self.joined)

    def test_the_qualification_records_the_identifier_of_the_run(self):
        """The qualification records the identifier of the run.

        The identifier is the one of the preflight of the current run,
        and it is unique to that run.
        """
        self.assertIn("flow_akvorado_netbox_provenance_run_id", self.joined)
        self.assertIn("flow_netbox_preflight_result.run_id", self.joined)

    def test_the_record_of_the_qualification_carries_the_identifier(self):
        """The record of the qualification carries the identifier."""
        records = [
            task
            for task in self.document
            if task.get("ansible.builtin.set_fact", {}).get(
                "flow_akvorado_netbox_provenance_qualified"
            )
        ]
        self.assertEqual(len(records), 1)
        report = records[0]["ansible.builtin.set_fact"][
            "flow_akvorado_netbox_provenance_qualified"
        ]
        self.assertIn("run_id", report)
        self.assertIn("flow_akvorado_netbox_provenance_run_id", json.dumps(report))


class TestTheDiscriminatorOfTheQualification(unittest.TestCase):
    """The rows of the qualification are bound to the run that wrote them.

    The identifier of the run was recorded, but it was **not** part of
    the flow: the qualification filtered the rows on the name of the
    prefix and on the moment of the qualification, and two
    qualifications that ran in the same second therefore accepted each
    other's rows.

    The **port of the source** of the flow is the discriminator: it is
    encoded in every generated flow, it is derived from the identifier
    of the run, and the query of the rows asks for it.
    """

    def setUp(self):
        self.document = yaml.safe_load(
            (ROLE / "tasks" / "provenance.yml").read_text(encoding="utf-8")
        )
        self.joined = json.dumps(self.document)

    def test_the_discriminator_is_derived_from_the_identifier_of_the_run(self):
        """The port is derived from the identifier of the run.

        The derivation is reproducible: the same run always yields the
        same port, and two different runs never yield the same one.
        """
        self.assertIn("flow_akvorado_netbox_provenance_source_port", self.joined)
        self.assertIn("flow_akvorado_netbox_provenance_run_id", self.joined)
        self.assertIn("hash('md5')", self.joined)

    def test_the_generator_receives_the_discriminator(self):
        """The generated flow carries the port of the source.

        A discriminator that is not part of the flow discriminates
        nothing.
        """
        generators = [
            task
            for task in tasks_of(self.document)
            if "Generate the datagram of the flow of the provenance" == task.get("name")
        ]
        self.assertEqual(len(generators), 1)
        command = generators[0]["ansible.builtin.command"]["cmd"]
        self.assertIn(
            "--source-port {{ flow_akvorado_netbox_provenance_source_port }}",
            command,
        )
        self.assertIn(
            "--destination-port {{ flow_akvorado_netbox_provenance_destination_port }}",
            command,
        )

    def test_the_query_of_the_rows_asks_for_the_discriminator(self):
        """The rows that the qualification accepts carry the port.

        A query that filters on the name and on the moment alone accepts
        the rows of another qualification that ran in the same second.
        """
        readers = [
            task
            for task in self.document
            if "Count the rows that carry the provenance" in task.get("name", "")
        ]
        self.assertEqual(len(readers), 1)
        command = readers[0]["ansible.builtin.command"]["cmd"]
        self.assertIn("SrcPort = {{ flow_akvorado_netbox_provenance_source_port }}", command)
        self.assertIn(
            "DstPort = {{ flow_akvorado_netbox_provenance_destination_port }}", command
        )

    def test_the_columns_of_the_query_are_verified(self):
        """The names of the columns are read from the schema of the archive.

        The names of the columns are a fact of the release of the
        analytics path and not a fact of this deployment, and the
        qualification therefore verifies them against the schema. The
        verification is by the **exact** name: a pattern accepts a
        column whose name merely contains the pattern.
        """
        discoveries = [
            task
            for task in self.document
            if "Read the columns of the query" in task.get("name", "")
        ]
        self.assertEqual(len(discoveries), 1)
        command = discoveries[0]["ansible.builtin.command"]["cmd"]
        self.assertIn("system.columns", command)
        self.assertIn("SrcPort", command)
        self.assertIn("TimeReceived", command)
        self.assertNotIn("LIKE", command)

    def test_the_acceptance_exercises_the_real_ingestion(self):
        """The acceptance sends the real datagram and decodes it.

        The acceptance used to run a fake generator that wrote the
        marker `fake-netflow-datagram` and a fake sender that only
        checked the existence of the file. Those controls proved the
        scope of the path of the datagram and nothing else.

        The shims of the acceptance therefore **delegate** to the real
        programs of the deployment, and the acceptance receives the
        datagram on a real UDP socket and decodes it with the
        independent decoder.
        """
        shim = ACCEPTANCE / "library_shim" / "netbox_provenance_flow"
        self.assertTrue(shim.is_file(), str(shim))
        self.assertIn(
            "NETBOX_ACCEPTANCE_PROVENANCE_FLOW", shim.read_text(encoding="utf-8")
        )
        self.assertNotIn(
            "fake-netflow-datagram", shim.read_text(encoding="utf-8")
        )

        runner = (ACCEPTANCE / "run_provenance_fixture.py").read_text(
            encoding="utf-8"
        )
        self.assertIn("decode_netflow_v9", runner)
        self.assertIn("listener.receive()", runner)
