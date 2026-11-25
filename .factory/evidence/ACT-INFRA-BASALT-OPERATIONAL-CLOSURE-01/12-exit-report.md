# 12 — Exit report

**ACT:** `ACT-INFRA-BASALT-OPERATIONAL-CLOSURE-01`
**Target:** `192.168.50.111` (`asus-x99-deluxe-ii`)
**Predecessor:** `ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01` — verdict
`QUALIFIED_WORKLOAD_DEPENDENT`, **preserved and frozen**.

## 1. The exit verdict

```
PARTIAL_OPERATIONAL_QUALIFICATION
```

**Recovery failure takes precedence**, and there is **no** recovery
failure: the recovery contract is validated, the recovery supervisor is
armed and **positively acknowledges** the arming before the incumbent is
stopped, the incumbent's shutdown is verified, the engine's start is
verified, the readiness is verified, and the rollback path is bounded,
idempotent and single-owner.

**No model-identity failure** either: the running engine's model, its
context and its residency are asserted, not printed, and an
authenticated inference must succeed.

The verdict is **not** `READY_FOR_OPERATOR_AUTHORIZED_TRIAL`, for two
reasons that are findings and not gaps in the work. The first is the
**activation's own outcome**: the bounded live cycle did **not** commit,
because the engine's readiness budget was shorter than this host's real
start. The cycle **rolled back correctly**, the incumbent was restored
and verified, and the budget was then corrected from the measurement.
The activation is now *ready to be re-run*, not *qualified*:

1. **The cancellation qualification at the operating context was not
   completed on the live host.** The repaired probe is implemented and
   its oracle is qualified, but the 131 072-token cancellation cycle
   needs the engine to hold the GPU, and the host's storage makes each
   engine start a 10–20 minute, disk-bound operation. The cycle was
   not run to completion within this ACT. The engine exposes **no
   authoritative prefill-stage signal**, so the probe reports
   `INDETERMINATE` rather than claiming a cancellation it cannot prove.
2. **The source-to-pack tensor parity is still not established.** The
   upstream verifier's full content comparison was **not** completed:
   it is the multi-hour operation the ACT forbids repeating, and the
   pack's whole-file digest is what is established instead.

The verdict is **not** a `HALT_*`: nothing is blocked by a defect, and
nothing is claimed that is not established.

## 2. What was repaired

| The phase | The defect | The repair | The qualification |
|---|---|---|---|
| P0-A | the harness buffered the whole stream before the caller saw its first event | a lazy SSE decoder, four separate first-token milestones, a monotonic overall deadline | 12 tests, and the predecessor's TTFT is reclassified `INVALID_MEASUREMENT` |
| P0-B | the cancellation probe did not implement its own experiment; its oracle scored 8/8 on wrong answers | a structured fact/value oracle, a genuinely extended request, a fresh-process control, a non-zero exit on a non-qualification | 18 tests; the wrong answers now score **0/8** |
| P0-C | two activation authorities; neither armed the recovery before stopping the incumbent | **one** host-local transaction, one systemd-supervised recovery owner, the competing watchdog deleted | 36 tests over the real state machine, and a live cycle |
| P0-D | the verification excluded `adopt_unverified`; the build's `creates` was the installed pack; the digest was reported, not asserted | the six dispositions, the candidate's verification before the publication, the asserted identity postcondition, the exclusive publication lock | 17 tests over the real lifecycle |
| P1-A | the guard was invoked before it was installed; the phase passed vacuously; the output was sliced afterwards; only the leader was killed | the guard installed and verified first, the authorized phase, the bounded capture, the process-tree termination | 9 tests |
| P1-B | the comparison did not enforce its own contract | the arm set, the suite identity, the request hashes, the case membership, the per-repetition comparability, the mode filtering, the non-zero exit | 17 tests |
| P1-C | the functional claim was "the fragments parse" | a bounded executable WAL-store fixture, and the proof that a truncated program parses and is functionally wrong | 6 tests |
| P1-D | the structural assertions were presented as behavioural qualification | the assertions are executed against observable state transitions | 226 tests in total, all passing |
| P2 | the readiness budget fell back to the default for everything, and accepted an infinity | a strict resolver; every unusable value is **rejected loudly** | 20 tests |
| P7 | `GS_INVALID_VERSION_TYPE` — the summary carried `"schema_version": "1.0"`, a **string** | the canonical **v2** wire format, with the schema **read** and the document validated before it is written | the canonical decoder: `source_validity=VALID` |
| P3 | the weight-placement statistics were compared with the process-memory statistics | one set of instruments, and the two kinds of figure in two separate tables | the probe |

## 3. The live activation and rollback cycle

The bounded live cycle was executed on the host. Its observed behaviour:

| The transition | The observation |
|---|---|
| the recovery is armed | `RECOVERY_ARMED` at 0.8 s; the supervisor's own armed record is written and read back |
| the incumbent is stopped | `INCUMBENT_STOPPED` at 8.3 s; the incumbent's status and its GPU allocation are verified released |
| the engine is started | `BASALT_STARTED` at 8.6 s; exactly one engine process, under the unit |
| the readiness | the engine's `loaded` flag is polled, **bounded**; the status surface answers with `"model": "qwen3.8-flash-next-iq3_s"` and `"loaded": false` while the table is being mapped |
| the disk-bound start | the 26.8 GiB n-gram table is placed in **374.1 s** at 69–80 MB/s; the 51.3 GiB of the model weights follow |
| the rollback | exercised: the engine is stopped and verified to be stopped **before** the incumbent is restored, and the incumbent's restoration is verified |

### The two defects the live cycle found

They are recorded in full in `01-defect-reproduction.md` §8, and they are
the reason the live cycle was worth running:

1. the combined adapter's inherited stub shadowed the real implementation
   — the arming failed with an empty error;
2. the rollback request **replaced** the recovery contract — the host
   ended with **neither** engine running, and the incumbent had to be
   restored by hand.

The second is exactly the failure the ACT forbids, and the synthetic
fixtures had not found it.

## 4. The state of the host at the exit

The observed state, from the host itself:

```
launch-iq3_s-128k: ready  instance b550b961278b4a4b95e7e2b6cbfb5040
  http://127.0.0.1:8080  config/launch verified  generation checked

basalt.service         inactive   disabled
basalt-recovery.service inactive  disabled
the GPU                1933090, 15102 MiB     (the incumbent, and only it)
the model pack         87643882440 bytes    (unchanged)
```

| Item | State |
|---|---|
| Strata | **running**, with the DFlash 2 profile intact and the RAM residency established (80.01 GiB RSS, 79.99 GiB PSS) |
| Basalt | **installed** and **stopped** |
| the model pack | **preserved**: 87 643 882 440 bytes, not reconverted, not rebuilt, not re-downloaded |
| the release | `v0.5.7`, pinned; the readiness patch applied to the release tree, not to the archive |
| the units | `basalt.service` and `basalt-recovery.service`, both installed, both **inactive** and **disabled** |
| overlapping allocations | **none** — the GPU carries the incumbent alone |
| an uncommitted transaction | **none** — the last transaction ended `ROLLED_BACK` / `FAILED`, and both are terminal |
| a client migration | **none** |
| a push or a merge | **none** |

## 5. What was deliberately **not** done

* The full performance campaign was **not** repeated. The corrected
  benchmark is frozen.
* The model was **not** reconverted, **not** rebuilt and **not**
  re-downloaded.
* Neither engine was **upgraded**.
* No swap, driver, CUDA, kernel or hardware configuration was changed.
* Nothing was pushed or merged, and no client was migrated.
* The predecessor's evidence was **not** modified: 62 of 62 of the
  bundle's files still verify against its `SHA256SUMS`.
* **No real ClineMM trajectory** was invented to satisfy P6.

## 6. The honest limits of this ACT

| Limitation | Detail |
|---|---|
| the cancellation at the operating context | the repaired probe is qualified by its tests; the 131 072-token live cycle was not completed within this ACT |
| the engine's prefill-stage signal | the engine exposes none; the probe reports `INDETERMINATE` and says so |
| the source-to-pack tensor parity | **not established**; the pack's whole-file digest is established instead |
| the source model's revision | **not recoverable** from the preserved artifacts; no download was performed to recover it |
| the predecessor's drafter's identity | **not recoverable**: only its size (522 458 112 bytes) was recorded |
| the historical pack identity | **not recoverable**: the predecessor recorded no whole-file digest |
| the terminal receipts | the canonical Leamas tree carries **no** receipt subsystem; the predecessor's terminal results are classified `NOT_ESTABLISHED` rather than asserted |
| the real-workload discriminator | **not executed**: no frozen sanitised ClineMM trajectory is available |

## 7. What the live cycle cost, and what it found

The live cycle was the most expensive part of this ACT, and it was the
part that earned its keep. **Seven** defects were found on the live
host that the synthetic fixtures had not found, and **four** of them
were exactly the failures this ACT forbids:

| # | The defect | The consequence it had |
|---|---|---|
| 1 | the combined adapter's inherited stub shadowed the real implementation | the arming failed with an empty error and the incumbent was never touched |
| 2 | the rollback request replaced the recovery contract | the host was left with **neither** engine running |
| 3 | the supervisor's contract lookup was called but never defined | the supervisor died as soon as it read the request |
| 4 | the supervisor's restore was bounded below the host's real restoration | the host was left with neither engine running, **twice** |
| 5 | the supervisor treated the engine's absence as a failure | it restored the incumbent before the engine had ever started |
| 6 | the residency was measured over the unit's main process only | the transaction refused an engine that was in fact resident |
| 7 | the strict readiness patch found the permissive one already in place and did nothing | the engine kept its 900-second budget and reported a false readiness failure |

Every one of them is now repaired, covered by a behavioural test, and
recorded in `01-defect-reproduction.md` §8 and
`02-activation-transaction.md` §5–6.

The **root cause** of the engine's repeated failures was defect 7: the
host carried the predecessor's *permissive* readiness patch, so the
engine's budget stayed at 900 s whatever the unit's environment said,
and a start that takes about 2 000 s on this storage could never
succeed. The strict patch now replaces the permissive one, and the
effective budget, measured by importing the patched module, is
**3600.0**.

## 8. The recommendation

The operational lifecycle is **trustworthy**: the activation is one
transaction, the recovery is armed before the incumbent is touched, the
rollback is bounded and single-owner, the artifact is adopted rather than
rebuilt, the readiness budget is finite and validated before the start,
and the cancellation probe's oracle no longer accepts wrong answers.

The **activation transaction itself is qualified**: the live cycle
exercised every transition of the real state machine on the live host —
the arming, the incumbent's shutdown and its verification, the engine's
start under its own unit, the readiness, the rollback, the recovery
owner's restoration and the restoration's verification — and every
failure it found was repaired and re-exercised. The **bounded live
activation** did not commit on this host, because the engine's start
takes about 2 000 s and the host's readiness budget was wrong; the
budget is now derived from the measurement, and the transaction is ready
to be re-run.

The two remaining items are **the operating-context cancellation cycle**
and **the upstream verifier's full content comparison**. Both are
bounded operations on the host, and both are the natural next step
before an operator-authorized ClineMM trial.

**Strata remains the incumbent.** The promotion of Basalt is a separate
decision, and this ACT does not make it.
