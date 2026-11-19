# ACT-PVE-QWEN38-CONTEXT128K-01 — a 131072-token context for the Qwen3.8 Q2_0

This document records the raising of the context of the
**Qwen3.8-Flash-Next `Q2_0`** deployment on OpenTofu VM 200
(`ubuntu-inference-01`, `192.168.50.239`, Tesla P40 24 GB) from 32768 to
**131072 tokens**, with the K/V cache streamed to the host's memory.

It is a bounded configuration record. It does not change the engine, the
model, the weights or the transaction framework.

| | |
| --- | --- |
| Branch | `act/pve-qwen38-context128k-01` |
| Base | `e04c96e3fa31ce89474a7fe141925ab056b03a70` |
| Pinned PolyStrata | `f66f19b9244cd30da5b30a41834d46896e808c7d` |
| Model | Qwen3.8-Flash-Next `Q2_0` (GSQ-RCO, ISTA-DASLab) |
| Engine | `strata` in `engine-cuda12/`, CUDA 12.9, `sm_61`, unchanged |
| Rollback artifact | the 32K run configuration, captured before the change |

## The interface is the engine's own command line

The `strata` engine of the pinned revision parses the three settings that
this change needs (`src/program/generate.cpp`):

```
  --kv fp16|int8   KV storage (plan v0.3 P7): int8 codes + fp16 scale per
                   64 values, half the VRAM; default fp16 until gate G-C
                   accepts int8
  --kv-resident N  KV streaming: keep N cells of each QSA layer in VRAM
                   (min 20480) and the whole K/V in pinned RAM; the freed
                   VRAM goes to expert slots. 0 (default): all of it in
                   VRAM. A context of N cells or fewer is not streamed
  --max-context N  KV/state capacity (default 4096)
```

**`--kv-streaming on` is NOT an engine argument.** It belongs to the
upstream's `setup.py`, which writes `--kv-resident` on its answer. The
pinned engine has no such flag, and its argument parser treats an unknown
flag as an error that exits with status 2, so passing it would keep the
engine from starting. The run configuration therefore carries
`--kv-resident` and not `--kv-streaming`.

`--kv-resident` is what turns the streaming on. The engine's own plan
(`src/core/layer.cpp`, `kv_plan`) puts a state into the streamed mode only
when the resident cells are fewer than the pages of the context:

```cpp
const int64_t r = (std::max(g_kv_resident, qsa_kv_resident_min())
                   + s.page_size - 1) / s.page_size;
if (r < p.pages) { p.mode = 1; p.slots = r; }
```

With 131072 cells of context and 32768 resident cells, the resident cells
are a quarter of the pages, so `p.mode` is 1. The engine reports it at
startup:

```
strata generate: KV streaming: 32768 of 131072 cells per QSA layer in VRAM,
                 the K/V in 1.55 GiB of pinned RAM
```

## The memory gate

The VRAM of the K/V pool is allocated for the **resident** window and not
for the whole context (`kv_pool_bytes(s, p.slots, ...)` in
`src/core/layer.cpp`). The resident window of 32768 cells is 8192 pages,
which is exactly the number of pages that the whole 32K context had, so
the K/V takes the same VRAM as before and the freed VRAM goes to the
expert slots.

| | 32K baseline | 128K, resident 32768 |
| --- | ---: | ---: |
| K/V pool in VRAM | 0.393 GiB | 0.393 GiB |
| Expert cache | 12,566 slots, 16.18 GiB | 12,744 slots, 16.41 GiB |
| VRAM free at start | 561 MiB | 559 MiB |
| Host copy of the K/V | none (all in VRAM) | 1.55 GiB pinned |

The host copy is computed with the engine's own formulas
(`kv_q8_bytes_per_cell` of `include/strata/kernels/kv_q8.hpp` with
`KV_Q8_GROUP = 64`, `n_head_kv = 2`, `head_dim = 256`, `page_size = 4`
from `qsa_real_shapes()`, and 12 QSA layers): 32768 pages per layer,
138,413,056 bytes per layer, 1,660,956,672 bytes in total, which is
1.547 GiB. The upstream's own estimate (`setup.py`,
`kv_streaming_ram_gb`) is 1.7 GB at 128K, and the engine reported 1.55 GiB.

The guest has 46.98 GiB of RAM and **no swap**, and it had 12.06 GiB
available before the change. The 1.55 GiB fits without pressure, and the
guest never swapped during the acceptance run.

**The engine does not reduce the expert residency to make room.** The
freed VRAM goes the other way: the expert cache grew from 12,566 to
12,744 slots.

## The measurements

Every request of the acceptance run carried a unique fresh prefix, so no
request could be served from the conversation cache. The engine's own
counters confirm it: `cache_n: 0` and `cached_tokens: 0` in every case.

### The long-context retrieval

Each long prompt is a document of independently generated records that
carries three distinct facts — at the **beginning**, the **middle** and
the **end** — a distractor in every record, and a **conflicting
statement right next to the true middle fact** (a superseded value that
differs from the real one in its last character). The question asks for
the three facts, and the checker compares the returned values
mechanically: a fact that is absent fails the test, and the presence of
the decoy fails it too, so a mere substring recall cannot pass.

| Test | Prompt tokens | Wall time | Prompt read | Decode | MTP | Facts | Decoy | Correct |
| --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |
| Smoke | 4,976 | 12.3 s | 437.1 tok/s | 42.1 tok/s | 26/27 | 3/3 | absent | **yes** |
| Medium | 18,947 | 43.3 s | 445.2 tok/s | 49.5 tok/s | 27/27 | 3/3 | absent | **yes** |
| Extended | 76,088 | 184.3 s | 415.0 tok/s | 44.7 tok/s | 28/33 | 3/3 | absent | **yes** |
| Large | 96,250 | 240.2 s | 402.3 tok/s | 48.5 tok/s | 26/30 | 3/3 | absent | **yes** |
| Near-limit | **125,767** | 328.9 s | 383.6 tok/s | 42.2 tok/s | 24/35 | 3/3 | absent | **yes** |

The longest successfully tested prompt is **125,767 tokens**. The
configured maximum is 131072. **The full 131072-token input length was
NOT verified**: the longest prompt that was processed is 125,767 tokens,
and the 5,305 tokens between them were not tested.

The streaming is visible in the engine's own log and grows with the
length of the prompt:

```
strata serve: KV streaming: 95.92% of 209508 block reads hit VRAM, 34.4 MiB read from RAM
strata serve: KV streaming: 91.43% of 252636 block reads hit VRAM, 87.2 MiB read from RAM
strata serve: KV streaming: 89.18% of 289596 block reads hit VRAM, 126.2 MiB read from RAM
```

### The tool call

A representative coding-agent context (a repository layout, a failing
test, a CI timeout and an issue that names the service that must not be
touched) with a `run_tests` tool. The arguments are parsed and checked
against the schema and against the values that the context states:

```json
{"service": "billing",
 "test_file": "services/billing/tests/test_invoice.py",
 "timeout_seconds": 900}
```

The service is the one that carries the failing test, the file is the one
that the traceback names, and the timeout is the one that the context
states. All three are correct and the types are correct.

### The coding task after the large context

A short coding task was run **after** the 125,767-token request, and the
service accepted it immediately. The written code was extracted and
**executed** against ten cases, and all ten passed:

```json
{"ok": true, "failures": [], "cases": 10}
```

The check is the execution of the code and not the presence of an answer,
so a nonempty but wrong reply does not pass.

## The performance against the 32K baseline

Both measurements are of a **fresh prefix** (`cache_n: 0`), one sample
each, on the same card, with the same tail skip.

| Case | Baseline (32K) | Final (128K) | Change |
| --- | ---: | ---: | ---: |
| 4K prompt read | 426.9 tok/s | 419.0 tok/s | **−1.9 %** |
| 16K prompt read | 430.9 tok/s | 427.0 tok/s | **−0.9 %** |
| 4K decode | 24.6 tok/s | 35.8 tok/s | +45.5 % |
| 16K decode | 26.9 tok/s | 26.8 tok/s | −0.4 % |
| 4K prompt tokens | 3,054 | 3,054 | — |
| 16K prompt tokens | 12,053 | 12,055 | — |

The prompt read is within two percent of the baseline, and the decode
rates are workload-dependent and not a clean comparison: the 4K decode is
a single sample of 24 generated tokens against 14 in the baseline.

**The larger context is not free.** The prefill rate falls from 445.2
tok/s at 19K tokens to 383.6 tok/s at 126K tokens, which is the price of
the K/V that no longer fits in VRAM. The short-context path pays less
than two percent for it.

## The resources

| | Value |
| --- | --- |
| Peak VRAM | 22,525 MiB of 23,040 MiB |
| Peak guest RSS of the engine | 36,874,572 kB (the pinned expert arena) |
| Free memory after the run | 10,106 MiB of 48,108 MiB |
| Swap | **none** — `pswpin` and `pswpout` stayed at 0 |
| Major page faults | 6,277 (baseline 5,785) |
| OOM kills | none (`dmesg` reports 0) |
| CUDA allocation failures | none |
| Expert cache hit rate | 85.3 % to 95.8 % over the measured requests |
| Tail skip | 28,793 entries and 26,959 distinct experts since the restart |

The tail skip is still active, and its counter is the one of the
**restarted** engine: the counter of the previous process was reset by
the restart, so the delta is measured against the new process and not
against the 32K run.

## The two defects that the deployment found

Both were found by the deployment itself and both are fixed. They are
recorded here because they are properties of the Ansible deployment and
not of the engine.

### The `count` method is not a usable idiom in Ansible

The assertion that the run configuration names the context exactly once
was written as:

```yaml
- qwen38q2_config.args.count('--max-context') == 1
```

Ansible registers a **`count` filter plugin**, and Jinja resolves
`args.count(x)` to that plugin and not to the method of the list. The
plugin counts the items of a mapping, so on the argument list it returns
0 and the assertion refuses **every** configuration, including the
correct one. The deployment of the 128K context stopped on this
assertion with a configuration that was exactly the desired one.

The occurrences are counted with the `select` filter and a length
instead, and the negative control confirms that the form detects a
duplicated switch:

```yaml
- >-
  qwen38q2_config.args | select('equalto', '--max-context')
  | list | length == 1
```

### The restart did not happen, and the cause was not the handler scope

The task of the model role that writes the run configuration notified the
`Restart polystrata service` handler. The notification did not restart the
service: the deployment wrote the 131072-token configuration, reported
`ok=229 changed=4 failed=0`, and the engine kept running with the previous
32768-token configuration.

**The handler scope was not the cause.** The first account of this defect
said that "a handler of another role cannot be notified", and that is not
what Ansible does. The official documentation states that there is *one
global, play-level scope* for handlers, that the handlers of a role are
inserted into that global scope, and that they "can be used outside of the
role they are defined in". A handler can also be named unambiguously
across roles with the `role_name : handler_name` form.

A probe of the pinned Ansible (2.21.1) confirms it: a task in one role
that notifies a handler by the bare name of a handler that another role
defines runs that handler, and the play reports it as
`RUNNING HANDLER [producer : Restart polystrata service]`.

The missed restart was therefore real, but its root cause was not
established. The possibilities that remain are the registration of the
handler, its name, the load order of the roles and the notification
itself. The fix does not depend on which of them it was: the restart
belongs to the `polystrata_service` role, which owns the service, and the
role decides it from the state of the running engine.

### The restart is decided on the whole run configuration

The service role compares the installed run configuration with the
settings that the running engine actually uses, and restarts the service
when they differ.

The comparison is **not** made on the context alone. The health endpoint
reports the context of the engine and no other setting, so a comparison of
the context alone cannot see a change of any other setting: a
configuration that keeps `--max-context 131072` and changes
`--kv-resident`, or the tail skip, or the speculative decoding
parameters, would be written to the disk, the context would still agree
and the engine would keep running with the settings of the previous
deployment.

The upstream server copies the `args` of the run configuration into the
command line of the engine process and its `env` block into the
environment of that process (`serve/server.py`, the function
`child_env`). The command line and the environment of the running engine
are therefore the effective settings of the engine, and the helper
`run_config_fingerprint.py` reads them out of the process table of the
kernel and compares them with the installed configuration, setting by
setting.

A comparison that could not be made is treated as a difference: an engine
that could not be observed is not an engine that is known to run with the
installed configuration, so the deployment restarts it rather than assume
that it does.

The regression is covered offline, with a synthetic process table and no
live restart: a change of the K/V residency with a constant context
schedules a restart, and the run after the restart schedules none.

## The idempotence

The same playbook was run a second time after the acceptance run:

| | Before | After |
| --- | --- | --- |
| `ExecMainPID` | 141604 | 141604 |
| `ActiveEnterTimestamp` | 2026-11-19 05:16:10 UTC | 2026-11-19 05:16:10 UTC |
| `NRestarts` | 0 | 0 |
| The configuration's SHA-256 | `8facf565…` | `8facf565…` |

The service was **not** restarted, and the run completed with
`ok=232 changed=3 unreachable=0 failed=0`.

## The state that was left behind

| | |
| --- | --- |
| The service | `active`, `NRestarts=0`, `ExecMainPID` 141604 |
| `/health` | `{"status":"ok","max_context":131072,"model":"qwen3.8-flash-next-q2_0","images":false,"api_key":true,"loaded":true,"service":"strata"}` |
| `/v1/models` | `qwen3.8-flash-next-q2_0`, `n_ctx` 131072 |
| `/v1/status` | `context: {"native":131072,"max_positions":131072}`, engine 0.1.45 |
| The engine's arguments | `--max-context 131072 --kv int8 --kv-resident 32768` |
| The engine's SHA-256 | `84c2f8e974c0885b1eb40a797987cb3d11d03ec97387ff3e92c559aa465b528a` — **unchanged** |
| The upstream checkout | `f66f19b9244cd30da5b30a41834d46896e808c7d` — **unchanged**, no rebuild |
| The model shards | **unchanged**, the digest cache recorded them and no download ran |
| Authentication | no key → 401, a wrong key → 401, the configured key → 200 |

## The values for the coding harness

```
Model:            qwen3.8-flash-next-q2_0
Advertised context: 131072
Quantization:      GSQ-RCO Q2_0
Engine:            strata (pinned)
KV:                INT8
KV residency:      32768 cells in VRAM, the whole K/V in 1.55 GiB of pinned host RAM
Tail skip:         7
```

**The output-token reserve has to be subtracted from the 131072.** The
context is the total: the prompt and the generated tokens share it, and
the harness's tool messages and its compaction overhead share it too. The
reserve that the measurements support is the one that the largest
measured prompt leaves: the 125,767-token request had 35 generated
tokens and the engine still had 5,305 cells of the context free.

A harness that assumes a usable **131072-token input** budget and that
also reserves output and tool-message space would exceed the context:
131,072 input tokens plus any reserve is larger than the 131,072 that the
engine has. The input budget must be 131,072 **minus** the reserve.

The value that the measurements support is a **125,767-token prompt that
was processed and answered correctly**, and the 125,767 is the length of
the prompt alone.

## What was not executed

* **The full 131072-token input was NOT tested.** The longest prompt
  that was processed is 125,767 tokens.
* **The live rollback to the 32K service was NOT executed.** The 32K
  configuration was captured before the change
  (`/var/lib/polystrata/act/strata-q2_0.json.32K-baseline`, SHA-256
  `f59406d67b8a29cb6e7676dfa1797b5b0f0b4a5fe5665a89a23a6cda7c27cad6`)
  and it is intact, but the service was not taken back to it.
* **The fallback to a resident window of 16384 was NOT needed.** The
  resident window of 32768 fitted, and the adjustment was not made.
* **A comparison of the answers with and without the tail skip was NOT
  made.** The measurements are of the model *with* the tail skip, as the
  upstream states, and the effect of the optimisation on the answers is
  still unmeasured.
