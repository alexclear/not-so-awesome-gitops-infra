# The lifecycle of the Basalt engine: the final conservation amendment

**ACT:** `ACT-INFRA-BASALT-LIFECYCLE-CORR03` (final amendment)
**Entry HEAD:** `8e09ad47f54ea01e7e2ea90a4840c39e17dc05da`
**Mode:** `SOURCE_ONLY / CONSERVATION`
**Verdict:** `READY_FOR_SINGLE_LIVE_QUALIFICATION` (production boundary micro-amendment)
**Live activation:** not authorized. **Strata remains the incumbent.**

The Nim architecture is kept: one compiled lifecycle controller, one
recovery path, one durable record, one systemd authority. The eight
corrections of the first pass are preserved; this amendment closes the
five counterexamples that the review named.

## The five counterexamples

| The counterexample | The correction |
| ------------------ | -------------- |
| the residency oracle awarded RAM residency from the row count of the table, and a full GPU cache was read as the RAM backing of the experts | `residencyFromLog` distinguishes the GPU expert cache, the RAM backing of the experts, the file-backed expert tier and the PLE's three modes, and every tier is resident, not resident or **indeterminate**. The authority is the pinned v0.5.7 implementation: `PLE table ... locked in RAM (--ple-io ram)` is the RAM backing, `the SSD is kept awake while rows are read` is the engine's own contradiction of it, and `experts via mmap (--mmap-experts)` is the file-backed tier. The preserved start-up log of the pinned release is therefore a **negative** witness |
| the observations of different engine generations were combined, and a historical positive could override an explicit negative | only the last generation of the log is evidence (the invocation's header marks it), and it is bound to the invocation that is running now (the unit's own start time) |
| anything but a genuine ENOENT established the absence of the recovery record, and the contract's digest was carried without being verified | `readRecordStrict` opens the record itself: only ENOENT is an absence, an unreadable file and an object that is not a regular file are errors. Every mandatory field must be there, of the right type and meaningful, and the digest of the contract is verified against its content. No incumbent mutation follows an invalid record |
| the reconciliation gave up at once when the activation still held the lock | `acquireLockWithin` gives the reconciliation a bounded wait, and the reconciliation unit is ordered after the activation unit. The disposable systemd qualification shows both sides: without the ordering it gives up at once, with it the obligation is executed |
| a healthy incumbent could not be recognised as restored because it owned the card | the restoration requires the absence of the engine and the **positive attribution** of the allocations to the incumbent, and it uses the persisted contract for the start, for the status and for the discovery of the processes |
| a stale result of an earlier invocation could certify a newly submitted activation | the activation path forgets the earlier result and requires a fresh `ActiveEnterTimestampMonotonic`; the effective startup timeout is asserted against the controller's budget and the wait for the lock |

## The qualification

* **The deployment target.** The final `linux/amd64` executable was built
  with the pinned compiler 2.2.4 in a Linux environment:
  `cc8e053ef6c8391653cc60a0e75ddbe1c302da202a92baf19169c3edc7c22753`,
  an ELF 64-bit LSB pie executable linked against `libc.so.6` only. The
  digests of the ten built sources are identical to the digests of the
  reviewed tree.
* **The fixture against the final source.** Thirty scenarios, thirty
  passes, on the deployment target. Eleven of them are the new witnesses
  of the five counterexamples.
* **The systemd behaviour.** Disposable units in an isolated systemd
  instance: the `OnFailure` trigger fires for a failing activation and
  not for a successful one, and the lock race is witnessed with and
  without the ordering.
* **The role.** 229 ansible tests of the Basalt role, no failure; the
  broader gate was run once at the closure and it has no new failure.

## The residual blockers

1. the residency evidence was exercised against the preserved start-up log
   of the pinned release and against synthetic generations, and not
   against a live engine in this ACT;
2. the production units were verified by `systemd-analyze verify` and
   the triggering was qualified with disposable units in an isolated
   systemd instance; they were not installed in the system manager of the
   host.

## The production boundary micro-amendment

| The counterexample | The correction |
| ------------------ | -------------- |
| the production extraction used the literal specification as the name of the component, so the merger preserved malformed entries and the readiness failed | the specification is normalised exactly once (`model.residencyRequirements`); the extraction, the log evidence and the merger speak the same names; the merger leaves exactly one observation per required component; the readiness is evaluated by the one shared rule (`model.residencySatisfied`): the exact set, no duplicates, no omissions |
| the evidence of the log was bound by the modification time of the file alone | the identity of the invocation is its main process and the moment it started (`backend.unitInvocation`, `backend.processStartEpoch`); an unknown identity and an older log both yield INDETERMINATE |
| the restoration started the incumbent whenever it was not established | two explicit branches: **already restored** (the engine is positively absent, the persisted incumbent identity is established, the allocations are attributable to the incumbent) and **start required** (the engine is positively absent, the incumbent is positively stopped, its processes are absent, the ledger is positively empty). Every other observation forbids the start; an unknown unit state is not an absence; the unchecked prior process list is gone |
| a stale systemd result could certify a new submission | the submission is a blocking start job under a bounded asynchronous supervision; the failure counters are not reset; the operation identity and the actual lifecycle result are verified; the three deadlines are asserted apart |

The four new witnesses fail against the predecessor's code and pass
against the corrected code, and a valid RAM-backed generation now passes
the **complete** readiness gate.

The final `linux/amd64` executable was rebuilt with the pinned compiler
2.2.4 through `nim/basaltctl/build.sh` and a cross C compiler:
`cffb949a3cb38e0579461514d8396d145f2396dec279b6951999c7188870d7a5`.
Thirty-four scenarios, thirty-four passes; 234 ansible tests of the
role, no failure. The binary was built here and not executed here (no
SSH to the inference host is permitted in this amendment), and the
residency evidence was not exercised against a live engine.

The evidence, the qualification JSON and the review archive are in
`.factory/evidence/ACT-INFRA-BASALT-LIFECYCLE-CORR03/` and in
`basalt-lifecycle-corr03-review.tar.gz`.
