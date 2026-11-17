# PVE OpenTofu VM: ubuntu-inference-01

Minimal OpenTofu + bpg/proxmox v0.121.0 (OpenTofu >= 1.10) provisioning of an Ubuntu 24.04 LTS VM from an official Canonical cloud image. This is a VM-only project: it does not manage or reconfigure the ZFS pools, Proxmox storage objects, network bridges, or GPU.

## Host preflight (root shell on pve)

```sh
pveversion
pvesm status
cat /etc/pve/storage.cfg
pvesh get /storage/local --output-format json
pvesh get /storage/tank --output-format json
pvesm status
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
```

DHCP address comes from your router/DHCP lease table (guest-agent is initially disabled). Log in with `ssh ubuntu@VM_IP` from a client with the matching private key.

Once booted, install and enable `qemu-guest-agent` **inside the guest**; then change the `agent` block to `enabled = true` and apply again.

## GPU later

Before P40 passthrough: check `readlink -f /sys/bus/pci/devices/0000:03:00.0/iommu_group`, `lspci -nnk -s 03:00.0`, IOMMU group peers, and the host's actual BIOS/boot configuration. GPU passthrough requires the appropriate host VFIO binding and PCI mapping; do not enable it merely because `lspci` sees the P40. The provider's `hostpci.id` does **not** support API tokens; with a token, prefer `proxmox_hardware_mapping_pci` and `hostpci.mapping`.

## Source docs

- https://bpg.sh/docs/guides/cloud-init/
- https://bpg.sh/docs/guides/cloud-image/
- https://bpg.sh/docs/resources/virtual_environment_vm/
- https://bpg.sh/docs/resources/download_file/
