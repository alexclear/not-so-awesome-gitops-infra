# 02 — P0-C: the activation transaction

## 1. The defect

The predecessor had **two** activation authorities:

1. `activate_basalt.sh` armed a detached `setsid` watchdog and could
   itself restore the incumbent on the timeout path;
2. `tasks/activate.yml` started the systemd unit **directly**, and did not
   call the wrapper or the watchdog at all.

Neither established the invariant. The six defects the independent review
confirmed were reproduced against the **actual** implementation, with
bounded synthetic fixtures, and each is repaired:

| # | The defect | The repair | The test that holds it |
|---|---|---|---|
| 1 | the incumbent is stopped before the recovery supervisor is armed | `stop_incumbent()` refuses to run unless the state is `RECOVERY_ARMED` | `test_the_recovery_is_armed_before_the_incumbent_is_stopped` |
| 2 | a failed or indeterminate status command is treated as evidence that the incumbent is stopped | `discover_incumbent()` accepts only `running` and `stopped`; everything else is `indeterminate` and refuses | `test_a_failed_status_command_does_not_establish_that_the_incumbent_is_stopped` |
| 3 | the timeout path initiates recovery without proving that Basalt has stopped | the rollback stops the engine and **verifies** it is gone before the incumbent is restored | `test_the_rollback_stops_the_engine_before_the_incumbent_returns` |
| 4 | both the wrapper and the watchdog can initiate recovery | the competing watchdog is **deleted**; the supervisor is the single rollback owner | `test_the_competing_detached_watchdog_is_gone` |
| 5 | recording a watchdog PID is not proof that the recovery is armed | the arming requires a **positive acknowledgement** carrying `armed: true` and the supervisor's identity | `test_a_pid_file_is_not_an_acknowledgement` |
| 6 | HTTP success from `/v1/models` alone does not establish model readiness | the identity is read from the status surface, the `loaded` flag is required, the context is asserted, an authenticated inference must succeed, and the residency is established from the host | `test_an_http_success_alone_does_not_establish_readiness` |

## 2. The transaction

`ansible/roles/basalt/files/basalt_transaction.py` is the **single**
activation authority. Its states:

```
NEW → CONTRACT_VALIDATED → RECOVERY_ARMED → INCUMBENT_STOPPED
    → BASALT_STARTED → BASALT_READY → COMMITTED
```

with `ROLLING_BACK → ROLLED_BACK | FAILED` on every failure after the
recovery is armed.

| Requirement | The implementation |
|---|---|
| the exclusive activation lock | `Lock`, an `flock` on `/opt/basalt/state/activation.lock`; a concurrent activation is refused with `EXIT_LOCK_BUSY` |
| the persistent transaction identity and state | `Journal`, an append-only fsynced `transaction.jsonl`; every transition is recorded **before** it is attempted |
| the validated incumbent recovery contract | `validate_recovery_contract()` refuses an incomplete contract before anything is stopped |
| the positive acknowledgement that the recovery is armed | `arm_recovery()` requires `{"armed": true, "supervisor": ...}` |
| the fail-closed incumbent-state discovery | `discover_incumbent()` — only `running` and `stopped` are determinate |
| the incumbent's shutdown only after the acknowledgement | `stop_incumbent()` asserts `self.state == RECOVERY_ARMED` |
| the verification that the incumbent's processes and GPU allocations are released | the transaction polls `incumbent_pids()` **and** `gpu_allocations()` until both are empty, bounded by `stop_timeout_s` |
| the engine's startup under one identified supervisor | the engine's **systemd unit**, which did not exist before this ACT; the transaction asserts exactly one engine process under that unit |
| the actual model identity, context, authenticated inference and residency | `verify_readiness()`: the status surface's `model`, `context.max_positions` and `loaded`; an authenticated `/v1/chat/completions`; the residency from the process's own `VmLck` |
| the single rollback owner | the recovery supervisor, a **systemd unit** (`basalt-recovery.service`), not a detached shell |
| the bounded, idempotent rollback | `rollback()` is bounded by `restore_timeout_s` and may be executed twice |
| the verification that Basalt has stopped before Strata is restored | the rollback stops the engine and waits for `engine_pids()` to be empty **before** `request_rollback()` |
| the full Strata recovery verification | the rollback waits for the incumbent's status to be `running` **and** for its PIDs to be non-empty |
| the explicit transaction commit | `commit()` records `COMMITTED` and then disarms the recovery |

### The production path

`ansible/roles/basalt/tasks/activate.yml` now:

* validates the readiness budgets **before** anything is started
  (the predecessor validated them *after* the service was already
  running and already holding the GPU);
* installs both units and the transaction's own programs;
* runs the transaction — it does **not** start the service itself, and it
  does **not** stop the incumbent itself;
* re-reads the transaction's journal and **asserts** that it committed;
* asserts that exactly one engine process runs under the unit — from the
  unit's own control group, not from a global process count;
* asserts the running engine's **model and context**, read on the host by
  the host's own program, not by a controller-local `lookup('file', ...)`.

The API key is read **on the host**. The predecessor read it with a
controller-local lookup, which fails when the controller is not the host
and which puts the key on the controller.

## 3. The failure injection

Every transition and every failure point the ACT enumerates is exercised
against the **real** state machine with synthetic service adapters
(`ansible/tests/test_basalt_closure_transaction.py`, 36 tests):

| Failure point | The test | The outcome |
|---|---|---|
| before the recovery is armed | `test_a_failed_arming_leaves_the_incumbent_untouched` | the incumbent is **not** stopped |
| after the recovery is armed, before the incumbent's shutdown | `test_the_incumbent_is_never_running_while_the_engine_runs` | the engine starts only after the release |
| during the incumbent's shutdown | `test_a_stop_that_leaves_the_gpu_allocation_held_rolls_back` | the rollback runs |
| after the incumbent's shutdown, before the engine's start | `test_a_failed_engine_start_rolls_back` | the rollback runs |
| during the engine's start | `test_two_engine_processes_are_refused` | the transaction refuses |
| after the engine's readiness, before the commit | `test_a_wrong_model_rolls_back` | the rollback runs |
| during the rollback | `test_a_rollback_that_cannot_stop_the_engine_does_not_restore_the_incumbent` | the incumbent is **not** restored |
| a concurrent activation | `test_a_concurrent_activation_is_refused` | `EXIT_LOCK_BUSY` |
| a failed incumbent status command | `test_a_failed_status_command_does_not_establish_that_the_incumbent_is_stopped` | `EXIT_INCUMBENT_UNKNOWN` |
| a stale PID | `test_a_stale_pid_does_not_establish_the_incumbent_as_running` | the PID is not evidence |
| the wrong model or context on the expected HTTP port | `test_a_wrong_model_rolls_back`, `test_a_wrong_context_rolls_back` | the transaction refuses |
| a controller disconnection | `test_a_controller_disconnection_leaves_the_recovery_armed` | the recovery stays armed |

**No failure permits overlapping engine allocations.** The invariant is
enforced by the *order* of the rollback: the engine is stopped and
verified to be stopped **before** the incumbent is restored, and the
tests assert that order in the adapter's own call record.

## 4. Two defects the live host found

The live cycle found two defects that the synthetic fixtures had not:

1. **The combined adapter's stub shadowing.** Every adapter inherits the
   whole `Adapter` interface, so an inherited stub was found on the class
   itself and the real implementation was never reached: the arming
   raised `NotImplementedError` with an empty message. The repair
   resolves the implementation by the *class* attribute, skipping the
   base class's stubs. The regression test is
   `test_the_real_implementations_are_reached`.

2. **The rollback request replaced the contract.** The request file
   carried the reason and the contract in the same place, and the
   rollback request wrote only the reason. The supervisor was therefore
   left with a reason and **no way to restore the incumbent**: the host
   ended with neither engine running. The repair carries the contract in
   **every** phase of the request file, and the supervisor falls back to
   its own armed record.

The second defect is exactly the failure mode the ACT forbids, and it
was found by the live cycle rather than by the synthetic fixtures. It is
recorded here as a finding, not hidden.
