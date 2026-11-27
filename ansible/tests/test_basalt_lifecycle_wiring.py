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

    def test_the_activation_submits_the_operation_to_the_service_manager(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertIn("basaltctl_binary", tasks)
        self.assertIn('"status"', tasks)
        self.assertIn('"systemctl"', tasks)
        self.assertIn("{{ basalt_activate_unit_name }}.service", tasks)

    def test_the_activation_never_starts_the_engine_itself(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertNotIn("state: started", tasks)
        self.assertNotIn('"{{ basalt_service_name }}.service"', tasks)

    def test_the_activation_never_stops_a_unit(self):
        # A stop outside the exclusive lock of the controller is a mutation
        # of the host that the lifecycle does not own.
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertNotIn("state: stopped", tasks)

    def test_the_activation_does_not_rewrite_the_configuration(self):
        # The configuration of the controller belongs to the installation:
        # the recovery contract is what the restoration executes, and it
        # must not change between the installation and the activation.
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertNotIn("basaltctl.json.j2", tasks)

    def test_the_activation_reloads_the_service_manager_first(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertIn("daemon_reload", tasks)

    def test_the_activation_waits_for_the_completion_of_the_start_job(self):
        # The submission is a blocking start job: systemd completes it
        # when the unit's operation is over, and Ansible supervises it
        # with a bounded asynchronous wait.
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertNotIn("--no-block", tasks)
        self.assertIn('"start"', tasks)
        self.assertIn("async:", tasks)
        self.assertIn("poll:", tasks)

    def test_the_activation_does_not_reset_the_failure_counters(self):
        # The failure counters are the service manager's own history.
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertNotIn("reset-failed", tasks)

    def test_the_activation_verifies_the_operation_identity(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertIn("recovery.operation_id", tasks)
        self.assertIn("ExecMainStatus", tasks)

    def test_the_activation_budget_covers_the_lock_wait(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertIn("basalt_lock_wait_s", tasks)
        self.assertIn("basalt_activation_timeout", tasks)

    def test_the_activation_never_stops_the_incumbent_itself(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertNotIn("runtime stop", tasks)

    def test_the_role_holds_no_python_lifecycle_authority(self):
        files = os.path.join(ROOT, "roles", "basalt", "files")
        for name in ("basalt_transaction.py", "basalt_recovery.py",
                     "activate_basalt.sh"):
            self.assertFalse(os.path.exists(os.path.join(files, name)), name)

    def test_the_role_installs_the_persistent_service_of_the_incumbent(self):
        # The incumbent is restored by starting **its own** unit. A
        # program of the controller belongs to the controller's own
        # control group, and the service manager kills it with that group
        # when the controller's unit ends.
        tasks = read("roles", "basalt", "tasks", "main.yml")
        self.assertIn("basalt_incumbent.service.j2", tasks)
        self.assertIn("basalt_incumbent_unit_name", tasks)

    def test_the_deployment_pins_the_identity_of_the_controller(self):
        # An installed controller whose identity differs from the
        # qualified artifact may not authorise the mutation of the
        # incumbent, and the deployment refuses to install one.
        tasks = read("roles", "basalt", "tasks", "main.yml")
        self.assertIn("basaltctl_binary_sha256", tasks)
        self.assertIn("checksum_algorithm: sha256", tasks)

    def test_the_operator_restoration_starts_the_persistent_unit(self):
        # The out-of-band path is closed as well: it starts the unit, and
        # it never starts the incumbent with a program of its own.
        script = read("roles", "basalt", "files", "restore-incumbent.sh")
        self.assertIn('systemctl start "$UNIT"', script)
        self.assertNotIn("runtime start", script)


class TestTheIncumbentsUnit(unittest.TestCase):
    """The incumbent has an ownership of its own."""

    def test_the_unit_owns_the_incumbent(self):
        unit = read("roles", "basalt", "templates", "basalt_incumbent.service.j2")
        self.assertIn("RemainAfterExit=yes", unit)
        self.assertIn("runtime start", unit)
        self.assertIn("runtime stop", unit)

    def test_the_unit_cleans_its_own_control_group(self):
        # The cleanup of the control group is **not** weakened: the
        # incumbent's processes belong to the unit, and they must not
        # survive it.
        unit = read("roles", "basalt", "templates", "basalt_incumbent.service.j2")
        self.assertIn("KillMode=control-group", unit)

    def test_the_unit_is_not_enabled_at_boot(self):
        # The ownership of the incumbent belongs to the lifecycle
        # controller, and the controller is the only authority.
        unit = read("roles", "basalt", "templates", "basalt_incumbent.service.j2")
        self.assertNotIn("Restart=always", unit)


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
        # The reconciliation never resumes a forward activation.
        self.assertNotIn("basaltctl_binary }} activate", unit)

    def test_the_reconciliation_unit_is_bounded(self):
        unit = read("roles", "basalt", "templates", "basalt_reconcile.service.j2")
        self.assertIn("StartLimitBurst", unit)
        self.assertIn("StartLimitIntervalSec", unit)

    def test_the_activation_is_supervised_by_the_service_manager(self):
        unit = read("roles", "basalt", "templates", "basalt_activate.service.j2")
        self.assertIn("basaltctl", unit)
        self.assertIn("activate", unit)
        self.assertIn("OnFailure={{ basalt_reconcile_unit_name }}.service", unit)

    def test_the_activation_unit_is_not_restarted_by_itself(self):
        unit = read("roles", "basalt", "templates", "basalt_activate.service.j2")
        self.assertNotIn("Restart=always", unit)

    def test_the_reconciliation_is_ordered_after_the_activation(self):
        # The service manager may start the reconciliation while the
        # activation still holds the lifecycle lock. The ordering makes it
        # wait for the activation to finish.
        unit = read("roles", "basalt", "templates", "basalt_reconcile.service.j2")
        self.assertIn("{{ basalt_activate_unit_name }}.service", unit)

    def test_the_reconciliation_covers_the_lock_wait(self):
        unit = read("roles", "basalt", "templates", "basalt_reconcile.service.j2")
        self.assertIn("basalt_lock_wait_s", unit)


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
            "basalt_activate_unit_name": "basalt-activate",
            "basalt_logs_dir": "/opt/basalt/logs",
            "basalt_install_root": "/opt/basalt",
            "basalt_activation_timeout": 7200,
            "basalt_lock_wait_s": 900,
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
            "basalt_engine_cache_dir": "/root/.cache/basalt",
            "basalt_incumbent_unit_name": "basalt-incumbent",
            "basaltctl_binary": "/opt/basalt/bin/basaltctl",
            "basaltctl_binary_sha256": "0" * 64,
        }
        self.assertIn("basaltctl_expected_pack_sha256", defaults)
        template = read("roles", "basalt", "templates", "basaltctl.json.j2")
        rendered = renderer(template, variables)
        document = json.loads(rendered) if isinstance(rendered, str) else rendered
        self.assertEqual(document["engine_unit"], "basalt")
        self.assertEqual(document["incumbent"]["profile"], "launch-iq3_s-128k")
        # The incumbent's **own** persistent service is named by the
        # configuration: it is the ownership of the restoration.
        self.assertEqual(document["incumbent"]["unit"], "basalt-incumbent")
        # The identity of the qualified controller is pinned by the
        # configuration: it is the gate of the deployment.
        self.assertEqual(document["controller"]["sha256"], "0" * 64)
        self.assertEqual(document["controller"]["path"],
                         "/opt/basalt/bin/basaltctl")
        self.assertEqual(document["engine"]["expected_context"], 131072)
        self.assertEqual(document["artifact"]["sha256"], "0" * 64)
        self.assertEqual(document["budgets"]["max_restore_attempts"], 3)
        self.assertEqual(document["activate_unit"], "basalt-activate")
        self.assertEqual(document["engine"]["log_path"], "/opt/basalt/logs/engine.log")
        self.assertIn("experts_gpu=resident", document["engine"]["residency_components"])
        self.assertIn("ple_ram=resident", document["engine"]["residency_components"])
        self.assertIn("experts_fallback=absent", document["engine"]["residency_components"])
        # The file mapping of the experts is allowed and it is
        # informational: the policy does not name it, and it does not
        # forbid it either.
        self.assertNotIn("experts_file=absent", document["engine"]["residency_components"])
        # The **cache directory** of the engine is the seam that makes
        # the boundary of the invocation establishable **before** the
        # start: the log of the engine is inside it, and the size of the
        # log before the start is the boundary.
        self.assertEqual(document["engine"]["cache_dir"], "/root/.cache/basalt")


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

    def test_a_committed_activation_is_not_a_discharged_obligation(self):
        model = read_repository("nim", "basaltctl", "src", "model.nim")
        lifecycle = read_repository("nim", "basaltctl", "src", "lifecycle.nim")
        self.assertIn("rpCommitted", model)
        self.assertIn("obligationLive", model)
        self.assertIn("rpCommitted", lifecycle)

    def test_the_persistence_checks_its_synchronisation(self):
        utility = read_repository("nim", "basaltctl", "src", "util.nim")
        store = read_repository("nim", "basaltctl", "src", "store.nim")
        self.assertIn("could not be synchronised", utility)
        self.assertNotIn("discard posix.fsync", utility)
        self.assertNotIn("discard posix.fsync", store)

    def test_an_unknown_recovery_phase_is_rejected(self):
        model = read_repository("nim", "basaltctl", "src", "model.nim")
        self.assertIn("is not a known state", model)

    def test_the_restoration_executes_the_persisted_contract(self):
        # The restoration executes the **persisted** contract: the unit
        # of the persisted contract is started, and the unit is what owns
        # the incumbent's processes.
        lifecycle = read_repository("nim", "basaltctl", "src", "lifecycle.nim")
        self.assertIn("incumbentUnitStart(record.contract.unit)", lifecycle)

    def test_the_restoration_never_starts_the_incumbent_with_a_program(self):
        # A program of the controller belongs to the controller's own
        # control group, and the service manager kills it with that group
        # when the controller's unit ends.
        lifecycle = read_repository("nim", "basaltctl", "src", "lifecycle.nim")
        self.assertNotIn("incumbentStartCommand(record.contract.start)", lifecycle)

    def test_the_restoration_requires_the_ownership_of_the_incumbent(self):
        # RESTORED is published only when the durable postcondition is
        # established, and the ownership of the incumbent is part of it.
        lifecycle = read_repository("nim", "basaltctl", "src", "lifecycle.nim")
        self.assertIn("incumbentUnitOwns", lifecycle)
        self.assertIn("rpRestored", lifecycle)

    def test_the_deployment_gate_is_before_every_mutation(self):
        # A controller whose identity differs from the qualified artifact
        # may not authorise the mutation of the incumbent.
        lifecycle = read_repository("nim", "basaltctl", "src", "lifecycle.nim")
        self.assertIn("deploymentGate", lifecycle)
        self.assertIn("ExitControllerMismatch", lifecycle)

    def test_the_capture_of_a_command_is_bounded(self):
        # The read of a capture is bounded, and the capture file does not
        # grow without a bound.
        execution = read_repository("nim", "basaltctl", "src", "exec.nim")
        self.assertNotIn("handle.readAll()", execution)
        self.assertIn("truncateCapture", execution)

    def test_the_role_adopts_the_pack_and_converts_nothing(self):
        tasks = read("roles", "basalt", "tasks", "main.yml")
        self.assertNotIn("Build the Basalt model pack", tasks)
        self.assertNotIn("Promote the Basalt model pack", tasks)
        self.assertIn("basalt_build_authorized", tasks)
        self.assertIn("basalt_adopt_unverified", tasks)

    def test_the_log_evidence_is_bound_to_the_current_invocation(self):
        backend = read_repository("nim", "basaltctl", "src", "backend.nim")
        self.assertIn("unitInvocation", backend)
        self.assertIn("processStartEpoch", backend)
        self.assertIn("basalt: system:", backend)

    def test_the_residency_policy_is_normalised_once(self):
        model = read_repository("nim", "basaltctl", "src", "model.nim")
        backend = read_repository("nim", "basaltctl", "src", "backend.nim")
        self.assertIn("residencyRequirements", model)
        self.assertIn("residencySatisfied", model)
        self.assertIn("mergeResidency(observed, proven, requirements)", backend)

    def test_the_restoration_has_two_authorized_branches(self):
        lifecycle = read_repository("nim", "basaltctl", "src", "lifecycle.nim")
        self.assertIn("rdAlreadyRestored", lifecycle)
        self.assertIn("rdStartRequired", lifecycle)
        self.assertIn("rdForbidden", lifecycle)
        self.assertIn("enginePositivelyAbsent", lifecycle)

    def test_the_residency_is_a_tri_state(self):
        model = read_repository("nim", "basaltctl", "src", "model.nim")
        self.assertIn("bsIndeterminate", model)
        self.assertIn("bsNotResident", model)
        self.assertIn("bsResident", model)

    def test_the_record_absence_is_only_a_genuine_enoent(self):
        store = read_repository("nim", "basaltctl", "src", "store.nim")
        self.assertIn("ENOENT", store)
        self.assertIn("is not a regular file", store)

    def test_the_contract_digest_is_verified(self):
        model = read_repository("nim", "basaltctl", "src", "model.nim")
        self.assertIn("does not match its content", model)

    def test_the_lock_is_acquired_with_a_bounded_wait(self):
        store = read_repository("nim", "basaltctl", "src", "store.nim")
        lifecycle = read_repository("nim", "basaltctl", "src", "lifecycle.nim")
        self.assertIn("acquireLockWithin", store)
        self.assertIn("acquireLockWithin", lifecycle)

    def test_the_restoration_uses_the_persisted_identity(self):
        lifecycle = read_repository("nim", "basaltctl", "src", "lifecycle.nim")
        self.assertIn("incumbentStatusCommand(contract.status)", lifecycle)
        self.assertIn("incumbentPidsCommand(contract.processMatch)", lifecycle)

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
                       "a mismatched model pack",
                       "the death of the controller after the incumbent's shutdown",
                       "the failure of the engine after a committed activation",
                       "a persistence that cannot be established",
                       "an unknown or unreadable recovery record",
                       "a configuration drift cannot change the target",
                       "the restoration attempts remain bounded",
                       "a failed discovery does not authorise the release",
                       "an absent start-up log establishes no residency",
                       "the SSD-backed generation does not qualify as RAM residency",
                       "a RAM-backed generation qualifies",
                       "the generations of the engine's log are not combined",
                       "an empty or malformed recovery record blocks the activation",
                       "a contract whose digest does not match its content blocks the activation",
                       "an unreadable recovery record blocks the activation",
                       "an unexpected object at the record path blocks the activation",
                       "the reconciliation waits for the lock of the activation",
                       "a healthy incumbent that owns the GPU allocations is already restored",
                       "an allocation that does not belong to the incumbent is not a restoration",
                       "the extraction, the merger and the readiness gate speak one policy",
                       "a RAM-backed generation passes the complete readiness gate",
                       "an unknown discovery forbids the start of the incumbent",
                       "a residual allocation forbids the start of the incumbent"):
            self.assertIn(phrase, fixture, phrase)


if __name__ == "__main__":
    unittest.main()
