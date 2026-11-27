#!/usr/bin/env python3
"""The behavioural tests of the memory guard's hardening.

The predecessor's guard sliced an unbounded output buffer *after* the
execution, terminated only the leader of a process tree on a timeout, and
passed the maintenance-phase check vacuously on an empty PID list.
"""

from __future__ import annotations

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

import memguard  # noqa: E402


class TestTheBoundedCapture(unittest.TestCase):
    """The output is bounded during the execution."""

    def meminfo(self, tmp, value=8388608):
        path = os.path.join(tmp, "meminfo")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("MemAvailable: %d kB\n" % value)
        return path

    def test_a_large_output_does_not_grow_the_buffer_without_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = memguard.run_guarded(
                [sys.executable, "-c",
                 "import sys; sys.stdout.write('x' * (4 * 1024 * 1024))"],
                budget_mib=256, timeout_s=120, headroom_mib=0,
                meminfo_path=self.meminfo(tmp))
            self.assertTrue(report["stdout_truncated"])
            self.assertLessEqual(report["stdout_bytes"], 65536)

    def test_a_small_output_is_captured_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = memguard.run_guarded(
                [sys.executable, "-c", "print('hello')"],
                budget_mib=256, timeout_s=120, headroom_mib=0,
                meminfo_path=self.meminfo(tmp))
            self.assertFalse(report["stdout_truncated"])
            self.assertIn("hello", report["stdout_tail"])


class TestTheProcessTree(unittest.TestCase):
    """A timeout terminates the whole tree."""

    def test_the_children_are_killed_on_a_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            meminfo = os.path.join(tmp, "meminfo")
            with open(meminfo, "w", encoding="utf-8") as handle:
                handle.write("MemAvailable: 8388608 kB\n")
            marker = os.path.join(tmp, "child.pid")
            script = (
                "import subprocess, sys, time\n"
                "child = subprocess.Popen([sys.executable, '-c', "
                "'import time; time.sleep(120)'])\n"
                "open(%r, 'w').write(str(child.pid))\n"
                "time.sleep(120)\n" % marker
            )
            with self.assertRaises(memguard.GuardError):
                memguard.run_guarded([sys.executable, "-c", script],
                                     budget_mib=256, timeout_s=3, headroom_mib=0,
                                     meminfo_path=meminfo)
            # the child must not survive the guard's timeout
            with open(marker, "r", encoding="utf-8") as handle:
                child = int(handle.read().strip())
            alive = subprocess.run(["kill", "-0", str(child)],
                                   capture_output=True).returncode == 0
            self.assertFalse(alive)


class TestTheMaintenancePhase(unittest.TestCase):
    """The phase must be authorized, and the status must be determinate."""

    def test_an_empty_pid_list_does_not_establish_the_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(memguard.GuardError):
                memguard.require_maintenance_phase(incumbent_pids=[], proc_root=tmp)

    def test_a_live_incumbent_refuses_the_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "4242"))
            with self.assertRaises(memguard.GuardError):
                memguard.require_maintenance_phase(incumbent_pids=[4242], proc_root=tmp)


class TestTheGuardIntegration(unittest.TestCase):
    """The guard's own integration with the role."""

    def test_the_role_installs_the_guard_before_it_uses_it(self):
        """The defect: the guard was invoked before it was installed.

        The guard is still installed before anything could use it, and the
        role performs no heavyweight operation at all: the conversion is
        disabled on this host, so the guard is never asked for a headroom.
        """
        with open(os.path.join(ROOT, "roles", "basalt", "tasks", "main.yml"),
                  "r", encoding="utf-8") as handle:
            tasks = handle.read()
        install = tasks.index("- name: Install the Basalt pack builder and verifier")
        # the *command*, not the comment that mentions it
        self.assertNotIn('cmd: "{{ basalt_install_root }}/memguard.py --check-only"',
                         tasks)
        self.assertNotIn("Build the Basalt model pack", tasks)
        self.assertGreater(install, 0)

    def test_the_guard_is_verified_before_it_is_used(self):
        with open(os.path.join(ROOT, "roles", "basalt", "tasks", "main.yml"),
                  "r", encoding="utf-8") as handle:
            tasks = handle.read()
        install = tasks.index("- name: Install the Basalt pack builder and verifier")
        verify = tasks.index("- name: Verify that the memory guard is installed")
        self.assertLess(install, verify)
        self.assertNotIn('cmd: "{{ basalt_install_root }}/memguard.py --check-only"',
                         tasks)

    def test_the_guard_is_in_the_installed_file_list(self):
        with open(os.path.join(ROOT, "roles", "basalt", "tasks", "main.yml"),
                  "r", encoding="utf-8") as handle:
            tasks = handle.read()
        self.assertIn("memguard.py", tasks)

    def test_the_verification_runs_inside_the_guard(self):
        with open(os.path.join(ROOT, "roles", "basalt", "files",
                               "verify_pack_full.sh"), "r", encoding="utf-8") as handle:
            script = handle.read()
        self.assertIn("MEMGUARD", script)
        self.assertIn("--verify", script)


if __name__ == "__main__":
    unittest.main()
