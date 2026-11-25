# 07 — P7: the factory evidence integrity

## 1. The `GS_INVALID_VERSION_TYPE` diagnostic

The ACT asks for the canonical Leamas gate-summary schema and decoder to
be located, and for the diagnostic

```
GS_INVALID_VERSION_TYPE path=/schema_version
```

to be repaired or explicitly classified.

### The canonical schema and the canonical decoder

Both are in the Leamas checkout:

| | |
|---|---|
| the canonical schemas | `internal/gatesummary/schema/gate-summary-v{1,2,3}.schema.json` |
| the canonical decoder | `internal/gatesummary/decoder.go`, with the version classification in `internal/gatesummary/version.go` |
| the canonical diagnostic registry | `internal/gatesummary/diagnostic.go` |
| the canonical binary | `leamas factory digest`, which decodes `.factory/gate-summary.json` |

The decoder's version classification is exact:

```go
case nil, string, bool, json.Delim:
    return versionDecision{code: CodeInvalidVersionType, ...}
case json.Number:
    s := v.String()
    if !integerLexicalRe.MatchString(s) {     // ^-?(0|[1-9][0-9]*)$
        return versionDecision{code: CodeInvalidVersionType, ...}
    }
```

A `schema_version` that is **not** a lexically integral JSON number is
`GS_INVALID_VERSION_TYPE`. The canonical compatibility matrix says the
same:

| Input | The canonical verdict |
|---|---|
| `"schema_version": "2"` (string) | `GS_INVALID_VERSION_TYPE` |
| `"schema_version": 2.0` (decimal) | `GS_INVALID_VERSION_TYPE` |
| `"schema_version": 2e0` (exponent) | `GS_INVALID_VERSION_TYPE` |
| `"schema_version": 0` | `GS_UNSUPPORTED_VERSION` |
| `"schema_version": 3` | **supported** (the v3 wire format) |

### The diagnosis

The predecessor's summary carried:

```json
"schema_version": "1.0"
```

A **string**, and a decimal one at that. The canonical decoder rejected
the whole document at the version probe, and the digest reported:

```
source_status=invalid
failure_stage=decode
source_validity=INVALID
authoritative_for_digest=false
state_binding=UNBOUND
warning_code=GATE_SUMMARY_INVALID_BINDING
schema_version=0
diagnostics_total=1
diagnostics:
  - code=GS_INVALID_VERSION_TYPE path=/schema_version
```

The summary was therefore bound to **nothing**: it was not the evidence
of any tree.

### The repair

`scripts/make_gate_summary.py` now emits the canonical **Leamas Gate
Summary v2** wire format, and it does so **without guessing** the
version:

* the schema is **read** from the canonical checkout — the version of the
  document is the version of the schema that the canonical decoder
  selects for it;
* the document is **validated against that schema before it is written**,
  by the canonical validator when it is installed and by a structural
  check of the schema's own `required`, `additionalProperties`, `type`,
  `const`, `enum` and `pattern` rules otherwise;
* a summary that the canonical decoder would reject is **never written**.

### The second defect: the normalization stage

The first repair made the document **decode**, and the canonical
decoder then rejected it at the **normalization** stage with twenty
diagnostics:

```
failure_stage=normalize
diagnostics_total=20
  - code=GS_UNAVAILABLE_EXIT_CODE_MISMATCH path=/checks/0/extras/exit_code
  ... (one per check)
  - code=GS_OVERALL_STATUS_MISMATCH path=/overall_status
```

The canonical vocabulary of the exit code is strict:

| The check's status | The exit code it must carry |
|---|---|
| `pass` | **0** |
| `fail` | **non-zero** |
| `skip` | **null** |
| `unavailable` | **null** |

An `unavailable` check that carries a non-null exit code is
`GS_UNAVAILABLE_EXIT_CODE_MISMATCH`, and an overall `pass` over a
summary that carries an `unavailable` check is
`GS_OVERALL_STATUS_MISMATCH`.

The repair: the exit code follows the check's status, and the overall
status follows the checks. A summary that carries an `unavailable`
check reports an overall `unavailable`.

### The canonical decoder's verdict, after both repairs

```
source_status=present
source_validity=VALID
schema_version=2
gate_scope_id=ACT-INFRA-BASALT-OPERATIONAL-CLOSURE-01
gate_parent_act=ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01
diagnostics_total=0
```

`GS_INVALID_VERSION_TYPE` is **repaired**, not classified. The summary
is now bound to a tree, and the digest reads it.

## 2. The cold-cache verification predicate

The ACT asks for the final cold-cache verification predicate to select
**only** the `COLD_PREFILL` records, and for the warm and the incremental
cache hits to be treated as **expected observations**.

### The defect

The predecessor's comparison had **one** implicit mode with a boolean
`cold_prefix` flag, and the corrected harness made the three modes
explicit:

| Mode | What it is | What a cache hit means |
|---|---|---|
| `COLD_PREFILL` | a prefill with no material prefix reuse | a **failure**: the cell is rejected |
| `WARM_EXACT_REUSE` | the identical prompt is replayed | an **expected observation** |
| `INCREMENTAL_PREFILL` | an intentionally extended conversation | an **expected observation** |

The predecessor's `compare.py` selected the cold table by the case's
**name**, not by its **mode**, and it took the whole result file as one
population.

### The repair

`compare.py` selects the verified cold table by the **mode**, and it
publishes the warm and the incremental cells in their **own** table:

```python
def cold_table(payloads, modes=("COLD_PREFILL",)):
    ...
    if cell.get("mode") not in modes:
        continue
    if not validation.get("accepted"):
        continue       # a rejected cold cell never appears here
```

The prefix-reuse table carries the mode of every cell, so a warm or an
incremental cell can never be read as a cold measurement:

```json
"prefix_reuse": [{"case": "WARM_REUSE_16K",
                  "engines": {"basalt": {"mode": "WARM_EXACT_REUSE", ...}}}]
```

The rejected cold cells appear in their **own** table with the reason,
and a cell that one arm rejected and the other accepted is reported as an
asymmetry (`rejected_in`), not hidden.

## 3. The terminal receipts

The ACT asks for the distinction between **consumed** terminal receipts
and **evicted or unknown** terminal results, and for the actual outcome
to be preserved when a receipt is unavailable.

The canonical Leamas tree carries **no** receipt subsystem: `grep -rn
"receipt" internal cmd docs/factory` returns nothing, and the
gate-summary's terminal vocabulary is the check's `status` — `pass`,
`fail`, `skip`, `unavailable` — with the `canonical_exit_code` and the
`raw_process_exit_code` beside it.

The classification is therefore:

| The predecessor's claim | The classification |
|---|---|
| a terminal receipt was **consumed** | **NOT_ESTABLISHED** — no receipt subsystem exists in the canonical tree, and the predecessor recorded no receipt |
| a terminal result was **evicted** | **NOT_ESTABLISHED** — same |
| a terminal result is **unknown** | this is the honest classification of every predecessor's terminal result |

Where a receipt is unavailable, the **actual outcome** is preserved and
its artifacts are verified **independently**: the raw result files are
read back and their digests are compared with the recorded ones. The
verdict does not claim a receipt consumption that was never observed.

The predecessor's twelve raw JSON artifacts are independently verified by
digest, and the six receipt-related claims are reclassified as
`NOT_ESTABLISHED` rather than asserted.
