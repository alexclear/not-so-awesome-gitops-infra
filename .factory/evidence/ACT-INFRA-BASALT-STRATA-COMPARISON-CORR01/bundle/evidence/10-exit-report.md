# 10 — Exit report

**ACT:** `ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01`
**Target:** `192.168.50.111` (`asus-x99-deluxe-ii`)
**Predecessor:** `ACT-INFRA-BASALT-STRATA-COMPARISON-01` — verdict
`QUALIFIED_BASALT_PREFERRED`, **suspended** by this ACT.

## 1. The exit verdict

```
QUALIFIED_WORKLOAD_DEPENDENT
```

**Recovery failure takes precedence over comparative performance
conclusions**, and there is no recovery failure: the incumbent was stopped
and restored with its complete effective configuration intact
(`--draft dflash2 --spec 6 --draft-conf 0.7`), and it is running now.

The verdict is *workload dependent*, not *Basalt preferred*, for three
reasons that the corrected measurements established:

1. **Basalt wins the cold prefill**, in every cell, by 0.5 % to 59.6 %.
2. **Basalt wins three of the four sustained decode classes** — prose by
   32 %, JSON by 11 %, agentic reasoning by 18 % — but **loses code** by
   1.7 %.
3. **Basalt's cost is a 767-second, disk-bound start** on this host,
   against a Strata start that is not disk-bound in the same way. For a
   workload that starts the engine often, that difference can dominate
   every other figure in this report.

The ACT's instruction — *"If either engine wins only on selected workload
classes, report that result instead of forcing a universal winner"* — is
what this verdict says.

The predecessor's `QUALIFIED_BASALT_PREFERRED` is **not** reinstated, and
it is **not** disproved. It was reached on measurements that this ACT has
shown to be contaminated, and it is therefore withdrawn as a *measurement*
and re-derived as a *workload-dependent* conclusion from clean data.

## 2. What the ACT's defects were, and their status

| # | Defect | Status |
|---|---|---|
| P0 | the cold-prefix benchmark was contaminated | **reproduced on the live host and fixed**; the corrected harness detects it |
| P1 | the harness failed open | **fixed**, with 20 negative fixtures |
| P1 | the decode cells measured 17–21 tokens | **fixed**: 780–2 048 tokens, with a sustained classification |
| P1 | model byte identity asserted from equal sizes | **corrected**: content-based verification is now in place; the parity claim itself is **not established** |
| P1 | the incumbent's restoration contract | **strengthened**: the complete effective configuration is verified, and the recovery is a remote watchdog |
| P1 | upstream prefix-cache issue #658 | **probed, not reproduced** at 16 K; no speculative patch |
| P0 | the digest was incomplete | **the bundle is compact, and it is verified to contain the implementation files** |

## 3. The evidence that changed the verdict

The single most important number in this ACT:

| | predecessor | corrected |
|---|---:|---:|
| PP127K TTFT | 14.28 s | **69.38 s** |
| PP127K tokens actually processed | 21 681 | **130 071** |
| PP127K tokens served from the cache | 108 380 | **0** |

The predecessor's 127 K prefill was 4.86× faster than the real one,
because 83 % of it was a cache read. Every conclusion that rested on it
had to be recomputed, and this ACT recomputed all of them.

## 4. The restored state of the host

| Item | State |
|---|---|
| Strata | **running**, PID 1911509, with the DFlash 2 profile intact |
| Strata's effective configuration | `--draft dflash2 --spec 6 --draft-conf 0.7 --max-context 131072 --kv int8` — identical to the entry state |
| Basalt | **installed and stopped**, as required |
| Basalt's model pack | present, not reconverted, not rebuilt |
| The model | not reconverted, not re-downloaded, not upgraded |
| Neither engine | upgraded |
| The host | no driver, kernel, swap, firmware or clock change |

## 5. What was deliberately **not** done

* The installation playbook was **not** run. The role was corrected first.
* The model was **not** reconverted, and the pack was **not** rebuilt.
* The engines were **not** upgraded.
* Nothing was pushed or merged, and no client was migrated.
* The predecessor's evidence was **not** modified: 37 of 37 files still
  verify against its `SHA256SUMS`.

## 6. The honest limits of this ACT

| Limitation | Detail |
|---|---|
| the model's byte parity | the pack's whole-file digest is now recorded, but the predecessor never recorded one, so there is nothing to compare against |
| the source model's revision | never recorded; closing it needs a download the ACT forbids |
| the cancellation probe's context | 16 K, not 128 K |
| the agentic trajectory | the agentic *decode* cell is measured; no real sanitised ClineMM trajectory was available |
| the startup's failure path | exercised through the watchdog; a deliberately failed engine start was not induced on the live host |
| the disk-dependent start | 767 s was measured **with** the pack hashing competing for the same disk; 555 s was measured without it. Both are recorded. |

## 7. The recommendation

**Basalt is the better engine for this host's long-context and sustained
generation workloads**, on clean measurements: it is faster on every cold
prefill cell from 512 to 131 072 tokens and faster on three of the four
sustained decode classes, with a smaller VRAM footprint and a far smaller
resident set.

**It is not yet promotable**, for reasons that are about operations rather
than about performance:

1. the **767-second disk-bound start** is the price of the RAM-resident
   n-gram table on this host's storage, and it must be characterised
   before an engine that is started and stopped is put into a service;
2. the **model's byte identity** is not established, so "the same model"
   is still a claim rather than a fact;
3. the **installation role** has been corrected but not exercised end to
   end, deliberately, because running it would have rebuilt the pack.

The next ACT should establish the pack's identity, characterise the
start, and then decide — on that basis — whether Basalt replaces Strata
for the ClineMM workloads or joins it for the long-context class only.
