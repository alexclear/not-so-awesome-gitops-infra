# 04 — P0-B: the cancellation experiment and its oracle

## 1. The defect

The independent review executed the predecessor's **actual** fact oracle
against eight deliberately wrong answers. It returned **8/8 coverage**.

Every finding below was confirmed against the actual program:

| Finding | The repair |
|---|---|
| no separately established initial cached context | `context_establishment` — the initial context is established **and validated** before any cancellation |
| no genuinely modified or extended request | `build_extension()` — the cancelled request is the established context **plus** new material |
| the same body cancelled and resubmitted | the cancelled body and the resubmitted body are **different** bodies |
| a successful `response.close()` counted as an executed cancellation | the outcome distinguishes `completed` from `cancelled`; a request that completed before the cancel is `NOT_EXECUTED` |
| all three raw stages reported `reached_terminal=true` | the stages that complete before the cancel are `NOT_EXECUTED` |
| the 2 s and 5 s stages carry full generation counters | a stage whose request generated is not a prefill cancellation |
| those requests process only seven new tokens | the extension is a real extension, and the stage is judged on the prefill, not on the generation |
| no fresh-process control | `run_control()` — the control runs in a **fresh process**, so the engine's cache cannot hide a corrupted context |
| the fact oracle accepts the first 24 characters of the description | the oracle is a **structured fact/value** oracle: the value is required, and the description alone never covers a fact |
| zero executed stages can produce a non-corruption verdict | zero executed stages produce `NOT_QUALIFIED_NO_EXECUTED_STAGE` |
| the program returns zero regardless of its verdict | the program returns **1** whenever it does not qualify |

## 2. The oracle

`cancel_probe.check_answer()` requires, for every fact:

* the fact's **value** is present, as a whole token sequence;
* **no stale value** of that fact is present.

A value that is only present as a *fragment* of a different value is not
present: `"the marn"` inside `"the marn ii"` is not the value, and
`"ilse marchetti"` inside `"ilse marchetti-ross"` is not the value.

The measurements, with the **actual** oracle:

| Answer | Coverage | Exact |
|---|---:|---|
| the eight correct values | 1.0 | yes |
| the eight deliberately wrong values | **0.0** | no |
| the eight descriptions, with no values | 0.0 | no |
| the empty answer | 0.0 | no |
| the correct values plus one stale value | 1.0 | **no** — the stale value is reported |

The predecessor's oracle scored the eight wrong answers at 8/8. The
repaired oracle scores them at 0/8.

## 3. The stages

Each stage reports one of three outcomes:

| Outcome | When |
|---|---|
| `EXECUTED` | the server produced an event of the extended request, the request had **not** completed, and there is server-side evidence |
| `NOT_EXECUTED` | the server produced no event, or the request completed before the cancel |
| `INDETERMINATE` | the cancellation happened but the API exposes **no** authoritative server-side signal |

A client closing its socket is **not** sufficient proof of a cancellation
during the prefill. The probe says so explicitly and reports
`INDETERMINATE` when the server-side evidence is unavailable. The
limitation is recorded in the report's own `limitations` field:

> the engine exposes no authoritative prefill-stage signal; the probe
> infers the prefill from the first streamed event and reports
> INDETERMINATE when the server-side evidence is unavailable

## 4. The verdict

| Condition | The verdict |
|---|---|
| any stage shows a corrupted answer | `HALT_CACHE_CORRECTNESS_REGRESSION` |
| zero executed stages | `NOT_QUALIFIED_NO_EXECUTED_STAGE` |
| the cold control failed or was incomplete | `NOT_QUALIFIED_CONTROL_FAILED` |
| the initial context was not established and validated | `NOT_QUALIFIED_CONTEXT_NOT_ESTABLISHED` |
| otherwise | `QUALIFIED_NO_REPRODUCED_CORRUPTION` |

**Any** of the first four prevents the qualification. The program exits
non-zero in every one of them.

## 5. The adversarial tests

`ansible/tests/test_basalt_closure_cancellation.py` (18 tests) covers
the wrong values, the correct descriptions with the wrong values, the
empty facts, the stale values, the request that completed before the
cancel, the zero executed stages and the incomplete resubmission.

## 6. The reclassification

The predecessor's cancellation qualification is
**`CANCELLATION_QUALIFICATION_INVALID`**: the probe did not implement
its described experiment, and its oracle accepted wrong answers.

The upstream issue #658 is **not** assumed to affect the pinned release.
It is probed against the pinned release, and a negative result is a
negative result.
