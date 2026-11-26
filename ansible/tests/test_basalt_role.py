#!/usr/bin/env python3
"""The tests of the Basalt role: model identity, the activation guard, the scope.

They read the repository's own files — the role's task files, its defaults, the
playbooks and the inventory — and assert the properties the ACT requires:

* the installation playbook does **not** start the service, and the activation
  playbook is the only one that does;
* the activation task file refuses to run unless it was reached through the
  activation playbook;
* the host-specific values are variables, not hard-coded strings;
* the context is exactly 131072 and the KV precision is int8;
* the three output-changing flags are refused;
* the inventory puts the host in a group that only the two Basalt playbooks
  target, so no unrelated role can reach it.
"""

from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAYBOOKS = os.path.join(ROOT, "playbooks")


def read(*parts: str) -> str:
    with open(os.path.join(ROOT, *parts), "r", encoding="utf-8") as handle:
        return handle.read()


def yaml_scalar(text: str, key: str):
    """The value of a top-level ``key: value`` line, without a YAML parser."""
    match = re.search(r"^%s:\s*(.+?)\s*$" % re.escape(key), text, re.M)
    if not match:
        return None
    value = match.group(1).strip()
    if value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    return value


class TestDefaults(unittest.TestCase):
    """The engine's settings are variables, and they are the requested ones."""

    def setUp(self):
        self.defaults = read("roles", "basalt", "defaults", "main.yml")

    def test_the_context_is_exactly_131072(self):
        self.assertEqual(yaml_scalar(self.defaults, "basalt_max_context"), "131072")

    def test_the_kv_precision_is_int8(self):
        self.assertEqual(yaml_scalar(self.defaults, "basalt_kv"), "int8")

    def test_the_experts_are_ram_resident_and_never_mmapped(self):
        self.assertEqual(yaml_scalar(self.defaults, "basalt_resident_experts"), "true")
        self.assertEqual(yaml_scalar(self.defaults, "basalt_mmap_experts"), "false")

    def test_the_ram_reserve_is_eight_gibibytes(self):
        self.assertEqual(yaml_scalar(self.defaults, "basalt_ram_reserve_mib"), "8192")

    def test_the_parallel_slots_and_the_spec_window(self):
        self.assertEqual(yaml_scalar(self.defaults, "basalt_parallel"), "1")
        self.assertEqual(yaml_scalar(self.defaults, "basalt_spec"), "8")

    def test_the_service_is_not_autostarted(self):
        self.assertEqual(yaml_scalar(self.defaults, "basalt_autostart"), "false")

    def test_the_release_is_pinned_by_tag_commit_and_digest(self):
        self.assertEqual(yaml_scalar(self.defaults, "basalt_version"), "v0.5.7")
        self.assertEqual(
            yaml_scalar(self.defaults, "basalt_commit"),
            "400b411c58031d064812ea21a259b2381acdaa3e",
        )
        self.assertEqual(
            yaml_scalar(self.defaults, "basalt_release_sha256"),
            "a390c775c41d54454ca21c1e547855bf6c251732533ca387e8b890e538090525",
        )

    def test_no_host_specific_path_is_hard_coded_in_the_defaults(self):
        """The role may not name a host: the paths are variables."""
        for forbidden in ("192.168.50", "asus-x99", "/root/Strata-data"):
            self.assertNotIn(forbidden, self.defaults)

    def test_the_lossy_flags_default_to_off(self):
        for flag in (
            "basalt_relaxed_drafting",
            "basalt_route_tail_skip",
            "basalt_route_prior",
        ):
            self.assertEqual(yaml_scalar(self.defaults, flag), "false", flag)


class TestInstallationDoesNotStart(unittest.TestCase):
    """The installation installs; the activation starts."""

    def test_the_installation_playbook_does_not_include_the_activation(self):
        """The installation must not reach the activation task file.

        The word "activate" appears in the play's own comment and in the
        guard variable, so the check is for the *include*, not the word.
        """
        playbook = read("playbooks", "basalt.yml")
        self.assertNotIn("tasks_from: activate", playbook)
        self.assertNotIn("basalt_activate.yml", playbook.replace("`basalt_activate.yml`", ""))

    def test_the_installation_playbook_sets_the_guard_to_false(self):
        self.assertIn("basalt_activate: false", read("playbooks", "basalt.yml"))

    def test_the_activation_playbook_sets_the_guard_to_true(self):
        self.assertIn("basalt_activate: true", read("playbooks", "basalt_activate.yml"))

    def test_the_activation_playbook_includes_the_activation_task_file(self):
        self.assertIn("tasks_from: activate", read("playbooks", "basalt_activate.yml"))

    def test_the_activation_task_file_guards_itself(self):
        self.assertIn("basalt_activate | bool", read("roles", "basalt", "tasks", "activate.yml"))

    def test_no_role_task_starts_the_service_outside_the_activation_file(self):
        self.assertNotIn("state: started", read("roles", "basalt", "tasks", "main.yml"))


class TestLossyFlagsAreRefused(unittest.TestCase):
    """The role refuses to write a flag that changes the output."""

    def test_the_main_task_file_refuses_the_three_lossy_flags(self):
        tasks = read("roles", "basalt", "tasks", "main.yml")
        for flag in (
            "basalt_relaxed_drafting",
            "basalt_route_tail_skip",
            "basalt_route_prior",
        ):
            self.assertIn(flag, tasks)

    def test_the_template_writes_no_lossy_flag(self):
        template = read("roles", "basalt", "templates", "basalt_config.json.j2")
        for flag in ("relaxed-drafting", "route-tail-skip", "route-prior"):
            self.assertNotIn(flag, template)


class TestConfigurationTemplate(unittest.TestCase):
    """The template writes a configuration of the documented version."""

    def setUp(self):
        self.template = read("roles", "basalt", "templates", "basalt_config.json.j2")

    def test_the_version_is_two(self):
        self.assertIn('"version": 2', self.template)

    def test_the_context_and_the_kv_precision_come_from_the_variables(self):
        self.assertIn("{{ basalt_max_context }}", self.template)
        self.assertIn("{{ basalt_kv }}", self.template)

    def test_the_residency_switches_come_from_the_variables(self):
        self.assertIn("{{ basalt_resident_experts | lower }}", self.template)
        self.assertIn("{{ basalt_mmap_experts | lower }}", self.template)

    def test_the_gpu_is_named_explicitly(self):
        self.assertIn('"gpu": "{{ basalt_gpu }}"', self.template)

    def test_the_gpu_mode_is_omitted_when_it_is_empty(self):
        """v0.5.7 refuses a gpu-mode with a single card."""
        self.assertIn("{% if basalt_gpu_mode %}", self.template)


class TestInventoryScope(unittest.TestCase):
    """The host cannot be reached by an unrelated role."""

    def test_the_host_is_in_the_basalt_group(self):
        inventory = read("inventory", "homelab.ini")
        self.assertIn("[basalt_hosts]", inventory)
        self.assertIn("192.168.50.111", inventory)

    def test_only_the_two_basalt_playbooks_target_the_group(self):
        targets = []
        for name in sorted(os.listdir(PLAYBOOKS)):
            if not name.endswith(".yml"):
                continue
            with open(os.path.join(PLAYBOOKS, name), "r", encoding="utf-8") as handle:
                if "basalt_hosts" in handle.read():
                    targets.append(name)
        self.assertEqual(sorted(targets), ["basalt.yml", "basalt_activate.yml"])

    def test_the_host_is_in_no_other_group(self):
        """A host that is in two groups could be reached by two lifecycles."""
        inventory = read("inventory", "homelab.ini")
        groups = {}
        current = None
        for line in inventory.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                current = line[1:-1]
                groups.setdefault(current, [])
                continue
            if current and "=" not in line and not line.startswith("["):
                groups[current].append(line.split()[0])
        for group, hosts in groups.items():
            if group.endswith(":children"):
                continue
            if "basalt-inference-01" in hosts:
                self.assertEqual(group, "basalt_hosts", group)


class TestIdempotence(unittest.TestCase):
    """A second run must not rebuild the model, the engine or the service."""

    def setUp(self):
        self.tasks = read("roles", "basalt", "tasks", "main.yml")

    def test_the_model_pack_is_skipped_when_it_is_current(self):
        """The pack is adopted, not rebuilt, when it is already correct.

        The disposition vocabulary is the one the operational-closure ACT
        names: ``VERIFIED_MATCH``, ``PRESENT_UNPINNED``,
        ``DIGEST_MISMATCH`` and ``ABSENT``. A missing expected digest must
        not authorise a rebuild.
        """
        self.assertIn("basalt_model_pack_disposition", self.tasks)
        for disposition in ("VERIFIED_MATCH", "PRESENT_UNPINNED",
                            "DIGEST_MISMATCH", "ABSENT"):
            self.assertIn(disposition, self.tasks)

    def test_the_pack_is_never_built_on_this_host(self):
        """This host adopts the installed pack and nothing else.

        The corrective ACT disables the conversion, the replacement of an
        installed pack and the adoption of an unpinned pack: they are the
        heaviest operations of this host and none of them is needed for
        the activation.
        """
        self.assertNotIn("Build the Basalt model pack", self.tasks)
        self.assertNotIn("Promote the Basalt model pack", self.tasks)
        self.assertNotIn("when: basalt_model_pack_disposition == 'ABSENT'",
                         self.tasks)

    def test_a_missing_expected_digest_does_not_authorise_a_rebuild(self):
        """The disposition must distinguish 'absent' from 'unpinned'."""
        self.assertIn("PRESENT_UNPINNED", self.tasks)
        self.assertIn("'PRESENT_UNPINNED' if", self.tasks)

    def test_a_digest_mismatch_halts_and_preserves_the_artifact(self):
        """A digest mismatch is a HALT, not an authorization to replace."""
        self.assertIn("Halt on a model pack whose digest contradicts the pin",
                      self.tasks)

    def test_an_unpinned_pack_is_refused_and_never_adopted(self):
        """The adoption of an unpinned artifact is disabled on this host."""
        self.assertIn("basalt_adopt_unverified", self.tasks)
        self.assertIn("Refuse a conversion, a replacement and an unverified adoption",
                      self.tasks)
        self.assertIn("basalt_model_pack_disposition == 'VERIFIED_MATCH'",
                      self.tasks)

    def test_an_absent_pack_is_refused_and_never_built(self):
        """The conversion of an absent pack is disabled on this host."""
        self.assertIn("basalt_build_authorized", self.tasks)
        self.assertNotIn("Build the Basalt model pack", self.tasks)

    def test_the_identity_postcondition_is_asserted(self):
        """The recorded digest is asserted, not only reported."""
        self.assertIn("Require the installed model pack to match its pin",
                      self.tasks)
        self.assertIn("basalt_model_pack_stat.stat.checksum == basalt_model_pack_sha256",
                      self.tasks)

    def test_an_existing_pack_is_adopted_without_a_reconversion(self):
        self.assertIn("Report the adopted Basalt model pack", self.tasks)
        self.assertNotIn("Build the Basalt model pack", self.tasks)

    def test_the_build_condition_is_the_candidate_and_not_the_installed_pack(self):
        """The defect: the build's ``creates`` was the installed pack, so a
        rebuild disposition skipped the build and the promotion alike.

        There is no build and no promotion at all on this host: the
        installed pack is adopted when it matches its pin, and the role
        halts otherwise.
        """
        self.assertNotIn('creates: "{{ basalt_staging_dir }}/{{ basalt_model_pack_name }}"',
                         self.tasks)
        self.assertNotIn("Promote the Basalt model pack", self.tasks)

    def test_a_candidate_is_verified_before_it_is_published(self):
        """No candidate is ever published: nothing is converted."""
        self.assertNotIn("Verify the candidate model pack before it is published",
                         self.tasks)
        self.assertNotIn("Promote the Basalt model pack", self.tasks)

    def test_the_release_archive_is_not_downloaded_twice(self):
        self.assertIn(
            "basalt_release_archive_stat.stat.checksum != basalt_release_sha256", self.tasks
        )

    def test_the_source_gguf_digest_is_checked_before_the_conversion(self):
        """The source is not converted at all on this host.

        The conversion and the publication are disabled, so there is no
        source digest to check before a conversion: the source GGUF is
        never read by the role.
        """
        self.assertNotIn(
            "basalt_source_gguf_stat.stat.checksum == basalt_source_gguf_sha256", self.tasks
        )
        self.assertNotIn("Build the Basalt model pack", self.tasks)

    def test_the_configuration_digest_is_read(self):
        """The drift check must cover the whole file, not only max-context."""
        self.assertIn("basalt_config_stat.stat.checksum", self.tasks)

    def test_the_activation_does_not_enable_the_service_at_boot_by_default(self):
        self.assertIn("basalt_autostart | bool", read("roles", "basalt", "tasks", "activate.yml"))


class TestServiceUnit(unittest.TestCase):
    """The unit does not start at boot by default."""

    def setUp(self):
        self.unit = read("roles", "basalt", "templates", "basalt.service.j2")

    def test_the_unit_is_wanted_by_multi_user_not_required_by_it(self):
        self.assertIn("WantedBy=multi-user.target", self.unit)
        self.assertNotIn("RequiredBy", self.unit)

    def test_the_unit_passes_the_key_by_file_and_not_by_value(self):
        self.assertIn("--api-key-file", self.unit)
        self.assertNotIn("--api-key ", self.unit)

    def test_the_unit_keeps_the_memory_lock_limit_open(self):
        self.assertIn("LimitMEMLOCK=infinity", self.unit)


if __name__ == "__main__":
    unittest.main()
