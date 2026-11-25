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

## 5. The defects the live cycle found in the recovery

The live cycle found **seven** defects that the synthetic fixtures had
not found. Four of them were in the **recovery**, and three of those four
are exactly the failures the ACT forbids.

| # | The defect | How the live host showed it | The repair |
|---|---|---|---|
| 3 | the supervisor's contract lookup was **called but never defined**, so the supervisor died with an `AttributeError` as soon as it read the request | `AttributeError: 'Supervisor' object has no attribute 'contract_of'` in `/opt/basalt/logs/recovery.log` | `contract_of()` reads the contract from the request and falls back to the supervisor's own armed record |
| 4 | the supervisor's restore was bounded at **1 800 s**, and the incumbent's real restoration takes about **25 minutes** — 52.2 GB of reads against the same disk | the incumbent's status stayed `stopped` and the host was left with neither engine running, **twice** | the restore is **retried** within the supervisor's own bound (3 600 s), and each attempt is idempotent |
| 5 | the supervisor treated the engine's **absence** as a failure, so it restored the incumbent **before the engine had ever started** | the arming failed with *"the recovery supervisor did not acknowledge the arming"*, and the supervisor had exited within one second | the supervisor watches for the engine to **become** active, and treats its disappearance as a failure only once it has been seen alive |

Two further defects were outside the recovery:

| # | The defect | How the live host showed it | The repair |
|---|---|---|---|
| 6 | the residency was measured over the unit's **main process** only, and the main process is the *server*; the engine's `serve` child holds the model | the transaction refused an engine that was in fact resident — the engine's own log said `placed ram 38.0GiB` | the measurement covers the unit's **whole process tree** |
| 7 | the strict readiness patch found the **permissive** one already in place and did nothing, while its own report claimed that the file was patched | the engine kept its 900-second budget and reported `the engine did not report READY within 900 s` although the unit's environment said 3 600 | the patch recognises the permissive block by its **shape** and replaces it; the identity moves from `b942970f…` to `cf9389ea…` |

The sixth defect had a second half: the residency used the process's
**locked** memory, which is the *incumbent's* mechanism — its n-gram
table is mlocked, and its `VmLck` is 26.8 GiB. Basalt's `ple-io: ram`
mode places the model in the process's address space and does not
necessarily lock it, so the locked memory was zero for an engine that
was in fact resident. The residency is now the **resident set** of the
tree, with the locked memory as the corroborating signal.

## 6. The third and fourth defects the live cycle found

Both are in the **recovery supervisor**, and both are the difference
between a host with an incumbent and a host without one.

| The defect | How the live host showed it | The repair |
|---|---|---|
| the supervisor's contract lookup was **called but never defined**, so the supervisor died with an `AttributeError` as soon as it read the request | `AttributeError: 'Supervisor' object has no attribute 'contract_of'` in `/opt/basalt/logs/recovery.log` | `contract_of()` reads the contract from the request and falls back to the supervisor's own armed record |
| the supervisor's restore was bounded at **1 800 s**, and the incumbent's real restoration takes about **1 500 s of reads plus the engine's own verification** — and the supervisor's wait ended before the restoration did | the incumbent's status stayed `stopped` and the host was left with neither engine running | the restore bound is the host's **real** restoration time (3 600 s), and the supervisor waits for the incumbent's status to become `running` before it disarms |

Both are covered by the nine behavioural tests of
`ansible/tests/test_basalt_closure_recovery.py`: the arming, the
atomicity of the armed record, the wait for the contract, the two
fallbacks, the idempotent restore, the restore's bound and the disarm.

## 6. The residency check, and the sixth defect the live cycle found

The residency is established from the **host**, because the engine's
HTTP surface does not report it: the n-gram table is *locked into RAM*,
and the host's own `VmLck` says how much of the process's memory is
page-locked.

The incumbent's own figures, measured on the host:

```
pid 1936159   VmLck: 28125136 kB   (26.8 GiB)   VmRSS: 79434740 kB
```

26.8 GiB locked — exactly the n-gram table. The measurement is
therefore a **real** signal, and a process that does not hold the table
in RAM reports a locked set far smaller.

The **sixth defect** the live cycle found: the measurement was taken
over the unit's **main process** only. The unit's main process is the
*server*; the engine's `serve` **child** is the process that holds the
model and the table. Measuring the main process therefore reported the
server's own mappings and found no residency at all — and the
transaction refused an engine that was, in fact, resident.

The repair: the measurement covers the unit's **whole process tree**,
the main process and its descendants. The test is
`test_a_non_resident_engine_rolls_back`, and the residency's own
threshold is a constant of the module.

## 7. The live cycle's complete observations

The live cycle exercised **both** directions on the live host:

| The direction | The observation |
|---|---|
| the recovery is armed | `RECOVERY_ARMED` at 0.8 s, with the supervisor's own armed record written and read back |
| the incumbent is stopped | `INCUMBENT_STOPPED` at 8.3 s, with the incumbent's processes and its GPU allocation verified released |
| the engine is started | `BASALT_STARTED` at 8.6 s, exactly one engine process under its own unit |
| the readiness | the engine's `loaded` flag is polled, bounded; the status surface answers with `"model": "qwen3.8-flash-next-iq3_s"` and `"loaded": false` while the table is being mapped |
| the disk-bound start | the 26.8 GiB n-gram table is placed in **374.1 s** at 69–80 MB/s; the 51.3 GiB of the model weights follow at 60–170 MB/s |
| the engine's own failure | the engine reported `the engine did not report READY within 900 s` and exited — **its own** failure, not a masked external timeout |
| the rollback | `ROLLING_BACK` at 1 587.99 s, with the reason recorded |
| the rollback's order | the engine was stopped and verified to be stopped **before** the incumbent was restored |
| the rollback's owner | the **recovery supervisor** performed the restoration, with 51.9 GB resident — the single owner, doing its job |

The earlier cycle completed the rollback successfully and recorded the
restored incumbent's PID:

```json
{"state": "ROLLED_BACK", "elapsed_s": 795.891, "incumbent_pids": [1922457]}
```
