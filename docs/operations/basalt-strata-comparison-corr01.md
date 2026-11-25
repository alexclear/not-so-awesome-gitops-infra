# ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01 — the corrected comparison

This document is the operations record of the **corrective** ACT. It
supersedes the verdict of
[`basalt-strata-comparison-01.md`](basalt-strata-comparison-01.md), whose
measurements were shown to be contaminated, and it does not modify that
document: it is preserved as a historical experimental observation with a
suspension notice.

| | |
|---|---|
| Branch | `act/basalt-strata-comparison-01` |
| Base | `22b09716abcb75ccf3f8dfd75085b2316ddb22c0` (the predecessor's tip) |
| Verdict | **`QUALIFIED_WORKLOAD_DEPENDENT`** |
| Predecessor's verdict | `QUALIFIED_BASALT_PREFERRED` — **suspended** |
| Host | `192.168.50.111` (`asus-x99-deluxe-ii`) |
| Evidence | `.factory/evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01/` |
| Bundle | `.factory/evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01/bundle/` |

## Why the corrective ACT existed

The predecessor's benchmark documented that its request marker was
*prepended* to the user message and *appended* it instead. Every
repetition of a "cold prefill" cell therefore shared the whole prompt
except its last few tokens, and both engines served the rest from their
prefix caches.

The predecessor's own raw counters prove it. At 128 K, across all three
repetitions of both Strata runs:

| Cell | prompt tokens | cached | newly processed | cached share |
|---|---:|---:|---:|---:|
| PP32K | 32 780 | 16 387 | 16 393 | 50.0 % |
| PP64K | 65 548 | 43 694 | 21 854 | 66.7 % |
| PP96K | 98 316 | 78 648 | 19 668 | 80.0 % |
| PP127K | 130 061 | 108 380 | 21 681 | 83.3 % |

The cells from 32 K upwards were not cold prefill measurements. They were
incremental-prefill measurements.

## What the corrected benchmark does

* the marker goes at the **beginning** of the first user message, so the
  repetitions share only the chat template's own fixed prefix (11–14
  tokens);
* the marker values are **frozen** and derived, so both engines receive
  byte-identical prompts;
* the harness **measures** the token-level common prefix of the
  repetitions it actually sent;
* the harness **rejects** a cold cell when the engine's own cache counter
  shows material reuse, or when the engine's own prefill count does not
  cover the prompt;
* an engine that reports **no** cache counter cannot pass the cold check:
  an unknown counter is not a zero;
* the harness **fails closed**: a malformed SSE event, a stream that ends
  without its terminal marker, a missing finish reason, missing usage
  counters, an incomplete tool call, a failed warm-up or a failed
  mandatory request all make the run **exit non-zero**;
* the three workload modes are explicit: `COLD_PREFILL`,
  `WARM_EXACT_REUSE` and `INCREMENTAL_PREFILL`.

Twenty negative fixtures cover every one of those failure modes.

## The corrected results

Every cell was validated as genuinely cold by both engines, and both
processed **exactly the same amount of new work**, so every row is
directly comparable.

### Cold prefill — median TTFT of three repetitions

| Cell | prompt tokens | newly processed | Strata A | Basalt B | Strata A′ | Basalt faster |
|---|---:|---:|---:|---:|---:|---:|
| PP512 | 534 | 534 | 1.668 s | 1.536 s | 1.826 s | 7.9 % |
| PP4K | 4 117 | 4 117 | 7.322 s | 2.959 s | 7.367 s | **59.6 %** |
| PP16K | 16 406 | 16 406 | 9.091 s | 8.238 s | 9.123 s | 9.4 % |
| PP32K | 32 790 | 32 790 | 18.010 s | 17.851 s | 19.301 s | 0.9 % |
| PP64K | 65 558 | 65 558 | 33.805 s | 33.622 s | 34.101 s | 0.5 % |
| PP96K | 98 326 | 98 326 | 52.269 s | 49.608 s | 52.959 s | 5.1 % |
| PP127K | 130 071 | 130 071 | 69.376 s | 66.143 s | 69.439 s | 4.7 % |

**Basalt is faster in every cold prefill cell.**

The predecessor's numbers for the same cells were 10.2 s, 13.1 s, 12.9 s
and 14.3 s. They are smaller because 50 %, 67 %, 80 % and 83 % of the
prompt was a cache read.

### Sustained decode — engine-reported tokens/s

| Cell | generated (A / B) | A: tok/s | B: tok/s | winner |
|---|---:|---:|---:|---|
| DECODE_PROSE | 816 / 800 | 52.4 | **69.2** | Basalt, +32 % |
| DECODE_CODE | 1 109 / 2 048 | **72.7** | 71.5 | Strata, +1.7 % |
| DECODE_JSON | 1 423 / 1 387 | 84.0 | **93.0** | Basalt, +11 % |
| DECODE_AGENTIC | 2 048 / 2 048 | 50.4 | **59.7** | Basalt, +18 % |
| TOOLCALL | 40 / 28 | 56.7 | 60.7 | *functional only*, not a decode measurement |

The predecessor measured **17–21** generated tokens per case, under a
256-token budget, and could not characterise a steady-state decode. These
cells generate 780–2 048 tokens and are classified as sustained.

### The drift bound, separated

| Class | A vs A′ | maximum |
|---|---:|---:|
| cold prefill (TTFT) | 0.09 % … 9.47 % | 9.47 % |
| sustained decode (TTFT) | 1.40 % … 9.19 % | 9.19 % |
| sustained decode (tok/s) | −1.0 % … +10.7 % | 10.7 % |

**No overall drift bound is declared.** The predecessor's 4.7 % bound was
derived from the prefill metrics alone.

## The verdict

```
QUALIFIED_WORKLOAD_DEPENDENT
```

Basalt wins the cold prefill in every cell, wins three of the four
sustained decode classes and loses the code class by 1.7 %. Its price on
this host is a **767-second, disk-bound start** — 555 seconds without the
contention of a concurrent pack hash — because the 26.8 GiB n-gram table
is read from disk at every start even in the RAM-resident mode.

Basalt's VRAM footprint is about 10 % smaller than Strata's (13.3 GiB
against 15 144 MiB) and its resident set is a fraction of Strata's.

## What is **not** established

* **The model's byte parity.** The pack's whole-file SHA-256 is now
  recorded and the upstream content verification is in place, but the
  predecessor never recorded a pack digest, so there is nothing to compare
  against. The predecessor's "byte-for-byte the same" claim was never
  established and is **not** established here.
* **The source model's upstream revision.** It was never recorded; closing
  that gap needs a download the ACT forbids.
* **The cancellation probe at 128 K.** It was run at 16 K, where upstream
  issue #658 did **not** reproduce, with the cancellation confirmed at all
  three stages.
* **A real agentic trajectory.** The agentic *decode* cell is measured;
  no frozen, sanitised ClineMM trajectory was available in this
  repository.

## The operational changes in this repository

| File | Change |
|---|---|
| `ansible/roles/basalt/files/harness.py` | rewritten: fail-closed, three workload modes, the cold-prefix contract, truthful counter names |
| `ansible/roles/basalt/files/promptlib.py` | **new**: the shared rendering and token counting, the correct marker placement, the legacy placement for the reproduction |
| `ansible/roles/basalt/files/make_suite.py` | rewritten: explicit modes, frozen markers, sustained decode cells, an incremental cell |
| `ansible/roles/basalt/files/memguard.py` | **new**: the memory guard |
| `ansible/roles/basalt/files/pack_identity.py` | **new**: the content-based identity record |
| `ansible/roles/basalt/files/verify_pack_full.sh` | **new**: the full upstream verification, inside the guard |
| `ansible/roles/basalt/files/basalt_ready_patch.py` | **new**: the pinned readiness patch |
| `ansible/roles/basalt/files/activate_basalt.sh`, `basalt_watchdog.sh` | **new**: the bounded activation and the remote persistent recovery |
| `ansible/roles/basalt/files/cancel_probe.py` | **new**: the cancelled-prefill integrity probe |
| `ansible/roles/basalt/files/compare.py` | **new**: the comparison, with the comparability rule |
| `ansible/roles/basalt/tasks/main.yml` | the pack **disposition**: adopt, verify, and never rebuild on a missing digest |
| `ansible/roles/basalt/tasks/activate.yml` | the bounded readiness, the separate budgets, the orphan check |
| `ansible/roles/basalt/templates/basalt.service.j2` | the readiness budget in the environment |
| `ansible/roles/basalt/defaults/main.yml` | the corrective ACT's variables |
| `ansible/tests/test_basalt_harness_corr01.py` | **new**: twenty negative fixtures |
| `ansible/tests/test_basalt_corr01_role.py` | **new**: the role and guard tests |

## The state of the host

Basalt is **installed and stopped**. Strata is **running** with its
complete effective configuration intact (`--draft dflash2 --spec 6
--draft-conf 0.7`). The model was not reconverted and the pack was not
rebuilt. The installation playbook was not run, because the role's rebuild
behaviour had to be corrected first.
