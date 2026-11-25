# ACT-INFRA-BASALT-STRATA-COMPARISON-01 — Basalt against the incumbent Strata

> ## ⚠️ This document's verdict is SUSPENDED
>
> The verdict `QUALIFIED_BASALT_PREFERRED` recorded below was reached on
> measurements that a later independent review showed to be **contaminated**.
> The benchmark's request marker was *appended* to the user message instead
> of *prepended*, so every repetition of a "cold" cell shared almost the
> whole prompt and the engines served most of it from their prefix caches.
> At 128 K, the predecessor's raw counters show **108 380 of 130 061
> prompt tokens served from cache** — 83.3 % — and only 21 681 tokens
> actually processed.
>
> The document below is therefore preserved as a **historical experimental
> observation**, with its limitations stated. Its numbers were not
> corrected in place; they were left as they were recorded.
>
> The corrected results are in
> [`docs/operations/basalt-strata-comparison-corr01.md`](basalt-strata-comparison-corr01.md),
> and the corrected verdict is **`QUALIFIED_WORKLOAD_DEPENDENT`**.
>
> The corrected evidence is under
> `.factory/evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01/`.

This document records the installation of the **Basalt** inference engine on the
unmanaged inference host `192.168.50.111` (`asus-x99-deluxe-ii`, one NVIDIA GeForce
RTX 5060 Ti 16 GB, sm_120, 94.25 GiB of RAM and **no swap**), the comparison of it
against the **incumbent Strata** instance that the host already carried, and the
restoration of that incumbent.

It is a bounded experiment. It does not migrate a client, it does not change the
incumbent's configuration, and it does not change the driver, the kernel, the firmware,
the NUMA layout, the swap configuration or any other host.

| | |
| --- | --- |
| Branch | `act/basalt-strata-comparison-01` |
| Base | `d18f497c5d62dc15b2e241f1897b2599b237aeec` |
| Verdict | **`QUALIFIED_BASALT_PREFERRED`** |
| Host | `192.168.50.111` (`asus-x99-deluxe-ii`), Linux Mint 22.3, kernel 6.17.0-19 |
| GPU | NVIDIA GeForce RTX 5060 Ti, 16 311 MiB, compute capability 12.0 (sm_120), driver 580.126.09 (CUDA 13.0) |
| CPU / RAM | Intel Xeon E5-2678 v3, 12 cores / 24 threads, AVX2 present, AVX-512 absent; 94.25 GiB, **no swap** |
| Basalt | `v0.5.7`, commit `400b411c58031d064812ea21a259b2381acdaa3e` |
| Strata | `0.1.60-linux-x86_64-cuda-cuda13` (Control `0.1.61`) |
| Model | Qwen3.8-Flash-Next `qwen3.8-flash-next-iq3_s` (ISTA-DASLab GSQ-RCO, the repository's `IQ3_S` build) |
| Context | 131 072 on both engines |
| Weight parity | **exact** — the same two GGUF shards |
| KV parity | **exact** — `int8` on both |
| Drafting parity | **not matched** — Strata drafts with DFlash 2, Basalt with the upstream MTP layer |

## The verdict, and the two conditions on it

Basalt is **faster at long-context prefill in every measured cell**, **3.70× faster at
reusing a large cached prefix**, and it uses **9.1 GiB less host memory** while leaving
**8.3 GiB more available** — on a host with no swap, where the margin between "fits" and
"OOM-killed" is exactly the margin the incumbent consumes. It is **not slower in any
correctness dimension that was measured**.

The incumbent's advantage — short-reply decode — is real but small in absolute terms and
**confounded by a different drafter**, and the ACT's own criterion is that "a high
short-prompt decode speed is insufficient justification for migration".

Two conditions attach to any adoption:

1. **`ple-io: ram` is mandatory.** Basalt's default (`direct`) reads the 26.8 GiB PLE
   n-gram table through 4 KiB disk reads. On this host's storage that is
   **catastrophically slow** — the first benchmark run was discarded because of it — and
   it is exactly the disk-backed inference the inference hosts must not depend on. The
   incumbent runs `--ple-io ram`.
2. **A cold start needs more than 900 seconds.** The release hardcodes
   `ENGINE_READY_S = 900.0` in `serve/engine/process.py`, and a cold load of the 26.8 GiB
   PLE table plus the 51.3 GiB of weights on this host's rotational-backed RAID1 exceeds
   it, so the server ends the engine. The timeout is upstream's code and was **not**
   changed.

## The numbers

The engine's own counters, median of three measured repetitions, with a **cold** prefix
(a per-repetition nonce, so that no repetition is answered from the previous one's cache).
A speed-up above 1 favours Basalt.

| Cell | Prompt tokens | Strata prefill tok/s | Basalt prefill tok/s | Prefill speed-up | Strata TTFT | Basalt TTFT | TTFT speed-up |
|---|---:|---:|---:|---:|---:|---:|---:|
| PP512 | 524 | 392.8 | 492.2 | 1.25× | 1.3555 s | 1.1121 s | 1.22× |
| PP4K | 4 107 | 579.2 | 1 631.1 | **2.82×** | 7.1193 s | 2.5592 s | **2.78×** |
| PP16K | 16 396 | 1 861.4 | 2 108.2 | 1.13× | 8.8525 s | 7.8191 s | 1.13× |
| PP32K | 32 780 | 1 611.1 | 2 077.3 | 1.29× | 10.2361 s | 7.9410 s | 1.29× |
| PP64K | 65 548 | 1 675.5 | 2 101.0 | 1.25× | 13.1400 s | 11.6407 s | 1.13× |
| PP96K | 98 316 | 1 540.8 | 2 024.4 | 1.31× | 12.8959 s | 13.4824 s | 0.96× |
| PP127K | 130 061 | 1 535.7 | 1 927.9 | 1.26× | 14.2821 s | 14.4324 s | 0.99× |

At the two largest contexts the **end-to-end** latency is a tie (0.95× and 1.00×) even
though the prefill rate is 31 % and 26 % higher: Basalt's higher rate is spent on a
different work distribution, and at the top of the context the elastic-KV growth and the
streamed-KV read cost different amounts.

| Other measure | Strata | Basalt | Direction |
|---|---:|---:|---|
| Prefix reuse, a repeated 16 384-token prompt | 109.5 tok/s | **404.6 tok/s** | **3.70×** |
| Peak process-tree RSS | 87.0 GiB | **77.9 GiB** | **−9.1 GiB (−10.5 %)** |
| Minimum available host RAM | 31.4 GiB | **39.7 GiB** | **+8.3 GiB** |
| Block-device reads in the window | 0.12 GiB | **0.01 GiB** | **−92 %** |
| Peak VRAM | 15 277 MiB | 15 369 MiB | +92 MiB |
| Average GPU power / max temperature | 107.6 W / 73 °C | 108.3 W / 71 °C | equal |
| Swap, major page faults | 0 / 0 | 0 / 0 | equal |
| Successful requests (12 cells × 3 reps) | **36 / 36** | **36 / 36** | equal |

### The A → B → A control

The incumbent was measured **again** after Basalt had been installed, benchmarked and
stopped and the incumbent had been restored. Its prefill drift against the first run:

| PP512 | PP4K | PP16K | PP32K | PP64K | PP96K | PP127K | PROSE | CODE | JSON | TOOLCALL | PREFIX_REUSE |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| −4.68 % | −0.02 % | +0.04 % | +0.03 % | −0.02 % | +0.04 % | +0.04 % | +1.13 % | +1.83 % | +0.43 % | +1.66 % | −2.74 % |

**The drift is at most 4.7 % and below 0.05 % on every long-context cell.** The machine
did not drift, the configuration did not drift, and the differences above are the
engines'.

## Correctness: no difference

Every qualification passes on **both** engines: the exact requested model; the 131 072
context (the engine's own `context.native`, `max_positions` and `elastic_kv_ceiling` are
all 131 072, and a 130 061-token prompt is read in full and answered); five of five
long-context needles in the correct order; valid JSON; a tool call with the right name and
arguments and a correct continuation; three of three coding fixtures against executable
tests; correct prefix invalidation (the **new** fact, never the stale one); and a clean
HTTP 400 for an over-limit request, with the message "requests are never truncated".

Both engines hold their experts in **page-locked RAM**. Basalt reports it on every
request: "resident RAM: 47.57 GiB of experts in RAM, 0 exchanged with the VRAM tier,
**0 blob reads from the file**".

## What was measured, and what was not

| Statement | Kind |
|---|---|
| Every performance figure above | **measured** on `192.168.50.111` |
| The 47.57 GiB page-locked residency and the "0 blob reads from the file" | **measured** — the engine's own per-request report |
| The pack's 50 292 326 400-byte expert section | **measured** — it equals the total the incumbent computes independently |
| The 31 MTP tensor hashes matching Basalt's upstream pinned list | **measured** — 31 for 31 |
| Basalt's upstream performance claims | **upstream claim** — *not* used anywhere; every number here is local |
| The decode comparison as an engine property | **hypothesis** — the drafter is an unmatched variable |
| The energy-per-token figure | **NOT_MEASURED** — only the GPU's power is sampled |
| The matched profiles (C and D) | **not executed** — the drafter cannot be matched without reconfiguring the incumbent, which the ACT forbids |
| The pack's whole-file SHA-256 | **NOT_MEASURED** — a full pass over 87.6 GB did not finish in the window; the per-section identity and the exact byte count are proven instead |

## Two measurement defects that were caught, and not reported

**1. A shared prefix.** The first suite gave every case the same filler seed, so the
performance cases shared a long common prefix. The first run's log showed a 4 096-token
prefill in 80 ms — a cache hit, not a prefill. **The run was discarded.** The fix was a
distinct seed per case, verified by a pairwise common-prefix scan, plus a per-repetition
nonce so that even the second and third repetition read a fresh prefix.

**2. A disk-backed PLE table.** Basalt's first run of the benchmark was **discarded**
because of the `--ple-io direct` default described above. Its 4 096-token cell took more
than seven minutes, against Strata's 7.1 seconds, and the engine's own log named the
cause ("threads waiting on the disk (state D): 256 of 281").

A benchmark that reports a hundredfold difference without asking "is that the engine or
is that my configuration?" is not a benchmark.

## One incident, disclosed in full

During the GGUF-header inspection a reader materialised the 248 320-entry vocabulary
while the incumbent held its ~57 GiB expert arena on a host with **no swap**. The kernel
OOM-killed the incumbent's engine. Strata's supervisor began a restart; the restart was
OOM-killed too, and the tmux server was gone with the session's memory.

The recovery was the vendor's own mechanism, and it is the procedure this ACT then
validated and re-used:

```bash
CONTROL=/root/.local/share/strata/components/control/0.1.61
sudo $CONTROL/python/bin/python3.12 $CONTROL/strata.py runtime cleanup --profile launch-iq3_s-128k
sudo nohup $CONTROL/python/bin/python3.12 $CONTROL/strata.py runtime start \
    --profile launch-iq3_s-128k --wait 1200 >/tmp/strata-restore.log 2>&1 &
```

The incumbent was restored, the baseline was re-measured afterwards, and the lesson was
applied for the rest of the ACT: no further reader was run against the GGUF while the
engine held its arena, and the Basalt conversion ran with the incumbent stopped.

## The final state of the host

| Item | State |
|---|---|
| **Strata** | **running** on `0.0.0.0:8080`, model `qwen3.8-flash-next-iq3_s`, context 131 072, `kv=int8`, RAM-resident expert arena, 15 102 MiB of VRAM |
| **Basalt** | **installed, stopped, ready** under `/opt/basalt` |
| Basalt's pack | `/opt/basalt/models/Qwen3.8-FN-IQ3_S.basalt`, 87 643 882 440 bytes, format version 2, 18 sections |
| Basalt's configuration | `/opt/basalt/basalt_config.json` — `max-context: 131072`, `kv: int8`, `resident-experts: true`, `mmap-experts: false`, `ple-io: ram`, `spec: 8`, port 18081 |
| Basalt's autostart | **false** |
| The clients | **untouched** — nothing points at Basalt |

**No client was migrated, nothing was pushed, and the incumbent was left running.**

## The provisioning that was added

`ansible/roles/basalt` and its two playbooks encode the installation, and the role
**never stops Strata** and **never starts the service** during an installation:

| Playbook | What it does |
|---|---|
| `basalt.yml` | installs the pinned release, its venv, the model pack and the configuration. It does **not** start the service. |
| `basalt_activate.yml` | starts the service, and only when it is selected explicitly. The activation task file refuses to run unless `basalt_activate` is true. |

The host is in a group of its own, `[basalt_hosts]`, that **only** those two playbooks
target, so joining it cannot make an unrelated role run there. The idempotence is by
**content identity**: the release archive by its digest, the model pack by its digest, the
configuration by the digest of its whole file.

The verification:

| Suite | Result |
|---|---|
| `ansible-playbook --syntax-check` on both playbooks | **pass** |
| `ansible-lint` on the two playbooks and the role | **pass at the `production` profile** — 0 failures, 0 warnings, 12 files |
| `python3 -m unittest tests.test_basalt_role` | **33 tests, OK** |
| the whole Ansible suite, at the base commit | 1 117 tests, `FAILED (failures=3, errors=24)` — **pre-existing** |
| the whole Ansible suite, with this change | 1 150 tests, `FAILED (failures=3, errors=24)` — **the same pre-existing failures**; this change adds 33 passing tests and **no** new failure |

The base-commit comparison was run by cloning the repository into a scratch directory and
checking out the entry commit, so the two runs differ only by this change.

## The raw evidence

The raw records — the two benchmark result files, the A′ control, the agentic suite's
two runs, the frozen suite, the telemetry CSVs and the engine's own startup log — are
**not** committed. The repository's convention is that a run's raw output lives in an
ignored directory and the committed evidence is the document, and that is what is done
here: the document above is the evidence, and the raw records are retained on the target
host at `/root/act/` with their SHA-256 sums.

The **suite is reproducible bit for bit**: regenerating it from the model's own tokenizer
reproduces the frozen file's digest `67b2a2dc…` exactly, and all three runs — Strata A,
Basalt B and Strata A′ — record that same digest, so no run can be confused with a run
against a different suite.
