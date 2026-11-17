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
ansible-inventory -i inventory/homelab.ini --list
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --syntax-check
ansible-lint
python3 -m unittest discover -s tests -p 'test_*.py' -v
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml
```

For the required Mac SSH agent socket:

```sh
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
```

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

Preflight reports configured VM RAM separately from usable guest RAM after
kernel reservations. It fails when either is below 32 GiB. Disk capacity is
measured in bytes on the filesystem backing `/srv/polystrata-data` and compared
with the selected model's requirement: about 58.4 GB for Coder IQ1_M, plus
about 8 GB for the MTP draft layer and about 15 GB for the CUDA toolchain,
source and build caches (81.4 GB total). Fix a deficit in a separately approved
OpenTofu change (VM memory, disk expansion, or an additional disk); this
playbook never repartitions a disk.

If the GPU or proprietary driver cannot initialize, the API cannot become
healthy, or SSH does not recover after the required guest reboot, the playbook
fails and does not claim a complete deployment.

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
