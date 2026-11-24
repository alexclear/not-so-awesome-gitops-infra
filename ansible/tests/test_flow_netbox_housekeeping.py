#!/usr/bin/env python3
"""Contract tests for the housekeeping of the sixth ACT.

The review of ACT-NETFLOW-LAB-06-REPAIR-06 accepted the three
architectural corrections and asked for three **housekeeping** items
before the live deployment:

  * the task that reads the declaration of the outlet of the analytics
    path reads a file that carries the **Bearer token** of the service
    identity of NetBox, and the task declared **no** `no_log`: the
    verbose output of Ansible therefore printed the base64 of the
    secret, and the log of the run outlives the run itself;

  * three files of the candidate carried an **extra blank line** at the
    end of the file, and the patch therefore failed
    `git diff --cached --check`;

  * the evidence of the digest was **not bound** to the state of the
    tree: the digest that LEAMAS reads is `.factory/gate-summary.json`,
    and the candidate carried no such file.

Every control that decides is **executed**: the proof of the secret is
a real run of the engine of Ansible against a declaration that carries a
**token of its own**, and the counterexample removes the `no_log` from a
**copy** of the file and shows that the token then reaches the output.
A suite that stays green when the contract is broken proves nothing
about the contract.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

ROLE = ROOT / "roles" / "flow_akvorado_netbox"

# The token that the fixture of the proof carries. It is a token of the
# **fixture**, and it is not a secret of the laboratory: the proof only
# has to show that a string that the declaration carries never reaches
# the output of the engine.
FIXTURE_TOKEN = "0123456789abcdefSENTINEL-TOKEN-OF-THE-FIXTURE"

# The files of the role that read the declaration of the outlet.
PROVENANCE = ROLE / "tasks" / "provenance.yml"
CONFIGURE = ROLE / "tasks" / "configure.yml"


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


def slurp_tasks(path: Path) -> list:
    """Return the tasks of a file that read a file with `slurp`."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [task for task in tasks_of(document) if "ansible.builtin.slurp" in task]


class TestTheSecretNeverReachesTheOutput(unittest.TestCase):
    """The declaration of the outlet carries a secret, and it is read quietly.

    The declaration of the outlet of the analytics path carries the
    **Bearer token** of the service identity of NetBox: the template
    `outlet-netbox.yaml.j2` writes the header of the source of NetBox
    into it. The answer of a `slurp` is the **base64** of the file, and
    the verbose output of Ansible prints the answer of every task.

    The revision that preceded this one read the declaration with a
    `slurp` that declared **no** `no_log`, and the base64 of the token
    therefore reached the output of the run.
    """

    def setUp(self):
        self.provenance = slurp_tasks(PROVENANCE)
        self.configure = slurp_tasks(CONFIGURE)

    def test_the_declaration_is_read_by_a_slurp(self):
        """The declaration is really read with a `slurp`.

        The control is **executed** against the real file of the role,
        and the reader is therefore really the one that carries the
        answer of the engine.
        """
        self.assertTrue(self.provenance)
        self.assertTrue(self.configure)

    def test_the_reader_of_the_provenance_is_quiet(self):
        """The reader of the declaration of the provenance is quiet.

        The task that reads the declaration carries `no_log`, and the
        answer of the `slurp` therefore never reaches the output.
        """
        for task in self.provenance:
            self.assertTrue(
                task.get("no_log") is True,
                "the slurp that reads the declaration of the outlet must "
                "carry `no_log: true`",
            )

    def test_the_reader_of_the_configuration_is_quiet(self):
        """The reader of the existing declaration is quiet.

        The file `configure.yml` reads **the same** declaration of the
        outlet, and the file carries the same token. A reader that is
        quiet in one file and loud in the other one exposes the secret
        through the other file.
        """
        for task in self.configure:
            self.assertTrue(
                task.get("no_log") is True,
                "the slurp that reads the existing declaration of the "
                "outlet must carry `no_log: true`",
            )

    def test_the_template_of_the_declaration_carries_the_token(self):
        """The declaration of the outlet really carries the token.

        The control is only meaningful when the file that is read
        really carries a secret, and the template proves it.
        """
        template = (
            ROLE / "templates" / "outlet-netbox.yaml.j2"
        ).read_text(encoding="utf-8")
        self.assertIn("Authorization", template)
        self.assertIn("flow_netbox_security_integration_token", template)


class TestTheEngineReallyKeepsTheSecretQuiet(unittest.TestCase):
    """The engine of Ansible really keeps the secret out of its output.

    The control of the class above reads the **source** of the task
    file. The source proves that the task declares `no_log`, and it
    proves nothing about the **output** that the engine really writes.

    The control of this class **executes** the engine: it writes a
    declaration that carries a token of its own, it runs a play that
    reads the declaration with the **real** task of the role, and it
    reads the output of the run. The token must not appear in it.
    """

    def setUp(self):
        self.workspace = Path(tempfile.mkdtemp(prefix="housekeeping-"))
        self.addCleanup(shutil.rmtree, self.workspace, ignore_errors=True)
        self.quiet = True

    def write_the_declaration(self) -> Path:
        """Write the declaration of the outlet, and return its directory.

        The declaration carries the **static** provider of the exporters
        and the **source** of NetBox, and the source carries the header
        of its authorization: the token of the fixture is therefore in
        the file, exactly as the Bearer token of NetBox is in the file
        of the laboratory.
        """
        config = self.workspace / "config"
        config.mkdir(parents=True, exist_ok=True)
        declaration = config / "outlet.yaml"
        declaration.write_text(
            "metadata:\n"
            "  providers:\n"
            "    - type: static\n"
            "      exporters:\n"
            "        127.0.0.1/32:\n"
            "          name: ubuntu-flow-collector-01\n"
            "networks:\n"
            "  networks:\n"
            "    192.168.50.0/24:\n"
            "      name: lab-internal\n"
            "      role: internal\n"
            "      tenant: laboratory\n"
            "network-sources:\n"
            "  netbox:\n"
            "    url: \"http://netbox:8080/api/ipam/prefixes/\"\n"
            "    headers:\n"
            f"      Authorization: \"Bearer {FIXTURE_TOKEN}\"\n",
            encoding="utf-8",
        )
        return config

    def write_the_play(self, quiet: bool) -> Path:
        """Write the play that reads the declaration, and return it."""
        config = self.write_the_declaration()
        play = self.workspace / "play.yml"
        play.write_text(
            "---\n"
            "- name: Read the declaration of the outlet\n"
            "  hosts: localhost\n"
            "  gather_facts: false\n"
            "  connection: local\n"
            "  vars:\n"
            f"    flow_akvorado_netbox_config_dir: {config}\n"
            "  tasks:\n"
            "    - name: Read the declaration of the outlet of the analytics path\n"
            "      ansible.builtin.slurp:\n"
            "        src: \"{{ flow_akvorado_netbox_config_dir }}/outlet.yaml\"\n"
            "      changed_when: false\n"
            "      check_mode: false\n"
            "      register: flow_akvorado_netbox_provenance_outlet\n"
            + ("      no_log: true\n" if quiet else ""),
            encoding="utf-8",
        )
        return play

    def run_the_engine(self, quiet: bool) -> str:
        """Run the engine against the play, and return its output.

        The engine is run in the **verbose** mode, and the mode matters:
        the default callback prints the result of a task that **succeeds**
        only as `ok: [host]`, and the answer of the `slurp` therefore
        reaches the output only when the run is verbose. The verbose
        mode is the mode that an operator uses when a run **fails**, and
        it is therefore the mode in which the secret leaks.
        """
        play = self.write_the_play(quiet)
        environment = dict(os.environ)
        temporary = self.workspace / "tmp"
        temporary.mkdir(parents=True, exist_ok=True)
        environment["ANSIBLE_LOCAL_TEMP"] = str(temporary)
        environment["ANSIBLE_REMOTE_TEMP"] = str(temporary)
        environment["ANSIBLE_NOCOLOR"] = "1"
        environment["ANSIBLE_FORCE_COLOR"] = "0"
        environment["ANSIBLE_LOCALHOST_WARNING"] = "0"
        environment["ANSIBLE_INVENTORY_UNPARSED_WARNING"] = "0"
        result = subprocess.run(
            ["ansible-playbook", "-v", str(play)],
            capture_output=True,
            text=True,
            env=environment,
            timeout=300,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"the engine refused the play: {result.stdout}{result.stderr}",
        )
        return result.stdout + result.stderr

    def test_the_quiet_reader_keeps_the_token_out(self):
        """A reader that declares `no_log` keeps the token out.

        The control reads the output of a **verbose** run, and the
        answer of the `slurp` is the base64 of the declaration of the
        outlet: the token of the declaration is therefore in the output
        of the run unless the task declares `no_log`.
        """
        output = self.run_the_engine(quiet=True)
        encoded = base64.b64encode(FIXTURE_TOKEN.encode("utf-8")).decode("ascii")
        self.assertNotIn(
            encoded,
            output,
            "the token of the declaration reached the output of the engine",
        )
        self.assertNotIn(
            FIXTURE_TOKEN,
            output,
            "the token of the declaration reached the output of the engine",
        )
        self.assertIn(
            "censored",
            output,
            "the answer of the reader was not censored: the control proves "
            "nothing",
        )

    def test_the_loud_reader_shows_the_token(self):
        """The counterexample: a reader without `no_log` prints the token.

        The counterexample shows that the control above is not vacuous:
        the engine prints the base64 of the declaration, and the base64
        of the token carries the token.
        """
        output = self.run_the_engine(quiet=False)
        encoded = base64.b64encode(FIXTURE_TOKEN.encode("utf-8")).decode("ascii")
        self.assertIn(
            encoded,
            output,
            "the counterexample did not reach the output of the engine: the "
            "control of the quiet reader proves nothing",
        )


class TestThePatchIsHygienic(unittest.TestCase):
    """The candidate carries no whitespace error.

    The `git diff --cached --check` of the candidate is the check that
    the review reads, and it refuses a file that carries an extra blank
    line at the end of the file.
    """

    def test_the_candidate_carries_no_whitespace_error(self):
        """The check of the patch is green.

        The patch is the one that the candidate **commit** carries, and
        not the one that the index carries with respect to the head: a
        candidate that is already committed has an index that changes
        nothing, and the check of the staged patch would therefore prove
        nothing about the patch of the candidate.
        """
        result = subprocess.run(
            ["git", "diff", "HEAD~1", "HEAD", "--check"],
            capture_output=True,
            text=True,
            cwd=ROOT.parent,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"the candidate fails the check of the patch: {result.stdout}",
        )

    def test_no_file_of_the_candidate_ends_with_a_blank_line(self):
        """No file of the candidate carries an extra blank line at the end.

        The files that the review named are checked **directly**, and
        the check of the patch above covers the **whole** of the
        candidate.
        """
        for name in (
            "ansible/tests/acceptance/library_shim/clickhouse",
            "ansible/tests/acceptance/run_outage_recovery.py",
            "docs/operations/netflow-lab-06-provenance.md",
        ):
            path = ROOT.parent / name
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            self.assertTrue(
                text.endswith("\n"),
                f"{name} does not end with a newline",
            )
            self.assertFalse(
                text.endswith("\n\n"),
                f"{name} carries an extra blank line at the end of the file",
            )

    def test_the_executable_bit_of_the_shim_is_preserved(self):
        """The shim of ClickHouse stays executable.

        The shim is installed on the `PATH` of the acceptance, and the
        repair that removes the blank line at the end of the file must
        not turn the shim into a plain file.
        """
        path = ROOT.parent / "ansible/tests/acceptance/library_shim/clickhouse"
        if not path.is_file():
            self.skipTest("the shim of ClickHouse is not part of the tree")
        self.assertTrue(os.access(path, os.X_OK), "the shim is not executable")


class TestTheEvidenceIsBoundToTheTree(unittest.TestCase):
    """The evidence of the digest names the tree that it describes.

    The digest that LEAMAS reads is the file
    `.factory/gate-summary.json`, and the digest is **authoritative**
    only for the tree that it names: the file therefore carries the
    revision of the tree, and the digest is **bound** to it.

    The revision that preceded this one carried a gate in the
    **documentation** alone, and the documentation is not machine
    readable: the state of the tree was therefore **unbound**.
    """

    def summary(self) -> Path:
        """Return the file of the summary of the gate."""
        return ROOT.parent / ".factory" / "gate-summary.json"

    def payload(self) -> dict:
        """Return the document of the summary of the gate."""
        return json.loads(self.summary().read_text(encoding="utf-8"))

    def revision_of_the_candidate(self) -> str:
        """Return the revision of the tree that the candidate describes.

        The summary of the gate is **part** of the candidate, and the
        summary names the tree of the candidate: the tree therefore
        cannot contain the summary itself, or the binding would never
        converge. The revision is therefore computed with a
        **temporary** index that carries the candidate without the
        summary.
        """
        with tempfile.TemporaryDirectory(prefix="gate-summary-") as workspace:
            temporary = Path(workspace) / "index"
            shutil.copyfile(ROOT.parent / ".git" / "index", temporary)
            environment = dict(os.environ)
            environment["GIT_INDEX_FILE"] = str(temporary)
            subprocess.run(
                ["git", "rm", "--cached", "--quiet", ".factory/gate-summary.json"],
                capture_output=True,
                text=True,
                cwd=ROOT.parent,
                env=environment,
                check=False,
            )
            result = subprocess.run(
                ["git", "write-tree"],
                capture_output=True,
                text=True,
                cwd=ROOT.parent,
                env=environment,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

    def test_the_summary_of_the_gate_exists(self):
        """The file of the summary of the gate exists.

        The file is the artefact that LEAMAS reads, and a gate whose
        artefact does not exist is a gate whose evidence is **unbound**.
        """
        self.assertTrue(
            self.summary().is_file(),
            "the file .factory/gate-summary.json does not exist",
        )

    def test_the_summary_is_machine_readable(self):
        """The summary of the gate is a JSON document."""
        self.assertIsInstance(self.payload(), dict)

    def test_the_summary_names_the_state_of_the_tree(self):
        """The summary names the revision of the tree that it describes.

        The binding is the pair of the **base** and the revision of the
        tree: the base is the commit that the candidate builds upon, and
        the revision of the tree is the identity of the content of the
        candidate.

        The summary is **part** of the candidate, and the summary names
        the tree of the candidate: the tree therefore cannot contain the
        summary itself, or the binding would never converge.
        """
        payload = self.payload()
        self.assertIn("state_binding", payload)
        self.assertEqual(payload["state_binding"], "BOUND")

        base = subprocess.run(
            ["git", "rev-parse", "HEAD~1"],
            capture_output=True,
            text=True,
            cwd=ROOT.parent,
            check=False,
        ).stdout.strip()

        self.assertEqual(payload.get("base"), base)
        self.assertEqual(payload.get("index"), self.revision_of_the_candidate())
        self.assertTrue(payload.get("authoritative_for_digest", False))

    def test_the_summary_carries_the_gates(self):
        """The summary carries the verdict of every gate."""
        payload = self.payload()
        self.assertIn("gates", payload)
        self.assertTrue(payload["gates"])
        for gate in payload["gates"]:
            self.assertIn("name", gate)
            self.assertIn("status", gate)

    def test_the_summary_is_not_stale(self):
        """The summary is **regenerated** when the tree changes.

        A summary that names a tree that is no longer the tree of the
        candidate is **stale**, and a stale summary is an evidence that
        binds to nothing.
        """
        payload = self.payload()
        self.assertEqual(payload.get("index"), self.revision_of_the_candidate())
