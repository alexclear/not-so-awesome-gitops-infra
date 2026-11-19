# PVE OpenTofu VM: ubuntu-inference-01

Minimal OpenTofu + bpg/proxmox v0.121.0 (OpenTofu >= 1.10) provisioning of an Ubuntu 24.04 LTS VM from an official Canonical cloud image, with an NVIDIA Tesla P40 (GP102GL) passed through from the Proxmox host. This is a VM-only project: it does not manage or reconfigure the ZFS pools, Proxmox storage objects, or network bridges. The GPU is attached declaratively via a Proxmox PCI hardware mapping; the host-side driver binding is handled by Proxmox itself.

## Host preflight (root shell on pve)

```sh
pveversion
pvesm status
cat /etc/pve/storage.cfg
pvesh get /storage/local --output-format json
pvesh get /storage/tank --output-format json
ip -br addr show vmbr0
qm status 200    # expected: QEMU configuration does not exist
pct status 200   # also check LXC; VMIDs are shared
pvesh get /cluster/nextid
lspci -nnk -s 03:00.0
```

`local` must permit `import`, while `tank` must permit `images`.

## Credentials

Prefer a dedicated `opentofu@pve` account with a restricted role and a token. A `PROXMOX_VE_API_TOKEN` is in the form `opentofu@pve!vm=SECRET`. Keep token and state private. **IMPORTANT:** `proxmox_download_file` specifically documents `Datastore.AllocateTemplate` plus `Sys.Audit` and `Sys.Modify` for the download-url operation. The earlier suggested `Sys.AccessNetwork`-only `TOFUDownload` role is therefore **not sufficient according to the provider documentation**. Grant only the documented minimum in an appropriately scoped role after inspecting the permissions/API error; do **not** grant `Administrator` by default. If you prefer to avoid `Sys.Modify` in the normal provisioning identity, stage the cloud image separately with an administrative workflow and use a data source/import-only pattern. See https://bpg.sh/docs/resources/download_file/.

Set variables on the **OpenTofu execution machine** (Mac/Linux workstation or dedicated IaC runner, not necessarily PVE):

```sh
export PROXMOX_VE_ENDPOINT='https://YOUR_PVE_HOST:8006/'
export PROXMOX_VE_API_TOKEN='opentofu@pve!vm=YOUR_SECRET'
# Only if you are using a self-signed TLS certificate:
export PROXMOX_VE_INSECURE=true
```

### TLS trust

`PROXMOX_VE_INSECURE=true` disables TLS verification and is acceptable only
for a self-signed certificate on a trusted management network. For anything
long-lived, install the PVE root CA on the execution machine instead and leave
`PROXMOX_VE_INSECURE` unset.

### Roles used on `pve`

The `opentofu@pve` identity is scoped by purpose-specific roles, listed in
`/etc/pve/user.cfg` and `/etc/pve/acl.cfg`. No `Administrator` role is granted.

| Role | Privileges | Purpose |
| --- | --- | --- |
| `TOFUVM` | `VM.Allocate`, `VM.Audit`, `VM.Config.*`, `VM.PowerMgmt`, `VM.GuestAgent.Audit` | manage VM 200 |
| `TOFUDownload` | `Sys.AccessNetwork`, `Sys.Audit`, `Sys.Modify` | download the cloud image (provider-documented minimum) |
| `TOFUStorage` | `Datastore.AllocateSpace`, `Datastore.AllocateTemplate`, `Datastore.Audit` | allocate space on `tank` / `local` |
| `TOFUNetwork` | `SDN.Use` | use the `localnetwork` zone / `vmbr0` |
| `TOFUMappingPci` | `Mapping.Audit`, `Mapping.Modify` | create/inspect PCI mappings under `/mapping/pci` |
| `TOFUMappingPciUse` | `Mapping.Use`, `Mapping.Modify` | assign the `tesla-p40` mapping to VM 200 |

`VM.GuestAgent.Audit` is **read-only** access to the guest agent (guest IP,
interfaces, OS info). Without it the provider cannot read the guest's network
interfaces and the plan/apply emits a `VM.GuestAgent.Audit` permission warning.
The write-capable guest-agent privileges (`VM.GuestAgent.FileWrite`,
`VM.GuestAgent.Unrestricted`, …) are deliberately **not** granted.

The two `TOFUMappingPci*` roles are scoped to the PCI mapping tree only; see
[Tesla P40 PCI passthrough](#tesla-p40-pci-passthrough) for the exact ACL
paths.


## Apply

```sh
cp terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars, particularly ssh_public_key_path.
# Make sure your public key exists.
tofu init  # first run creates the dependency lock file
tofu fmt -check
tofu validate
tofu plan -out=first-vm.tfplan
tofu apply first-vm.tfplan
```

Commit `.terraform.lock.hcl` to version control. Later runs can use `tofu init -lockfile=readonly`.

## Verify (on pve)

```sh
qm status 200
qm config 200
pvesm list tank --vmid 200
qm agent 200 ping          # requires the guest agent (see below)
qm agent 200 get-osinfo
```

The guest receives its address over DHCP. With the guest agent enabled the
address can be read directly instead of consulting the router lease table:

```sh
qm agent 200 network-get-interfaces
```

Log in with `ssh ubuntu@VM_IP` from a client holding the matching private key.
The `ubuntu` account is provisioned with **key-only** authentication
(`PasswordAuthentication no` in `/etc/ssh/sshd_config.d/60-cloudimg-settings.conf`);
there is no password login and no password is set for the account.

## Guest bootstrap: qemu-guest-agent

The agent is installed **inside the guest** and then declared in OpenTofu.
This ordering is required: the `qemu-guest-agent.service` unit is `BindsTo`
the `dev-virtio-ports-org.qemu.guest_agent.0.device`, which only exists once
the PVE side exposes the virtio-serial channel.

1. Install and start the agent in the guest:

   ```sh
   sudo apt-get update
   sudo DEBIAN_FRONTEND=noninteractive apt-get install -y qemu-guest-agent
   sudo systemctl start qemu-guest-agent
   ```

   The unit is `static` (it has no `[Install]` section) but is pulled in by the
   virtio-port device unit, so it starts automatically on every boot once the
   device is present. `systemctl enable` is not required and reports
   "The unit files have no installation config".

2. Flip `agent { enabled = true }` in `main.tf` and apply. This is an
   **in-place** change: the VM is not recreated, disks are untouched and
   cloud-init configuration is preserved.

3. Confirm:

   ```sh
   qm agent 200 ping
   qm agent 200 get-osinfo
   ```

### Bootstrap reproducibility

The steps above are the canonical record, but they are **not** captured in
`main.tf`, so a rebuilt guest would need them repeated by hand. Making the
install declarative (for example a cloud-init `packages:` / `runcmd:` block in
`initialization.user_data`) is an open follow-up item; see
[Follow-up hardening](#follow-up-hardening-items).

## State, backup and recovery

State ownership and recovery:

| Item | Value |
| --- | --- |
| Backend | **Local** state (`terraform.tfstate` in this directory) — no `backend` block is declared |
| State file | `pve-opentofu-ubuntu/terraform.tfstate` (mode `0600`, Git-ignored) |
| Lineage | `d6ec8370-7483-cd33-b0d4-724e073d353a` (stable across applies) |
| Contents | exactly `proxmox_download_file.ubuntu_noble`, `proxmox_hardware_mapping_pci.tesla_p40` and `proxmox_virtual_environment_vm.inference` |
| Provider | `bpg/proxmox` pinned to `0.121.0` via `.terraform.lock.hcl` (committed) |

The local state file is the single source of truth for VM 200. It is excluded
from Git by `pve-opentofu-ubuntu/.gitignore` (`*.tfstate`, `*.tfstate.*`).

### Backup

```sh
BK="$HOME/.local/state/opentofu-backups/pve-opentofu-ubuntu"   # pick a writable, non-repo path
mkdir -p "$BK" && chmod 700 "$BK"
cp terraform.tfstate "$BK/terraform.tfstate.$(date +%Y%m%dT%H%M%S).bak"
chmod 600 "$BK"/*.bak
shasum -a 256 terraform.tfstate "$BK"/*.bak      # verify
```

Keep backups outside the repository, with `0600` file and `0700` directory
permissions, and confirm the SHA-256 matches the live state file.

### Recovery procedure for lost state

1. Stop any further `tofu` runs so the state is not rewritten concurrently.
2. Restore the newest verified backup over `terraform.tfstate`:

   ```sh
   cp "$BK"/terraform.tfstate.<timestamp>.bak terraform.tfstate
   chmod 600 terraform.tfstate
   ```

3. Verify the restored state before doing anything else:

   ```sh
   tofu state list
   # expect exactly:
   #   proxmox_download_file.ubuntu_noble
   #   proxmox_hardware_mapping_pci.tesla_p40
   #   proxmox_virtual_environment_vm.inference
   ```

4. Confirm the lineage matches the original (`d6ec8370-...`). A mismatched
   lineage means the backup is from a different state lineage and must not be
   used.
5. Run `tofu plan -detailed-exitcode`. Exit code `0` means the restored state
   matches the live infrastructure exactly — stop here.
6. If the plan reports changes, inspect them before acting. Do **not** use
   `tofu state push`, `tofu import` or a forced apply to "fix" a mismatch
   without a reviewed plan.

Remote state migration is intentionally **not** performed here: it requires a
backend decision and its own credentials, and is tracked as a separate task.

## Destructive operations requiring explicit approval

Never run these without an explicit, separately approved change:

| Operation | Effect |
| --- | --- |
| `tofu destroy` | Deletes VM 200 and its disks (`tank/vm-200-disk-1`, `tank/vm-200-disk-2`) |
| `tofu apply -replace=...` | Recreates the VM, discarding the guest |
| `tofu state rm <addr>` | Removes the resource from state, orphaning the live VM |
| `tofu state push` | Overwrites local state with an arbitrary snapshot |
| `tofu import` | Binds existing infrastructure to a new address |
| `tofu force-unlock` | Breaks the state lock; only after confirming no live run holds it |
| `qm destroy 200` / `qm disk unlink` | Destroys the VM or detaches its disks |

`stop_on_destroy = true` is set on the VM resource, so a `tofu destroy` will
also try to stop the guest. Treat any `destroy`/`-replace` as a
data-loss event for VM 200.

## Dedicated model disk (scsi1)

VM 200 carries a second, dedicated disk for the PolyStrata model shards. It
is independent of the 100 GB Ubuntu root disk, which stays unchanged.

| Resource | Configuration |
| --- | --- |
| Root disk | `scsi0`, 100 GB, imported cloud image, unchanged |
| Model disk | `scsi1`, 300 GB, `serial = "polystrata-models"` |
| Storage | `tank` (ZFS), volume `tank/vm-200-disk-2` |
| Filesystem | ext4, created and mounted by Ansible |
| Guest mount | `/srv/polystrata-data` |

The disk is declared as a second `disk` block on the VM resource:

```hcl
disk {
  datastore_id = var.model_disk_datastore
  interface    = "scsi1"
  size         = var.model_disk_gb
  backup       = true
  discard      = "on"
  ssd          = true
  serial       = var.model_disk_serial
}
```

The `serial` is the stable, guest-visible identity that the Ansible storage
role uses to discover the disk. The device name inside the guest is a
function of the enumeration order of the virtio disks and is **not** a
stable identity: `/dev/sdb` is only the usual name, and the guest is never
addressed by it.

### Applying the disk

```sh
tofu fmt -check
tofu validate
tofu plan -out=model-disk.tfplan
tofu show -no-color model-disk.tfplan
tofu apply model-disk.tfplan
```

The plan must update VM 200 **in place** and add only the `scsi1` block. The
`scsi0` block, the EFI disk, the cloud-init drive, the PCI mapping and the
networking must be unchanged in the plan output. A plan that replaces the
VM or that touches `scsi0` must not be applied.

### Verification

On the Proxmox host:

```sh
qm config 200 | grep -E '^scsi[01]:'
zfs list -t volume -o name,volsize,used -r tank
```

Inside the guest:

```sh
lsblk -o NAME,PATH,SIZE,TYPE,FSTYPE,UUID,SERIAL,MOUNTPOINTS
```

The disk is created and attached by OpenTofu; the filesystem and the mount
are managed by Ansible (`ansible/playbooks/storage.yml`). See
[`ansible/README.md`](../ansible/README.md).

## Tesla P40 PCI passthrough

The Tesla P40 (`0000:03:00.0`, `10de:1b38`) is passed through to VM 200
declaratively. Two resources are involved:

* `proxmox_hardware_mapping_pci.tesla_p40` — the named PCI mapping
  (`tesla-p40`) that pins the device's identity, path, IOMMU group and
  subsystem ID.
* `hostpci { device = "hostpci0" mapping = ... }` on the VM resource, which
  attaches the mapping to the guest as a non-primary PCIe device.

The P40 is a **compute** device: `xvga = false`, so the VM keeps its existing
virtual VGA device and the P40 is not the primary display adapter.

### Hardware preflight (read-only, 2026-11-17, node `pve`)

```
lspci -nnk -s 03:00.0
03:00.0 3D controller [0302]: NVIDIA Corporation GP102GL [Tesla P40] [10de:1b38] (rev a1)
        Subsystem: NVIDIA Corporation Device [10de:11d9]
        Kernel driver in use: nouveau
        Kernel modules: nvidiafb, nouveau, nova_core

lspci -nnk -s 07:00.0
07:00.0 VGA compatible controller [0300]: ASPEED Technology, Inc. ASPEED Graphics Family [1a03:2000] (rev 30)
        Subsystem: Gigabyte Technology Co., Ltd Device [1458:1000]
        Kernel driver in use: ast

readlink -f /sys/bus/pci/devices/0000:03:00.0/iommu_group
/sys/kernel/iommu_groups/92

ls -l /sys/bus/pci/devices/0000:03:00.0/iommu_group/devices/
0000:03:00.0 -> ../../../../devices/pci0000:00/0000:00:03.0/0000:03:00.0
```

* **Device**: Tesla P40 (GP102GL), single PCI function `03:00.0`, rev a1.
* **Subsystem**: `10de:11d9` (read from the host, not guessed).
* **IOMMU group**: `92`, containing **only** `0000:03:00.0` — no peer
  devices, so the GPU can be handed to exactly one guest cleanly.
* **VT-d**: enabled via the ACPI DMAR table. `intel_iommu=on` is *not* in
  `/proc/cmdline`; `/sys/class/iommu/` exposes `dmar0` and `dmar1`, and
  `DMAR-IR` IRQ remapping is enabled.
* **ASPEED**: the host console adapter lives in IOMMU group `93` with the
  `ast` driver and is entirely independent of the passthrough.
* **Ownership**: VM 200 was the only VM on the node and no `hostpci` entry
  existed anywhere under `/etc/pve/qemu-server/`.

### Host driver policy

Proxmox performed the driver handoff **automatically**. No host kernel
configuration, bootloader, initramfs or kernel command line change was made.

| | Before | After |
| --- | --- | --- |
| `03:00.0` driver | `nouveau` | `vfio-pci` |
| `/proc/cmdline` | `initrd=... root=ZFS=rpool/ROOT/pve-1 boot=zfs` | unchanged |
| `lsmod \| grep vfio` | empty | `vfio` + `vfio_pci` loaded on demand |
| host uptime | 1d 6h | unchanged (no reboot) |

`dmesg` shows a clean detach/attach sequence with no errors:

```
[Tue Nov 17 07:47:02 2026] VFIO - User Level meta-driver version: 0.3
[Tue Nov 17 07:47:02 2026] vfio-pci 0000:03:00.0: resetting
[Tue Nov 17 07:47:02 2026] vfio-pci 0000:03:00.0: reset done
[Tue Nov 17 07:47:11 2026] vfio-pci 0000:03:00.0: resetting
[Tue Nov 17 07:47:11 2026] vfio-pci 0000:03:00.0: reset done
```

Because the automatic handoff succeeded, **no persistent host-side VFIO
configuration was introduced**. There is no `vfio-pci` kernel-module
blacklist and no `softdep`/`pci-stub` override on this host, and none is
needed: the driver binding is driven entirely by the live VM's
`hostpci` device.

### API permissions

`opentofu@pve` did not originally hold any `Mapping.*` privilege. Two
purpose-specific roles were added, scoped to the PCI mapping tree only:

| Role | Privileges | Scope |
| --- | --- | --- |
| `TOFUMappingPci` | `Mapping.Audit`, `Mapping.Modify` | `/mapping/pci` |
| `TOFUMappingPciUse` | `Mapping.Use`, `Mapping.Modify` | `/mapping/pci/tesla-p40` |

Both are granted to `opentofu@pve` via `pveum acl modify`. No
`Administrator` role was granted, SSH root-ticket impersonation was not
enabled, and root password authentication was not changed. The effective
permissions were verified through `GET /access/permissions` with the API
token before the apply:

```
/mapping/pci             => {Mapping.Audit: 1, Mapping.Modify: 1}
/mapping/pci/tesla-p40   => {Mapping.Use: 1, Mapping.Modify: 1}
```

`Mapping.Use` on `/mapping/pci/{id}` is required by `PVE/API2/Qemu.pm` to
attach a mapping to a VM; `Mapping.Modify` on the collection path
`/mapping/pci` is required to create one.

### Activation

Adding `hostpci0` required a full VM stop/start. Proxmox performed a
**graceful ACPI shutdown** (`qmshutdown`, task `...OK`) followed by
`qmstart` — no forced termination of QEMU, no host process kills, no disk
operations. The QEMU command line now contains:

```
-device vfio-pci,host=0000:03:00.0,id=hostpci0,bus=ich9-pcie-port-1,addr=0x0
-device VGA,id=vga,bus=pcie.0,addr=0x1
```

The virtual VGA device is retained alongside the passthroughed GPU.

### Verification

On the host (`pve`):

```
qm status 200                                    -> status: running
qm config 200 | grep hostpci                     -> hostpci0: mapping=tesla-p40,pcie=1,rombar=1,x-vga=0
lspci -nnk -s 03:00.0                            -> Kernel driver in use: vfio-pci
qm agent 200 ping                                -> (ok)
pvesh get /cluster/mapping/pci                   -> id=tesla-p40, map="id=10de:1b38,node=pve,path=0000:03:00.0,iommugroup=92,subsystem-id=10de:11d9"
```

Inside the guest (Ubuntu 24.04.5 LTS, kernel `6.8.0-149-generic`):

```
lspci -nn | grep -i nvidia
01:00.0 3D controller [0302]: NVIDIA Corporation GP102GL [Tesla P40] [10de:1b38] (rev a1)

lspci -nnk -d 10de:1b38
01:00.0 3D controller [0302]: NVIDIA Corporation GP102GL [Tesla P40] [10de:1b38] (rev a1)
        Subsystem: NVIDIA Corporation GP102GL [Tesla P40] [10de:11d9]
        Kernel modules: nvidiafb
```

`nvidia-smi` is **not** present and is **not** expected: the proprietary
NVIDIA guest driver is not installed yet. Passthrough validation and
driver/CUDA validation are separate concerns — only the former is covered
here.

### Rollback

To detach the GPU without touching the VM, its disks or the state lineage:

1. Remove the `hostpci { ... }` block from `main.tf`.
2. `tofu plan` must show an **in-place update** of
   `proxmox_virtual_environment_vm.inference` only — no replacement, no
   deletion. Then `tofu apply`.
3. The VM is shut down gracefully and restarted by the apply.

The `tesla-p40` PCI mapping is intentionally **kept** during rollback, so
that ownership and dependencies of the mapping stay reconciled and the
change can be re-applied without recreating it. Delete it explicitly only
once the passthrough is known to be abandoned for good.

### Follow-up (separate work)

Installing the NVIDIA guest driver and validating CUDA inside the guest is
out of scope for the passthrough change. The P40 (GP102GL) requires a
driver branch that still supports Pascal — the modern `nvidia-driver-*`
packages for Turing+ do not cover it, so the supported branch and the
CUDA runtime version need to be selected deliberately.


## The flow collector VM (ACT-NETFLOW-LAB-01)

The project manages a second guest beside the inference VM: the
**flow collector** of the NetFlow laboratory. It is a separate resource
in the same project and the same state file, and it never touches VM
200.

| Item | Value |
| --- | --- |
| Resource | `proxmox_virtual_environment_vm.flow_collector` |
| VM ID | 201 |
| Name | `ubuntu-flow-collector-01` |
| Node | `pve` |
| Address | `192.168.50.69`, over DHCP, exactly like VM 200 |
| OS | Ubuntu Server 24.04.5 LTS, from the same pinned cloud image |
| CPU | 6 vCPU, `type = "host"` (the host exposes AVX2 on all 88 cores) |
| RAM | 16 GiB |
| OS disk | `scsi0`, 32 GiB, `tank` |
| Data disk | `scsi1`, 128 GiB, `tank`, `serial = "flow-collector-data"` |
| GPU | none |
| Cloud-init drive | `tank` (explicitly; `local-lvm` does not exist on this node) |
| Guest agent | enabled |

The capacity report and the storage model that justify the sizing are
in [`docs/operations/netflow-lab-01-capacity-audit.md`](../docs/operations/netflow-lab-01-capacity-audit.md).
The design of the laboratory is in
[`docs/operations/netflow-lab-01-architecture.md`](../docs/operations/netflow-lab-01-architecture.md).
The execution record is in
[`docs/operations/netflow-lab-01-execution-report.md`](../docs/operations/netflow-lab-01-execution-report.md).

### The cloud image is pinned at the point of use

`proxmox_download_file.ubuntu_noble` is **shared** between the two
guests, and it is deliberately left without a `checksum` attribute:
adding one forces the replacement of that resource, and the replacement
cascades into a change of `import_from` on
`proxmox_virtual_environment_vm.inference` — a modification of VM 200.

The integrity of the image is therefore pinned where the collector uses
it, by a read-only data source and a precondition:

```hcl
data "proxmox_file" "ubuntu_noble_cloud_image" { … }

resource "terraform_data" "flow_collector_cloud_image_provenance" {
  lifecycle {
    precondition {
      condition     = data.proxmox_file.ubuntu_noble_cloud_image.file_size == var.flow_collector_cloud_image_size_bytes
      error_message = "The staged cloud image is not the pinned Canonical release …"
    }
  }
}
```

The size that the precondition checks is the `Content-Length` that
Canonical publishes for
`ubuntu-24.04-server-cloudimg-amd64.img` of the 24.04 release
`20261017` (621 284 352 bytes). The full SHA-256 of the same file was
verified against Canonical's published `SHA256SUMS`:

```
04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94
```

### The plan gate

`plan_gate.sh` inspects a **saved** plan and refuses it when the plan
contains an action that the ACT forbids. It refuses a plan that
destroys or replaces a resource, that modifies
`proxmox_virtual_environment_vm.inference`, that modifies a VM resource
outside the allowed set, or whose text contains something that looks
like a credential.

```sh
tofu fmt -check -recursive
tofu validate
tofu plan -out=collector.tfplan -detailed-exitcode
bash plan_gate.sh collector.tfplan --allow-vm flow_collector
tofu apply collector.tfplan
```

The gate is a separate, executable script rather than a condition
inside the configuration, so that the decision is reproducible and can
be exercised by a negative control.

## Follow-up hardening items

1. **Cloud image is not pinned or checksum-verified.** `proxmox_download_file`
   points at the mutable `releases/server/24.04/release/...-amd64.img` URL and
   the resource's `checksum` attribute is unset, so the provider performs no
   integrity verification. The image deployed on 2026-11-17 was verified
   *after the fact* — its SHA-256
   `04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94` matches
   Canonical's published `SHA256SUMS` entry for
   `ubuntu-24.04-server-cloudimg-amd64.img`. **Future runs should set
   `checksum` / `checksum_algorithm` explicitly, or use a versioned
   `.../release-<date>/` URL.** The already-imported image is deliberately
   left in place.
   **Partially addressed by ACT-NETFLOW-LAB-01:** the *collector* pins the
   provenance of the image through a read-only data source and a
   precondition (see "The flow collector VM" above), because a `checksum`
   on the *shared* download resource would force its replacement and would
   therefore modify VM 200. The shared resource itself still carries no
   `checksum`, and that remains open.
2. **State is local.** `terraform.tfstate` lives only on the operator's
   workstation. Migrating to a remote backend (with its own credentials and
   locking) is a separate task.
3. **Guest bootstrap is not declarative.** Installing `qemu-guest-agent` is a
   manual in-guest step (see above); it is not expressed as cloud-init
   `packages:`/`runcmd:`, so a rebuilt guest would need it repeated.
4. **No `VM.GuestAgent.*` write privileges.** The provisioning role holds
   `VM.GuestAgent.Audit` (read-only). Agent file write / exec / unrestricted
   access is intentionally not granted.
5. **`on_boot = false`.** The VM does not start automatically with the host.

## Source docs

- https://bpg.sh/docs/guides/cloud-init/
- https://bpg.sh/docs/guides/cloud-image/
- https://bpg.sh/docs/resources/virtual_environment_vm/
- https://bpg.sh/docs/resources/download_file/
