# 03 — the scenarios and the regression witnesses

The fixture is `nim/basaltctl/tests/test_lifecycle.nim`. It exercises the
**real** lifecycle procedures; only the external commands, the clock, the
transport and the host observations are substituted, and the synthetic
host keeps its own exclusive resource ledger.

## The mandatory scenarios

| Scenario | Result | The assertion |
| --- | --- | --- |
| successful asynchronous activation | PASS | the model loads on a later poll; the incumbent is stopped before the engine starts; the operation commits |
| interruption after the incumbent's shutdown | PASS | the reconciliation restores the incumbent and never starts the engine |
| interruption during the loading of the engine | PASS | the activation fails with the readiness code, the incumbent is restored, the record is resolved |
| recovery while the engine is active | PASS | the engine is stopped **before** the incumbent is started, and the GPU ledger is empty at that moment |
| engine termination or GPU-discovery failure | PASS | a failed discovery is not an empty ledger; the restoration stays unresolved and the record keeps the contract, the identity and the failure state |
| failed restoration followed by another activation | PASS | the second activation is refused with the exit code 4 and the incumbent is not stopped again |
| concurrent production entry-point invocation | PASS | the second invocation is refused with the exit code 3 |
| invalid incumbent status | PASS | an indeterminate status authorises nothing: no stop, no record |
| existing artifact mismatch | PASS | the activation is refused with the exit code 8 and nothing is mutated |

## The predecessor's defects as acceptance witnesses

| The predecessor's defect | Where it is now |
| --- | --- |
| the recovery timeout starts Strata while Basalt remains active | the mechanism is deleted: the restoration stops the engine and establishes the release before the incumbent is started (`performRestore`), and the fixture asserts the order |
| the failed restoration discards the recovery acknowledgement | the mechanism is deleted: the request/acknowledgement protocol is gone, and a failed restoration keeps the record with its contract, its identity and its failure state |
| a stale acknowledgement authorises the incumbent's shutdown | the mechanism is deleted: there is no acknowledgement, and the contract is persisted **before** the shutdown |
| Ansible stops the recovery before acquiring the exclusive ownership | the mechanism is deleted: Ansible stops nothing, and the controller holds the exclusive lock for the whole operation |
| the asynchronous readiness discards the residency observations | the mechanism is deleted: one identity observation per iteration carries the residency evidence with it |
| "not ready" is parsed as running | the mechanism is deleted: the words are matched exactly and a negated word counts |
| a failed GPU discovery is interpreted as released resources | the mechanism is deleted: the ledger carries a `known` flag, and an unknown ledger never authorises a mutation |
| the artifact publication bypasses the verification | the mechanism is deleted: the controller verifies the installed pack before anything is started, and the role publishes no artifact |

No obsolete mechanism was recreated in Nim in order to reproduce its test.
