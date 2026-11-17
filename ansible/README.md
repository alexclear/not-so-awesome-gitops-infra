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
ansible-playbook -i inventory/homelab.ini playbooks/storage.yml --syntax-check
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --syntax-check
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --list-tasks --tags preflight
ansible-lint
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

## Storage layers

The guest has two storage layers, and each one is managed by exactly one
tool.

| Layer | Managed by | Resource |
| --- | --- | --- |
| VM definition and disks | OpenTofu (`pve-opentofu-ubuntu/`) | `scsi0` root disk, `scsi1` model disk |
| Filesystem and mount | Ansible (`roles/model_storage`) | ext4 at `/srv/polystrata-data` |

The 100 GB Ubuntu root disk keeps the operating system and the CUDA
toolchain. The 300 GB model disk carries the PolyStrata model shards. The
disk is created and attached by OpenTofu; Ansible never changes the VM
definition, the Proxmox host or the OpenTofu state.

### The dedicated model disk

The model disk is discovered by the serial `polystrata-models` that OpenTofu
sets on it. The device name inside the guest (`/dev/sdb` on the current
build) is a function of the enumeration order of the virtio disks and is
never assumed, never written down and never persisted in `/etc/fstab`.

The `model_storage` role is fail-closed:

* it selects only whole disks whose serial matches, and corroborates the
  serial with the measured size;
* it refuses zero candidates and more than one candidate, so an ambiguous
  device identity is an error rather than a guess;
* it refuses the root disk;
* it refuses a disk that is mounted anywhere other than the managed mount
  point `/srv/polystrata-data`. The mount points are read from `lsblk`,
  whose column is `MOUNTPOINTS` in the plural; a check that reads the
  singular `mountpoint` never sees a mount and would silently accept a
  disk that is already in use;
* it refuses a disk whose filesystem UUID differs from the UUID that
  `/etc/fstab` declares, and it refuses a disk that carries no UUID at all
  while a UUID is required, because the mount source is persisted by the
  filesystem UUID;
* it refuses the managed mount point when another device owns it, so that
  the role never mounts the model disk over the data of another device.
  The owner of a mount target is observed with
  `findmnt --output SOURCE,TARGET`;
* it accepts a disk that is **not mounted yet**, because the identity check
  runs before the role creates the filesystem and mounts it. A blank disk
  is formatted for the first time, and a disk that already holds the
  managed ext4 filesystem is mounted again. A disk that is not mounted is
  never refused on its own;
* it refuses a disk that carries a partition table, a filesystem signature
  or a UUID, so existing data is never overwritten — the independent blank
  check exists because `community.general.filesystem` cannot detect every
  existing data format;
* it creates the ext4 filesystem with `force: false`, only on the verified
  blank disk;
* it mounts the filesystem persistently by its **filesystem UUID** with
  `ansible.posix.mount` and `state: mounted`;
* it preserves the mount and the existing data on every subsequent run: a
  disk that already holds the managed ext4 filesystem is reused, not
  reformatted;
* it requires the model filesystem to be mounted before the PolyStrata
  installation continues.

The storage provisioning runs separately, before the read-only preflight:

```sh
cd ansible
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
ansible-playbook -i inventory/homelab.ini playbooks/storage.yml
```

Verify it on the guest:

```sh
findmnt /srv/polystrata-data
df -h /srv/polystrata-data
```

The `polystrata.yml` playbook runs the same role first, so a full
deployment cannot proceed without the model filesystem. The role is also
selected by the `storage` tag.

### The service depends on the model mount

The model shards live on the dedicated model filesystem, so the systemd
unit declares that dependency explicitly:

```ini
[Unit]
RequiresMountsFor=/srv/polystrata-data
AssertPathIsMountPoint=/srv/polystrata-data
```

`RequiresMountsFor=` pulls in the `srv-polystrata\x2ddata.mount` unit and
orders the service after it, so the service never starts before the model
filesystem is mounted. `AssertPathIsMountPoint=` refuses the start when the
path is an ordinary directory, so a missing mount is a visible startup
failure instead of a silent fallback to the root filesystem.

`ReadWritePaths=/srv/polystrata-data` alone is not enough: it grants the
write access but establishes no ordering against the mount. The effective
dependencies are observable on the guest:

```sh
systemctl show polystrata.service \
  -p RequiresMountsFor -p Requires -p After
```

The mount keeps its `nofail` option, so the guest still boots when the
data disk is unavailable; only PolyStrata refuses to start.

The upstream `setup.sh` downloads the two model shards (about 58 GB) and
then builds the MTP draft layer (about 8 GB) on the same filesystem. On the
observed link that is well over three hours, so
`polystrata_install_timeout` is six hours: the timeout has to cover the
download and the build together, not either of them alone. An interrupted
run leaves the download in place and the next run resumes it.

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
* The dedicated 300 GB model disk on `scsi1`, formatted as ext4 and mounted
  at `/srv/polystrata-data` by filesystem UUID.
* `polystrata.service`, bound only to `127.0.0.1:8080`.

The driver and toolkit are pinned independently: the driver to the Ubuntu
`580-server` branch and CUDA to versioned `12.9` packages. The unversioned
`cuda` metapackage, open NVIDIA driver packages and CUDA 13 are prohibited.

The upstream setup procedure also builds the model from the checked-out
source. The checkout must therefore be repeatable: the `git` module creates
its remote temporary directory *inside* the directory it works in, so a clone
straight into the installation directory leaves a staging directory behind
and the clone refuses the non-empty destination. The checkout therefore
clones into a sibling directory and moves it into place, and the ownership
of the installation directory is restored afterwards. The git commands that
read the repository run as the account that owns it, because git refuses a
repository that belongs to another user.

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

### Incremental disk capacity

The disk requirement is the space that the installation *still* needs, not a
fixed total. The preflight measures the free space of the filesystem that
backs the model directory and compares it with:

* the size of every model shard that is missing or invalid, less the bytes
  that a partially downloaded shard already occupies, so the occupied space
  is never counted twice;
* the MTP draft layer, if it is not in place;
* the transient space that one running download needs for the incomplete
  file that it renames into place, charged once and only when something has
  to be downloaded;
* the toolchain, source and build caches; and
* a documented safety margin.

The measurement is taken on the deepest existing ancestor of the model
directory, so it follows the dedicated model filesystem once it is mounted:
the 300 GB model disk is measured when it is in place, and the 100 GB root
disk is measured only while the model directory still lives there.

An installation that is already complete therefore needs only the toolchain
overhead and the margin, and a repeat run over the disk that the first run
filled succeeds. A disk that cannot hold the missing shard still fails with
the measured deficit.

If the GPU or proprietary driver cannot initialize, the API cannot become
healthy, or SSH does not recover after the required guest reboot, the playbook
fails and does not claim a complete deployment.

## Idempotency

A second run over an unchanged installation must not install, reboot,
download or restart anything. The installation decision is derived from the
checked-out commit, the engine metadata, the model configuration and the
SHA-256 digest of every pinned model shard, so a valid installation skips
`setup.sh` and the model download entirely. The `daemon-reload` of the
service unit follows the unit template change only.

The verification evidence is split into the stable state of the installation
and the per-run observations. The stable part - the health of the API and the
published model list - decides whether the managed configuration changed.
The per-run part - the verification timestamp, the inference response with
its identifier, creation time and token counts, and the GPU telemetry - is
retained as execution evidence but is not a change of the configuration. Two
successful verification runs therefore rewrite nothing and restart no
service.

## NVIDIA driver dependency closure

The preflight accepts the deployment's own managed proprietary 580 server
packages and their real Ubuntu 24.04 dependency closure: the DKMS package,
the kernel common, kernel source and compute utilities packages, the matching
libraries and the versioned firmware package. The closure is declared in
`group_vars/inference.yml` and mirrors
`tests/fixtures/nvidia_580_server_closure.json`, which records the
dependencies of the `nvidia-graphics-drivers-580-server` source package.

This is not a blanket `nvidia-*` allow rule. A package that is neither
managed nor a declared dependency is still a conflict, a different driver
branch is rejected, an open kernel module package is rejected, and an
installed closure member whose version does not satisfy the declared
constraint is rejected.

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
   The dedicated model disk itself is not removed by this rollback: unmount
   it with `sudo umount /srv/polystrata-data` and remove its `/etc/fstab`
   entry, but keep the filesystem and its data unless the disk is
   deliberately decommissioned.
4. Remove the CUDA repository keyring and versioned CUDA 12.9 packages, then
   the NVIDIA 580 server driver packages, using an explicit reviewed package
   removal. Do not purge unrelated packages or branch automatically.
5. Reboot the guest and verify SSH, cloud-init and QEMU Guest Agent.

The OpenTofu PCI mapping, the VM definition and the model disk are not
rollback targets of this Ansible deployment.
