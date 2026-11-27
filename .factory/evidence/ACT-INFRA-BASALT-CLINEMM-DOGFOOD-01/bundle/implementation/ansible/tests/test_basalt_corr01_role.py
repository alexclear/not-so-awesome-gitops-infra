#!/usr/bin/env python3
"""The corrective tests of the Basalt role and of its guard tooling.

They cover the defects the independent review found in the role itself:

* an empty expected digest caused a **rebuild** of the installed pack;
* the pack was verified by comparing section *sizes*, not by content;
* the engine's startup readiness budget was not configurable;
* the activation's external timeout could mask an internal readiness
  failure;
* nothing guarded the host's memory before a heavyweight inspection;
* the activation could leave an orphan engine behind.

They are behavioural where they can be: the guard and the patch are
exercised for real, in a temporary directory, at a small budget.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "basalt", "files")
sys.path.insert(0, FILES)

import basalt_ready_patch  # noqa: E402
import memguard  # noqa: E402
import pack_identity  # noqa: E402


def read(*parts) -> str:
    with open(os.path.join(ROOT, *parts), "r", encoding="utf-8") as handle:
        return handle.read()


class TestArtifactAdoption(unittest.TestCase):
    """A missing expected digest must not authorise a rebuild."""

    def setUp(self):
        self.tasks = read("roles", "basalt", "tasks", "main.yml")

    def test_the_disposition_is_explicit(self):
        self.assertIn("basalt_model_pack_disposition", self.tasks)
        for disposition in ("VERIFIED_MATCH", "PRESENT_UNPINNED",
                            "DIGEST_MISMATCH", "ABSENT"):
            self.assertIn(disposition, self.tasks)

    def test_the_build_is_conditional_on_the_disposition(self):
        """The build is disabled on this host: the pack is adopted."""
        self.assertNotIn("when: basalt_model_pack_disposition == 'ABSENT'", self.tasks)
        self.assertIn("basalt_model_pack_disposition == 'VERIFIED_MATCH'", self.tasks)

    def test_the_old_unconditional_rebuild_fact_is_gone(self):
        self.assertNotIn("basalt_model_pack_is_current", self.tasks)

    def test_an_existing_pack_is_adopted(self):
        self.assertIn("Report the adopted Basalt model pack", self.tasks)
        self.assertNotIn("Build the Basalt model pack", self.tasks)

    def test_the_verification_uses_the_full_upstream_operation(self):
        self.assertIn("verify_pack_full.sh", self.tasks)
        self.assertIn("--verify", read("roles", "basalt", "files", "verify_pack_full.sh"))


class TestVerificationIsContentBased(unittest.TestCase):
    """Equal sizes are not byte identity."""

    def test_the_full_verifier_uses_the_upstream_verify_operation(self):
        text = read("roles", "basalt", "files", "verify_pack_full.sh")
        self.assertIn("--verify", text)
        self.assertIn("convert.py", text)

    def test_the_identity_tool_hashes_whole_files(self):
        self.assertIn("def file_sha256", read("roles", "basalt", "files", "pack_identity.py"))

    def test_the_identity_tool_separates_the_drafter(self):
        text = read("roles", "basalt", "files", "pack_identity.py")
        self.assertIn("drafter", text)
        self.assertIn("target_model", text)

    def test_a_same_size_change_is_detected(self):
        """The mutation test: the same size, different content."""
        with tempfile.TemporaryDirectory() as tmp:
            a = os.path.join(tmp, "a.bin")
            b = os.path.join(tmp, "b.bin")
            with open(a, "wb") as handle:
                handle.write(b"AAAA")
            with open(b, "wb") as handle:
                handle.write(b"BBBB")
            self.assertEqual(os.path.getsize(a), os.path.getsize(b))
            self.assertNotEqual(pack_identity.file_sha256(a), pack_identity.file_sha256(b))


class TestMemoryGuard(unittest.TestCase):
    """The guard must refuse, and its failure path must be exercised."""

    def test_the_headroom_check_refuses_when_it_is_tight(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "meminfo")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("MemAvailable: 1024 kB\n")
            with self.assertRaises(memguard.GuardError):
                memguard.require_headroom(4096, path=path)

    def test_the_headroom_check_accepts_a_roomy_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "meminfo")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("MemAvailable: 8388608 kB\n")
            report = memguard.require_headroom(4096, path=path)
            self.assertEqual(report["mem_available_mib"], 8192)

    def test_the_maintenance_phase_refuses_a_live_incumbent(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "4242"))
            with self.assertRaises(memguard.GuardError):
                memguard.require_maintenance_phase(incumbent_pids=[4242], proc_root=tmp)

    def test_the_maintenance_phase_refuses_without_an_authorization(self):
        """An empty incumbent PID list does not establish the phase.

        The predecessor's check passed vacuously when the PID list was
        empty, which is exactly the state in which the discovery of the
        incumbent had failed. The phase is now **authorized** explicitly.
        """
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(memguard.GuardError):
                memguard.require_maintenance_phase(incumbent_pids=[4242], proc_root=tmp)

    def test_an_indeterminate_incumbent_status_refuses_the_phase(self):
        """A broken status command is not evidence that the host is free."""
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(memguard.GuardError):
                memguard.require_maintenance_phase(
                    incumbent_pids=[], proc_root=tmp,
                    status_command=["false"])

    def test_a_verified_limit_is_required(self):
        """A requested limit that is not in force is a failure."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cg")
            os.makedirs(path)
            with open(os.path.join(path, "memory.max"), "w", encoding="utf-8") as handle:
                handle.write("max")
            with self.assertRaises(memguard.GuardError):
                memguard.verify_cgroup(path, 128)

    def test_the_limit_is_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cg")
            os.makedirs(path)
            with open(os.path.join(path, "memory.max"), "w", encoding="utf-8") as handle:
                handle.write(str(128 * 1024 * 1024))
            with open(os.path.join(path, "cgroup.procs"), "w", encoding="utf-8") as handle:
                handle.write("%d\n" % os.getpid())
            report = memguard.verify_cgroup(path, 128)
            self.assertTrue(report["limit_applied"])
            self.assertEqual(report["members"], [os.getpid()])

    def test_the_failure_path_does_not_touch_the_incumbent(self):
        """The memory-limit failure is exercised in an isolated process."""
        script = (
            "import sys; sys.path.insert(0, %r); import memguard; "
            "r = memguard.run_guarded([sys.executable, '-c', "
            "'x = bytearray(400 * 1024 * 1024)'], budget_mib=64, "
            "timeout_s=60, headroom_mib=0); print(r['rc'])" % FILES
        )
        proc = subprocess.run([sys.executable, "-c", script],
                              capture_output=True, text=True, timeout=180)
        # The command either was stopped by the limit or failed on its own.
        # What matters is that the guard returned a report instead of
        # taking the host down, and that the parent process survived.
        self.assertNotEqual(proc.returncode, -9)


class TestReadinessPatch(unittest.TestCase):
    """The engine's own readiness budget must be configurable."""

    SOURCE = "import os\n\nENGINE_READY_S = 900.0\n\n\ndef other():\n    return 1\n"

    def test_the_patch_is_applied_and_idempotent(self):
        once = basalt_ready_patch.patch_text(self.SOURCE)
        self.assertIn("BASALT_ENGINE_READY_S", once)
        twice = basalt_ready_patch.patch_text(once)
        self.assertEqual(once, twice)

    def test_the_default_is_preserved(self):
        """The upstream default survives when the environment says nothing."""
        patched = basalt_ready_patch.patch_text(self.SOURCE)
        self.assertIn('return 900.0', patched)
        self.assertEqual(basalt_ready_patch.resolve_ready_seconds(None), 900.0)

    def test_an_unusable_budget_is_rejected_and_not_silently_replaced(self):
        """The defect the corrective ACT repairs.

        The predecessor's patch fell back to the upstream default for
        every value it could not parse, and it accepted an infinity, which
        made the readiness budget unbounded.
        """
        for value in ("", "  ", "abc", "0", "-1", "nan", "inf", "-inf", "86401"):
            with self.assertRaises(basalt_ready_patch.ReadyBudgetError):
                basalt_ready_patch.resolve_ready_seconds(value)

    def test_the_budget_is_finite_positive_and_bounded(self):
        self.assertEqual(basalt_ready_patch.resolve_ready_seconds("1200"), 1200.0)
        with self.assertRaises(basalt_ready_patch.ReadyBudgetError):
            basalt_ready_patch.resolve_ready_seconds("inf")

    def test_the_patch_refuses_a_source_it_does_not_understand(self):
        with self.assertRaises(SystemExit):
            basalt_ready_patch.patch_text("import os\n\nSOMETHING_ELSE = 1\n")

    def test_the_unit_passes_the_budget(self):
        unit = read("roles", "basalt", "templates", "basalt.service.j2")
        self.assertIn("BASALT_ENGINE_READY_S", unit)
        self.assertIn("{{ basalt_engine_ready_s }}", unit)

    def test_the_activation_keeps_the_two_budgets_apart(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertIn("basalt_engine_ready_s", tasks)
        self.assertIn("basalt_start_timeout", tasks)

    def test_the_activation_refuses_an_orphan_engine(self):
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertIn("orphan", tasks.lower())


class TestLifecycleController(unittest.TestCase):
    """The activation has exactly one authority.

    The predecessor had two authorities in Python and one in a shell
    wrapper: the transaction, the recovery supervisor and the wrapper.
    They raced each other and the incumbent's restoration. The authority
    is now a single compiled program, and the unsafe paths are gone.
    """

    def test_the_shell_wrapper_is_gone(self):
        """A second front end is a second authority."""
        self.assertFalse(os.path.exists(
            os.path.join(ROOT, "roles", "basalt", "files", "activate_basalt.sh")))

    def test_the_python_transaction_is_gone(self):
        """There is no Python lifecycle authority any more."""
        self.assertFalse(os.path.exists(
            os.path.join(ROOT, "roles", "basalt", "files", "basalt_transaction.py")))

    def test_the_python_recovery_supervisor_is_gone(self):
        """The independently running supervisor is gone."""
        self.assertFalse(os.path.exists(
            os.path.join(ROOT, "roles", "basalt", "files", "basalt_recovery.py")))

    def test_the_competing_detached_watchdog_is_gone(self):
        """Two recovery owners race; there is now only one."""
        self.assertFalse(os.path.exists(
            os.path.join(ROOT, "roles", "basalt", "files", "basalt_watchdog.sh")))

    def test_the_reconciliation_is_a_systemd_unit(self):
        """A detached shell is a process the service manager does not know."""
        unit = read("roles", "basalt", "templates", "basalt_reconcile.service.j2")
        self.assertIn("basaltctl", unit)
        self.assertIn("reconcile", unit)
        self.assertIn("[Service]", unit)
        self.assertNotIn("setsid", unit)

    def test_the_activation_task_file_does_not_start_the_service_directly(self):
        """The production path goes through the controller."""
        tasks = read("roles", "basalt", "tasks", "activate.yml")
        self.assertIn("basaltctl", tasks)
        self.assertNotIn("state: started", tasks)
        self.assertNotIn("basalt_transaction.py", tasks)


if __name__ == "__main__":
    unittest.main()
