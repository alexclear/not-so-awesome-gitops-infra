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
| 10 | the installed controller is not the qualified artifact |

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
* **The engine's own log is resolved from the running invocation.** The
  engine's placement statements are in the engine's **own** log, and the
  server names that log in its own standard output at every start:
  `[server] engine log: /root/.cache/basalt/<model-hash>/engine.log`.
  The controller resolves the log from that announcement and binds it to
  the invocation that is running now: only a log that was written after
  the invocation started is that invocation's log. The configured path is
  the server's own standard output, and it is only a fallback, because it
  carries none of the placement statements.
* **A file mapping is not a storage fallback.** The amended residency
  policy of ACT-INFRA-BASALT-LIVE-QUAL01 distinguishes them, and it
  never confuses them:
  * the **file mapping** of the experts is **allowed** and it is
    informational -- it is the *source* of the experts, and the pinned
    v0.5.7 implements the RAM copy as a mapping with a page-locked
    complement (`--resident-experts` is `--mmap-experts
    --resident-cpu-experts`);
  * the **GPU expert cache** is **required**;
  * the **RAM expert complement** is **required**;
  * the **nonresident expert storage fallback** is **forbidden**: the
    engine's own counter of the expert blobs read from the file must be
    zero (`expert tiers: ... since the start RAM N blobs, files N blobs
    M.M MB read`);
  * the **RAM-backed PLE** is **required**;
  * the **direct PLE storage access** is **forbidden**.
  A **partial** complement residency is never a full expert residency:
  the complement must be resident and page-locked, and the fallback
  counter must be zero.
* **The capture of a command can never kill what the command started.**
  The output of an external program is captured through a **file** and
  never through a pipe. A pipe whose read end is closed raises
  `SIGPIPE` in the child, and a daemon that the command started
  inherits the capture: the restoration of the incumbent started its
  engine and the capture of that command stopped it. The bytes are
  copied and they are never cast either: a cast of an open array to a
  string reads the length of the string from the wrong place, and the
  capture carried four gigabytes instead of thirty-five bytes.
* **The boundary of the evidence is an offset, not a time.** The engine's
  log is shared and append-only, and every writer of it shares its
  modification time: a time cannot say where one invocation's writing
  ended and the next one began. The controller takes the **byte offset**
  of the invocation's own generation header (`basalt: system:`) and
  reads only from there. The offset is a **content** boundary, and it is
  the engine's own.
* **A historical positive does not qualify a new invocation.** The
  engine's log is shared and append-only, and several invocations write
  into it. The controller reads only the last generation, and an
  invocation that states nothing about the placement is
  **indeterminate**, never resident.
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
  measured with the monotonic clock. The read of a capture is **bounded**
  by the room that the caller can still keep, and the capture file is cut
  back to the limit: the limit bounds the memory of the controller and
  the size of its files, and not only the length of the text that it
  keeps.
* **A persistent launcher inherits no capture.** A command whose child
  outlives it is executed by `execDetached`: its standard output and its
  standard error are the null device, and no capture file is created at
  all. A launcher that inherited the temporary capture would write into a
  file that the controller removes when the capture is over.
* **The incumbent has an ownership of its own.** The restoration starts
  the incumbent's **persistent unit** (`basalt-incumbent.service`), and
  the unit is what owns the incumbent's processes. The predecessor
  restored the incumbent with a program of the controller: the program
  belonged to the control group of the activation's unit, and the
  service manager killed it with that group when the unit ended. The
  ownership is part of the postcondition of the restoration: the record
  reaches `RESTORED` only when the incumbent runs, when its processes
  belong to its own unit's control group, and when the record itself is
  durable. An incumbent that runs outside its own unit is **adopted**
  into it before the activation interrupts it.
* **The installed controller is the qualified artifact.** The digest of
  the executable that is running is compared with the identity of the
  qualified build before the lock is taken and before every mutation.
  A controller whose identity differs is refused (exit code 10), and so
  is a controller whose identity cannot be established.
* **The identity of the contract is verified exactly.** A current
  identity is the printable hexadecimal of the digest of the contract's
  content, and a historical identity is the raw bytes of the predecessor's
  digest: the bytes are compared with the digest of the very same
  content. An identity that cannot be verified is not an identity, the
  record is refused, and it needs an explicit migration or an operator
  recovery. The predecessor accepted an arbitrary identity of that shape,
  and the command vectors of such a record were executed.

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
