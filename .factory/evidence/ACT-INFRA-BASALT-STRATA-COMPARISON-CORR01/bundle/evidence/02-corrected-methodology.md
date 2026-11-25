# 02 — The repaired benchmark methodology

## 1. The three workload modes

The predecessor had one implicit mode with a boolean `cold_prefix` flag.
The corrected suite declares an explicit mode per case, and the three are
mutually exclusive.

| Mode | What it measures | The marker | A cache hit is |
|---|---|---|---|
| `COLD_PREFILL` | a prefill with no material prefix reuse | at the **beginning** of the first user message, frozen | **a failure** |
| `WARM_EXACT_REUSE` | the replay of an identical prompt | none | the expected result |
| `INCREMENTAL_PREFILL` | a conversation that grows by one turn | at the beginning of the **new** turn | the expected result |

## 2. The frozen marker

The marker is **derived**, not random:

```python
def marker_for(case, kind, index):
    seed = case.get("marker_seed", case["name"])
    return "%s-%s-%d-%s" % (seed, kind, index, case.get("marker_nonce", "0"))
```

Two consequences matter:

* the same case, the same kind and the same index produce the **same**
  marker on every host and for every engine, so the two engines receive
  **byte-identical** prompts and the comparison is fair;
* a marker cannot silently become a fixed prefix between runs, because it
  is a function of the repetition's index.

The marker values are **frozen in the suite file**, whose SHA-256 is
`5449af4792c8a08d3cac53cf8a5476001ca0260e1d92fe4579fd5c38b31af67c`, and
that digest is recorded in every result file.

## 3. The prompt-level measurement

The harness renders the prompt it is **about to send** — through the same
`promptlib` module that the suite generator used — and measures the
**token-level** common prefix of the repetitions:

```python
def common_prefix_tokens(tokenizer, left, right):
    a = tokenizer.encode(left, parse_special=True)
    b = tokenizer.encode(right, parse_special=True)
    ...
```

The comparison is token by token, not byte by byte: a byte comparison
would call two different tokenisations of the same text different.

Measured on the live host, the repetitions of every cold cell share
**11–14 tokens** — the chat template's own fixed prefix, which is
disclosed as `DISCLOSED_TEMPLATE_PREFIX_TOKENS = 64`.

## 4. The cold-prefix contract

A cold cell is **rejected** when any of three independent checks fails:

| Check | Rule |
|---|---|
| the prompt | the shared prefix must not exceed the disclosed fixed prefix plus 2 % of the prompt |
| the engine's cache counter | the cached share must not be material |
| the engine's prefill count | the engine must report reading the whole prompt |

The third check has an important consequence: **an engine that reports no
cache counter cannot pass the second check at all.** An unknown counter is
not a zero.

## 5. The fail-closed measurement contract

Every one of the predecessor's fail-open behaviours is now a hard failure.
The states the harness can report:

| State | Meaning |
|---|---|
| `ok` | the stream terminated, carried a legitimate finish reason, reported usable usage, and left no tool call incomplete |
| `http_error` | the engine answered with an error status |
| `premature_eof` | the stream ended without its terminal marker |
| `malformed_stream` | an SSE event could not be decoded |
| `missing_finish_reason` | no finish reason was reported |
| `invalid_finish_reason` | the finish reason is not one the protocol defines |
| `missing_usage` | the usage counters are absent or incomplete |
| `incomplete_tool_calls` | a tool call never received its terminating arguments |
| `deadline_exceeded` | the request exceeded its overall deadline |
| `render_error` | the prompt could not be rendered |

The specific repairs:

| Defect | Repair |
|---|---|
| malformed SSE silently ignored | it becomes an event with an error, and the terminal state is `malformed_stream` |
| premature EOF counted as `ok` | the terminal marker is required |
| the finish reason not recorded | it is recorded and validated |
| missing usage accepted | it invalidates the measurement |
| a failed warm-up discarded | it fails the run |
| the exit status independent of failures | the gate is computed and a failure returns a non-zero exit |
| the hash did not cover the sent request | `request_sha256` covers the **transmitted body**, and the frozen case's own hash is kept beside it |
| tool-call deltas collected without reconstruction | the calls are rebuilt **by their stream index**, and an incomplete call fails the measurement |
| millisecond fields named with `_s` | they are named `_ms` |
| engine-derived rates named `client_*` | they are named `engine_*_recomputed`, and the engine's own values are kept verbatim |

## 6. The legitimate use of the whole output budget

A reply that ends because the output budget was spent is **not** a
truncation:

```python
def budget_exhausted(record):
    if record.get("finish_reason") != "length":
        return False
    ...
    return completion >= budget
```

It is recorded separately, so that a decode cell whose answer is cut short
by `max_tokens` is not silently treated as a complete measurement of the
requested length. The `DECODE_CODE` and `DECODE_AGENTIC` cells show
`finish_reason: length` on some repetitions, and they are classified as
sustained because they still generated more than 512 tokens.

## 7. The tool-call reconstruction, observed

On the live host, the corrected harness reconstructed **one** complete
tool call on each engine, from 9 chunks, with valid JSON arguments:

```json
{"arguments": "{\"city\":\"Lisbon\"}", "chunks": 9, "id": "call_e0d82a…",
 "index": 0, "name": "get_weather", "type": "function"}
```

The predecessor would have recorded 9 separate partial calls, each with a
fragment of the arguments.

## 8. The negative fixtures

`ansible/tests/test_basalt_harness_corr01.py` holds **20** fixtures, one
for each failure mode above, each driving the real code path with a
synthetic transport:

```
Ran 80 tests in 0.050s

OK
```

(The 80 are the 20 new fixtures, the 25 corrective role and guard tests
and the predecessor's 35 role tests, updated for the new disposition
logic.)
