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

## The design

* **One authority.** `src/lifecycle.nim` holds the procedures; the
  commands are thin wrappers around them.
* **One recovery record.** `src/store.nim` writes it durably: the file is
  synchronised, it is renamed into place, and its directory is
  synchronised too. The contract and the operation identity are written
  *before* the incumbent is interrupted.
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
* **Bounded execution.** Every external command runs with an explicit
  argument vector, a deadline and a capture limit. The elapsed times are
  measured with the monotonic clock.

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
