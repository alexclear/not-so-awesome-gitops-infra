# PVE OpenTofu VM: ubuntu-inference-01

Minimal OpenTofu + bpg/proxmox v0.121.0 (OpenTofu >= 1.10) provisioning of an Ubuntu 24.04 LTS VM from an official Canonical cloud image. This is a VM-only project: it does not manage or reconfigure the ZFS pools, Proxmox storage objects, network bridges, or GPU.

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

The `opentofu@pve` identity is scoped by four purpose-specific roles, listed in
`/etc/pve/user.cfg`. No `Administrator` role is granted.

| Role | Privileges | Purpose |
| --- | --- | --- |
| `TOFUVM` | `VM.Allocate`, `VM.Audit`, `VM.Config.*`, `VM.PowerMgmt`, `VM.GuestAgent.Audit` | manage VM 200 |
| `TOFUDownload` | `Sys.AccessNetwork`, `Sys.Audit`, `Sys.Modify` | download the cloud image (provider-documented minimum) |
| `TOFUStorage` | `Datastore.AllocateSpace`, `Datastore.AllocateTemplate`, `Datastore.Audit` | allocate space on `tank` / `local` |
| `TOFUNetwork` | `SDN.Use` | use the `localnetwork` zone / `vmbr0` |

`VM.GuestAgent.Audit` is **read-only** access to the guest agent (guest IP,
interfaces, OS info). Without it the provider cannot read the guest's network
interfaces and the plan/apply emits a `VM.GuestAgent.Audit` permission warning.
The write-capable guest-agent privileges (`VM.GuestAgent.FileWrite`,
`VM.GuestAgent.Unrestricted`, …) are deliberately **not** granted.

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
| Contents | exactly `proxmox_download_file.ubuntu_noble` and `proxmox_virtual_environment_vm.inference` |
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
| `tofu destroy` | Deletes VM 200 and its disks (`tank/vm-200-disk-1`) |
| `tofu apply -replace=...` | Recreates the VM, discarding the guest |
| `tofu state rm <addr>` | Removes the resource from state, orphaning the live VM |
| `tofu state push` | Overwrites local state with an arbitrary snapshot |
| `tofu import` | Binds existing infrastructure to a new address |
| `tofu force-unlock` | Breaks the state lock; only after confirming no live run holds it |
| `qm destroy 200` / `qm disk unlink` | Destroys the VM or detaches its disks |

`stop_on_destroy = true` is set on the VM resource, so a `tofu destroy` will
also try to stop the guest. Treat any `destroy`/`-replace` as a
data-loss event for VM 200.

## GPU later

Before P40 passthrough: check `readlink -f /sys/bus/pci/devices/0000:03:00.0/iommu_group`, `lspci -nnk -s 03:00.0`, IOMMU group peers, and the host's actual BIOS/boot configuration. GPU passthrough requires the appropriate host VFIO binding and PCI mapping; do not enable it merely because `lspci` sees the P40. The provider's `hostpci.id` does **not** support API tokens; with a token, prefer `proxmox_hardware_mapping_pci` and `hostpci.mapping`.

### P40 readiness snapshot (read-only, 2026-11-17)

Collected on `pve` (PVE 9.2.2, kernel `7.0.2-6-pve`):

```
lspci -nnk -s 03:00.0
03:00.0 3D controller [0302]: NVIDIA Corporation GP102GL [Tesla P40] [10de:1b38] (rev a1)
        Subsystem: NVIDIA Corporation Device [10de:11d9]
        Kernel driver in use: nouveau
        Kernel modules: nvidiafb, nouveau, nova_core

readlink -f /sys/bus/pci/devices/0000:03:00.0/iommu_group
/sys/kernel/iommu_groups/92

ls -l /sys/bus/pci/devices/0000:03:00.0/iommu_group/devices/
0000:03:00.0 -> ../../../../devices/pci0000:00/0000:00:03.0/0000:03:00.0
```

* **Device**: Tesla P40 (GP102GL), single PCI function `03:00.0`, rev a1.
* **Current driver**: `nouveau` — the GPU is *not* bound to `vfio-pci`.
  `vfio-pci` is available as a module on the host
  (`/lib/modules/7.0.2-6-pve/kernel/drivers/vfio/pci/vfio-pci.ko`).
* **IOMMU group**: `92`, containing **only** `0000:03:00.0` — no peer
  devices. This is the ideal isolation case for passthrough.
* **VT-d**: enabled via the ACPI DMAR table (the `intel_iommu=on` kernel
  argument is *not* present in `/proc/cmdline`). `/sys/class/iommu/` exposes
  `dmar0` and `dmar1`; `DMAR-IR` IRQ remapping is enabled and the default
  domain type is `Translated`.
* **Other GPUs**: the ASPEED BMC display adapter `07:00.0` (`ast` driver) is
  the host console. It is not in IOMMU group 92 and does not block passthrough.

**Conclusion**: passthrough appears *feasible* — the P40 is isolated in its own
IOMMU group and VT-d is operational. It is **not** enabled by this project.
Binding the device to `vfio-pci`, creating a PCI hardware mapping and adding
the device to the VM are separate, explicitly approved steps. Changing the
kernel command line, bootloader, VFIO binding or VM hardware is out of scope.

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
