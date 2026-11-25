# 05 — the scope compliance

| Constraint | Disposition |
| --- | --- |
| no SSH or live host changes | the only remote action was the compilation and the execution of the fixture, in a temporary directory of the operator's home; the toolchain was removed afterwards |
| no engine installation, activation or restart | none: the host's `basalt.service` was not started, stopped or restarted |
| no model downloads, hashing, conversion or rebuilding | none: the pack was not read, and the controller's verification was exercised against synthetic artifacts |
| no benchmark reruns | none |
| no unrelated refactoring | the changes are confined to the Basalt lifecycle, to its qualification and to the gate summary's scope |
| no new Python lifecycle implementation | none: the Python lifecycle is deleted, and the new implementation is Nim |
| no push or merge | none: the work is local, on the branch |
| the predecessor's evidence is preserved | yes: the predecessor's evidence, its documents and its review archive are untouched |
| targeted tests during development, the broader gate once at closure | yes: the Nim fixture and the wiring test were run during the development, and the repository's suite was run at the closure |
| stop after two unsuccessful repair attempts against the same invariant | no invariant needed more than one repair |

The deferred work of the ACT — the general-purpose artifact replacement,
the streaming benchmark deadlines, the additional performance
measurements, the model tensor parity, the operating-context
cancellation qualification, the ClineMM trajectory benchmarking, the
migration of the unrelated Python utilities, the general qualification
infrastructure and the repository-wide test economy audit — is
**deferred**, and it is not passed.

## The repository's own gate

The suite of `ansible/tests` was run at the closure. The failures that it
reports are the **pre-existing** ones of the entry commit: the failures
of `test_flow_collector_lan_console` (the laboratory's own compose
fixtures), the failure of `test_polystrata_filters` and the three
failures of `test_flow_netbox_housekeeping`. The baseline was measured
on a pristine worktree of the entry commit and it reports the same set.
The ACT adds no failure.
