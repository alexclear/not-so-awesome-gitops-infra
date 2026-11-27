# 02 - The exit report

**Verdict: `PARTIAL_SOURCE_QUALIFICATION`.**

The source corrections of this amendment are complete and the focused fixture is green
(76 scenarios, 0 failures, on the development host). The dogfood admissibility matrix is
**executed** for all three tasks: the pristine checkout fails each task oracle with an
executed assertion, the reference solution of each task applies and passes it, and the
deliberately defective solution of each task applies and fails it with an executed
assertion. The exit is **partial** for one reason, and it is disclosed rather than
hidden: this host has no Linux amd64 runner and no disposable systemd host, so the
production recovery witnesses (W2, W5, W6, W7) and the Linux rebuild of the controller
were **not executed here**.

## What was corrected

* **A1 — the recovery execution authority.** The effective systemd execution configuration
  of the persistent service is bound to the verified recovery contract; a drift of it
  refuses the execution of the unit and the obligation stays unresolved.
* **A2 — the ownership of the incumbent.** The ownership is tri-state: owned, positively
  external and unknown. An **unknown** ownership authorises no mutation at all.
* **A3 — the identity of the controller.** The identity that authorises a mutation is the
  identity of the **executing** artifact (`/proc/self/exe`), and the Ansible distribution
  gate now precedes the installation of the controller.
* **A4 — the emergency restoration.** A failed GPU discovery is distinguished from an
  empty ledger, and the emergency path takes the controller's **own** lock with the
  **same primitive** (an fcntl lock); the shell's `flock` is a different lock on Linux
  and it is not an exclusion. The refusal was executed: with the lock held the path
  reports `RESTORE_EXHAUSTED` and starts nothing.
* **A5 — the witnesses.** W2 awaits the termination of the activation's unit and binds
  the observation to the operation identity, to the invocation of the unit, to the
  process of the incumbent and to its control group. W4 proves from the log of the
  incumbent's own control program that the start was **never invoked**. W5 injects a
  deterministic failure at the durable record boundary (the temporary file of the durable
  write is occupied by a directory, which the root cannot bypass) and proves that the
  incumbent and the engine were untouched. W6 establishes a fresh obligation, changes
  the **effective** configuration of the incumbent's own unit to an unauthorised target,
  reloads the service manager and proves that the unauthorised target did not execute.
  W7 executes an unqualified artifact while the configuration names the qualified one.
* **A6 — the capture bound.** The configured storage ceiling is the ceiling that the
  kernel enforces on the writer (`RLIMIT_FSIZE`), it is reported by the capture, and the
  truncation failure and the cumulative production are established.
* **A7/A8/A9 — the dogfood artefacts.** The six reference and defective patches are
  regenerated from the exact pristine frozen commit `e1b54b31…`; every reference solution
  implements its own task alone and every defective solution violates one named
  requirement of that task. The oracle of T3 exercises the **existing** command boundary
  and never names a function that the frozen commit does not have. The witness runner
  takes an explicit artifact root, verifies every frozen digest and the frozen commit
  before it executes anything, uses anchored Go test selectors and classifies every
  outcome.

## What was executed

| item | outcome |
|---|---|
| the focused lifecycle fixture (development host) | **76 pass, 0 fail** |
| the Linux semantic check of the sources (`nim check --os:linux --cpu:amd64`) | **PASS** |
| the emergency restoration against a held controller lock | **refused, nothing started** |
| the dogfood admissibility matrix (T1, T2, T3) | **executed: pristine FAIL, reference PASS, defective FAIL** |
| the regression guard of the whole repository | **red at the frozen commit** for pre-existing reasons; the measurement is recorded and the excluded names are listed |
| the production recovery witnesses on a disposable systemd host | **NOT EXECUTED here**: no Linux runner is available on this host |
| the Linux amd64 rebuild of the controller and of the fixture | **NOT EXECUTED here** |

## The limitations that are disclosed

* the production recovery boundary is **not** re-established by this amendment: the
  witnesses are corrected and syntactically verified, and their outcomes are pending a
  disposable systemd host with root;
* the admissibility witnesses were executed with the Go toolchain of this host, and not
  in the execution environment of the model-comparison laboratory; the systemd
  qualification VM is not a substitute for that laboratory environment;
* the guard receipt of the executed run carries the scope `./cmd/leamas/`: a scoped guard
  is never presented as the guard of the campaign, and the whole-repository guard does
  not complete inside the execution budget of this host.

## The artefacts

| artefact | identity |
|---|---|
| the amendment-only production patch | `bundle/amendment-production.patch` |
| the tested source | the final HEAD of this amendment, on top of `67f940af0694edbcf68bf8115b89a4a0daf13297` |
| the focused fixture on the development host | `raw/fixture-macos-arm64.log` |
| the dogfood receipts | `raw/dogfood-oracle-receipts.txt`, `raw/dogfood-oracle-witnesses.log` |
| the baseline measurement of the guard | `raw/guard-pristine-macos-arm64.log` |
| the qualification | `results/qualification.json` |
| the contract | `results/dogfood-contract-v2.json` |

The historical raw evidence of the predecessor is preserved and is not duplicated. The
amendment is committed locally; there is no push and no merge.

**A successful closure does not authorise a live engine activation.** Strata remains the
incumbent.
