# The PolyStrata inference service

This document describes the running state of the inference service on the
Ubuntu inference VM 200 (`ubuntu-inference-01`, `192.168.50.239`) and the
operations that it needs. The deployment itself is in `ansible/`; see
`ansible/README.md` for the management of the secret, the authentication and
the model.

## What runs

| | |
| --- | --- |
| Service | `polystrata.service`, enabled and started at boot |
| Address | `127.0.0.1:8080`, or `0.0.0.0:8080` when it is exposed to the LAN |
| Model | Qwen3.6-35B-A3B, `UD-Q2_K_XL` |
| Engine | `strata-poly`, CUDA 12.9, compiled for `sm_61` |
| GPU | Tesla P40, compute capability 6.1, 23,040 MiB |
| Authentication | an API key, delivered through a systemd credential |

## The model

The model is selected declaratively. The registry in
`ansible/inventory/group_vars/inference.yml` carries the metadata of every
known model, and `polystrata_model_select` names the entry that the
deployment activates:

| Entry | Model | Engine | Artifact | Rollback |
| --- | --- | --- | --- | --- |
| `qwen36` | Qwen3.6-35B-A3B `UD-Q2_K_XL` | `strata-poly` | `unsloth/Qwen3.6-35B-A3B-MTP-GGUF` | the immediate target |
| `flint` | Flint 40B-A2.5B `UD-Q3_K_XL` | `strata-poly` | `unsloth/flint-GGUF` | the second target |

To go back to Flint, set `polystrata_model_select: flint` and run the
playbook again. The artifacts of both models and of the Coder installation
stay on the model filesystem, so the switch needs no download.

### The artifact of Qwen3.6

The artifact is fetched from `unsloth/Qwen3.6-35B-A3B-MTP-GGUF` and not from
`unsloth/Qwen3.6-35B-A3B-GGUF`, which the deployment plan named. The
headers of both files were read with the upstream GGUF reader:

| | plain repository | MTP repository |
| --- | --- | --- |
| `general.architecture` | `qwen35moe` | `qwen35moe` |
| `general.file_type` | 10 (`MOSTLY_Q2_K`) | 10 (`MOSTLY_Q2_K`) |
| `qwen35moe.nextn_predict_layers` | absent | 1 |
| `nextn.*` tensors | 0 | 4 |

The plain repository carries no MTP block, so it cannot satisfy the
embedded-MTP requirement. The MTP repository is also the artifact that the
pinned PolyStrata revision names for the `qwen36` family, and its size and
digest are the ones that revision carries:

* revision `5bc3e238d916f48a861bac2f8a1990a0e9b7e98d`;
* size `12574128416` bytes;
* SHA-256 `ed7cda7e38985b4fcff76475865135039641d2bfbac3c169df15ca770f37fb0c`.

### The engine

The engine is compiled from the pinned upstream revision
`f66f19b9244cd30da5b30a41834d46896e808c7d` ("Merge PR 87: build
strata-poly for Pascal sm_60 again"). The revision that was deployed before
this change, `f096adb0c2739b6348a5c69f94dfb09737c4b044`, carries the
model families but calls `__dp4a` and asks cuBLAS for a tensor-core
algorithm that the Tesla P40 does not have. The pinned revision replaces
both with a form that the card supports, and the difference in the engine
is seven files with 197 inserted and 60 deleted lines.

`engine-poly/BUILD.json` records the fingerprint of the source that the
engine was compiled from. The deployment compares it with the fingerprint
of the checkout and compiles the engine again when the two differ, so an
engine of an older revision is never taken for a ready one.

The API is the OpenAI-compatible one:

```sh
curl -sS http://127.0.0.1:8080/v1/models \
    -H "Authorization: Bearer $POLYSTRATA_API_KEY" | jq .
```

`/health` is the one endpoint that does not need the key. It reports
`"api_key": true` when the service requires authentication, which is what
the deployment checks before it exposes the service.

## The API key

The key is a managed secret. On the guest it is a root-owned file with mode
`0400` at `/etc/polystrata-credentials/api-key`, and systemd hands it to
the service as a credential named `polystrata-api-key`. The service
account cannot read the file.

To use the service from the host, an operator reads the key with the
account that administers the guest:

```sh
sudo -n cat /etc/polystrata-credentials/api-key
```

The key is never an argument of the unit and never in the process table.
Do not paste it into a ticket, into a chat or into a log.

## The GPU

```sh
nvidia-smi --query-gpu=name,compute_cap,temperature.gpu,memory.used,memory.total --format=csv
```

The service holds the model's experts in the VRAM of the card and reads the
rest through the OS file cache, so the memory use follows the size of the
model. The temperature is the one of the card, not of the host.

## The rollback target

The Qwen3.8 Coder installation stays in place:

* the `strata` engine in `/opt/polystrata/engine-cuda12/`;
* the run configuration `/opt/polystrata/strata-coder-iq1_m.json`;
* the two model shards in `/srv/polystrata-data/models/coder-IQ1_M/`.

To fall back to it, point the startup wrapper at the Coder run configuration
and restart the service. The wrapper is the file that names the
configuration, not the unit:

```sh
sudo -n sed -i 's|strata-flint-ud_q3_k_xl.json|strata-coder-iq1_m.json|' \
    /usr/local/sbin/polystrata-start
sudo -n systemctl restart polystrata.service
```

The Coder model answers the same request, the same API key applies and the
authentication still refuses the requests that carry no key. To return to
Flint, reverse the substitution and restart the service again, or run the
deployment, which writes the wrapper from the template.

## The automatic rollback

The deployment records the model that runs and the unit that starts it
before it touches the service. If the activation fails, the rescue of the
service role writes that unit back, restarts the service and proves the
authenticated inference on the restored model. The failure of the
activation and the result of the rollback are reported separately.

The rollback covers the **whole** activation. The model listing, the
three authentication cases, the structured tool call, the coding
completion and the long prompt are inside the same transaction as the
health check, so a model that comes up and answers the health endpoint
but refuses the authenticated requests, or that answers the wrong model,
is rolled back like any other failed activation. The verification
evidence is written after the transaction, so a rollback leaves a record
of what was measured and of what was restored.

The unit is the thing that carries the rollback. Its `ConditionPathExists`
names the run configuration of the model, so a service that is pointed at a
configuration that does not exist refuses to start instead of serving
another model. That refusal is what the rescue reacts to.

### The engine build rolls back too

The engine that runs is an open file of the running process, so the
upstream procedure cannot copy over it. The deployment therefore moves
the engine directory aside before the build and restores it when the
build or its proof fails. A move does not change the inode, so the
running process keeps the engine it already has and the service is never
stopped by a build. A failed build leaves the guest with a working
inference service on the model that ran before, and the deployment stops
with the reason of the failure.

## The measurements

The measurements below were taken on the guest with the deployed engine
and the deployed model. Every case was sent once as a warm-up and then
three times, and the median of the three is reported.

### What the figures do and do not show

The table reports two different things, and they must not be read as one.

The **decode** column is the rate at which the model wrote the answer.
It is the engine's own counter and it is comparable.

The **prompt read** column was the rate that the server computed, and it
is **not** comparable, because it is not a rate of the whole prompt. The
server computes it as `prompt_n / prompt_ms`, where `prompt_n` is the
number of prompt tokens the engine actually *read* and `prompt_ms` is
the engine's own clock for the read. When the conversation cache already
held the prefix of the prompt, `prompt_n` is small while `prompt_ms`
still covers the whole read, and the rate collapses. The deployment
therefore records `prompt_n`, `prompt_ms`, `cache_n` and `cached_tokens`
of every request beside the wall time, so that a slow prefill can be
told apart from a prompt that was mostly served from the cache.

The **correct** column counts the cases whose answer was *checked*. The
benchmark used for these figures only checked that a reply carried an
answer and was not cut short, so it measured availability and not
accuracy: the figures are a throughput smoke test. The benchmark now
checks the answer itself (the long-context cases against the number of
the last paragraph of the prompt, the short chat against the exact
expected text) and exits non-zero when a case fails, so that a wrong
answer can no longer be reported as a pass.

| Case | Prompt tokens | Decode | Prompt read | MTP accepted | Answered |
| --- | --- | --- | --- | --- | --- |
| Short chat, 256 token target | 23 | 16.4 tokens/s | 10.0 tokens/s | 5/5 | 3/3 |
| Structured tool call | 300 | 14.4 tokens/s | 9.9 tokens/s | 28/29 | 3/3 |
| 4K prompt | 3,973 | 15.5 tokens/s | 9.9 tokens/s | 6/6 | 3/3 |
| 16K prompt | 16,060 | 15.0 tokens/s | 9.6 tokens/s | 7/7 | 3/3 |
| 24K agent-style context | 24,167 | 14.7 tokens/s | 9.5 tokens/s | 7/7 | 3/3 |

The expert cache reported a hit rate of 100 %. The GPU held 14,561 MiB of
23,040 MiB at 36–37 °C and 49.8–55.2 W, and the host had 29 GiB of the
32 GiB of its memory available.

### The prompt rate needs reconciling

The dashboard reported about 992 tokens/s for a prompt of 20,320 tokens
that produced 261 tokens in 42.3 seconds. Those numbers are internally
consistent: a prefill of about 20.5 seconds and a decode of about 21.8
seconds at 12 tokens/s add up to the 42.3 seconds.

The benchmark reports 9.5 to 10 tokens/s for the prompt path instead,
which is a hundredfold away from 992. The two figures were taken under
different cache conditions, and the raw counters above are what decides
between them. The deployment does not conclude that Qwen3.6 reads a
prompt more slowly than Flint: the comparison is not a matched
measurement and the prompt rate of the benchmark is not the rate of a
whole prompt.

### The comparison with Flint

The Flint figures are the ones that the migration document recorded, so
they are historical and not matched: they were taken with the thinking of
the model enabled, and the Qwen3.6 figures above were taken with it
disabled.

| | Flint 40B-A2.5B UD-Q3_K_XL | Qwen3.6-35B-A3B UD-Q2_K_XL |
| --- | --- | --- |
| Decode | 12.1 tokens/s | 14.7–16.4 tokens/s |
| Prompt read | 14.1 tokens/s | 9.5–10.0 tokens/s |
| Expert cache | 100 % | 100 % |
| VRAM used | 19,449–19,643 MiB | 14,561 MiB |
| Temperature | 35–37 °C | 36–37 °C |

The decode rate of Qwen3.6 is the higher one, and it is the higher one
without the thinking, so the two figures are not the same measurement. The
prompt path is not comparable until the raw counters reconcile it. The
new model needs less of the card and less of the host's memory, so it
leaves more room for the expert cache and for the workload beside the
service.

### The tail skip of the engine

The run configuration asks the engine for `--tail-skip 6`, which leaves
the experts that are not in VRAM out of the answer. The upstream
documentation says that the optimisation is **not applied when every
expert is resident in VRAM**, because then nothing is missed, and that
the upstream's own comparison against llama.cpp was performed without
omitted experts.

The deployment observes this instead of assuming it: the engine's request
log carries the line `route tail skip: N missed experts skipped` while
the optimisation is active. The verification reads that counter and
records it in `/var/lib/polystrata/verification.json` under
`tail_skip`, so that the state of the optimisation is a measured fact
and not a belief.

The configuration is **not** changed on theoretical grounds. A
controlled comparison would run the same weights, the same prompts and
the same sampling with `--tail-skip 0` and with `--tail-skip 6`, and
compare the answers; that is a separate measurement, not a deployment
change.

## Application uninstall (preserve model storage)

1. Stop and disable the service: `sudo systemctl disable --now polystrata.service`.
2. Remove `/etc/systemd/system/polystrata.service` and run
   `sudo systemctl daemon-reload`.
3. Remove the credential directory:
   `sudo rm -rf /etc/polystrata-credentials` and the wrapper
   `sudo rm -f /usr/local/sbin/polystrata-start`.
4. Remove the service account and the application directory:
   `sudo userdel polystrata` and `sudo rm -rf /opt/polystrata`.
   Leave `/srv/polystrata-data` and its mounted 300 GB filesystem untouched;
   they contain the Flint and Coder model data.
5. Remove the CUDA repository keyring and the versioned CUDA 12.9 packages,
   then the NVIDIA 580 server driver packages, using an explicit reviewed
   package removal. Do not purge unrelated packages or the branch
   automatically.
6. Reboot the guest and verify SSH, cloud-init and QEMU Guest Agent.

The OpenTofu PCI mapping, the VM definition and the model disk are not
rollback targets of this Ansible deployment.

## The firewall

The guest's firewall denies the incoming traffic by default and opens the
PolyStrata port and SSH from the trusted LAN only:

```sh
sudo -n ufw status verbose
```

The trusted LAN is `inference_trusted_lan_cidr` in the group scope. A host
outside that network cannot reach the service, whatever the API key says.

## The evidence

The deployment writes its verification evidence to
`/var/lib/polystrata/verification.json`: the health of the API, the
published models, a completion, the three authentication cases, the token
counts of the coding and the long-prompt requests, the tool call and the
GPU telemetry before and after the inference.

```sh
sudo -n jq . /var/lib/polystrata/verification.json
```
