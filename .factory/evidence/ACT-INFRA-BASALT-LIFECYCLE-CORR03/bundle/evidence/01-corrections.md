# 01 — The corrections of the final amendment

The eight corrections of the first pass are preserved. This amendment
closes the five counterexamples that the review named.

## A. The residency oracle

`nim/basaltctl/src/backend.nim residencyFromLog` distinguishes **three**
tiers of the experts and **three** modes of the PLE table, and the state
of every tier is a tri-state: resident, not resident, indeterminate.

| Tier | The engine's own statement | The state |
| ---- | -------------------------- | --------- |
| the GPU expert cache | `expert cache N slots, X GiB of VRAM` and `pre-filled N of N slots` | resident when every slot is filled |
| the RAM backing of the experts | `expert arena: ...` or `cache complement ready: resident X GiB` | resident when the arena or a ready complement is reported |
| the file-backed expert tier | `experts via mmap (--mmap-experts)`, or the experts that the RAM cannot hold | resident when the tier is there |
| the PLE in RAM | `PLE table ... locked in RAM (--ple-io ram)` | resident |
| the PLE mapped, not locked | `PLE table ... loaded (not locked) (--ple-io ram)` | not resident |
| the PLE read from the drive | `the SSD is kept awake while rows are read` | not resident |

The row count of the table (`PLE on, table N rows of ...`) proves
nothing about its backing, and the drive's keep-alive is the engine's own
contradiction of a RAM backing: the preserved start-up log of the pinned
release is therefore a **negative** witness, not a positive one.

The evidence is bound to the invocation that is running now: only the
last generation of the log is read (the invocation's header marks it),
and a log that is older than the engine's own start is not evidence about
it. An explicit negative is never overridden by a historical positive,
and a tier that the observation does not establish is **indeterminate**,
which never authorises anything.

The authority is the pinned implementation itself
(`jesdga95/basalt@400b411c`): `src/models/qwen4exp/load/vision.cpp`,
`load/cache_size.cpp`, `load/sources.cpp`, `src/core/expert_source.cpp`
and `src/program/cli/gpu.cpp`. No status field was invented and upstream
was not patched.

## B. The authority of the recovery record

`nim/basaltctl/src/store.nim readRecordStrict` opens the record itself:
only a genuine **ENOENT** establishes its absence. An existing file that
cannot be read, and an object at the path that is not a regular file,
are errors.

`nim/basaltctl/src/model.nim recordProblems` rejects a missing field, a
null field, a field of the wrong type, an unknown phase, an empty
command and a contract whose **digest does not match its content**. The
digest is verified, not merely carried.

No incumbent mutation follows an invalid record: the activation ends
with the exit code 4 before anything on the host is touched.

## C. The recovery notification and the lock race

The service manager may start the reconciliation **while** the activation
still holds the lifecycle lock: the engine can fail before the activation
completes. Two corrections, and no new protocol:

* `store.acquireLockWithin` gives the reconciliation and the restoration
  a **bounded wait** for the lock (`lock_wait_s`), instead of failing at
  once;
* `basalt_reconcile.service.j2` orders the reconciliation **after** the
  activation unit, so the job waits for the activation to finish.

The disposable systemd qualification shows both sides: without the
ordering the reconciliation gives up at once (`unordered-failed`), and
with it the reconciliation waits and then executes the obligation
(`ordered-acquired`).

## D. The idempotent restoration

A healthy incumbent may legitimately own the card. `incumbentEstablished`
therefore requires the **absence of the engine** and the **positive
attribution** of every GPU allocation to the incumbent's own observed
processes; it does not require an empty ledger. Before the incumbent is
started, `engineReleased` still requires the positive release of the
conflicting resources: the engine's processes are gone and the
allocations that it held are gone.

The start, the status and the discovery of the processes all use the
**persisted** contract, so the identity of the restored incumbent is the
identity of the contract.

## E. The production completion and the build

* `tasks/activate.yml` forgets the result of an earlier invocation
  (`systemctl reset-failed`) and requires a **fresh** invocation: the
  `ActiveEnterTimestampMonotonic` of the unit must be greater than the
  one that was read before the submission. A stale result never certifies
  a newly submitted activation.
* The effective startup timeout is asserted: the activation unit's
  deadline covers the controller's budget and the wait for the lock, and
  the reconciliation unit's deadline covers the wait and the
  restoration.
* The final **linux/amd64** executable was built with the pinned
  compiler 2.2.4 in a Linux environment, and the focused fixture was
  executed against that exact source on that target.
# 01 (amendment) — The production boundary

## The residency integration

The specification of the residency is normalised **exactly once**, when
the configuration is parsed (`model.residencyRequirements`). The
extraction of the status surface, the evidence of the engine's own log
and the merger all speak the normalised names, so the names match and
the malformed entries of the predecessor cannot survive.

The merger leaves **exactly one** observation per required component, in
the order of the policy, and the readiness is evaluated by the one
shared rule (`model.residencySatisfied`): the exact configured set, no
duplicates, no omissions, and the log's explicit negative is never
overridden by the payload's positive.

The evidence is bound to the invocation that the service manager is
running now: the identity of the invocation is its main process and the
moment that process started (`backend.unitInvocation` and
`backend.processStartEpoch`). An unknown identity and a log that is
older than the invocation both yield **indeterminate**, and the
modification time of the file alone is never the identity.

## The restoration authorization

The restoration has two authorized branches and nothing else:

| Branch | The conditions |
| ------ | -------------- |
| already restored | the engine is **positively** absent, the persisted incumbent identity is established, and every GPU allocation belongs to the incumbent |
| start required | the engine is positively absent, the incumbent is positively stopped, its processes are absent, and the allocation ledger is positively empty |

Every other observation **forbids** the start of the incumbent, and an
unknown state of the engine's unit is not an absence. The unchecked
prior process list of `engineReleased` is gone.

## The completion of the activation

The activation is submitted as a **blocking** start job, and Ansible
supervises the submission with a bounded asynchronous wait. The failure
counters of the service manager are left alone, the operation identity
(the committed operation id) and the actual lifecycle result (the unit's
`Result` and `ExecMainStatus`) are verified, and the three deadlines --
the engine's internal readiness deadline, the controller's budget and the
unit's deadline -- are asserted apart.
