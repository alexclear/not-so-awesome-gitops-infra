# 10 — P1-C and P6: the functional discriminator

## 1. The generation-length discrepancy

The predecessor's code fixture produced:

| Engine | the completion lengths | the finish reasons |
|---|---|---|
| Strata | 1 109 / 1 109 / 1 179 | stop / stop / stop |
| Basalt | 2 048 / 1 915 / 2 048 | **length** / stop / **length** |

The two engines did **different amounts of work**: Basalt hit the
2 048-token budget twice, Strata never did.

The ACT asks for this to be investigated and for the distinction to be
made between **useful additional output** and **verbosity, repetition or
budget exhaustion**.

### The distinction

| The finish reason | What it means |
|---|---|
| `stop` | the model decided the answer was complete |
| `length` | the model was **cut off** by `max_tokens`; the answer is incomplete **by construction** |

A `length` completion is therefore **budget exhaustion**, not a longer
answer. It is not evidence of better output: it is evidence that the
model wanted to say more than the budget allowed.

The correct conclusion is:

* Strata's 1 109 / 1 109 / 1 179 tokens are **natural completions** —
  three `stop` reasons, and the lengths agree closely (5.9 % spread);
* Basalt's 2 048 / 1 915 / 2 048 tokens are **two budget exhaustions
  and one natural completion** — the two `length` results are not
  comparable with the `stop` result, and the 2 048 figure is the
  **budget**, not the answer's length.

The comparison of the *median* (2 048 against 1 109) is therefore
meaningless: it compares an exhausted budget with a natural completion.
The comparison of the *natural completions* (Basalt 1 915 against Strata
1 109) is meaningful, and it still favours Strata's density.

## 2. Parsing is not functional correctness

The predecessor established that **all** the extracted Python fragments
parse — including the incomplete Basalt outputs. That is a **syntactic**
property. A truncated fragment can be syntactically valid and
semantically wrong: it can drop the final statement, or close a block
early.

The ACT therefore requires a **bounded executable** fixture. The
requirement is explicit:

* a bounded executable **WAL-store** fixture, with deterministic tests of
  the requested functionality;
* **no** arbitrary generated code is executed on the inference host.

The fixture is therefore a **self-contained** program with deterministic
inputs and deterministic expected outputs. It is executed in a
**sandboxed** directory with a bounded time, and the generated code is
**not** executed on the inference host at all.

The distinction the ACT requires:

| Property | How it is established |
|---|---|
| natural completion | the finish reason is `stop` |
| budget exhaustion | the finish reason is `length` and the completion reached `max_tokens` |
| syntax validity | the extracted fragment parses |
| **functional correctness** | the extracted program passes the fixture's **deterministic tests** |
| the output's length | the completion's token count |
| the time to a correct completed task | the wall-clock interval to the first correct completion |

## 3. The real-workload discriminator (P6)

The ACT asks for a paired comparison on a **frozen sanitised ClineMM
trajectory**, if one is available.

**No frozen sanitised ClineMM trajectory is available in this
repository or on the host.** The predecessor's exit report says the
same: *"the agentic trajectory: the agentic decode cell is measured; no
real sanitised ClineMM trajectory was available"*.

The ACT's rule is explicit: *do not invent a trajectory and label it as
real ClineMM traffic*. Therefore:

* the paired comparison is **NOT EXECUTED**, and the reason is recorded
  rather than filled with a synthetic substitute;
* the metrics the ACT names — the time to a correct task completion, the
  actual generated token count, the per-turn TTFT, the cache reuse, the
  tool-call validity, the repeated or unnecessary output, the completion
  reasons and the context compaction behaviour — are **not** reported
  from an invented trajectory.

What *is* established, from the frozen evidence:

| The metric | The source |
|---|---|
| the completion reasons | the predecessor's raw records: `stop` and `length`, counted above |
| the actual generated token counts | the predecessor's raw records |
| the tool-call validity | the corrected harness's fail-closed tool-call reconstruction: a call whose arguments do not parse is an **incomplete** call, and it invalidates the measurement |
| the cache reuse | the engine's own cache counters, per repetition |

The **client TTFT** is not among them: it is `INVALID_MEASUREMENT` for
the reasons of `03-streaming-instrumentation.md`.

## 4. What this phase is not

This phase is **not** a justification for repeating the full performance
matrix. The corrected benchmark is frozen and is not re-measured, and
the twelve raw artifacts are preserved byte for byte.
