# 03 — The behavioural witnesses

The existing fixture was reused and extended with the witnesses of the
five counterexamples. Thirty scenarios, thirty passes, no failure, and
the run was executed on the deployment target (linux/amd64) against the
reviewed source.

| Scenario | Result |
| --------- | ------ |
| the incumbent's vocabulary is matched exactly | PASS |
| a failed GPU discovery is not an empty ledger | PASS |
| a successful asynchronous activation commits the operation | PASS |
| an interruption after the incumbent's shutdown is reconciled | PASS |
| an interruption during the loading of the engine restores the incumbent | PASS |
| a recovery while the engine is active releases the engine first | PASS |
| a failed GPU discovery keeps the restoration unresolved | PASS |
| an unresolved restoration forbids the next activation | PASS |
| a concurrent entry point is refused | PASS |
| an invalid incumbent status authorises nothing | PASS |
| a mismatched model pack halts the activation | PASS |
| the death of the controller after the incumbent's shutdown is recovered | PASS |
| the failure of the engine after a committed activation restores the incumbent | PASS |
| a persistence that cannot be established forbids the mutation of the incumbent | PASS |
| an unknown or unreadable recovery record blocks the activation | PASS |
| a configuration drift cannot change the target of the restoration | PASS |
| the restoration attempts remain bounded | PASS |
| a failed discovery does not authorise the release of the resource | PASS |
| **the SSD-backed generation does not qualify as RAM residency** | PASS |
| **a RAM-backed generation qualifies** | PASS |
| **the generations of the engine's log are not combined** | PASS |
| **an absent start-up log establishes no residency** | PASS |
| **an empty or malformed recovery record blocks the activation** | PASS |
| **a contract whose digest does not match its content blocks the activation** | PASS |
| **an unreadable recovery record blocks the activation** | PASS |
| **an unexpected object at the record path blocks the activation** | PASS |
| **the reconciliation waits for the lock of the activation** | PASS |
| **a healthy incumbent that owns the GPU allocations is already restored** | PASS |
| **an allocation that does not belong to the incumbent is not a restoration** | PASS |
| the validation reports the problems of the configuration | PASS |

The raw output is in `raw/behaviour-linux.log` (the deployment target)
and in `raw/behaviour.log`.
# 03 (amendment) — The witnesses of the production defects

Four witnesses were added, and they are the reproduction of the two
production defects: against the predecessor's code they fail, and
against the corrected code they pass.

| Witness | Result |
| ------- | ------ |
| the extraction, the merger and the readiness gate speak one policy | PASS |
| a RAM-backed generation passes the complete readiness gate | PASS |
| an unknown discovery forbids the start of the incumbent | PASS |
| a residual allocation forbids the start of the incumbent | PASS |

The witness of the foreign allocation now asserts that the incumbent was
**never** started, and the synthetic ledger refuses an overlapping
allocation at the point of the mutation.

Thirty-four scenarios, thirty-four passes. The reproduction against the
predecessor's code is in `raw/defect-reproduction-summary.txt`.
