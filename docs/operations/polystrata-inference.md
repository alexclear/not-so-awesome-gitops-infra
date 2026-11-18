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
