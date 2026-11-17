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
resource "proxmox_download_file" "ubuntu_noble" {
  content_type = "import"
  datastore_id = "local"
  node_name    = var.node_name
  file_name    = "ubuntu-24.04-server-cloudimg-amd64.qcow2"
  url          = "https://cloud-images.ubuntu.com/releases/server/24.04/release/ubuntu-24.04-server-cloudimg-amd64.img"
  overwrite    = false
}

resource "proxmox_virtual_environment_vm" "inference" {
  name        = var.vm_name
  vm_id       = var.vm_id
  node_name   = var.node_name
  description = "OpenTofu-managed Ubuntu cloud-image VM; GPU passthrough not yet enabled"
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

  memory {
    dedicated = var.memory_mb
  }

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
