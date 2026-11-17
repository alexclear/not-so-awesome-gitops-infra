# PolyStrata inference server (Ansible)

This directory manages only the Ubuntu guest at `192.168.50.239` (OpenTofu VM
200). The Proxmox host, VM definition and PCI mapping remain OpenTofu-managed and
are not modified by this playbook.

## Requirements

* macOS control host with Ansible Core and `ansible-lint` installed.
* SSH public-key access for `ubuntu@192.168.50.239`; the key must be available
  through the local SSH agent. No private key, password or token belongs in
  this repository.
* The guest address is currently DHCP-assigned. If it changes, update
  `inventory/homelab.ini`; this ACT does not alter guest networking.

Run from this directory:

```sh
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
ansible-inventory -i inventory/homelab.ini --list
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --syntax-check
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --list-tasks --tags preflight
ansible-lint
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

## Live deployment

The deployment runs on a macOS control host with a working SSH agent. It
installs packages on the guest, performs at most one guest reboot and starts
the service. It does not change the Proxmox host or the VM definition.

```sh
cd ansible
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml
```

A read-only preflight that changes nothing on the guest:

```sh
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --tags preflight
```

## Tag isolation

`--tags preflight` selects only read-only checks. The preflight tasks carry
the `preflight` tag and the installing tasks carry the `base` tag; no role
declares a role-level tag, so an installing task can never inherit
`preflight` from its role. The playbook uses a single play, so every check
is selected exactly once. Verify the selection before every deployment:

```sh
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --list-tasks --tags preflight
```

The selected list must contain no package install, no download, no reboot and
no service change. The local test suite asserts this.

## Managed state

* Ubuntu 24.04 x86_64 guest only.
* Proprietary NVIDIA 580 server driver for the passed-through Tesla P40.
* NVIDIA's authenticated CUDA 12.9 repository and minimal toolkit packages.
* PolyStrata at upstream commit
  `7a6c098362d014cd7a0b498897ae387635169c41`, under `/opt/polystrata`.
* Coder IQ1_M model under `/srv/polystrata-data`, pinned to Hugging Face
  revision `5348543e0147355ac9cbcb031184a3546350988e`.
* `polystrata.service`, bound only to `127.0.0.1:8080`.

The driver and toolkit are pinned independently: the driver to the Ubuntu
`580-server` branch and CUDA to versioned `12.9` packages. The unversioned
`cuda` metapackage, open NVIDIA driver packages and CUDA 13 are prohibited.

## Capacity and failure policy

Preflight keeps three memory quantities apart. The *configured* capacity is
the declarative VM memory of OpenTofu VM 200 (`memory_mb = 32768`, that is
32 GiB); the guest exposes no standard DMI attribute for the configured size,
so the known declarative allocation is the source of that capacity. The
*usable* memory is the guest's `MemTotal` after the kernel's own
reservations, and the *workload* budget is the selected model's runtime
requirement, which is not a capacity threshold.

PolyStrata documents 32 GB of system RAM for IQ1_M. A guest that is
configured with 32 GiB and reports a slightly smaller `MemTotal` because the
kernel reserved memory satisfies that requirement and must not fail the
deployment. A guest that is materially smaller, or that cannot expose the
configured capacity, fails the preflight with the measured deficit. Fix a
deficit in a separately approved OpenTofu change (VM memory, disk expansion,
or an additional disk); this playbook never repartitions a disk.

Disk capacity is measured in bytes on the filesystem backing
`/srv/polystrata-data` and compared with the selected model's requirement:
about 58.4 GB for Coder IQ1_M, plus about 8 GB for the MTP draft layer and
about 15 GB for the CUDA toolchain, source and build caches (81.4 GB total).

If the GPU or proprietary driver cannot initialize, the API cannot become
healthy, or SSH does not recover after the required guest reboot, the playbook
fails and does not claim a complete deployment.

## Idempotency

A second run over an unchanged installation must not install, reboot,
download or restart anything. The installation decision is derived from the
checked-out commit, the engine metadata, the model configuration and the
SHA-256 digest of every pinned model shard, so a valid installation skips
`setup.sh` and the model download entirely. The verification evidence
compares the recorded payload without its volatile timestamp, so unchanged
evidence is not rewritten and does not trigger a service restart. The
`daemon-reload` of the service unit follows the unit template change only.

## NVIDIA driver activation

The first `nvidia-smi` invocation is a readiness probe, not a success
criterion. If the newly installed proprietary module is not yet active, the
playbook performs the single permitted guest reboot, reconnects and then
validates `nvidia-smi` strictly. A probe that fails without a package change
is an unexpected failure and stays visible.

A repeat run accepts the deployment's own managed 580 server packages. A
different driver branch, an open kernel module package or inconsistent
dependency versions are rejected by the preflight and must be resolved
explicitly.

## Rollback

1. Stop and disable the service: `sudo systemctl disable --now polystrata.service`.
2. Remove `/etc/systemd/system/polystrata.service` and run `sudo systemctl daemon-reload`.
3. Remove the service account and managed guest directories only after backing
   up the model if it must be retained:
   `sudo userdel polystrata` and `sudo rm -rf /opt/polystrata /srv/polystrata-data`.
4. Remove the CUDA repository keyring and versioned CUDA 12.9 packages, then
   the NVIDIA 580 server driver packages, using an explicit reviewed package
   removal. Do not purge unrelated packages or branch automatically.
5. Reboot the guest and verify SSH, cloud-init and QEMU Guest Agent.

The OpenTofu PCI mapping and VM definition are not rollback targets of this
Ansible deployment.
