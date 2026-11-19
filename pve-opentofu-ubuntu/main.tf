terraform {
  required_version = ">= 1.10.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "= 0.121.0"
    }
  }
}

# Set PROXMOX_VE_ENDPOINT and PROXMOX_VE_API_TOKEN in the environment.
# Set PROXMOX_VE_INSECURE=true only temporarily for a self-signed PVE cert.
provider "proxmox" {}

# Proxmox 'local' storage must have Import content enabled.
# The published .img is a qcow2 image; rename it for the import API.
#
# The image is *not* re-downloaded and the resource is deliberately left
# without a `checksum` attribute: adding one to this shared resource
# forces its replacement (`ForceNew` in the provider), and the replacement
# cascades into a change of `import_from` on `proxmox_virtual_environment_vm.inference`
# — a forbidden modification of VM 200 in ACT-NETFLOW-LAB-01.
#
# The integrity of the image is instead pinned at the point of use, in
# `collector.tf`, through the read-only `proxmox_file` data source and
# the precondition of `terraform_data`, which touches nothing that VM
# 200 depends on.
#
# The digest of the image that is staged on the node and that this resource
# refers to is Canonical's published entry for
# `ubuntu-24.04-server-cloudimg-amd64.img` in the current 24.04 release
# (SHA256SUMS, release 20261017):
#
#   04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94
#
# It was verified against the staged file on 2026-11-19:
#
#   sha256sum /var/lib/vz/import/ubuntu-24.04-server-cloudimg-amd64.qcow2
#   04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94
resource "proxmox_download_file" "ubuntu_noble" {
  content_type = "import"
  datastore_id = "local"
  node_name    = var.node_name
  file_name    = "ubuntu-24.04-server-cloudimg-amd64.qcow2"
  url          = "https://cloud-images.ubuntu.com/releases/server/24.04/release/ubuntu-24.04-server-cloudimg-amd64.img"
  overwrite    = false
}


# PCI hardware mapping for the NVIDIA Tesla P40 (GP102GL) on node `pve`.
#
# The identifiers below were read from the host on 2026-11-17:
#   lspci -nnk -s 03:00.0
#     03:00.0 3D controller [0302]: NVIDIA Corporation GP102GL [Tesla P40]
#              [10de:1b38] (rev a1)
#     Subsystem: NVIDIA Corporation Device [10de:11d9]
#   readlink -f /sys/bus/pci/devices/0000:03:00.0/iommu_group
#     /sys/kernel/iommu_groups/92
#   pvesh get /nodes/pve/hardware/pci --pci-class-blacklist ""
#     iommugroup=92, subsystem_vendor=0x10de, subsystem_device=0x11d9
#
# The P40 is alone in IOMMU group 92, so it can be bound to vfio-pci and handed
# to exactly one guest without dragging peer devices along.
resource "proxmox_hardware_mapping_pci" "tesla_p40" {
  name    = "tesla-p40"
  comment = "Tesla P40 on node pve"

  map = [
    {
      node         = var.node_name
      path         = "0000:03:00.0"
      id           = "10de:1b38"
      iommu_group  = 92
      subsystem_id = "10de:11d9"
    }
  ]

  mediated_devices = false
}

resource "proxmox_virtual_environment_vm" "inference" {
  name        = var.vm_name
  vm_id       = var.vm_id
  node_name   = var.node_name
  description = "OpenTofu-managed Ubuntu cloud-image VM with Tesla P40 PCI passthrough"
  tags        = ["inference", "opentofu", "ubuntu"]

  started         = true
  stop_on_destroy = true
  on_boot         = false

  machine    = "q35"
  bios       = "ovmf"
  boot_order = ["scsi0"]

  cpu {
    cores   = var.vcpus
    sockets = 1
    type    = "host"
  }

  # The guest RAM of the inference service. The value is fixed in the
  # declarative definition instead of being read from a variable, so that the
  # allocation has exactly one source of truth in Git. The Ansible group scope
  # mirrors it as polystrata_configured_ram_gib for the memory preflight.
  memory {
    dedicated = 49152
  }

  # The provider must never reboot or power off the VM on its own during an
  # update. The memory change is applied to the running guest as a hotplug
  # operation; if the guest does not pick the new size up on its own, the
  # reboot stays a deliberate, manual operator decision.
  reboot_after_update = false

  efi_disk {
    datastore_id      = var.vm_datastore
    type              = "4m"
    pre_enrolled_keys = false
  }

  scsi_hardware = "virtio-scsi-single"
  disk {
    datastore_id = var.vm_datastore
    import_from  = proxmox_download_file.ubuntu_noble.id
    interface    = "scsi0"
    iothread     = true
    discard      = "on"
    size         = var.disk_gb
  }

  # Dedicated model/data disk. It is separate from the 100 GB Ubuntu root disk
  # on scsi0, which stays untouched: the root disk keeps the operating system
  # and the CUDA toolchain, this disk carries the PolyStrata model shards.
  #
  # The stable serial is the guest-visible identity that the Ansible storage
  # role uses to discover the disk. The device name inside the guest is not
  # guaranteed (/dev/sdb is only the usual order), so the disk is never
  # addressed by name.
  disk {
    datastore_id = var.model_disk_datastore
    interface    = "scsi1"
    size         = var.model_disk_gb
    backup       = true
    discard      = "on"
    ssd          = true
    serial       = var.model_disk_serial
  }

  network_device {
    bridge = var.network_bridge
    model  = "virtio"
  }

  initialization {
    datastore_id = var.vm_datastore

    ip_config {
      ipv4 {
        address = "dhcp"
      }
    }

    user_account {
      username = "ubuntu"
      keys     = [trimspace(file(pathexpand(var.ssh_public_key_path)))]
    }
  }

  operating_system {
    type = "l26"
  }

  # The qemu-guest-agent package is installed and running inside the guest.
  # Enabling the agent adds a virtio-serial channel so the PVE API can query
  # guest network/interfaces. This is an in-place, non-destructive change.
  agent {
    enabled = true
  }

  # Tesla P40 (GP102GL) passed through from node `pve`.
  #
  # The P40 is a compute device, so it is attached as a non-primary PCIe
  # device (xvga = false) and the VM keeps its existing virtual display.
  # `mapping` refers to the proxmox_hardware_mapping_pci.tesla_p40 resource
  # so that the PCI identity is declared in exactly one place.
  hostpci {
    device  = "hostpci0"
    mapping = proxmox_hardware_mapping_pci.tesla_p40.name
    pcie    = true
    rombar  = true
    xvga    = false
  }
}

output "vm_id" {
  value = proxmox_virtual_environment_vm.inference.vm_id
}

output "vm_name" {
  value = proxmox_virtual_environment_vm.inference.name
}

output "node" {
  value = proxmox_virtual_environment_vm.inference.node_name
}
