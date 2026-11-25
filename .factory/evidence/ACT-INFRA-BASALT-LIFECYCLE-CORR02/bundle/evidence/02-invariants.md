# 02 — the invariants

| | Disposition | Witness |
| --- | --- | --- |
| I1 exclusive engine ownership | ESTABLISHED | `releaseConfirmed` in `src/lifecycle.nim` requires a **known** process list and a **known** GPU ledger; it is called by the activation and, independently, by the restoration before the incumbent is started. The fixture asserts that the engine is stopped and that the card is free at the moment the incumbent is started. |
| I2 durable recovery obligation | ESTABLISHED | `writeFileDurable` in `src/store.nim` writes the record, `fsync`s it, renames it into place and `fsync`s its directory. The record is written **before** the incumbent is stopped; the fixture asserts that the record exists at the moment of the shutdown. |
| I3 interruption recovery | ESTABLISHED | the record survives the death of the process; `basalt_reconcile.service.j2` is started by the service manager when the engine's unit fails; `performRestore` restores the incumbent and never starts the engine — the fixture asserts both for an interrupted operation. |
| I4 unresolved recovery | ESTABLISHED | a failed restoration keeps the contract, the operation identity, the attempts and the failure state; `activate` refuses with the exit code 4 while the obligation is unresolved; the attempts are bounded by `max_restore_attempts`. |
| I5 fail-closed discovery | ESTABLISHED | `IncumbentState`, `PidsObservation` and `GpuLedger` carry a `known` flag; `parseIncumbentState` matches the words exactly and `isNegatedBefore` refuses "not ready"; `parseGpuLedger` marks a malformed line as unknown. The fixture asserts all three. |
| I6 coherent readiness | ESTABLISHED | `awaitReadiness` takes **one** identity observation per iteration and requires the model, the context, the residency of `experts` and of `ple`, an authenticated inference and the loaded postcondition. The aggregate resident set is not read anywhere: the fixture and the wiring test assert that `VmRSS` does not appear in the source. |
| I7 artifact preservation | ESTABLISHED | `artifactState` verifies the installed pack against the recorded digest (with a cached verification that is bound to the size and to the modification time); a missing, mismatched or unverified pack halts the activation with the exit code 8, before any mutation. There is no build or replacement path in the controller. |
| I8 unified entry point | ESTABLISHED | the role's activation file contains no `systemctl start` and no `runtime stop`; it invokes the controller. The Python authorities are deleted, and the wiring test asserts their absence. |

The dispositions are the dispositions of the **source and of the
behavioural fixture**. The live dispositions are not claimed: no live
activation was performed.
