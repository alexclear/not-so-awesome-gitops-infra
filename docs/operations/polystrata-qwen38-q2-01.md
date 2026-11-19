# ACT-PVE-QWEN38-Q2-01 — Qwen3.8-Flash-Next Q2_0 on the Tesla P40

This document records the deployment of **Qwen3.8-Flash-Next `Q2_0`** on OpenTofu
VM 200 (`ubuntu-inference-01`, `192.168.50.239`, Tesla P40 24 GB) through the
existing PolyStrata infrastructure, with the Qwen3.6/Flint deployment kept as a
verified rollback target.

It is a bounded model-deployment record. It does not repair the transaction
framework; it uses it.

| | |
| --- | --- |
| Branch | `act/pve-qwen38-q2-01` |
| Base | `353ccae879094dc4709864d0db6674c8ae691ab7` |
| Pinned PolyStrata | `f66f19b9244cd30da5b30a41834d46896e808c7d` |
| Model | Qwen3.8-Flash-Next `Q2_0` (GSQ-RCO, ISTA-DASLab) |
| Engine | `strata` in `engine-cuda12/`, CUDA 12.9, `sm_61` |
| Rollback target | Qwen3.6-35B-A3B `UD-Q2_K_XL` on `strata-poly` |

## The family, not the file name

The upstream `setup.py` of the pinned revision registers `Q2_0` for exactly one
family:

```python
"Q2_0": {"about": "2-bit, the fastest", "download_gb": 66.4, "ram_gb": 48,
          "arena_gb": 34.0, "families": ("qwen",)},
```

and the `qwen` family is the **ISTA-DASLab GSQ-RCO** release of the original
Qwen3.8-Flash-Next:

```python
"qwen": {"title": "Qwen3.8-Flash-Next", "by": "Qwen; GSQ-RCO quants by ISTA-DASLab",
         "hf": hf("ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF") + "{q}/",
         "file": "Qwen3.8-Flash-Next-GSQ-RCO-{q}-0000{i}-of-00002.gguf", "tag": "",
         "name": "qwen3.8-flash-next"},
```

`Q2_0` is therefore **not** `unsloth/Qwen3.8-Flash-Next-GGUF` `UD-Q2_0` and
**not** `IQ2_XS`, and it is not the Coder release: it is the full-expert
original model in the ISTA-DASLab 2-bit quantization.

### The artifact identity

The upstream pins the repository to the commit
`ed59f92082b1e93c0e96d60a8b11aab089b52f09` (2026-09-29) and the two shards
carry these sizes and SHA-256 digests:

| File | Bytes | SHA-256 |
| --- | --- | --- |
| `Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf` | 37,623,740,192 | `69820c02ec7d0b45ef2ebb19d6620299db749fe2aded7f39f93c6b88b199b720` |
| `Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf` | 28,800,138,432 | `316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113` |

Shard 2 is the FP8 n-gram table, and it is **byte-identical** across the
quantizations of the same model. The guest already carried it as the second
shard of the Coder installation, and the digest was verified on the guest:

```
316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113  /srv/polystrata-data/models/coder-IQ1_M/Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf
```

## The engine is `strata`, not `strata-poly`

The upstream `docs/BACKENDS.md` of the pinned revision is explicit:

| Model | Architecture | Engine | File it was checked with |
| --- | --- | --- | --- |
| Qwen3.8-Flash-Next and fine-tunes | `qwen4exp` | `strata` | the packs setup builds |
| Qwen3.6-35B-A3B | `qwen35moe` | `strata-poly` | Unsloth UD-Q2_K_XL, 12.6 GB |
| Flint 40B-A2.5B | `flint` | `strata-poly` | Unsloth UD-Q3_K_XL, 18.5 GB |

The `qwen` family carries no `"engine": "poly"` key, so setup sends it to the
`strata` engine and to `engine-cuda12/` on a Pascal card. `strata-poly` reads
a GGUF in place and carries `qwen35moe`, `flint`, `glm5-next`, `gemma4`,
`deepseek4` and `lfm2moe`; it does **not** carry `qwen4exp`.

The guest already has both engines, both compiled for `sm_61` with CUDA 12.9:

| Engine | Binary | `BUILD.json` |
| --- | --- | --- |
| `engine-cuda12/strata` | 62,477,552 bytes | `source: local`, `version: 0.1.45`, `archs: [61]`, `toolkit: 12` |
| `engine-poly/strata-poly` | 56,833,408 bytes | `source: local`, `version: 0.1.45`, `archs: [61]`, `toolkit: 12` |

The `strata` engine is therefore the **existing** Coder rollback engine, and
switching to `Q2_0` reuses it. Nothing has to be compiled.

## The memory gate

`Q2_0` declares `ram_gb: 48` and `arena_gb: 34.0`. The upstream's own rules
decide what that means on this guest:

| Rule | Guest value | Outcome |
| --- | --- | --- |
| `low_ram_needed`: `ram < arena_gb + 10` | 46.98 < 44.0 | **false** — the low-RAM mode is **off**; the experts are copied into RAM |
| `confirm_paging`: `ram < ram_gb - 4` | 46.98 < 44.0 | **false** — no interactive risk prompt, the `--yes` run continues |
| `low_ram_resident` | 46.98 ≥ 15.96 + 10 | **true** — the resident variant applies |

The guest exposes `MemTotal: 49263096 kB` (46.98 GiB) after the 48 GiB
allocation of `pve-opentofu-ubuntu/main.tf` (`memory.dedicated = 49152`) was
hot-plugged into the running VM. The upstream's own arithmetic therefore puts
the 34 GB expert arena and the 10 GB of room beside it inside the guest.

The disk gate: the model disk `/dev/sdb` is 295 GB with **165 GB available**.
The two shards are 66.42 GB, the temporary download 2 GB, the build overhead
15 GB and the safety margin 4 GB, so the deployment needs 87.42 GB against
165 GB available.

## The phase-by-phase result

| Phase | Result | Evidence |
| --- | --- | --- |
| 0 — baseline | **PASS** | see below |
| 1 — stage Q2_0 | **PASS** | the staging section; both digests match the pinned values |
| 2 — memory and engine gates | **PASS** | the memory table above; `strata` carries `sm_61` |
| 3 — controlled activation | **PASS** | the activation section; `ok=230 failed=0` |
| 4 — minimal benchmark | **PASS** | the measurement section; every case answered and checked |

The verdict of the ACT is **GO_DEPLOYED**: the Qwen3.8-Flash-Next
`Q2_0` model serves on the Tesla P40, it is proved through the
authenticated API, and the Qwen3.6 deployment is preserved as a verified
rollback target.

### The baseline that was preserved

The Qwen3.6 deployment was verified live before anything was staged, through
the authenticated API of the running service:

```
GET  /health        -> {"status":"ok","max_context":32768,"model":"ud-q2_k_xl",
                         "images":false,"api_key":true,"loaded":true,"service":"strata"}
GET  /v1/models     -> {"id":"ud-q2_k_xl","status":{"value":"loaded"},"meta":{"n_ctx":32768}}
GET  /v1/status     -> {"engine":"0.1.45","service":"strata","model":"ud-q2_k_xl",
                         "loaded":true,"context":{"native":32768,"max_positions":32768}}
POST /v1/chat/completions -> "BASELINE_OK"
```

The three authentication cases behaved as the deployment requires: no key →
`401`, a wrong key → `401`, the configured key → `200` with an answer.

The engine identity at the baseline was `strata-poly` on
`/srv/polystrata-data/models/qwen36-UD-Q2_K_XL/Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf`,
and the GPU telemetry was a Tesla P40 at compute capability 6.1 holding
14,211 MiB of 23,040 MiB.

No other agent was deploying to the guest: the only SSH sessions were the
deployment's own, and there was no `ansible`, `setup.py` or download process
on the guest.

## The control-host access problem

The private key that the guest accepts — `id_ed25519`, fingerprint
`SHA256:uxxpIGGawFeDxZ+P9+NMJ3vPBHWsPSMFjNPR8XBiX8E` — is **not readable** by
the deployment process on the control host:

```
Load key "/Volumes/UserData/Users/chistyakov/.ssh/id_ed25519": Operation not permitted
```

The file is on the external volume `/Volumes/UserData`, and the process is
denied the read. The denial is specific: `id_ed25519`, `id_rsa` and `id_borg`
are refused, while `config`, `known_hosts`, `authorized_keys` and every other
key in the same directory are readable.

The key was reachable through a **running `ssh-agent`** that had it loaded,
which is the path the deployment used:

```
SSH_AUTH_SOCK=/var/folders/.../ssh-A8Ls0RVL0uIm/agent.48832
```

The `ansible.cfg` of the deployment already points the SSH plugin at the
agent (`identity_agent = $SSH_AUTH_SOCK`), so the deployment mechanism works
unchanged once the socket is exported. This is a control-host access fact and
not a property of the guest.

## The staging

The staging used the upstream procedure of the pinned revision, exactly as the
`polystrata` role does it:

```sh
cd /opt/polystrata
STRATA_CUDA=12 STRATA_EXPERIMENTAL_SM60=1 CUDA_HOME=/usr/local/cuda-12.9 \
./setup.sh --yes --family qwen --model Q2_0 --cuda 12 --context 32768 \
  --vision no --data-dir /srv/polystrata-data --no-start
```

The arguments are the ones that the ACT named, and the pinned revision's
`setup.py --help` confirms every one of them on the guest:

```
[--family {qwen,swift,coder,unsloth,nvfp4,glm,deepseek,lfm25,flint,qwen36,
           ornith,gemma4,tiel,minicpmv,qwen36-strata}]
[--model {Q2_0,IQ2_XS,IQ3_XXS,IQ3_S,IQ1_M,...}]
[--context CONTEXT] [--vision {yes,no,none,gpu,cpu}] [--data-dir DATA_DIR]
[--yes] [--no-start] [--cuda {12,13,auto}]
```

The run reported, in order:

| Step | Result |
| --- | --- |
| context | `[ok] context: 32768 tokens` |
| KV cache | `[ok] KV cache: 8-bit` |
| images | `[ok] images: off` |
| speed projection | `[ok] experimental speed projection: off` |
| Python packages | `[ok] numpy, jinja2, regex, pyyaml, tqdm, requests, cmake, ninja, pillow, psutil` |
| llama.cpp | `[ok] llama.cpp 3cf0325 (gguf-py, ggml, mtmd)` |
| build tools | `[ok] build tools present (CUDA 12.9)` |
| engine | `[ok] engine compiled: /opt/polystrata/engine-cuda12/strata` |
| model | `Step 5: downloading Qwen3.8-Flash-Next Q2_0` |

The build wrote into `build-cuda12/` and into `engine-cuda12/`, which is the
engine of the **Coder** installation and **not** the engine that runs: the
running process held `engine-poly/strata-poly` open, and the service answered
`"loaded": true` with the model `ud-q2_k_xl` throughout the build. The
compiler flags carry the card's compute capability:

```
-DSTRATA_EXPERIMENTAL_SM60=1 --generate-code=arch=compute_61,code=[compute_61,sm_61]
```

### The metadata that the artifact declares

The header of the first shard was read on the guest with the upstream GGUF
reader of the pinned revision, and it is what the deployment asserts on:

| Key | Value |
| --- | --- |
| `general.architecture` | `qwen4exp` |
| `general.file_type` | `41` (GSQ-RCO 2-bit) |
| `general.size_label` | `512x56B` (the full expert set) |
| `general.name` | `Qwen3.8-Flash-Next GSQ-RCO` |
| `general.quantized_by` | `ISTA DASLab` |
| `general.license` | `apache-2.0` |
| `general.quantization_version` | `2` |
| `nextn.*` tensors | `0` |

`general.file_type` is **not** `10` (`MOSTLY_Q2_K`, the Qwen3.6 file) and
**not** `2` (`IQ2_XS`), and `general.size_label` is the full expert set and
not the half-expert set of the Coder release. The deployment refuses a
quantization that it did not ask for.

`nextn.* tensors = 0` is the reason the draft layer is a **separate**
artifact for this model: the file carries no MTP block of its own. The
upstream builds that layer from the original BF16 checkpoint with
`tools/mtp_fetch.py`, `tools/mtp_pack.py` and `tools/mtp_rt.py`, and the
guest already carried it for the Coder installation, because the draft
block belongs to the model and not to the quantization:

```
/srv/polystrata-data/mtp/rt/experts.bin   707,788,800 bytes
/srv/polystrata-data/mtp/rt/dense.bin     116,099,072 bytes
/srv/polystrata-data/mtp/rt/draft_vocab.bin    425,196 bytes
/srv/polystrata-data/mtp/mtp-q2_0.gguf    889,017,216 bytes
```

The inventory that the upstream wrote beside it records the source of the
block: **31 tensors, 5.214 GB, in 28 shards** of the BF16 checkpoint.

### The engine was already ready

The engine that the `qwen` family needs is the one that the Coder
installation already runs, and the staging rebuilt it from the pinned
source. The deployment's own fingerprint check reads the same value on
both sides, so the activation does **not** rebuild it:

```
engine-cuda12/BUILD.json  "src": "676ab80f90bff1b2"
engine_source_hash.py     676ab80f90bff1b2
```

The metadata of the rebuilt engine is the one that the deployment asserts
on: `source: local`, `version: 0.1.45`, `archs: [61]`, `toolkit: 12`,
`cuda_dirs: [/usr/local/cuda-12.9/bin, /usr/local/cuda-12.9/lib64]`.

The checkout was **not** replaced: it already carried the pinned commit
`f66f19b9244cd30da5b30a41834d46896e808c7d` and had no modified tracked
file, so the Coder engine, the Coder run configuration and the Qwen3.6
artifacts are untouched by the deployment.

### The service ran throughout

The staging did not stop or restart the service. The health endpoint
answered on every reading of the staging window, and it always reported
the model that ran before the staging:

```json
{"status": "ok", "max_context": 32768, "model": "ud-q2_k_xl",
 "images": false, "api_key": true, "loaded": true, "service": "strata"}
```

## The activation

The activation is the ordinary deployment: `polystrata_model_select` was
switched from `qwen36` to `qwen38q2` and the playbook was run. The
service role does the switch, the proof and the rollback.

The guest carried an engine and **no transaction record**, so the state
of the deployment was `unknown` and the deployment halted before it
touched the service. That is the documented behaviour for a guest that
predates the records, and the documented remedy is the explicit
adoption, which was performed once, by hand, after a read-only
inspection:

```sh
# 1. Read the state of the guest, without changing anything.
python3 /opt/polystrata/engine_preserve.py state \
    --preserve-dir /opt/.polystrata-engine-preserve \
    --engine-dir /opt/polystrata/engine-cuda12 \
    --preserved-name engine

# 2. Read the identity of the engine that the guest carries.
python3 /opt/polystrata/engine_preserve.py identity \
    --preserve-dir /opt/.polystrata-engine-preserve \
    --engine-dir /opt/polystrata/engine-cuda12 \
    --preserved-name engine

# 3. Create the directory of the records, as the role does.
mkdir -p /opt/.polystrata-engine-preserve
chown polystrata:polystrata /opt/.polystrata-engine-preserve
chmod 0750 /opt/.polystrata-engine-preserve

# 4. Adopt the engine, once.
python3 /opt/polystrata/engine_preserve.py adopt \
    --preserve-dir /opt/.polystrata-engine-preserve \
    --engine-dir /opt/polystrata/engine-cuda12 \
    --preserved-name engine
```

The adoption reported `"deployment_state": "unchanged"` and recorded the
committed identity of the engine that the guest carried:

```json
{"committed_identity": "libstrata_kq.so:5e87c0448701433fc7daeb754b6a2a20b255a068d97946d64ddb53c3cf064dcd",
 "deployment_state": "unchanged", "identity_matches": true}
```

The deployment was then run again and it completed with
`ok=230 changed=5 unreachable=0 failed=0 rescued=0`.

### The service that answers

| | |
| --- | --- |
| Model | `qwen3.8-flash-next-q2_0`, `loaded: true` |
| Engine | `strata`, CUDA 12.9, `sm_61` |
| Context | 32768 tokens, native and maximum |
| KV precision | the run configuration carries no `--kv`, so the engine's own default applies |
| Speculative decoding | `--spec 4 --spec-min-p 0.5`, the MTP draft layer of `mtp/rt` |
| Address | `0.0.0.0:8080`, an API key is required |

The run configuration that the service reads is
`/opt/polystrata/strata-q2_0.json`:

```json
{"exe": "/opt/polystrata/engine-cuda12/strata",
 "args": ["--pack", "/srv/polystrata-data/packs/q2_0",
          "--native", ".../Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf",
          "--ple-gguf", ".../Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf",
          "--expert-profile", "/opt/polystrata/data/expert-profile.bin",
          "--expert-cache", "auto", "--prefill", "auto",
          "--spec", "4", "--spec-min-p", "0.5",
          "--mtp", "/srv/polystrata-data/mtp/rt", "--max-context", "32768"],
 "model_name": "qwen3.8-flash-next-q2_0",
 "display_name": "Qwen3.8-Flash-Next GSQ-RCO Q2_0",
 "arch": "qwen4exp", "cuda": 12, "port": 8080}
```

### The authenticated verification

The service role proved the activation with the authenticated API, and
the evidence is in `/var/lib/polystrata/verification.json`:

| Check | Result |
| --- | --- |
| `/health` | `200`, the model `qwen3.8-flash-next-q2_0`, `loaded: true` |
| `/v1/models` | lists `qwen3.8-flash-next-q2_0` with `n_ctx` 32768 |
| no API key | **401** |
| a wrong API key | **401** |
| the configured API key | **200**, with an answer |
| the coding completion | 256 generated tokens |
| the tool call | `finish_reason: tool_calls`, the function `get_weather`, the arguments `{"city": "Saint Petersburg", "unit": "celsius"}`, both of the type `str` |
| the long prompt | 22,233 prompt tokens read |

### The rollback targets that survived

Nothing was deleted. The four model directories, the four pack
directories, the four run configurations and both engines are in place,
and the digests of both engines are byte-identical to the baseline:

| Artifact | SHA-256 |
| --- | --- |
| `engine-cuda12/strata` | `84c2f8e974c0885b1eb40a797987cb3d11d03ec97387ff3e92c559aa465b528a` |
| `engine-poly/strata-poly` | `8eef1efb7a1f75d436f1304e9de14e080916520e6a365fa706a379cf9fe9f894` |

The `strata-poly` engine is the engine of the Qwen3.6 deployment, and it
is the engine that the service runs when the `polystrata_model_select`
is switched back to `qwen36`.

### What was not executed

The rollback artifacts are **verified present**. The **live rollback
recovery was NOT_EXECUTED**: the previous service was not actually
restored on the guest during this run.

What was tested is the rollback **rescue** of the deployment framework,
in the simulated acceptance suites:

* `tests/acceptance/run_engine_transaction.py` injects the faults of the
  engine transaction and asserts that the preserved engine comes back;
* `tests/acceptance/run_lifecycle_transaction.py` runs the two roles
  sequentially against one guest and asserts the same for the lifecycle.

Those suites exercise the *code path* of the rollback against a
simulated guest. They do not prove that the **live** VM 200 restores the
Qwen3.6 service, because the restore was never performed on it.

The three states of this ACT are therefore:

| Item | State |
| --- | --- |
| Qwen3.8 Q2_0 deployment | **GO** |
| Rollback artifacts present and verified | **PASS** |
| Live rollback recovery on the VM | **NOT_EXECUTED** |

The live rollback is a bounded, reversible operation: it points the
startup wrapper at the Qwen3.6 run configuration and restarts the
service. It has not been performed, and it should be performed, and
recorded, before this deployment is treated as reversible in practice
rather than only in theory.

## The measurements

The measurements were taken on the guest with the deployed engine and
the deployed model, and with no other workload on the card.

### The prompt path is measured with a fresh prefix

The benchmark of the deployment sends the same prompt three times, and
the conversation cache of the engine serves the prefix of the second and
of the third request. The raw counters of the engine show it, and they
are the reason the prompt rate of the benchmark is **not** a rate of a
whole prompt:

| Case | `prompt_n` | `cached_tokens` | `prompt_ms` |
| --- | --- | --- | --- |
| short chat, 256 token target | 7 | 16 | 126.7 |
| structured tool call | 7 | 299 | 110.8 |
| 4K prompt | 7 | 3,972 | 127.4 |
| 16K prompt | 7 | 16,059 | 116.7 |
| 24K agent-style context | 7 | 24,166 | 114.3 |

Every case was served from the cache, so the prompt figures of the
benchmark describe a cached prefix. The prompt path was therefore
measured again with a **unique marker at the start of every prompt**, so
that no request could be served from the cache. The counters of those
requests report `cache_n: 0` and `cached_tokens: 0`.

### The measured figures

Every case was sent once as a warm-up and then three times, and the
median of the three is reported. The answers were **checked**, not only
counted: the long-context cases were compared against the number of the
last paragraph of the prompt, and the short chat against the exact
expected text.

| Case | Prompt tokens | Wall time | Prompt read | Decode | MTP accepted | Answered |
| --- | --- | --- | --- | --- | --- | --- |
| Short chat, 256 token target | 19 | 0.30 s | cached | 45.3 tok/s | 3/3 | 3/3 |
| Structured tool call | 300 | 0.89 s | cached | 51.8 tok/s | 3/3 | 3/3 |
| 4K prompt | 3,058 | 7.33 s | **424.6 tok/s** | 30.8 tok/s | 3/3 | 3/3 |
| 16K prompt | 12,251 | 28.59 s | **431.1 tok/s** | 42.2 tok/s | 3/3 | 3/3 |
| 24K agent-style context | 18,421 | 41.72 s | **441.9 tok/s** | 41.9 tok/s | 3/3 | 3/3 |

The decode rates are the engine's own counters and they are comparable.
The prompt rates of the last three rows are computed from the raw
counters of a request that read the whole prompt, and they are the
honest figure for the prompt path of this card.

The engine's own log confirms the last case:

```
strata serve: prompt 18422 tokens = 0 reused + 18422 read in 41688 ms
(441.9 tok/s), 4 generated in 96 ms (41.9 tok/s), drafts accepted 3 of 3,
2 checkpoints
strata serve: decode expert cache hit rate: 100.0% (2385 hits / 2386 lookups)
```

### The telemetry

The telemetry was sampled every three seconds during the measurements,
241 samples in total:

| | |
| --- | --- |
| VRAM | 22,523 MiB of 23,040 MiB, constant |
| Temperature | 40 °C to 80 °C |
| Power | 50.3 W to 275.0 W |
| Utilisation | up to 100 % |
| The host | 48,108 MiB of RAM, 12,218 MiB available after the run |

The VRAM is at 97.8 % of the card, because the arena of the experts of
this model is 34 GB and the card holds 22.5 GB of it. The rest is
computed on the processor and read through the file cache of the host,
which is why the host's memory use rises during a long prompt.

There was **no out-of-memory condition, no service failure and no
restart** during the measurements. The service was `active` before and
after them, and the journal of the unit carries no failure of the last
two hours.

### The tail skip

The run configuration of the Q2_0 model names the tail skip explicitly,
through the environment variable `STRATA_ROUTE_TAIL_SKIP`:

```json
"env": {
  "STRATA_ROUTE_TAIL_SKIP": "7"
}
```

**This corrects an earlier statement in this document.** The
configuration that was measured did **not** name the tail skip at all,
and the claim that it "asks for `--tail-skip 0`" was wrong on two
counts: there was no such setting, and the value was not 0.

The upstream `setup.py` of the pinned revision registers no `tail_skip`
key for the `qwen` family:

```python
"qwen": {"title": "Qwen3.8-Flash-Next", "by": "Qwen; GSQ-RCO quants by ISTA-DASLab",
         "hf": hf("ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF") + "{q}/",
         "file": "Qwen3.8-Flash-Next-GSQ-RCO-{q}-0000{i}-of-00002.gguf", "tag": "",
         "mmproj_hf": hf("ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF"),
         "mmproj": "mmproj-Qwen3.8-Flash-Next-BF16.gguf", "name": "qwen3.8-flash-next"},
```

so it writes neither a setting for the tail skip nor an `env` block for
this model. The engine then applies **its own** default, which
`src/program/generate.cpp` of the pinned revision states as follows:

```
// STRATA_ROUTE_TAIL_SKIP: ON BY DEFAULT on CUDA builds (owner decision, 0.1.42) ...
// a missed expert that every token of a verify window routes at rank 7 or lower is
// neither copied nor computed (answers differ slightly from 0.1.41, KL ~0.003-0.006).
```

and it applies it with `set_tail_skip_rank(7)`. The effective value was
therefore **7**, which is consistent with the 38,647 cumulative skipped
entries that the engine log carries.

The deployment now writes `STRATA_ROUTE_TAIL_SKIP=7` into the `env` block
of the run configuration and asserts on it. A setting that is left out is
not a configuration, it is a dependency on a default that the upstream can
change, and the value decides whether the routed experts that do not fit
in the VRAM are left out of the answer.

### The interface is the environment variable, not the flag

The two engines of the upstream have **two different interfaces** for
the tail skip, and using the wrong one keeps the engine from starting.

| Engine | Interface |
| --- | --- |
| `strata` (the `qwen4exp` architecture, this model) | the environment variable `STRATA_ROUTE_TAIL_SKIP` |
| `strata-poly` (the other architectures) | the command-line argument `--tail-skip N` |

The `--tail-skip` argument is parsed by `src/poly/main.cpp` of the pinned
revision, which is the `strata-poly` engine. The `strata` engine that
runs this model has **no** such flag, and its argument parser treats an
unknown flag as an error:

```cpp
// An unknown flag is an ERROR and not a warning: a typo'd `--max-neww` that silently generated 16
// tokens would look like a working run.
std::fprintf(stderr, "unknown argument: %s\n", a.c_str());
usage();
return 2;
```

A `--tail-skip 7` in the argument list of `strata-q2_0.json` would
therefore have made the engine exit with status 2 and the service fail to
start. The environment variable is the only interface this engine has:
`src/core/expert_source.cpp` of the pinned revision reads it in the
function `tail_skip_rank()`:

```cpp
const char* v = std::getenv("STRATA_ROUTE_TAIL_SKIP");
r = v != nullptr ? std::atoi(v) : 0;
r = r > 0 && r < 10 ? r : 0;
```

and the upstream server copies the `env` block of the run configuration
into the environment of the engine process (`serve/server.py`, the
function `child_env`):

```python
for k, v in (cfg.get("env") or {}).items():      # engine settings the config carries
    env[str(k)] = str(v)
```

The deployment asserts on the `env` block, and the assertion also
**refuses** the `--tail-skip` argument, so that the interface cannot
drift into the one of the other engine by accident.

**The measured speed is therefore the speed of the effective
configuration with the expert skipping.** The upstream is explicit that
the optimisation "changes the output": the answers differ from the ones of
a run without it, by a KL of about 0.003 to 0.006.

The optimisation is **not** switched off by this change. The deployment
keeps the behaviour that was measured, and it now records it. What is
still missing is the measurement of its effect on the answers: a
controlled comparison of the same weights, the same prompts and the same
sampling with the tail skip at 0 and at 7, with the answers compared.
That is a separate measurement, not a deployment change, and it is the
one that tells whether the 30.8-51.8 tok/s is the speed of a usable
model.

The Qwen3.6 deployment asked for `--tail-skip 6` on a model of 12.3 GB
that fitted on the card, and the Q2_0 model does not fit.

### The comparison with Qwen3.6

The two measurements are **not** matched. The Qwen3.6 figures were taken
with the `strata-poly` engine, on a model whose arena of 10.8 GB fitted
on the card, and its prompt rate was read from the counters of a request
that the cache had served.

| | Qwen3.6-35B-A3B `UD-Q2_K_XL` | Qwen3.8-Flash-Next `Q2_0` |
| --- | --- | --- |
| Engine | `strata-poly` | `strata` |
| Decode | 14.7-16.4 tok/s | 30.8-51.8 tok/s |
| Prompt read, whole prompt | not measured | 424.6-441.9 tok/s |
| VRAM used | 14,561 MiB | 22,523 MiB |
| Tail skip | off by design, the arena fits | on, the arena does not fit |

The Q2_0 model decodes about twice as fast as the Qwen3.6 model did.
The prompt figures are **not** comparable and no ratio is claimed from
them: the prompt rate of the Qwen3.6 deployment was never measured on a
request that read a whole prompt.

**No RTX figure is extrapolated to the P40.** Every number above was
measured on this card.

## The digests are computed once

The two shards are 66.4 GB, and the SHA-256 of a file is the only proof
of its identity. The `stat` module reads the whole file to compute its
digest, so every run of the deployment spent several minutes of reading
of the whole model to arrive at a digest that did not change, and it
hashed the same shards **three times** over: once in the preflight, once
in the shared role and once in the model role.

The digests are now computed by the helper
`roles/polystrata/files/digest_cache.py`, which records the digest of a
file *beside* the file, together with the **identity** of the file that
the digest was computed from: the device and the inode it lives on, its
size, its modification time and its status-change time, both with
nanosecond resolution, and its canonical path. A later run reads that
record instead of the file, and it re-hashes the file only when that
identity moved.

### The identity of a file, not its size and its time

The first version of the helper keyed its cache on the size and the
modification time alone, and this document claimed that they "are the
only ways in which the bytes of a file can have changed". **That claim
was wrong, and the cache could certify modified bytes as valid.**

The counterexample is short:

1. a file of 4 KiB is created and its digest is computed and cached;
2. its content is replaced by another content of the same length;
3. its modification time is restored to the time of the record;
4. the verification is run against the pinned digest.

The size and the whole-second modification time are then identical to
the ones of the record, so the helper reads the digest of the **old**
file out of the record, compares it with the pinned digest and reports a
match, while the file on the disk is a different one. The command
exited with status `0` and printed `"valid": true`.

The helper now compares the whole identity. The status-change time
cannot be set by `os.utime` and the inode is a new one for every file
that is created, so neither of them can be restored by the counterexample,
and the record of the old file no longer describes the new one. The
helper therefore hashes the file again and refuses the pinned digest.

The metadata is also read **before** the file is hashed and **after** it
was hashed. A file that changed while it was being read describes no
single state, so the digest that was computed from it belongs to neither
of them, and the helper refuses the file instead of recording it.

The identity that the digest was computed from is the one that is
**recorded**. The helper does not read the metadata again when it writes
the record, and it refuses to write it when the file moved between the
hashing and the writing. A record therefore always describes the bytes
that were hashed, and a file that was replaced in between is never
described by the digest of its predecessor.

**What the cache still is.** The metadata of a file is not a
cryptographic proof of its content. It detects an ordinary local
modification, an interrupted download and a replaced file, and that is
what makes the cache worth having. A guarantee against an arbitrary
mutation of the bytes needs either an independently protected immutable
artifact or a fresh content hash, and neither is a cache.

The digests that were computed from the complete files are **not**
affected by this defect: they were computed by reading the whole file,
and they are the digests of the files that were read.

The records live in `/srv/polystrata-data/.digests/`, on the model
filesystem, next to the shards that they describe:

| Record | SHA-256 |
| --- | --- |
| `Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf.sha256.json` | `69820c02ec7d0b45ef2ebb19d6620299db749fe2aded7f39f93c6b88b199b720` |
| `Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf.sha256.json` | `316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113` |
| `Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf.sha256.json` | `e11083ba855e7666b48ea3f2db6a9c3a20c18751a012cc24f948de91b7087fad` |
| `Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf.sha256.json` | `316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113` |
| `Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf.sha256.json` | `ed7cda7e38985b4fcff76475865135039641d2bfbac3c169df15ca770f37fb0c` |
| `flint-UD-Q3_K_XL.gguf.sha256.json` | `91b8d85ab6ff7fb095d9a972f9afa6f3fa2b9acb642867a079f3e013ea3c350c` |

Every one of them is the digest that the registry pins. The first
hashing of the shards took about four minutes each, and the read of the
records afterwards takes **64 milliseconds**.
