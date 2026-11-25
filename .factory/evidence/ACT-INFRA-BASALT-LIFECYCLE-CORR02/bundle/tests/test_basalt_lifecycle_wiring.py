#!/usr/bin/env python3
"""The wiring of the compiled lifecycle controller.

The controller is the single authority of the Basalt lifecycle. These
tests read the repository's own files and they assert the properties
that the architecture depends on:

  * the Ansible role only distributes the executable, renders the
    configuration, installs the units and invokes the controller;
  * the engine's unit never resumes a forward activation by itself;
  * the recovery path of the controller is one path, and it is durable;
  * the external commands run with explicit argument vectors.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
REPOSITORY = os.path.dirname(ROOT)
sys.path.insert(0, HERE)

from ansible_template import template_renderer  # noqa: E402


def read(*parts: str) -> str:
    with open(os.path.join(ROOT, *parts), "r", encoding="utf-8") as handle:
        return handle.read()


def read_repository(*parts: str) -> str:
    with open(os.path.join(REPOSITORY, *parts), "r", encoding="utf-8") as handle:
        return handle.read()


class TestTheRoleOfTheController(unittest.TestCase):
    """Ansible distributes, renders, installs and invokes."""

    def test_the_role_distributes_the_compiled_controller(self):
        tasks = read("roles", "basalt", "tasks", "main.yml")
        self.assertIn("basaltctl_binary", tasks)
        self.assertIn("basaltctl.json.j2", tasks)

    def test_the_activation_invokes_the_controller(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertIn("basaltctl_binary", tasks)
        self.assertIn('"activate"', tasks)
        self.assertIn('"status"', tasks)

    def test_the_activation_never_starts_the_unit_itself(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertNotIn("state: started", tasks)
        self.assertNotIn("systemctl start", tasks)

    def test_the_activation_never_stops_the_incumbent_itself(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertNotIn("runtime stop", tasks)

    def test_the_role_holds_no_python_lifecycle_authority(self):
        files = os.path.join(ROOT, "roles", "basalt", "files")
        for name in ("basalt_transaction.py", "basalt_recovery.py",
                     "activate_basalt.sh"):
            self.assertFalse(os.path.exists(os.path.join(files, name)), name)


class TestTheUnits(unittest.TestCase):
    """The service manager supervises; it does not decide."""

    def test_the_engine_unit_does_not_restart_itself(self):
        unit = read("roles", "basalt", "templates", "basalt.service.j2")
        self.assertIn("Restart=no", unit)
        self.assertNotIn("Restart=on-failure", unit)

    def test_the_failure_of_the_engine_unit_is_a_reconciliation(self):
        unit = read("roles", "basalt", "templates", "basalt.service.j2")
        self.assertIn("OnFailure={{ basalt_reconcile_unit_name }}.service", unit)

    def test_the_reconciliation_unit_invokes_the_controller(self):
        unit = read("roles", "basalt", "templates", "basalt_reconcile.service.j2")
        self.assertIn("basaltctl", unit)
        self.assertIn("reconcile", unit)
        self.assertNotIn("activate", unit)

    def test_the_reconciliation_unit_is_bounded(self):
        unit = read("roles", "basalt", "templates", "basalt_reconcile.service.j2")
        self.assertIn("StartLimitBurst", unit)
        self.assertIn("StartLimitIntervalSec", unit)


class TestTheConfiguration(unittest.TestCase):
    """The configuration is rendered, and it is machine-readable."""

    def test_the_rendered_configuration_is_a_valid_document(self):
        renderer = template_renderer()
        if renderer is None:
            self.skipTest("no usable Ansible installation is available")
        defaults = read("roles", "basalt", "defaults", "main.yml")
        variables = {
            "basalt_state_dir": "/opt/basalt/state",
            "basalt_service_name": "basalt",
            "basalt_reconcile_unit_name": "basalt-reconcile",
            "basalt_strata_control": "/root/strata.py",
            "basalt_strata_control_python": "/root/python",
            "basalt_strata_profile": "launch-iq3_s-128k",
            "basalt_incumbent_process_match": "strata --serve",
            "basalt_bind_host": "127.0.0.1",
            "basalt_port": 18081,
            "basalt_api_key_file": "/opt/basalt/keys/basalt.key",
            "basalt_model_alias": "qwen3.8-flash-next-iq3_s",
            "basalt_max_context": 131072,
            "basalt_model_pack": "/opt/basalt/models/model.basalt",
            "basaltctl_expected_pack_sha256": "0" * 64,
            "basalt_stop_timeout": 120,
            "basalt_start_timeout": 4200,
            "basalt_start_delay": 5,
            "basalt_max_restore_attempts": 3,
            "basalt_command_timeout": 120,
            "basalt_http_timeout_ms": 30000,
        }
        self.assertIn("basaltctl_expected_pack_sha256", defaults)
        template = read("roles", "basalt", "templates", "basaltctl.json.j2")
        rendered = renderer(template, variables)
        document = json.loads(rendered) if isinstance(rendered, str) else rendered
        self.assertEqual(document["engine_unit"], "basalt")
        self.assertEqual(document["incumbent"]["profile"], "launch-iq3_s-128k")
        self.assertEqual(document["engine"]["expected_context"], 131072)
        self.assertEqual(document["artifact"]["sha256"], "0" * 64)
        self.assertEqual(document["budgets"]["max_restore_attempts"], 3)


class TestTheController(unittest.TestCase):
    """The compiled controller keeps the properties of the architecture."""

    def test_the_sources_are_present(self):
        for name in ("src/basaltctl.nim", "src/lifecycle.nim", "src/store.nim",
                     "src/backend.nim", "src/exec.nim", "src/http.nim",
                     "src/sha256.nim", "src/model.nim", "src/util.nim",
                     "tests/test_lifecycle.nim", "build.sh", "config.nims"):
            self.assertTrue(os.path.exists(
                os.path.join(REPOSITORY, "nim", "basaltctl", name)), name)

    def test_the_recovery_record_is_written_durably(self):
        store = read_repository("nim", "basaltctl", "src", "store.nim")
        self.assertIn("writeFileDurable", store)
        self.assertIn("fsync", store)

    def test_the_external_commands_use_argument_vectors(self):
        execution = read_repository("nim", "basaltctl", "src", "exec.nim")
        self.assertIn("execvp", execution)
        self.assertNotIn("poEvalCommand", execution)
        self.assertNotIn("/bin/sh", execution)

    def test_the_readiness_does_not_use_an_aggregate_resident_set(self):
        backend = read_repository("nim", "basaltctl", "src", "backend.nim")
        self.assertNotIn("VmRSS", backend)
        self.assertIn("VmLck", backend)

    def test_the_incumbent_vocabulary_is_matched_exactly(self):
        backend = read_repository("nim", "basaltctl", "src", "backend.nim")
        self.assertIn("isNegatedBefore", backend)

    def test_the_fixture_names_the_mandatory_scenarios(self):
        fixture = read_repository("nim", "basaltctl", "tests", "test_lifecycle.nim")
        for phrase in ("a successful asynchronous activation",
                       "an interruption after the incumbent's shutdown",
                       "an interruption during the loading of the engine",
                       "a recovery while the engine is active",
                       "a failed GPU discovery",
                       "an unresolved restoration forbids the next activation",
                       "a concurrent entry point is refused",
                       "an invalid incumbent status",
                       "a mismatched model pack"):
            self.assertIn(phrase, fixture, phrase)


if __name__ == "__main__":
    unittest.main()
