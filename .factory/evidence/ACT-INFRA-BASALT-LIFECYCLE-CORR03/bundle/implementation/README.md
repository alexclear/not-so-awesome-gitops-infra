# `basaltctl` -- the lifecycle controller of the Basalt engine

`basaltctl` is a compiled, host-local program that owns the lifecycle of
the already-installed Basalt instance: the activation, the restoration and
the reconciliation of an interrupted operation.

It replaces the fragmented Python activation (`basalt_transaction.py`), the
independently running Python recovery supervisor (`basalt_recovery.py`) and
the shell wrapper (`activate_basalt.sh`). There is **one** authority and
**one** durable recovery record.

## The interface

```
basaltctl validate  [--config PATH]   # the configuration and the artifact
basaltctl status    [--config PATH]   # the machine-readable state of the host
basaltctl activate  [--config PATH]   # the activation
basaltctl restore   [--config PATH]   # the explicit restoration
basaltctl reconcile [--config PATH]   # the reconciliation of an interrupted operation
```

Every command answers with one JSON document on the standard output, and
its exit code is the machine-readable result:

| code | meaning |
| --- | --- |
| 0 | the operation succeeded |
| 1 | the operation failed |
| 2 | the command line or the configuration is not usable |
| 3 | another lifecycle operation holds the exclusive lock |
| 4 | a recovery obligation is unresolved |
| 5 | the incumbent's state is indeterminate |
| 6 | the engine did not become ready |
| 7 | the restoration failed |
| 8 | the model pack is not verified |
| 9 | the recovery obligation could not be persisted |

## The design

* **One authority.** `src/lifecycle.nim` holds the procedures; the
  commands are thin wrappers around them.
* **One recovery record.** `src/store.nim` writes it durably: the file is
  synchronised, it is renamed into place, and its directory is
  synchronised too. Every synchronisation is **checked**: a failure to
  establish the durability ends the operation *before* the incumbent is
  interrupted. The contract and the operation identity are written
  *before* the incumbent is interrupted.
* **A committed activation is not a discharged obligation.** The recovery
  contract stays usable for as long as the engine replaces the incumbent:
  a committed activation that is followed by the failure of the engine
  brings the incumbent back through the very same path. The obligation is
  discharged only by a restoration, so a **new** activation requires the
  incumbent to be back (`basaltctl restore`) and is refused with the exit
  code 4 while the obligation is live.
* **The restoration executes the persisted contract.** The command vectors
  of the record are the ones that were validated when the operation began,
  so a configuration that changes in the meantime cannot change the target
  of the restoration. The contract carries the digest of its own content.
* **One exclusive ownership.** An advisory whole-file lock
  (`lockf`) on `state/lifecycle.lock`. The kernel releases it when the
  process dies, so an interrupted operation never leaves a stale lock.
* **One reconciliation path.** `performRestore` serves the explicit
  restoration and the reconciliation. It never resumes a forward
  activation.
* **Typed observations.** `IncumbentState`, `PidsObservation` and
  `GpuLedger` distinguish a known absence from an unknown state. An
  unknown state never authorises a mutation, and "not ready" is never
  parsed as "running".
* **One normalisation of the residency policy.** The specification is
  normalised once, when the configuration is parsed. The extraction of
  the engine's status surface, the evidence of its start-up log and the
  merger speak the same names, the merger leaves exactly one observation
  per required component, and the readiness is evaluated by the one
  shared rule. The evidence is bound to the **identity** of the
  invocation that is running now -- its main process and the moment that
  process started -- and not to the modification time of the log alone.
* **The residency is a tri-state.** The GPU expert cache, the RAM
  backing of the experts, the file-backed expert tier and the PLE's three
  modes are distinguished, and the evidence is the engine's **own**
  start-up log: the tier that holds the data, the tier that is empty and
  the tier that the observation does not establish are three different
  answers. The row count of the PLE table proves nothing about its
  backing, and the drive's keep-alive is the engine's own contradiction
  of a RAM backing. Only the current generation of the log is evidence,
  and it is bound to the invocation that is running now.
* **The record has authority.** Only a genuine ENOENT establishes the
  absence of the recovery record. A missing field, a null field, a field
  of the wrong type, an unknown phase and a contract whose digest does
  not match its content are all defects, and a defect never authorises
  an operation.
* **The lock is acquired with a bounded wait.** The service manager may
  start the reconciliation while the activation still holds the lock. The
  reconciliation waits for it, and the unit is ordered after the
  activation.
* **The restoration is idempotent and authorized.** A healthy incumbent
  may own the card: the restoration requires the absence of the engine
  and the positive attribution of the allocations to the incumbent, and
  it uses the **persisted** contract for the start, for the status and
  for the discovery of the processes. The start of the incumbent has two
  authorized branches -- the incumbent is already back, or the incumbent
  is positively stopped and the card is positively empty -- and **every
  other observation forbids it**.
* **Bounded execution.** Every external command runs with an explicit
  argument vector, a deadline and a capture limit. The elapsed times are
  measured with the monotonic clock.

## The supervision

The activation is **not** executed by Ansible over SSH. It is submitted to
the service manager, which runs it in the `basalt-activate.service` unit.
That unit carries `OnFailure=basalt-reconcile.service`: when the
controller dies between the shutdown of the incumbent and the start of the
engine, the unit fails and the service manager starts the reconciliation,
which restores the incumbent through the same Nim path. There is no second
watchdog and no second authority.

## The build

```
./build.sh
```

The compiler is pinned to Nim 2.2.4 and the build refuses to run with
another one. The build produces the Linux amd64 executable and the
qualification fixture.

## The qualification

```
nim c -r tests/test_lifecycle.nim
```

The fixture exercises the **real** lifecycle procedures. Only the external
commands, the clock, the transport and the host observations are
substituted; the synthetic host keeps its own exclusive resource ledger.
