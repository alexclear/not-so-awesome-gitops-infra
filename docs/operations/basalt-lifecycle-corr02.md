# `ACT-INFRA-BASALT-LIFECYCLE-CORR02` — the compiled lifecycle controller

| | |
| --- | --- |
| ACT | `ACT-INFRA-BASALT-LIFECYCLE-CORR02` |
| Predecessor | `ACT-INFRA-BASALT-OPERATIONAL-CLOSURE-01` |
| Subject | `bbfa50a` (tree `c09945e2fa8eaf838861eb07a0829d48d418b6c6`) |
| Implementation | Nim 2.2.4 (`basaltctl`) |
| Verdict | `PARTIAL_SOURCE_QUALIFICATION` |

## What this ACT is about

The predecessor's activation was fragmented: a host-local Python
transaction, an independently running Python recovery supervisor, a
shell wrapper, an Ansible task file that started the systemd unit
directly, and a request/acknowledgement protocol between the transaction
and the supervisor. The live host had found seven defects in it, and
every one of them was a consequence of that fragmentation.

This ACT replaces the whole of it with **one** compiled, host-local
program, `basaltctl`, with **one** durable recovery record, with **one**
exclusive ownership mechanism and with **one** reconciliation path.

The goal is not a line-by-line port. The Python request/acknowledgement
protocol is gone because the record itself is the acknowledgement; the
independently running supervisor is gone because the service manager
supervises the reconciliation unit; and the wrapper is gone because
there is nothing left for it to wrap.

## The architecture

```
Ansible ── distributes build/basaltctl ──▶ /opt/basalt/bin/basaltctl
        ── renders basaltctl.json   ──▶ /opt/basalt/basaltctl.json
        ── installs the units        ──▶ basalt.service, basalt-reconcile.service
        ── invokes                   ──▶ basaltctl activate | status | validate | restore | reconcile
```

| Concern | Where it lives now |
| --- | --- |
| the activation | `nim/basaltctl/src/lifecycle.nim` (`activate`) |
| the restoration | `nim/basaltctl/src/lifecycle.nim` (`performRestore`) |
| the reconciliation | `nim/basaltctl/src/lifecycle.nim` (`performRestore`) |
| the durable recovery record | `nim/basaltctl/src/store.nim` |
| the exclusive ownership | `nim/basaltctl/src/store.nim` (`lockf` on `state/lifecycle.lock`) |
| the host observations | `nim/basaltctl/src/backend.nim` |

The commands are thin wrappers: `validate`, `status --json`, `activate`,
`restore` and `reconcile`. Every command answers with one JSON document
and with an exit code.

## What was eliminated

| Eliminated | Why it was unsafe |
| --- | --- |
| `basalt_transaction.py` (1131 lines) | a second authority beside the supervisor; the request/acknowledgement protocol could acknowledge a stale contract |
| `basalt_recovery.py` (331 lines) | an independently running supervisor that restored the incumbent while the engine was still active |
| `activate_basalt.sh` (71 lines) | a third front end with its own timeouts |
| `basalt_recovery.service.j2` | a unit whose supervisor raced the transaction's own rollback |
| the request/acknowledgement protocol | the acknowledgement could be stale, and a failed restoration could discard it |
| the engine unit's `Restart=on-failure` | a blind forward resume of an activation nobody witnessed |

The Python qualification of the two deleted modules
(`test_basalt_closure_transaction.py`, `test_basalt_closure_recovery.py`)
is deleted with them: the mechanisms are gone, and the acceptance
witnesses of §6 of the ACT are carried by the Nim fixture and by the
wiring test.

## The invariants

| | Invariant | How it is established |
| --- | --- | --- |
| I1 | exclusive engine ownership | `releaseConfirmed` requires a **known** process list and a **known** GPU ledger, and it is used by the activation and by the restoration, independently |
| I2 | durable recovery obligation | the contract and the operation identity are written with `writeFileDurable` (write, `fsync`, rename, `fsync` of the directory) **before** the incumbent is interrupted |
| I3 | interruption recovery | the record survives the death of the process; the service manager starts `basalt-reconcile`, which restores the incumbent and never resumes the activation |
| I4 | unresolved recovery | a failed restoration keeps the contract, the identity and the failure state; `activate` refuses with the exit code 4 until it is resolved; the attempts are bounded |
| I5 | fail-closed discovery | `IncumbentState`, `PidsObservation` and `GpuLedger` distinguish the known absence from the unknown state; the words are matched exactly and "not ready" is not "running" |
| I6 | coherent readiness | one identity observation per iteration; the model, the context, the residency of `experts` and `ple`, an authenticated inference and the loaded postcondition are all required; the aggregate RSS is never used |
| I7 | artifact preservation | the pack is verified against the recorded digest before anything is started; a missing, mismatched or unverified pack halts with the exit code 8; there is no build or replacement path |
| I8 | unified entry point | the role installs and invokes the controller; the activation task file contains no `systemctl start` and no `runtime stop`; the Python authorities are deleted |

## The scenarios

The Nim fixture (`nim/basaltctl/tests/test_lifecycle.nim`) exercises the
real procedures with a synthetic host and a synthetic exclusive resource
ledger. It substitutes only the external commands, the clock, the
transport and the host observations.

| Scenario | Witness |
| --- | --- |
| successful asynchronous activation | the model loads on a later poll; the operation commits |
| interruption after the incumbent's shutdown | the reconciliation restores the incumbent and never starts the engine |
| interruption during the loading of the engine | the activation fails, the incumbent is restored |
| recovery while the engine is active | the engine is stopped **before** the incumbent is started, and the card is free at that moment |
| engine termination or GPU-discovery failure | the failed discovery is not an empty ledger; the restoration stays unresolved |
| failed restoration followed by another activation | the second activation is refused with the exit code 4 and the incumbent is not stopped again |
| concurrent production entry point | the second invocation is refused with the exit code 3 |
| invalid incumbent status | an indeterminate status authorises nothing |
| existing artifact mismatch | the activation is refused with the exit code 8 and nothing is mutated |

## The build

The build is pinned to Nim 2.2.4 and the target is Linux amd64. The
qualified executable was built and **executed** on the Linux build host;
the qualification is not a cross-compilation claim.

| | |
| --- | --- |
| compiler | Nim Compiler Version 2.2.4 [Linux: amd64] |
| command | `nim/basaltctl/build.sh` |
| target | Linux amd64 (`--os:linux --cpu:amd64`) |
| SHA-256 | `abba2d9e465907fe6bb8ec5429faf9babf80f39e132f9b58dfbfe7864461085e` |
| ELF | 64-bit LSB pie executable, x86-64, dynamically linked |
| dependencies | `libc.so.6`, `ld-linux-x86-64.so.2` |
| behavioural test | 12 of 12 scenarios passed on Linux amd64 |

## The remaining blockers

1. **No live activation was performed.** The ACT forbids it, and the
   incumbent Strata is untouched. The verdict is therefore
   `PARTIAL_SOURCE_QUALIFICATION`.
2. **The residency contract needs the engine's own report.** The
   controller requires the engine's status surface to report the
   residency of the `experts` and of the `ple` components. The engine
   v0.5.7 does not expose it in a documented form, so the readiness
   cannot be qualified live until the surface is confirmed. The
   controller fails closed in the meantime: an unreported component is
   not a resident component.
3. **The engine's unit is not restarted by the service manager.** The
   failure of the engine now restores the incumbent instead of resuming
   the activation. That is the safe direction, and it changes the
   operational behaviour of the host: a crash of the engine takes the
   incumbent back.

The deferred work of the ACT — the general-purpose artifact replacement,
the streaming benchmark deadlines, the model tensor parity, the
operating-context cancellation qualification, the ClineMM trajectory
benchmarking, the migration of the unrelated Python utilities and the
general qualification infrastructure — is **deferred**, not passed.
