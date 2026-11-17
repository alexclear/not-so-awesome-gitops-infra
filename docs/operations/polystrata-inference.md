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
| Model | Flint 40B-A2.5B, `UD-Q3_K_XL` |
| Engine | `strata-poly`, CUDA 12.9, compiled for `sm_61` |
| GPU | Tesla P40, compute capability 6.1, 23,040 MiB |
| Authentication | an API key, delivered through a systemd credential |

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

## The rollback of the deployment itself

1. Stop and disable the service: `sudo systemctl disable --now polystrata.service`.
2. Remove `/etc/systemd/system/polystrata.service` and run
   `sudo systemctl daemon-reload`.
3. Remove the credential directory:
   `sudo rm -rf /etc/polystrata-credentials` and the wrapper
   `sudo rm -f /usr/local/sbin/polystrata-start`.
4. Remove the service account and the managed guest directories only after
   backing up the model if it must be retained:
   `sudo userdel polystrata` and `sudo rm -rf /opt/polystrata /srv/polystrata-data`.
   The dedicated model disk itself is not removed by this rollback: unmount
   it with `sudo umount /srv/polystrata-data` and remove its `/etc/fstab`
   entry, but keep the filesystem and its data unless the disk is
   deliberately decommissioned.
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
