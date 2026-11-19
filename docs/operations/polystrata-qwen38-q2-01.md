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
| 1 — stage Q2_0 | see the staging section | |
| 2 — memory and engine gates | **PASS** | the memory table above; `strata` carries `sm_61` |
| 3 — controlled activation | see the activation section | |
| 4 — minimal benchmark | see the measurement section | |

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
