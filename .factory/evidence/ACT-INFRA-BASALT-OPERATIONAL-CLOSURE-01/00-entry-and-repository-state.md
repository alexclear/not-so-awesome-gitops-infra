# 00 — Entry and repository state

**ACT:** `ACT-INFRA-BASALT-OPERATIONAL-CLOSURE-01`
**Target:** `192.168.50.111` (`asus-x99-deluxe-ii`)
**Predecessor:** `ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01` — verdict
`QUALIFIED_WORKLOAD_DEPENDENT`.

## 1. The entry invariants

| Invariant | Observed | Verdict |
|---|---|---|
| HEAD | `b57d62360d8f5bb798cd83626ff7f877aca8f6ab` | **as expected** |
| branch | `act/basalt-strata-comparison-01` | recorded |
| working tree | clean at entry | recorded |
| the predecessor's evidence | 37 of 37 files verify against its `SHA256SUMS` | **preserved** |
| Strata | running, PID 1911509, DFlash 2 profile intact | **as expected** |
| Basalt | installed and stopped | **as expected** |
| the model pack | present, 87 643 882 440 bytes | **as expected** |
| no push, merge, rollout or migration | none performed | **held** |
| no swap, driver, CUDA, kernel or hardware change | none performed | **held** |

The host's incumbent reported its own state through the control program:

```
launch-iq3_s-128k: ready  instance 9e2a736c5e7c4b3da46f37f584c80073
  http://127.0.0.1:8080  config/launch verified  generation checked
```

The GPU carried 15 277 MiB, all of it the incumbent's.

## 2. What the predecessor's evidence is, and how it is treated

The corrected benchmark is **frozen**. Its twelve raw JSON artifacts, its
126 measured requests across A/B/A′, its 108 cold-mode requests with zero
cached tokens and its 42 matching request hashes are **preserved byte for
byte** and are **not** re-measured by this ACT.

Two of the predecessor's *measurements* are reclassified by this ACT, on
the grounds established in `03-streaming-instrumentation.md` and
`04-cancellation-qualification.md`:

| Predecessor's claim | Reclassified as | Why |
|---|---|---|
| the client TTFT and the client-derived decode throughput | `INVALID_MEASUREMENT` | the harness buffered the whole stream before the caller saw its first event |
| the cancellation qualification | `CANCELLATION_QUALIFICATION_INVALID` | the probe did not implement its described experiment, and its oracle accepted wrong answers |

The predecessor's **engine-native** timing counters and its client E2E
durations are **retained**: they are not affected by the streaming
defect.

## 3. The state of the host at the entry

| Item | State at the entry |
|---|---|
| Strata | running, with `--draft dflash2 --spec 6 --draft-conf 0.7 --max-context 131072 --kv int8` |
| Strata's RAM residency | established by the predecessor |
| Basalt | installed and stopped; **no systemd unit existed** — the predecessor started the engine in a detached session |
| the model pack | present, not reconverted, not rebuilt, not re-downloaded |
| the engine release | `v0.5.7`, pinned by tag, commit and archive digest |
| the readiness patch | applied to the release tree, not to the upstream archive |

The absence of a systemd unit for Basalt is itself a P0-C finding: the
engine had **no identified supervisor**, and the activation's direct
`systemctl start` therefore supervised nothing.
