#!/usr/bin/env python3
"""Contract tests for the repair of the backup lifecycle of NetBox.

The tests of ACT-NETFLOW-LAB-06-REPAIR-01 exercise the **contract** of
the repair:

  * the calendar expressions of the timers are the ones that the real
    parser of systemd accepts;
  * the scheduled restore reads a backup that really exists and it never
    renders a bare `--password`;
  * the publication of a backup is collision-safe, and a failed run never
    destroys the backup that was published before it;
  * the backup carries the media of the application; and
  * the rendered configuration of the outlet does not expose the token of
    the integration to every account of the guest.

The controls that decide are **executed**: the program of the backup is
run with an injected failure, and the counterexample of the review is
reproduced and shown to be refused.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

from ansible_template import template_renderer  # noqa: E402

BACKUP = ROOT / "roles" / "flow_netbox_backup" / "files" / "netbox_backup"
RESTORE = ROOT / "roles" / "flow_netbox_backup" / "files" / "netbox_restore_test"


def load(name: str, path: Path):
    """Load a program of the deployment as a module."""
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def render(template: Path, variables: dict) -> str:
    """Render a template with Ansible's own engine."""
    return render_text(template.read_text(encoding="utf-8"), variables)


def render_text(text: str, variables: dict) -> str:
    """Render a **text** with Ansible's own engine.

    The helper renders an expression that the test builds itself, and it
    therefore takes the text and not the path of a template.
    """
    renderer = template_renderer()
    if renderer is None:
        raise AssertionError(
            "Ansible is not available, and the template cannot be rendered. "
            "The contract of a unit is a safety contract: the test fails "
            "instead of being skipped."
        )
    return renderer(text, variables)


def deployment_variables() -> dict:
    """The variables of the deployment, as the deployment sees them."""
    variables: dict = {}
    sources = [
        ROOT / "inventory" / "group_vars" / "flow_collectors.yml",
        ROOT / "roles" / "flow_netbox_backup" / "defaults" / "main.yml",
    ]
    for source in sources:
        if source.is_file():
            loaded = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
            variables.update(loaded)
    variables["flow_netbox_backup_restore_password"] = ""
    return variables


class TestTheCalendarExpressions(unittest.TestCase):
    """The expressions of the timers of the backup."""

    def setUp(self):
        self.variables = deployment_variables()

    def render(self, name: str) -> str:
        return render(
            ROOT / "roles" / "flow_netbox_backup" / "templates" / name,
            self.variables,
        )

    def test_the_backup_timer_carries_a_full_calendar_specification(self):
        """The daily backup is expressed as a full specification.

        `daily` is a calendar specification **of its own**, and systemd
        refuses `daily *-*-* 03:17:00` with `Invalid argument`. The
        expression of the timer is therefore the full specification.
        """
        timer = self.render("netbox-backup.timer.j2")
        calendars = [
            line.split("=", 1)[1].strip()
            for line in timer.splitlines()
            if line.strip().startswith("OnCalendar=")
        ]
        self.assertEqual(len(calendars), 1)
        self.assertEqual(calendars[0], "*-*-* 3:17:00")
        self.assertNotIn("daily", calendars[0])
        self.assertNotIn("weekly", calendars[0])

    def test_the_restore_timer_carries_a_full_calendar_specification(self):
        """The weekly qualification is expressed as a full specification.

        `weekly` is a calendar specification **of its own**, and systemd
        refuses `weekly Sun *-*-* 04:23:00` with `Invalid argument`. The
        expression of the timer is therefore the full specification with
        the weekday of the laboratory.
        """
        timer = self.render("netbox-restore-test.timer.j2")
        calendars = [
            line.split("=", 1)[1].strip()
            for line in timer.splitlines()
            if line.strip().startswith("OnCalendar=")
        ]
        self.assertEqual(len(calendars), 1)
        self.assertEqual(calendars[0], "Sun *-*-* 4:23:00")
        self.assertNotIn("weekly", calendars[0])

    def test_the_defaults_carry_no_calendar_shorthand(self):
        """The deployment declares no shorthand of the calendar.

        The shorthands `daily` and `weekly` are the cause of the defect:
        they cannot be combined with a full specification, and the timer
        would then never fire.
        """
        defaults = (
            ROOT / "roles" / "flow_netbox_backup" / "defaults" / "main.yml"
        ).read_text(encoding="utf-8")
        self.assertNotIn("flow_netbox_backup_schedule: daily", defaults)
        self.assertNotIn("flow_netbox_backup_restore_schedule: weekly", defaults)

    def test_the_role_parses_the_expressions_with_systemd(self):
        """The role proves the expressions with the real parser."""
        document = yaml.safe_load(
            (
                ROOT / "roles" / "flow_netbox_backup" / "tasks" / "verify.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("systemd-analyze calendar", joined)
        self.assertIn("NextElapseUSecRealtime", joined)
        self.assertIn("is-failed", joined)


class TestTheScheduledRestore(unittest.TestCase):
    """The invocation of the scheduled restore of a backup."""

    def setUp(self):
        self.variables = deployment_variables()

    def render(self, variables: dict | None = None) -> str:
        return render(
            ROOT
            / "roles"
            / "flow_netbox_backup"
            / "templates"
            / "netbox-restore-test.service.j2",
            variables or self.variables,
        )

    def test_the_unit_reads_the_latest_backup_of_the_directory(self):
        """The unit names the directory, and not a path that may be absent.

        The pointer `latest` was never created by the backup, and a unit
        that names it restores a directory that does not exist. The unit
        therefore names the **directory** of the backups, and the program
        selects the backup that is really published.
        """
        unit = self.render()
        self.assertIn("--latest /srv/flow-data/netbox/backups", unit)
        self.assertNotIn("--backup /srv/flow-data/netbox/backups/latest", unit)

    def test_the_unit_never_renders_a_bare_password(self):
        """The unit omits the password when the deployment has none.

        A rendered `--password` without a value is refused by the parser
        of the arguments, and the qualification would never run at all.
        The assertion therefore reads the **directive** of the unit and
        not its comments.
        """
        unit = self.render()
        directives = [
            line.strip()
            for line in unit.splitlines()
            if line.strip().startswith("ExecStart=")
        ]
        self.assertEqual(len(directives), 1)
        self.assertNotIn("--password", directives[0])

    def test_the_unit_renders_the_password_when_the_deployment_carries_one(self):
        """The unit renders the password when there is one to render."""
        variables = deployment_variables()
        variables["flow_netbox_backup_restore_password"] = "PLACEHOLDER-PASSWORD"
        unit = self.render(variables)
        directives = [
            line.strip()
            for line in unit.splitlines()
            if line.strip().startswith("ExecStart=")
        ]
        self.assertEqual(len(directives), 1)
        self.assertIn("--password PLACEHOLDER-PASSWORD", directives[0])

    def test_the_rendered_directive_is_a_whole_line(self):
        """The directive of the unit is not merged with the next one.

        A block of Jinja that ends the line swallows the line break, and
        the directive of the unit would then carry the directive that
        follows it. The unit would be refused by systemd.
        """
        for variables in (
            deployment_variables(),
            {**deployment_variables(), "flow_netbox_backup_restore_password": "SECRET"},
        ):
            with self.subTest(password=variables.get("flow_netbox_backup_restore_password")):
                unit = self.render(variables)
                lines = [line.strip() for line in unit.splitlines()]
                for index, line in enumerate(lines):
                    if not line.startswith("ExecStart="):
                        continue
                    self.assertTrue(
                        line.startswith("ExecStart=")
                        and "TimeoutStartSec" not in line
                        and "SuccessExitStatus" not in line
                    )
                    self.assertRegex(line, r"^ExecStart=\S+ .+$")

    def test_the_program_selects_a_validated_backup(self):
        """The program selects the newest backup whose manifest matches.

        The selection is **validated**: a backup whose manifest is absent
        or whose digest disagrees with its dump is skipped.
        """
        program = RESTORE.read_text(encoding="utf-8")
        self.assertIn("def select_backup(", program)
        self.assertIn("def verify_integrity(", program)
        self.assertIn("checksum(dump) != expected", program)

    def test_the_program_refuses_a_backup_whose_manifest_disagrees(self):
        """A defective backup is refused, and it is never restored."""
        module = load("netbox_restore_test", RESTORE)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "netbox-20261123T120709Z"
            backup.mkdir()
            (backup / "netbox.dump").write_bytes(b"THE-DUMP")
            # The manifest carries a digest that does not match the dump.
            (backup / "manifest.json").write_text(
                json.dumps({"dump": "netbox.dump", "dump_sha256": "0" * 64})
            )
            intact, reason, _ = module.verify_integrity(backup)
            self.assertFalse(intact)
            self.assertIn("digest", reason)
            selected, reason = module.select_backup(root)
            self.assertIsNone(selected)
            self.assertIn("no published backup", reason)


class TestTheCollisionSafePublication(unittest.TestCase):
    """The publication of a backup never destroys a published backup."""

    def setUp(self):
        self.module = load("netbox_backup", BACKUP)
        self.root = Path(tempfile.mkdtemp(prefix="netbox-repair-"))
        self.backup_root = self.root / "backups"
        self.staging = self.root / "staging"
        self.media = self.root / "media"
        self.backup_root.mkdir()
        self.staging.mkdir()
        self.media.mkdir()
        (self.media / "attachment.txt").write_text("THE-ATTACHMENT")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        # The steps that need Docker are stubbed: the publication is the
        # logic that is under test.
        self.module.container_version = lambda container: "18.7"
        self.module.verify_dump = lambda container, path: (True, "")

        def take_dump(container, path):
            path.write_bytes(b"THE-DUMP")
            return True, ""

        self.module.take_dump = take_dump

    def arguments(self) -> object:
        root = self

        class Arguments:
            container = "the-container"
            staging = str(root.staging)
            backup = str(root.backup_root)
            keep = 7
            manifest = ""
            secret_reference = ""
            media = str(root.media)

        return Arguments()

    def publish_a_backup(self) -> None:
        self.assertEqual(
            self.module.run_backup(self.arguments(), self.staging, self.backup_root),
            0,
        )

    def test_a_failed_publication_preserves_the_previous_backup(self):
        """The counterexample of the review is refused.

        The review placed a valid backup at the colliding timestamp and
        made the rename fail. The old implementation deleted the
        published backup **before** the rename, and the previous backup
        was therefore destroyed. The repaired implementation never removes
        a published backup, and the previous backup survives.
        """
        stamp = "20261123T120709Z"
        old = self.backup_root / f"netbox-{stamp}"
        old.mkdir()
        (old / "netbox.dump").write_bytes(b"OLD-DUMP")
        (old / "manifest.json").write_text(
            json.dumps(
                {"created": stamp, "dump": "netbox.dump", "dump_sha256": "0" * 64}
            )
        )

        real_rename = os.rename

        def failing_rename(source, destination, *args, **kwargs):
            raise OSError("Injected rename failure")

        self.module.os.rename = failing_rename
        try:
            status = self.module.run_backup(
                self.arguments(), self.staging, self.backup_root
            )
        finally:
            self.module.os.rename = real_rename

        # The run failed.
        self.assertEqual(status, 1)
        # The published backup survives, and its files are intact.
        self.assertTrue(old.is_dir())
        self.assertEqual(
            sorted(path.name for path in old.iterdir()),
            ["manifest.json", "netbox.dump"],
        )
        self.assertEqual((old / "netbox.dump").read_bytes(), b"OLD-DUMP")

    def test_the_destination_is_never_removed_as_a_preparation(self):
        """The program never deletes a published backup before the rename."""
        program = BACKUP.read_text(encoding="utf-8")
        self.assertNotIn("shutil.rmtree(published", program)
        self.assertIn("unique_destination(", program)

    def test_two_publications_in_the_same_second_get_unique_names(self):
        """The name of a backup always carries a transaction identifier.

        A name that carried the transaction only on a collision would
        have two different shapes, and a reader of the directory could
        not tell a published backup from a directory of another shape.
        """
        real_datetime = self.module.datetime

        class Frozen(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return real_datetime(
                    2026, 11, 23, 12, 7, 9, tzinfo=real_datetime.now().tzinfo
                )

        self.module.datetime = Frozen
        try:
            self.publish_a_backup()
            self.publish_a_backup()
        finally:
            self.module.datetime = real_datetime

        names = sorted(
            path.name
            for path in self.backup_root.iterdir()
            if path.is_dir() and not path.is_symlink()
        )
        self.assertEqual(len(names), 2)
        self.assertEqual(len(set(names)), 2)
        # **Every** name carries the transaction identifier.
        for name in names:
            with self.subTest(name=name):
                self.assertRegex(name, r"^netbox-\d{8}T\d{6}Z-[0-9a-f]{8}$")

    def test_the_pointer_latest_names_the_backup_that_was_published(self):
        """The pointer `latest` is moved atomically after the publication."""
        self.publish_a_backup()
        pointer = self.backup_root / "latest"
        self.assertTrue(pointer.is_symlink())
        self.assertTrue((self.backup_root / os.readlink(pointer)).is_dir())

    def test_the_pruning_never_removes_the_pointer(self):
        """The pointer and the lock are not backups, and they survive."""
        self.publish_a_backup()
        self.module.prune(self.backup_root, 0)
        self.assertTrue((self.backup_root / "latest").is_symlink())


class TestTheMediaOfTheBackup(unittest.TestCase):
    """The backup carries the media of the application."""

    def setUp(self):
        self.module = load("netbox_backup", BACKUP)

    def test_the_backup_takes_the_media(self):
        """The program copies the media of the application."""
        program = BACKUP.read_text(encoding="utf-8")
        self.assertIn("def take_media(", program)
        self.assertIn("--media", program)
        self.assertIn("checksum_tree(", program)

    def test_the_manifest_carries_the_digest_of_the_media(self):
        """The manifest records the digest of the media of the backup."""
        program = BACKUP.read_text(encoding="utf-8")
        self.assertIn('manifest["media"] = {', program)
        self.assertIn('"sha256": media_digest', program)

    def test_the_restore_verifies_the_media_of_the_backup(self):
        """The qualification proves that the media is restorable."""
        program = RESTORE.read_text(encoding="utf-8")
        self.assertIn("the digest of the media does not match the manifest", program)
        self.assertIn("the manifest of the backup carries no media", program)

    def test_the_digest_of_a_tree_is_stable(self):
        """The digest of a tree does not depend on the order of the walk."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "b").mkdir()
            (root / "a").mkdir()
            (root / "b" / "second.txt").write_text("second")
            (root / "a" / "first.txt").write_text("first")
            first = self.module.checksum_tree(root)
            second = self.module.checksum_tree(root)
            self.assertEqual(first, second)
            self.assertEqual(first[1], 2)
            self.assertGreater(first[2], 0)

    def test_the_service_passes_the_media_to_the_program(self):
        """The unit of the backup names the directory of the media."""
        variables = deployment_variables()
        unit = render(
            ROOT
            / "roles"
            / "flow_netbox_backup"
            / "templates"
            / "netbox-backup.service.j2",
            variables,
        )
        self.assertIn("--media /srv/flow-data/netbox/media", unit)


class TestTheBackupFixture(unittest.TestCase):
    """The backup path on an isolated filesystem fixture.

    The fixture covers the cases that the review named:

      * a **missing** directory of the media;
      * a **corrupted** newest backup;
      * a **valid** older backup;
      * a **collision** of the timestamp; and
      * a **failure** during the publication.
    """

    def setUp(self):
        self.backup = load("netbox_backup", BACKUP)
        self.restore = load("netbox_restore_test", RESTORE)
        self.root = Path(tempfile.mkdtemp(prefix="netbox-fixture-"))
        self.backup_root = self.root / "backups"
        self.staging = self.root / "staging"
        self.media = self.root / "media"
        self.backup_root.mkdir()
        self.staging.mkdir()
        self.media.mkdir()
        (self.media / "uploads").mkdir()
        (self.media / "uploads" / "attachment.txt").write_text("THE-ATTACHMENT")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

        self.backup.container_version = lambda container: "18.7"
        self.backup.verify_dump = lambda container, path: (True, "")

        def take_dump(container, path):
            path.write_bytes(b"THE-DUMP")
            return True, ""

        self.backup.take_dump = take_dump

    def arguments(self, media: str | None = None) -> object:
        root = self
        # The class body does not see the scope of the method, and the
        # value of the media is therefore bound as a **default** of the
        # method of the class.
        class Arguments:
            container = "the-container"
            staging = str(root.staging)
            backup = str(root.backup_root)
            keep = 7
            manifest = ""
            secret_reference = ""

            def __init__(self, media: str):
                self.media = media

        return Arguments(str(root.media) if media is None else media)

    def publish(self, media: str | None = None) -> int:
        return self.backup.run_backup(
            self.arguments(media), self.staging, self.backup_root
        )

    def published(self) -> list:
        return sorted(
            path
            for path in self.backup_root.iterdir()
            if path.is_dir() and not path.is_symlink()
        )

    def test_a_missing_media_directory_refuses_the_backup(self):
        """A backup without the media is never published.

        The media is part of a complete recovery of an instance, and a
        backup that carries no media is a backup that the qualification
        of the restore would reject. The program therefore refuses to
        publish it.
        """
        status = self.publish(media=str(self.root / "absent"))
        self.assertEqual(status, 1)
        self.assertEqual(self.published(), [])

    def test_a_backup_without_a_declared_media_is_refused(self):
        """The declaration of the media is required."""
        status = self.publish(media="")
        self.assertEqual(status, 1)

    def test_the_selection_skips_a_backup_with_a_corrupted_media(self):
        """A backup whose media is corrupt is skipped by the selection.

        The selection restores the **newest** backup whose manifest
        agrees with its files, and the media is part of the validity. A
        backup whose media is corrupt is therefore skipped, and the
        previous valid backup is selected.
        """
        # A valid, older backup.
        self.assertEqual(self.publish(), 0)
        older = self.published()[0]

        # A newer backup whose **media** is corrupt. The dump and the
        # manifest agree, and only the media does not.
        newer = self.backup_root / "netbox-20991231T235959Z-deadbeef"
        newer.mkdir()
        (newer / "netbox.dump").write_bytes(b"THE-DUMP")
        digest = self.backup.checksum(newer / "netbox.dump")
        (newer / "manifest.json").write_text(
            json.dumps(
                {
                    "created": "20991231T235959Z",
                    "dump": "netbox.dump",
                    "dump_sha256": digest,
                    "media": {
                        "directory": "media",
                        "sha256": "0" * 64,
                        "files": 1,
                        "bytes": 13,
                    },
                }
            )
        )
        (newer / "media").mkdir()
        (newer / "media" / "attachment.txt").write_text("CORRUPTED")

        selected, reason = self.restore.select_backup(self.backup_root)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.name, older.name)
        self.assertEqual(reason, "")

    def test_the_selection_refuses_every_defective_backup(self):
        """A directory of defective backups restores nothing."""
        defective = self.backup_root / "netbox-20991231T235959Z-deadbeef"
        defective.mkdir()
        (defective / "netbox.dump").write_bytes(b"THE-DUMP")
        (defective / "manifest.json").write_text(
            json.dumps({"dump": "netbox.dump", "dump_sha256": "0" * 64})
        )
        selected, reason = self.restore.select_backup(self.backup_root)
        self.assertIsNone(selected)
        self.assertIn("no published backup", reason)

    def test_the_restored_media_matches_the_archived_media(self):
        """The restored media is compared with the archived one byte by byte."""
        self.assertEqual(self.publish(), 0)
        backup = self.published()[0]
        # The comparison of two identical trees finds no difference.
        archived = backup / "media"
        restored = self.root / "restored"
        shutil.copytree(archived, restored)
        self.assertEqual(self.restore.compare_trees(archived, restored), [])
        # The comparison of two different trees finds the difference.
        (restored / "uploads" / "attachment.txt").write_text("DIFFERENT")
        differences = self.restore.compare_trees(archived, restored)
        self.assertEqual(len(differences), 1)
        self.assertIn("attachment.txt", differences[0])

    def test_a_collision_of_the_timestamp_preserves_the_previous_backup(self):
        """A collision of the timestamp never destroys the old backup."""
        stamp = "20261123T120709Z"
        old = self.backup_root / f"netbox-{stamp}-aaaaaaaa"
        old.mkdir()
        (old / "netbox.dump").write_bytes(b"OLD-DUMP")
        (old / "manifest.json").write_text(
            json.dumps(
                {"created": stamp, "dump": "netbox.dump", "dump_sha256": "0" * 64}
            )
        )
        # The publication is made to fail.
        real_rename = os.rename

        def failing_rename(source, destination, *args, **kwargs):
            raise OSError("Injected rename failure")

        self.backup.os.rename = failing_rename
        try:
            status = self.publish()
        finally:
            self.backup.os.rename = real_rename

        self.assertEqual(status, 1)
        self.assertTrue(old.is_dir())
        self.assertEqual((old / "netbox.dump").read_bytes(), b"OLD-DUMP")

    def test_a_failure_during_the_publication_leaves_no_partial_backup(self):
        """A failed publication leaves the directory of the backups clean."""
        real_rename = os.rename

        def failing_rename(source, destination, *args, **kwargs):
            raise OSError("Injected rename failure")

        self.backup.os.rename = failing_rename
        try:
            status = self.publish()
        finally:
            self.backup.os.rename = real_rename

        self.assertEqual(status, 1)
        self.assertEqual(self.published(), [])
        # The staging area carries no partial backup either.
        leftovers = [
            path
            for path in self.staging.iterdir()
            if path.is_dir() and not path.is_symlink()
        ]
        self.assertEqual(leftovers, [])


class TestTheTokenOfTheIntegration(unittest.TestCase):
    """The rendered configuration of the outlet does not expose the token."""
    """The rendered configuration of the outlet does not expose the token."""

    def test_the_configuration_is_not_world_readable(self):
        """The file that carries the token is not readable by everybody."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "tasks"
                / "configure.yml"
            ).read_text(encoding="utf-8")
        )
        renders = [
            task
            for task in document
            if task.get("ansible.builtin.template", {}).get("src")
            == "outlet-netbox.yaml.j2"
        ]
        self.assertEqual(len(renders), 1)
        self.assertNotEqual(renders[0]["ansible.builtin.template"]["mode"], "0644")
        self.assertIn(
            "flow_akvorado_netbox_outlet_config_mode",
            renders[0]["ansible.builtin.template"]["mode"],
        )

    def test_the_role_proves_the_effective_access(self):
        """The role verifies the effective access of the file."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "tasks"
                / "configure.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("flow_akvorado_netbox_outlet_file", joined)
        self.assertIn("not world-readable", joined)

    def test_the_defaults_declare_the_owner_and_the_mode(self):
        """The deployment declares the identity of the outlet."""
        defaults = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "defaults"
                / "main.yml"
            ).read_text(encoding="utf-8")
        )
        self.assertIn("flow_akvorado_netbox_outlet_uid", defaults)
        self.assertIn("flow_akvorado_netbox_outlet_gid", defaults)
        self.assertEqual(
            defaults["flow_akvorado_netbox_outlet_config_mode"], "0400"
        )


class TestTheProvenanceOfTheEnrichment(unittest.TestCase):
    """The enrichment is proven with data that only NetBox carries."""

    def setUp(self):
        self.variables = deployment_variables()
        for source in (
            ROOT / "roles" / "flow_akvorado_netbox" / "defaults" / "main.yml",
            ROOT / "roles" / "flow_netbox_inventory" / "defaults" / "main.yml",
        ):
            loaded = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
            self.variables.update(loaded)

    def test_the_prefix_of_the_provenance_is_absent_from_the_static_configuration(self):
        """The static configuration of the outlet does not carry it.

        The name `lab-internal` is declared statically, and an assertion
        that observes that name proves nothing. The prefix of the
        provenance therefore exists **only** in NetBox.
        """
        self.assertIn("flow_akvorado_netbox_provenance_prefix", self.variables)
        self.assertIn("flow_akvorado_netbox_provenance_name", self.variables)
        self.assertIn("flow_akvorado_netbox_provenance_role", self.variables)
        self.assertNotEqual(
            self.variables["flow_akvorado_netbox_provenance_prefix"],
            self.variables["flow_akvorado_netbox_static_prefix"],
        )

    def test_the_declared_name_is_the_name_that_the_transform_produces(self):
        """The name of the prefix is the description of the prefix.

        The transformation of the source of Akvorado reads the name of a
        prefix from its description:

            name: (.description // .prefix)

        The declaration of the prefix and the expectation of the
        qualification therefore have to agree. A name that the
        declaration does not carry would never appear in the rows, and
        the qualification would wait for a row that can never come.
        """
        transform = self.variables["flow_akvorado_netbox_transform"]
        self.assertIn("name: (.description // .prefix)", transform)
        declared = self.variables["flow_netbox_inventory_provenance_prefix"]
        self.assertEqual(
            declared["description"],
            self.variables["flow_akvorado_netbox_provenance_name"],
        )

    def test_the_inventory_declares_the_prefix_of_the_provenance(self):
        """The inventory creates the prefix that only NetBox carries."""
        self.assertIn("flow_netbox_inventory_provenance_prefix", self.variables)
        self.assertIn("flow_netbox_inventory_provenance_role", self.variables)

    def test_the_qualification_observes_the_rows_of_the_prefix(self):
        """The qualification reads the rows that carry the name of NetBox."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "tasks"
                / "provenance.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("flow_akvorado_netbox_provenance_prefix", joined)
        self.assertIn("flow_akvorado_netbox_provenance_name", joined)
        self.assertIn("flow_akvorado_netbox_provenance_role", joined)

    def test_the_qualification_refuses_a_static_prefix_of_the_provenance(self):
        """The qualification refuses a prefix that the static source carries."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "tasks"
                / "provenance.yml"
            ).read_text(encoding="utf-8")
        )
        guards = [
            task
            for task in document
            if "not in flow_akvorado_netbox_internal_networks" in json.dumps(task)
        ]
        self.assertEqual(len(guards), 1)

    def test_the_qualification_generates_a_flow_and_bounds_it_in_time(self):
        """The qualification generates the flow and bounds the rows in time.

        A documentation range never carries traffic on its own, and the
        qualification therefore **generates** the flow. The rows that it
        accepts are the rows that appeared **after** the flow was sent, so
        that a row of an earlier run never satisfies the qualification of
        the current run.
        """
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "tasks"
                / "provenance.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        # The flow is generated and sent.
        self.assertIn("flow_akvorado_netbox_provenance_program", joined)
        self.assertIn("flow_akvorado_netbox_provenance_sender", joined)
        self.assertIn("flow_akvorado_netbox_provenance_listener", joined)
        # The rows are bounded in time. The column of the moment of the
        # reception is `TimeReceived`, and the archive of the release
        # carries no column named `Timestamp`.
        self.assertIn("TimeReceived >= toDateTime(", joined)
        self.assertNotIn("Timestamp >= toDateTime(", joined)
        self.assertIn("flow_akvorado_netbox_provenance_since", joined)

    def test_the_generator_emits_a_real_netflow_datagram(self):
        """The program emits a NetFlow v9 datagram.

        The datagram is parsed and the fields are read back, so that a
        program that emitted garbage would fail the test.

        The header of the version 9 carries the version, the count of
        the records, the uptime of the exporter, the time of the export,
        the sequence number and the identifier of the observation
        domain. The length of the datagram is **not** one of them: the
        header has no field for it, and the program used to write the
        length into the identifier of the source.
        """
        module = load(
            "netbox_provenance_flow",
            ROOT
            / "roles"
            / "flow_akvorado_netbox"
            / "files"
            / "netbox_provenance_flow",
        )
        datagram = module.build_datagram(
            "198.51.100.1", "192.168.50.69", 1, 1, 100, 10000
        )
        header = struct.unpack(">HHIIII", datagram[:20])
        self.assertEqual(header[0], 9)
        self.assertGreaterEqual(header[1], 2)
        # The identifier of the source is the identifier of the
        # observation domain of the exporter, and it is not the length
        # of the datagram.
        self.assertNotEqual(header[5], len(datagram))
        # The moment of the export is a moment of the epoch of 1970.
        self.assertGreater(header[3], 1_500_000_000)
        # The source address of the flow is the address of the prefix of
        # the provenance, and it is really in the datagram.
        self.assertIn(bytes([198, 51, 100, 1]), datagram)

    def test_the_sender_puts_the_datagram_on_the_wire(self):
        """The sender sends the datagram to the listener of the inlet."""
        source = (
            ROOT
            / "roles"
            / "flow_akvorado_netbox"
            / "files"
            / "netbox_provenance_send"
        ).read_text(encoding="utf-8")
        self.assertIn("socket.SOCK_DGRAM", source)
        self.assertIn("sendto", source)


def _tasks(tasks: list) -> list:
    """Return the tasks of a list, including the tasks of the blocks.

    A task may carry a `block`, an `always` or a `rescue`, and the tasks
    of those blocks are tasks of the play. The helper therefore walks
    into them, so that a control can look at the tasks that the play
    really runs.
    """
    collected: list = []
    for task in tasks or []:
        collected.append(task)
        for key in ("block", "always", "rescue"):
            nested = task.get(key)
            if isinstance(nested, list):
                collected.extend(_tasks(nested))
    return collected


class TestTheEffectiveAccessOfTheToken(unittest.TestCase):
    """The assertion of the access to the token accepts the mode `0400`.

    The assertion of the access to the rendered configuration of the
    outlet used to carry a condition that decomposed the mode into its
    digits. The decomposition **inverted** the meaning of the test: the
    digit of the owner is never a zero in a mode that grants the read to
    the owner, and the assertion therefore rejected a file that carried
    exactly the permissions that the deployment declares.

    The control of this class **executes** the expressions of the
    assertion through the engine of Ansible, and it proves that the
    correct mode is accepted and that the unsafe modes are refused.
    """

    def conditions(self) -> list[str]:
        """The conditions of the assertion of the access, as they are."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "tasks"
                / "configure.yml"
            ).read_text(encoding="utf-8")
        )
        for task in document:
            conditions = task.get("ansible.builtin.assert", {}).get("that")
            if not conditions:
                continue
            joined = json.dumps(task)
            if "flow_akvorado_netbox_outlet_file.stat.mode" in joined:
                return conditions
        raise AssertionError("the assertion of the access to the token is absent")

    def evaluate(self, conditions: list[str], mode: str, uid: int = 65532) -> bool:
        """Evaluate the conditions of the assertion for the given file.

        The conditions are the expressions that the role really runs, and
        they are evaluated through the engine of Ansible. The helper
        joins the lines of a condition that the YAML folded, and it
        evaluates the result of the expression as a **boolean**, exactly
        as the module of the assertion does.
        """
        variables = {
            "flow_akvorado_netbox_outlet_file": {
                "stat": {
                    "exists": True,
                    "mode": mode,
                    "uid": uid,
                    "gid": uid,
                }
            },
            "flow_akvorado_netbox_outlet_config_mode": "0400",
            "flow_akvorado_netbox_outlet_uid": 65532,
            "flow_akvorado_netbox_outlet_gid": 65532,
        }
        for condition in conditions:
            expression = " ".join(
                part.strip() for part in str(condition).splitlines()
            )
            # The engine of Ansible renders a top-level interpolation as
            # a **string**, and the result of the expression would then
            # be the text of the expression and not its value. The
            # condition is therefore rendered as a **block** that yields
            # the value of the expression, exactly as the module of the
            # assertion evaluates it.
            template = (
                "{% if " + expression + " %}TRUE{% else %}FALSE{% endif %}"
            )
            rendered = render_text(template, variables)
            if str(rendered).strip() != "TRUE":
                return False
        return True

    def test_the_corrected_mode_is_accepted(self):
        """The mode that the deployment declares is accepted."""
        conditions = self.conditions()
        self.assertTrue(
            self.evaluate(conditions, "0400"),
            "the assertion refused the mode that the deployment declares",
        )

    def test_the_world_readable_mode_is_refused(self):
        """A mode that every account may read is refused."""
        conditions = self.conditions()
        self.assertFalse(self.evaluate(conditions, "0644"))
        self.assertFalse(self.evaluate(conditions, "0444"))

    def test_a_foreign_owner_is_refused(self):
        """A file that belongs to another account is refused."""
        conditions = self.conditions()
        self.assertFalse(self.evaluate(conditions, "0400", uid=1000))

    def test_no_condition_decomposes_the_mode_into_its_digits(self):
        """No condition of the assertion decomposes the mode.

        The decomposition of the mode into its digits is the defect
        itself, and the control refuses it by name: a condition that
        looks at a digit of the mode would reject the mode `0400`.
        """
        for condition in self.conditions():
            with self.subTest(condition=condition):
                self.assertNotIn("mode[", condition)
                self.assertNotIn("mode |", condition)


class TestThePreflightOfTheQualification(unittest.TestCase):
    """The qualification of the outage runs the authoritative preflight.

    The file of the qualification is included with `tasks_from`, and
    `tasks_from` runs the selected file **instead of** `tasks/main.yml`.
    The gate of the preflight that `tasks/main.yml` carries therefore
    does not run, and the qualification would stop a container of a guest
    whose identity nobody proved.

    The control of this class proves that the **playbook** runs the
    preflight and that the **file** of the qualification carries the
    gate itself.
    """

    def playbook(self) -> dict:
        return yaml.safe_load(
            (
                ROOT / "playbooks" / "akvorado_netbox_qualification.yml"
            ).read_text(encoding="utf-8")
        )

    def test_the_playbook_runs_the_authoritative_preflight(self):
        """The qualification begins with the preflight of the current run."""
        document = self.playbook()
        roles = document[0].get("roles", [])
        names = [
            role["role"] if isinstance(role, dict) else role for role in roles
        ]
        self.assertIn("flow_netbox_preflight", names)
        self.assertEqual(names[0], "flow_netbox_preflight")

    def test_the_playbook_publishes_the_service_identity(self):
        """The qualification reads the token of the service identity."""
        document = self.playbook()
        roles = document[0].get("roles", [])
        names = [
            role["role"] if isinstance(role, dict) else role for role in roles
        ]
        self.assertIn("flow_netbox_security", names)

    def test_the_file_of_the_qualification_carries_the_gate(self):
        """The file of the qualification carries the gate itself."""
        for name in ("outage.yml", "provenance.yml"):
            with self.subTest(file=name):
                document = yaml.safe_load(
                    (
                        ROOT
                        / "roles"
                        / "flow_akvorado_netbox"
                        / "tasks"
                        / name
                    ).read_text(encoding="utf-8")
                )
                gates = [
                    task
                    for task in document
                    if "require_preflight.yml"
                    in json.dumps(task.get("ansible.builtin.include_tasks", {}))
                ]
                self.assertEqual(len(gates), 1, name)
                self.assertEqual(
                    gates[0]["ansible.builtin.include_tasks"]["file"],
                    "{{ role_path }}/../flow_netbox_preflight/tasks/require_preflight.yml",
                    name,
                )

    def test_the_recovery_is_bound_to_the_armament_and_to_the_state(self):
        """The recovery runs when the outage was armed and the container stopped.

        The `always` block restores the web interface of NetBox whatever
        happened, and the restoration is bound to the **armament** of the
        recovery and to the **observed state** of the container. A
        failure before the armament therefore never restarts the stack of
        NetBox.

        The armament precedes the stop: the stop of the container can
        fail **after** it stopped the container, and a fact that was
        written only after a **successful** stop would never reach the
        `always` block in that case, and the qualification would leave
        the web interface of NetBox stopped.
        """
        document = self.playbook()
        joined = json.dumps(document)
        self.assertIn("flow_akvorado_netbox_outage_armed", joined)
        self.assertIn("always", joined)

        recoveries = [
            task
            for task in _tasks(document[0].get("tasks", []))
            if "restarted" in json.dumps(task.get("ansible.builtin.systemd", {}))
        ]
        self.assertEqual(len(recoveries), 1)
        self.assertIn("when", recoveries[0])
        condition = json.dumps(recoveries[0]["when"])
        self.assertIn("flow_akvorado_netbox_outage_armed", condition)
        self.assertIn("flow_akvorado_netbox_state_before_recovery", condition)

    def test_the_recovery_is_armed_before_the_stop(self):
        """The recovery is armed before the stop of the container.

        The stop of the container can fail **after** it stopped the
        container, and the recovery therefore has to be armed before the
        attempt and not after it.
        """
        names = [
            task.get("name", "")
            for task in _tasks(self.playbook()[0].get("tasks", []))
        ]
        self.assertLess(
            names.index("Arm the recovery of the web interface of NetBox"),
            names.index("Stop the web interface of NetBox"),
            "the recovery is armed after the stop of the container",
        )
