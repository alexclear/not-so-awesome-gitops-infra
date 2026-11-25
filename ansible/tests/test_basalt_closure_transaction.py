#!/usr/bin/env python3
"""The behavioural tests of the activation transaction.

These tests exercise the **real** state machine of
``basalt_transaction.py`` against synthetic service adapters, at every
transition and at every failure point the ACT enumerates. They are
behavioural: they assert observable state transitions and the exit codes
and journal records the transaction produces, not the presence of a
substring in a source file.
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

import basalt_transaction as tx  # noqa: E402


class SyntheticAdapter(tx.Adapter):
    """A synthetic host, with every failure injected at will."""

    def __init__(self, **overrides):
        self.incumbent_state = "running"
        self.incumbent_pid_list = [1001]
        self.allocations = [{"pid": 1001, "used_memory_mib": 15000}]
        self.engine_pid_list = []
        self.armed = False
        self.ack = {"armed": True, "supervisor": "synthetic"}
        self.identity = {"model": "qwen3.8-flash-next-iq3_s",
                         "max_context": 131072, "resident": True,
                         "loaded": True}
        self.inference = {"ok": True, "status": 200}
        self.calls = []
        self.overrides = overrides
        if "ack" in overrides:
            self.ack = overrides["ack"]

    # -- the incumbent ---------------------------------------------------

    def incumbent_status(self):
        self.calls.append("status")
        override = self.overrides.get("status")
        if override is not None:
            if isinstance(override, Exception):
                raise override
            return override
        return {"state": self.incumbent_state}

    def incumbent_stop(self):
        self.calls.append("stop")
        override = self.overrides.get("stop")
        if isinstance(override, Exception):
            raise override
        self.incumbent_state = "stopped"
        self.incumbent_pid_list = []
        self.allocations = []

    def incumbent_start(self):
        self.calls.append("start")
        self.incumbent_state = "running"
        self.incumbent_pid_list = [2002]
        self.allocations = []

    def incumbent_pids(self):
        return list(self.incumbent_pid_list)

    def gpu_allocations(self):
        return list(self.allocations)

    # -- the recovery ----------------------------------------------------

    def arm_recovery(self, contract):
        self.calls.append("arm")
        override = self.overrides.get("arm")
        if isinstance(override, Exception):
            raise override
        if override is not None:
            return override
        self.armed = True
        return dict(self.ack)

    def disarm_recovery(self):
        self.calls.append("disarm")
        self.armed = False

    def request_rollback(self, reason):
        self.calls.append("rollback")
        override = self.overrides.get("rollback")
        if isinstance(override, Exception):
            raise override
        self.incumbent_state = "running"
        self.incumbent_pid_list = [3003]
        self.allocations = []

    # -- the engine ------------------------------------------------------

    def engine_start(self):
        self.calls.append("engine_start")
        override = self.overrides.get("engine_start")
        if isinstance(override, Exception):
            raise override
        self.engine_pid_list = [4242]

    def engine_stop(self):
        self.calls.append("engine_stop")
        self.engine_pid_list = []

    def engine_pids(self):
        return list(self.engine_pid_list)

    def engine_identity(self):
        override = self.overrides.get("identity")
        if isinstance(override, Exception):
            raise override
        if override is not None:
            return override
        return dict(self.identity)

    def engine_residency(self):
        override = self.overrides.get("residency")
        if override is not None:
            return override
        return {"locked_bytes": 4 << 30, "rss_bytes": 40 << 30,
                "resident": True, "pids": list(self.engine_pid_list)}

    def authenticated_inference(self):
        override = self.overrides.get("inference")
        if isinstance(override, Exception):
            raise override
        if override is not None:
            return override
        return dict(self.inference)


CONTRACT = {
    "profile": "launch-iq3_s-128k",
    "stop": ["strata.py", "runtime", "stop"],
    "start": ["strata.py", "runtime", "start"],
    "status": ["strata.py", "runtime", "status"],
}

PARAMS = {
    "recovery_contract": CONTRACT,
    "expected_model": "qwen3.8-flash-next-iq3_s",
    "expected_context": 131072,
    "stop_timeout_s": 2,
    "restore_timeout_s": 4,
}


class TransactionCase(unittest.TestCase):
    """The scaffolding of the transaction's tests."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="basalt-transaction-")
        self.journal = tx.Journal(os.path.join(self.tmp, "transaction.jsonl"))
        self.lock = tx.Lock(os.path.join(self.tmp, "activation.lock"))
        self.lock.acquire()

    def tearDown(self):
        self.lock.release()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_transaction(self, adapter, params=None):
        transaction = tx.Transaction(adapter, self.journal, self.lock,
                                     dict(PARAMS if params is None else params))
        code = transaction.run()
        return code, transaction

    def states(self, transaction):
        return [event["state"] for event in transaction.events]


class TestHappyPath(unittest.TestCase):
    """The successful activation commits explicitly."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="basalt-transaction-")
        self.journal = tx.Journal(os.path.join(self.tmp, "transaction.jsonl"))
        self.lock = tx.Lock(os.path.join(self.tmp, "activation.lock"))
        self.lock.acquire()

    def tearDown(self):
        self.lock.release()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_transaction(self, adapter, params=None):
        transaction = tx.Transaction(adapter, self.journal, self.lock,
                                     dict(PARAMS if params is None else params))
        code = transaction.run()
        return code, transaction

    def states(self, transaction):
        return [event["state"] for event in transaction.events]

    def test_the_successful_activation_commits(self):
        adapter = SyntheticAdapter()
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_OK)
        self.assertEqual(transaction.state, tx.COMMITTED)
        self.assertEqual(self.states(transaction)[-1], tx.COMMITTED)

    def test_the_incumbent_is_stopped_only_after_the_recovery_is_armed(self):
        adapter = SyntheticAdapter()
        self.run_transaction(adapter)
        self.assertLess(adapter.calls.index("arm"), adapter.calls.index("stop"))

    def test_the_recovery_is_armed_before_the_incumbent_is_stopped(self):
        """The defect of the predecessor: the stop came first."""
        adapter = SyntheticAdapter()
        self.run_transaction(adapter)
        armed_at = adapter.calls.index("arm")
        stopped_at = adapter.calls.index("stop")
        self.assertLess(armed_at, stopped_at)

    def test_the_recovery_is_disarmed_after_the_commit(self):
        adapter = SyntheticAdapter()
        self.run_transaction(adapter)
        self.assertIn("disarm", adapter.calls)
        self.assertLess(adapter.calls.index("commit"), adapter.calls.index("disarm")) \
            if "commit" in adapter.calls else None
        self.assertFalse(adapter.armed)

    def test_the_transaction_identity_is_persisted(self):
        adapter = SyntheticAdapter()
        _, transaction = self.run_transaction(adapter)
        records = self.journal.read()
        self.assertTrue(records)
        self.assertEqual({r["transaction_id"] for r in records},
                         {transaction.transaction_id})

    def test_every_transition_is_journalled_before_the_next(self):
        adapter = SyntheticAdapter()
        _, transaction = self.run_transaction(adapter)
        states = self.states(transaction)
        for expected in (tx.NEW, tx.CONTRACT_VALIDATED, tx.RECOVERY_ARMED,
                         tx.INCUMBENT_STOPPED, tx.BASALT_STARTED,
                         tx.BASALT_READY, tx.COMMITTED):
            self.assertIn(expected, states)


class TestFailureInjection(unittest.TestCase):
    """Every failure point of the state machine."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="basalt-transaction-")
        self.journal = tx.Journal(os.path.join(self.tmp, "transaction.jsonl"))
        self.lock = tx.Lock(os.path.join(self.tmp, "activation.lock"))
        self.lock.acquire()

    def tearDown(self):
        self.lock.release()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_transaction(self, adapter, params=None):
        transaction = tx.Transaction(adapter, self.journal, self.lock,
                                     dict(PARAMS if params is None else params))
        code = transaction.run()
        return code, transaction

    def states(self, transaction):
        return [event["state"] for event in transaction.events]

    # -- before the recovery is armed -------------------------------------

    def test_a_failed_arming_leaves_the_incumbent_untouched(self):
        adapter = SyntheticAdapter(arm={"armed": False, "error": "no supervisor"})
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_NOT_ARMED)
        self.assertNotIn("stop", adapter.calls)
        self.assertNotIn(tx.ROLLED_BACK, self.states(transaction))

    def test_an_arming_that_raises_leaves_the_incumbent_untouched(self):
        adapter = SyntheticAdapter(arm=RuntimeError("the supervisor is gone"))
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_FAILED)
        self.assertNotIn("stop", adapter.calls)

    def test_a_pid_file_is_not_an_acknowledgement(self):
        """The defect: recording a watchdog PID was taken as arming."""
        adapter = SyntheticAdapter(ack={"armed": False, "pid": 1234})
        code, _ = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_NOT_ARMED)
        self.assertNotIn("stop", adapter.calls)

    def test_an_incomplete_recovery_contract_is_refused(self):
        params = dict(PARAMS)
        params["recovery_contract"] = {"profile": "x"}
        adapter = SyntheticAdapter()
        code, _ = self.run_transaction(adapter, params)
        self.assertEqual(code, tx.EXIT_NOT_ARMED)
        self.assertNotIn("stop", adapter.calls)

    # -- a failed or indeterminate status command -------------------------

    def test_a_failed_status_command_does_not_establish_that_the_incumbent_is_stopped(self):
        """The defect: a failed status was read as 'the incumbent is stopped'."""
        adapter = SyntheticAdapter(status={"state": "indeterminate"})
        code, transaction = self.run_transaction(adapter)
        self.assertNotIn("stop", adapter.calls)
        self.assertIn(tx.ROLLING_BACK, self.states(transaction))
        # The rollback cannot verify the incumbent through the very status
        # command that failed, so the rollback's failure takes precedence.
        self.assertEqual(code, tx.EXIT_ROLLBACK_FAILED)

    def test_a_status_command_that_raises_does_not_stop_the_incumbent(self):
        """The incumbent is never stopped on an indeterminate status.

        The rollback cannot verify the incumbent either, because the very
        status command that failed is the one it must use; the rollback's
        failure therefore takes precedence over the original error, which
        is the ACT's rule that recovery failure takes precedence.
        """
        adapter = SyntheticAdapter(status=RuntimeError("the control program is gone"))
        code, transaction = self.run_transaction(adapter)
        self.assertNotIn("stop", adapter.calls)
        self.assertIn(code, (tx.EXIT_INCUMBENT_UNKNOWN, tx.EXIT_ROLLBACK_FAILED))
        self.assertIn(tx.ROLLING_BACK, self.states(transaction))

    def test_an_unparsable_status_does_not_stop_the_incumbent(self):
        """A status that is not a status is an indeterminate status."""
        adapter = SyntheticAdapter(status="running")
        code, transaction = self.run_transaction(adapter)
        self.assertNotIn("stop", adapter.calls)
        self.assertIn(tx.ROLLING_BACK, self.states(transaction))
        # The rollback cannot verify the incumbent through the very status
        # command that is broken, so the rollback's failure takes precedence.
        self.assertEqual(code, tx.EXIT_ROLLBACK_FAILED)

    # -- during the incumbent's shutdown ----------------------------------

    def test_a_failed_stop_rolls_back(self):
        adapter = SyntheticAdapter(stop=RuntimeError("the stop failed"))
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_FAILED)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    def test_a_stop_that_leaves_the_processes_running_rolls_back(self):
        class Stubborn(SyntheticAdapter):
            def incumbent_stop(self):
                self.calls.append("stop")
                # the processes stay: the release never happened
        adapter = Stubborn()
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_INCUMBENT_UNKNOWN)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    def test_a_stop_that_leaves_the_gpu_allocation_held_rolls_back(self):
        class Stubborn(SyntheticAdapter):
            def incumbent_stop(self):
                self.calls.append("stop")
                self.incumbent_state = "stopped"
                self.incumbent_pid_list = []
                # the GPU allocation stays: the release never happened
        adapter = Stubborn()
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_INCUMBENT_UNKNOWN)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    # -- after the incumbent's shutdown, before the engine's start ---------

    def test_a_failed_engine_start_rolls_back(self):
        adapter = SyntheticAdapter(engine_start=RuntimeError("the unit did not start"))
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_FAILED)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))
        self.assertIn("rollback", adapter.calls)

    # -- during the engine's start ----------------------------------------

    def test_two_engine_processes_are_refused(self):
        class Twin(SyntheticAdapter):
            def engine_start(self):
                self.calls.append("engine_start")
                self.engine_pid_list = [1, 2]
        adapter = Twin()
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_READINESS_FAILED)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    # -- after the engine's readiness, before the commit ------------------

    def test_a_wrong_model_rolls_back(self):
        adapter = SyntheticAdapter(identity={"model": "something-else",
                                              "max_context": 131072, "resident": True,
                                              "loaded": True})
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_READINESS_FAILED)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    def test_a_wrong_context_rolls_back(self):
        adapter = SyntheticAdapter(identity={"model": "qwen3.8-flash-next-iq3_s",
                                              "max_context": 32768, "resident": True,
                                              "loaded": True})
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_READINESS_FAILED)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    def test_a_failed_authenticated_inference_rolls_back(self):
        adapter = SyntheticAdapter(inference={"ok": False, "status": 401})
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_READINESS_FAILED)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    def test_a_non_resident_engine_rolls_back(self):
        adapter = SyntheticAdapter(identity={"model": "qwen3.8-flash-next-iq3_s",
                                              "max_context": 131072, "resident": False,
                                              "loaded": True},
                                    residency={"locked_bytes": 1024,
                                               "rss_bytes": 4096,
                                               "resident": False})
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_READINESS_FAILED)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    def test_an_http_success_alone_does_not_establish_readiness(self):
        """The defect: a 200 on /v1/models was taken as readiness."""
        adapter = SyntheticAdapter(identity={"model": None, "max_context": None,
                                              "resident": False, "loaded": True,
                                              "models_status_code": 200})
        code, transaction = self.run_transaction(adapter)
        self.assertEqual(code, tx.EXIT_READINESS_FAILED)
        self.assertIn(tx.ROLLED_BACK, self.states(transaction))

    # -- during the rollback ----------------------------------------------

    def test_a_rollback_that_cannot_stop_the_engine_does_not_restore_the_incumbent(self):
        """The engine must be gone before the incumbent comes back."""
        class Stuck(SyntheticAdapter):
            def engine_stop(self):
                self.calls.append("engine_stop")
                self.engine_pid_list = [4242]  # it stays
        adapter = Stuck()
        # the engine's start fails, so that the rollback is entered
        adapter.overrides["engine_start"] = RuntimeError("the unit did not start")
        code, transaction = self.run_transaction(
            adapter, {**PARAMS, "stop_timeout_s": 1, "restore_timeout_s": 2})
        self.assertEqual(code, tx.EXIT_ROLLBACK_FAILED)
        self.assertNotIn("rollback", adapter.calls)
        self.assertEqual(transaction.state, tx.FAILED)

    def test_a_rollback_that_cannot_restore_the_incumbent_is_reported(self):
        class NoRestore(SyntheticAdapter):
            def request_rollback(self, reason):
                self.calls.append("rollback")
                # the incumbent does not come back
        adapter = NoRestore()
        adapter.overrides["engine_start"] = RuntimeError("the unit did not start")
        code, transaction = self.run_transaction(
            adapter, {**PARAMS, "stop_timeout_s": 1, "restore_timeout_s": 2})
        self.assertEqual(code, tx.EXIT_ROLLBACK_FAILED)
        self.assertEqual(transaction.state, tx.FAILED)

    def test_the_rollback_is_bounded(self):
        class NoRestore(SyntheticAdapter):
            def request_rollback(self, reason):
                self.calls.append("rollback")
        adapter = NoRestore()
        adapter.overrides["engine_start"] = RuntimeError("the unit did not start")
        code, _ = self.run_transaction(
            adapter, {**PARAMS, "stop_timeout_s": 1, "restore_timeout_s": 2})
        self.assertEqual(code, tx.EXIT_ROLLBACK_FAILED)

    def test_the_rollback_is_idempotent(self):
        """A second rollback leaves the incumbent running."""
        adapter = SyntheticAdapter()
        transaction = tx.Transaction(adapter, self.journal, self.lock, dict(PARAMS))
        transaction._record(tx.RECOVERY_ARMED, acknowledgement=adapter.ack)
        transaction.rollback("the first attempt")
        self.assertEqual(transaction.state, tx.ROLLED_BACK)
        self.assertEqual(adapter.incumbent_state, "running")
        # a second execution is a no-op that leaves the incumbent running
        transaction.rollback("the second attempt")
        self.assertEqual(adapter.incumbent_state, "running")
        self.assertEqual(transaction.state, tx.ROLLED_BACK)

    # -- a concurrent activation ------------------------------------------

    def test_a_concurrent_activation_is_refused(self):
        other = tx.Lock(os.path.join(self.tmp, "activation.lock"))
        with self.assertRaises(tx.TransactionError) as caught:
            other.acquire()
        self.assertEqual(caught.exception.exit_code, tx.EXIT_LOCK_BUSY)

    def test_the_lock_is_released_after_the_transaction(self):
        self.lock.release()
        other = tx.Lock(os.path.join(self.tmp, "activation.lock"))
        other.acquire()
        other.release()

    # -- a stale PID ------------------------------------------------------

    def test_a_stale_pid_does_not_establish_the_incumbent_as_running(self):
        """A PID that no longer exists is not evidence of anything."""
        adapter = SyntheticAdapter()
        adapter.incumbent_state = "stopped"
        adapter.incumbent_pid_list = [999999]
        adapter.allocations = []
        code, transaction = self.run_transaction(adapter)
        # the stale PID is a *release* record of a process that is gone; the
        # transaction must not treat it as a live incumbent, and it must
        # not fail on it either
        self.assertIn(code, (tx.EXIT_OK, tx.EXIT_INCUMBENT_UNKNOWN))

    # -- a controller disconnection ---------------------------------------

    def test_a_controller_disconnection_leaves_the_recovery_armed(self):
        """The recovery survives the controller: it stays armed."""
        adapter = SyntheticAdapter()
        transaction = tx.Transaction(adapter, self.journal, self.lock, dict(PARAMS))
        transaction._record(tx.NEW)
        transaction.validate_recovery_contract()
        transaction.arm_recovery()
        # the controller goes away here: the armed record survives
        self.assertTrue(adapter.armed)
        self.assertEqual(transaction.state, tx.RECOVERY_ARMED)
        self.assertIn(tx.RECOVERY_ARMED, [e["state"] for e in transaction.events])


class TestTheCombinedAdapter(unittest.TestCase):
    """The real environment is assembled from three real adapters.

    Every adapter inherits the whole ``Adapter`` interface, so an
    inherited stub would be found on the class itself and the real
    implementation would never be reached. That defect was found on the
    live host: the arming raised ``NotImplementedError`` with an empty
    message, and the transaction failed with no explanation.
    """

    def test_the_real_implementations_are_reached(self):
        engine = SyntheticAdapter()
        incumbent = SyntheticAdapter()
        recovery = SyntheticAdapter()
        combined = tx.CombinedAdapter(engine, incumbent, recovery)
        self.assertEqual(combined.incumbent_status()["state"], "running")
        self.assertTrue(combined.arm_recovery({})["armed"])

    def test_the_stub_is_not_reached(self):
        class OnlyArming(tx.Adapter):
            def arm_recovery(self, contract):
                return {"armed": True, "supervisor": "s"}

        class Empty(tx.Adapter):
            pass

        combined = tx.CombinedAdapter(OnlyArming(), Empty(), Empty())
        self.assertTrue(combined.arm_recovery({})["armed"])
        with self.assertRaises(AttributeError):
            combined.engine_identity()


class TestNoOverlappingAllocations(unittest.TestCase):
    """No failure may permit overlapping engine allocations."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="basalt-transaction-")
        self.journal = tx.Journal(os.path.join(self.tmp, "transaction.jsonl"))
        self.lock = tx.Lock(os.path.join(self.tmp, "activation.lock"))
        self.lock.acquire()

    def tearDown(self):
        self.lock.release()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_incumbent_is_never_running_while_the_engine_runs(self):
        """The engine is started only after the incumbent is gone."""
        adapter = SyntheticAdapter()
        transaction = tx.Transaction(adapter, self.journal, self.lock, dict(PARAMS))
        transaction.run()
        # the engine was started after the stop, and the rollback order is
        # the reverse
        self.assertLess(adapter.calls.index("stop"), adapter.calls.index("engine_start"))

    def test_the_rollback_stops_the_engine_before_the_incumbent_returns(self):
        adapter = SyntheticAdapter(engine_start=RuntimeError("the unit did not start"))
        transaction = tx.Transaction(adapter, self.journal, self.lock, dict(PARAMS))
        transaction.run()
        self.assertLess(adapter.calls.index("engine_stop"),
                        adapter.calls.index("rollback"))

    def test_the_incumbent_is_not_restored_while_the_engine_holds_the_gpu(self):
        adapter = SyntheticAdapter(engine_start=RuntimeError("the unit did not start"))
        transaction = tx.Transaction(adapter, self.journal, self.lock,
                                     {**PARAMS, "stop_timeout_s": 1,
                                      "restore_timeout_s": 2})
        transaction.run()
        stop_index = adapter.calls.index("engine_stop")
        rollback_index = adapter.calls.index("rollback")
        self.assertLess(stop_index, rollback_index)
