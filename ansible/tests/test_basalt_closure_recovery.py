#!/usr/bin/env python3
"""The behavioural tests of the recovery supervisor.

The supervisor is the **single** rollback owner. The live host found two
defects in it that the synthetic fixtures had not:

1. the supervisor exited with ``2/INVALIDARGUMENT`` because it read the
   request file before the transaction had written the contract into it;
2. the rollback request **replaced** the contract, so the supervisor was
   left with a reason and no way to restore the incumbent — and the host
   ended with neither engine running.

The third defect was a missing method: the supervisor's contract lookup
was called but never defined.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "basalt", "files")
sys.path.insert(0, FILES)

import basalt_recovery as rec  # noqa: E402

CONTRACT = {
    "profile": "launch-iq3_s-128k",
    "stop": ["strata.py", "runtime", "stop"],
    "start": ["strata.py", "runtime", "start"],
    "status": ["strata.py", "runtime", "status"],
}


class SupervisorCase(unittest.TestCase):
    """The scaffolding of the supervisor's tests."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="basalt-recovery-")
        self.supervisor = rec.Supervisor(self.tmp, "basalt", watch_timeout_s=2,
                                        poll_s=0.1)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_request(self, payload):
        with open(self.supervisor.request_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def write_armed(self, payload):
        with open(self.supervisor.armed_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)


class TestTheArming(SupervisorCase):
    """The arming and its acknowledgement."""

    def test_the_armed_record_carries_the_supervisor_s_identity(self):
        record = self.supervisor.write_armed(CONTRACT)
        self.assertTrue(record["armed"])
        self.assertEqual(record["supervisor"], "basalt-recovery")
        self.assertEqual(record["contract"], CONTRACT)
        self.assertIn("armed_at", record)
        self.assertIn("pid", record)

    def test_the_armed_record_is_written_atomically(self):
        """A partially written armed record is never published."""
        self.supervisor.write_armed(CONTRACT)
        self.assertFalse(os.path.exists(self.supervisor.armed_path + ".partial"))

    def test_the_supervisor_waits_for_the_contract(self):
        """The defect: the supervisor exited before the contract arrived."""
        self.assertEqual(self.supervisor.wait_for_contract(timeout_s=0.3), {})

    def test_the_contract_is_found_in_the_request(self):
        self.write_request({"contract": CONTRACT})
        self.assertEqual(self.supervisor.contract_of(self.supervisor.read_request()),
                         CONTRACT)

    def test_the_contract_falls_back_to_the_armed_record(self):
        """The defect: a request without a contract left the supervisor
        with no way to restore the incumbent."""
        self.write_armed({"armed": True, "contract": CONTRACT})
        self.assertEqual(self.supervisor.contract_of({"reason": "x"}), CONTRACT)

    def test_a_rollback_request_without_a_contract_still_finds_it(self):
        self.write_request({"contract": CONTRACT})
        self.write_armed({"armed": True, "contract": CONTRACT})
        request = self.supervisor.read_request()
        request.pop("contract")
        self.assertEqual(self.supervisor.contract_of(request), CONTRACT)


class TestTheRestore(SupervisorCase):
    """The restore and its idempotence."""

    def test_the_restore_is_idempotent(self):
        """Restoring an already-running incumbent is a no-op."""
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            class Proc:
                returncode = 0
                stdout = "launch-iq3_s-128k: ready"
                stderr = ""
            return Proc()

        self.supervisor.runner = runner
        rc = self.supervisor.restore(CONTRACT)
        self.assertEqual(rc, 0)
        # the running incumbent is not started again
        self.assertEqual([c for c in calls if "start" in c], [])

    def test_the_restore_uses_the_contract(self):
        """The restore runs the contract's own start command."""
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            class Proc:
                returncode = 0
                stdout = "launch-iq3_s-128k: stopped"
                stderr = ""
            return Proc()

        self.supervisor.runner = runner
        # the bound is short: the restore is **retried**, and the test
        # only cares about the command it ran.
        self.supervisor.restore_timeout_s = 1
        self.supervisor.restore(CONTRACT)
        self.assertIn(CONTRACT["start"], calls)

    def test_the_restore_is_retried_within_its_bound(self):
        """The control program caps its own wait below the restoration.

        The restore must therefore be retried, and the retry is what
        makes the restoration reliable on a host whose restoration is
        slower than the cap.
        """
        attempts = []

        def runner(argv, **kwargs):
            attempts.append(argv)
            class Proc:
                returncode = 0
                stdout = "launch-iq3_s-128k: stopped"
                stderr = ""
            return Proc()

        self.supervisor.runner = runner
        self.supervisor.restore_timeout_s = 1
        self.supervisor.restore(CONTRACT)
        self.assertGreater(len(attempts), 1,
                           "the restore was attempted only once")


class TestTheWatch(SupervisorCase):
    """The watch loop, and the qualification of the engine's start."""

    def test_the_supervisor_waits_for_the_engine_to_start(self):
        """The defect: the supervisor restored the incumbent immediately.

        The supervisor is armed BEFORE the engine is started, so the
        engine is not running when the watch begins. A supervisor that
        treats the engine's absence as a failure restores the incumbent
        before the engine has ever started.

        The test records the order: the restore must happen only after
        the engine has been seen alive.
        """
        import threading
        import time

        alive = {"value": False}
        seen = {"engine_seen": False}

        def runner(argv, **kwargs):
            class Proc:
                returncode = 0
                stdout = "inactive"
                stderr = ""
            return Proc()

        self.supervisor.runner = runner
        self.supervisor.engine_alive = lambda: alive["value"]
        self.supervisor.poll_s = 0.05
        self.supervisor.watch_timeout_s = 3.0
        self.supervisor.wait_for_restore = lambda contract: True
        self.write_request({"contract": CONTRACT})

        restored_at = []

        def spy(contract):
            restored_at.append(seen["engine_seen"])
            return 0

        self.supervisor.restore = spy
        self.supervisor.restore_timeout_s = 2

        def start_the_engine():
            time.sleep(0.2)
            alive["value"] = True

        def mark_seen():
            time.sleep(0.5)
            seen["engine_seen"] = True

        def stop_the_watch():
            time.sleep(0.9)
            self.write_request({"contract": CONTRACT, "reason": "the test ends"})

        for target in (start_the_engine, mark_seen, stop_the_watch):
            threading.Thread(target=target, daemon=True).start()
        self.supervisor.watch()
        # The restore happened once, and the engine had been seen alive
        # before it: the supervisor did not restore the incumbent just
        # because the engine had not started yet.
        self.assertEqual(len(restored_at), 1)
        self.assertTrue(restored_at[0],
                        "the supervisor restored the incumbent before the engine "
                        "had started")

    def test_the_supervisor_restores_when_the_engine_disappears(self):
        """The engine was running and is gone: that is a failure."""
        alive = {"value": True}

        def runner(argv, **kwargs):
            class Proc:
                returncode = 0
                stdout = "launch-iq3_s-128k: ready"
                stderr = ""
            return Proc()

        self.supervisor.runner = runner
        self.supervisor.engine_alive = lambda: alive["value"]
        self.supervisor.poll_s = 0.05
        self.supervisor.watch_timeout_s = 2.0
        self.write_request({"contract": CONTRACT})
        restored = []
        self.supervisor.restore = lambda contract: restored.append(contract) or 0
        self.supervisor.wait_for_restore = lambda contract: True
        self.supervisor.restore_timeout_s = 2
        import threading

        def stop_the_engine():
            import time
            time.sleep(0.2)
            alive["value"] = False

        threading.Thread(target=stop_the_engine, daemon=True).start()
        self.supervisor.watch()
        self.assertEqual(len(restored), 1)


class TestTheDisarm(SupervisorCase):
    """The disarm."""

    def test_the_disarm_removes_the_armed_record(self):
        self.supervisor.write_armed(CONTRACT)
        self.supervisor.disarm()
        self.assertFalse(os.path.exists(self.supervisor.armed_path))


if __name__ == "__main__":
    unittest.main()
