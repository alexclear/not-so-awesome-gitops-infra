# 09 — The corrected results

Every figure below comes from the **corrected** harness, on the **frozen**
suite `suite.json` (SHA-256 `5449af4792c8a08d3cac53cf8a5476001ca0260e1d92fe4579fd5c38b31af67c`),
at concurrency 1, with one verified warm-up and three measured repetitions
per cell.

The three runs:

| Label | Engine | Profile |
|---|---|---|
| `STRATA_OPERATIONAL` | Strata, DFlash 2 | `--draft dflash2 --spec 6 --draft-conf 0.7` |
| `BASALT_OPERATIONAL` | Basalt v0.5.7 | MTP, RAM-resident (`ple-io: ram`) |
| `STRATA_RESTORED` | Strata, DFlash 2, after the restoration | the same profile, re-measured |

All three runs passed the corrected gate with **zero failures**, and
**zero** cold cells were rejected.

## 1. Verified cold prefill

Every cell was validated by the harness: the token-level common prefix of
the repetitions was 11–14 tokens (the chat template's own fixed prefix),
the engine's cache counter was **0**, and the engine's own prefill count
covered the whole prompt.

**Both engines processed exactly the same amount of new work in every
cell**, so every row is directly comparable.

| Cell | Prompt tokens | Newly processed (A / B / A′) | Cached | TTFT A (s) | TTFT B (s) | TTFT A′ (s) | Basalt faster |
|---|---:|---|---:|---:|---:|---:|---:|
| PP512 | 534 | 534 / 534 / 534 | 0 | 1.668 | 1.536 | 1.826 | 7.9 % |
| PP4K | 4 117 | 4 117 / 4 117 / 4 117 | 0 | 7.322 | 2.959 | 7.367 | **59.6 %** |
| PP16K | 16 406 | 16 406 / 16 406 / 16 406 | 0 | 9.091 | 8.238 | 9.123 | 9.4 % |
| PP32K | 32 790 | 32 790 / 32 790 / 32 790 | 0 | 18.010 | 17.851 | 19.301 | 0.9 % |
| PP64K | 65 558 | 65 558 / 65 558 / 65 558 | 0 | 33.805 | 33.622 | 34.101 | 0.5 % |
| PP96K | 98 326 | 98 326 / 98 326 / 98 326 | 0 | 52.269 | 49.608 | 52.959 | 5.1 % |
| PP127K | 130 071 | 130 071 / 130 071 / 130 071 | 0 | 69.376 | 66.143 | 69.439 | 4.7 % |

**Basalt is faster in every cold prefill cell**, by 0.5 % at 64 K and
4.7 % at 128 K. The one large margin, PP4K, is a low-context effect
(3.0 s against 7.3 s) where Strata's fixed overhead dominates.

### 1.1 The predecessor's numbers, side by side

This is the core of the corrective ACT. The predecessor's cells were
**not** cold prefill; they were incremental prefill.

| Cell | predecessor's TTFT | corrected TTFT | ratio | predecessor's cached share |
|---|---:|---:|---:|---:|
| PP32K | 10.236 | 18.010 | 1.76× | 50.0 % |
| PP64K | 13.140 | 33.805 | 2.57× | 66.7 % |
| PP96K | 12.896 | 52.269 | 4.05× | 80.0 % |
| PP127K | 14.282 | 69.376 | 4.86× | 83.3 % |

The predecessor's TTFT **collapsed** as the context grew, because almost
nothing was actually being read. The corrected TTFT **grows** with the
prompt, as a prefill must. The predecessor's "83 % faster at 127 K" was
an artifact of measuring a cache read.

## 2. Sustained decode

The predecessor measured 17–21 generated tokens under a 256-token budget.
The corrected cells ask for sustained output.

| Cell | A: generated | A: tok/s | B: generated | B: tok/s | A′: generated | A′: tok/s | classification |
|---|---:|---:|---:|---:|---:|---:|---|
| DECODE_PROSE | 816 | 52.4 | 800 | **69.2** | 854 | 58.0 | sustained, both |
| DECODE_CODE | 1 109 | **72.7** | 2 048 | 71.5 | 1 174 | 78.0 | sustained, both |
| DECODE_JSON | 1 423 | 84.0 | 1 387 | **93.0** | 1 427 | 83.2 | sustained, both |
| DECODE_AGENTIC | 2 048 | 50.4 | 2 048 | **59.7** | 1 951 | 53.1 | sustained, both |
| TOOLCALL | 40 | 56.7 | 28 | 60.7 | 40 | 51.2 | **functional only**, both |

Basalt is faster on **three of the four** sustained classes: prose by
32 %, JSON by 11 %, agentic reasoning by 18 %. Strata is faster on code,
by 1.7 %.

The tool call is **not** a sustained measurement on either engine: 40 and
28 generated tokens are a naturally short answer. Both are valid
functional observations, and both are recorded as such; neither is
classified as a decode measurement.

## 3. Exact prefix reuse

| Cell | A: TTFT | B: TTFT | A′: TTFT | cached | newly processed |
|---|---:|---:|---:|---:|---:|
| WARM_REUSE_16K | 0.435 | 0.323 | 0.495 | 16 377 | 7 |

Both engines serve the replayed prompt from their cache and process 7
tokens. Basalt is 26 % faster, but the absolute difference is 112 ms.

## 4. Incremental prefill

| Cell | A: TTFT | B: TTFT | A′: TTFT | cached | newly processed |
|---|---:|---:|---:|---:|---:|
| INCREMENTAL_16K | 0.827 | 0.560 | 1.005 | 16 377 | 50 |

This is the workload the predecessor's contaminated benchmark actually
measured. On it, Basalt is 32 % faster, but both engines process the same
50 new tokens, and the difference is 267 ms.

## 5. The drift bound, separated

The predecessor declared a 4.7 % drift bound from the **prefill** metrics
alone. The ACT requires the prefill and the decode bounds to be
separated, and forbids an overall bound derived from the prefill alone.

| Class | A vs A′ | Maximum |
|---|---:|---:|
| cold prefill (TTFT) | 0.09 % … 9.47 % | **9.47 %** |
| sustained decode (TTFT) | 1.40 % … 9.19 % | **9.19 %** |
| sustained decode (tok/s) | −1.0 % … +10.7 % | **10.7 %** |

**No overall drift bound is declared.** The two classes drift by
comparable amounts, and the largest single drift is on PP512 — a
1.7-second cell whose absolute variation is 158 ms.

## 6. Resources

| Figure | Strata | Basalt |
|---|---:|---:|
| VRAM at the GPU | 15 144 MiB | 13.3 GiB (≈13 619 MiB) |
| host RAM held (RSS) | 87 642 052 KiB | 38.0 GiB reported by the engine |
| weights placed on the GPU | — | 767.1 s (555.1 s without contention) |
| disk read during the start | — | 26.8 GiB n-gram table + 51.3 GiB weights |

Basalt's VRAM footprint is about 10 % smaller than Strata's, and its
resident set is a fraction of Strata's. Its price is the **disk-bound
start**: 767 seconds on this host's storage, because the 26.8 GiB n-gram
table is read from disk at every start even in the RAM-resident mode.

## 7. What is not established

* **The model's byte parity with the incumbent's model.** The pack's
  whole-file SHA-256 is recorded, and the upstream verifier's operation is
  in place, but the predecessor never recorded a pack digest, so there is
  nothing to compare against. The predecessor's "byte-for-byte" claim was
  never established and is **not** established here.
* **The source model's upstream revision.** The GGUF was obtained without
  a recorded revision. A new download would be needed, and the ACT
  forbids one.
* **The agentic end-to-end workload.** The agentic *decode* cell is
  measured; a real, frozen, sanitised ClineMM trajectory was not
  available in this repository, so no end-to-end agentic trajectory
  measurement is claimed.
* **The cancellation probe at 128 K.** It was run at 16 K.
