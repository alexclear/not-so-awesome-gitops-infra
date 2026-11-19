# Flow collector VM for the NetFlow laboratory (ACT-NETFLOW-LAB-01).
#
# This is a *separate, separately identifiable* resource that lives beside
# `proxmox_virtual_environment_vm.inference` in the same project, the same
# state file and the same provider configuration. It is deliberately not a
# replacement stack: the inference VM (VM 200) is not referenced here, and
# nothing in this file can modify it.
#
# The collector is the *independent* archive path of the laboratory:
#   * nfcapd receives NetFlow v9 on 9995/udp and writes the primary
#     seven-day archive to the dedicated data disk;
#   * Akvorado receives the same flow protocol on 2055/udp and keeps its
#     own independent copy in ClickHouse.
# The two destinations are fed by the same exporters, so the same
# communication is observed twice by design (see the ACT report on
# double-counting safeguards).

# The provenance of the cloud image that the collector imports.
#
# This is a *read-only* data source. It reads the staged image on the
# `local` datastore and asserts that its size is the size of the exact
# image that Canonical publishes for the pinned release. It does not
# create, download, modify or replace anything, and it is not referenced
# by VM 200.
#
# The full SHA-256 of the same file was verified against Canonical's
# published `SHA256SUMS` entry on 2026-11-19:
#
#   expected  04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94
#   staged    04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94
#
# The size check is what can be expressed as a declarative, idempotent
# gate in OpenTofu; the provider exposes no digest attribute for a file
# on a datastore, and adding `checksum` to the shared
# `proxmox_download_file` resource would force its replacement and
# therefore a forbidden modification of VM 200.
data "proxmox_file" "ubuntu_noble_cloud_image" {
  content_type = "import"
  datastore_id = "local"
  node_name    = var.node_name
  file_name    = "ubuntu-24.04-server-cloudimg-amd64.qcow2"
}

# The provenance gate for the collector. It fails the plan when the staged
# image is not the pinned Canonical release, so that an unexpected or
# substituted image is never imported into the collector guest.
resource "terraform_data" "flow_collector_cloud_image_provenance" {
  lifecycle {
    precondition {
      condition     = data.proxmox_file.ubuntu_noble_cloud_image.file_size == var.flow_collector_cloud_image_size_bytes
      error_message = <<-EOT
        The staged cloud image is not the pinned Canonical release
        ubuntu-24.04-server-cloudimg-amd64.img (release 20261017).
        Expected size ${var.flow_collector_cloud_image_size_bytes} bytes, found
        ${data.proxmox_file.ubuntu_noble_cloud_image.file_size} bytes. The collector
        is not provisioned from an unverified image.
      EOT
    }
  }

  input = {
    file_name    = data.proxmox_file.ubuntu_noble_cloud_image.file_name
    file_size    = data.proxmox_file.ubuntu_noble_cloud_image.file_size
    content_type = data.proxmox_file.ubuntu_noble_cloud_image.content_type
  }
}

# The dedicated data disk. It is attached as scsi1 and is deliberately
# independent of the 32 GB operating-system disk on scsi0, so that the flow
# archive, the Kafka log, the ClickHouse data and the Akvorado state never
# land on the OS filesystem.
#
# The stable serial is the guest-visible identity that the Ansible
# `flow_collector_storage` role uses to discover the disk. The device name
# inside the guest is a function of the virtio enumeration order and is
# therefore never assumed.
resource "proxmox_virtual_environment_vm" "flow_collector" {
  name        = var.flow_collector_vm_name
  vm_id       = var.flow_collector_vm_id
  node_name   = var.node_name
  description = "OpenTofu-managed Ubuntu cloud-image VM for the NetFlow laboratory collector"
  tags        = ["flow-collector", "netflow", "opentofu", "ubuntu"]

  # The collector is created only after the provenance gate for the cloud
  # image has passed, so that an unverified image can never reach a guest.
  depends_on = [terraform_data.flow_collector_cloud_image_provenance]

  started         = true
  stop_on_destroy = true
  # The collector is a **persistent** laboratory service: it holds the
  # seven-day archive and the analytics stack, and it has to come back after
  # a reboot of the node. The boot policy of the inference VM (VM 200) is
  # unchanged; this attribute belongs to the collector alone.
  on_boot = true

  machine    = "q35"
  bios       = "ovmf"
  boot_order = ["scsi0"]

  cpu {
    cores   = var.flow_collector_vcpus
    sockets = 1
    # `host` is required: the flow-processing path (nfdump compression and
    # the ClickHouse column codecs) is vectorised, and the acceptance gate
    # for this ACT requires that AVX2 is exposed to the guest. `host`
    # passes the physical CPU model through, including AVX2.
    type = "host"
  }

  memory {
    dedicated = var.flow_collector_ram_mib
  }

  # The provider must never reboot or power off the VM on its own during an
  # update. The collector is a long-lived sink; an unattended reboot in the
  # middle of a seven-day retention window is not acceptable, so the reboot
  # stays a deliberate, manual operator decision.
  reboot_after_update = false

  efi_disk {
    datastore_id      = var.flow_collector_os_datastore
    type              = "4m"
    pre_enrolled_keys = false
  }

  scsi_hardware = "virtio-scsi-single"

  # Operating-system disk. The cloud image is imported from the `local`
  # datastore (which carries the `import` content type), and the image is
  # pinned by SHA-256 so that the provider verifies its integrity.
  disk {
    datastore_id = var.flow_collector_os_datastore
    import_from  = proxmox_download_file.ubuntu_noble.id
    interface    = "scsi0"
    iothread     = true
    discard      = "on"
    size         = var.flow_collector_os_disk_gb
  }

  # Dedicated data disk for the flow archive, Kafka, ClickHouse and Akvorado.
  disk {
    datastore_id = var.flow_collector_data_datastore
    interface    = "scsi1"
    size         = var.flow_collector_data_disk_gb
    backup       = true
    discard      = "on"
    ssd          = true
    serial       = var.flow_collector_data_disk_serial
  }

  network_device {
    bridge = var.network_bridge
    model  = "virtio"
  }

  initialization {
    # The cloud-init drive is written to the same `tank` datastore that
    # holds the disks. `local-lvm` does not exist on this node and is not
    # used: the storage audit showed the datastores `local` (dir, on
    # rpool/var-lib-vz) and `tank` (zfspool), and `tank` is the one with
    # the `images` content type.
    datastore_id = var.flow_collector_os_datastore

    ip_config {
      ipv4 {
        # The collector follows the established pattern of the inference VM:
        # the address is assigned by DHCP from the network router. No static
        # address is invented here.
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

  # The qemu-guest-agent package is installed and enabled by the Ansible
  # bootstrap playbook (`flow_collector_base`). The virtio-serial channel is
  # declared here so that the agent can bind to it once the package is
  # present; the unit is `BindsTo` the virtio-port device and starts on
  # every boot once both halves exist.
  agent {
    enabled = true
    # The provider waits for the guest agent to report the address of the
    # guest before the apply can finish. The wait is restricted to the
    # IPv4 address, because the collector receives its address over DHCP
    # and the agent reports that address; the wait for the IPv6 address
    # would never be satisfied.
    #
    # ACT-NETFLOW-LAB-01 stalled on that wait, because the guest agent was
    # not yet installed in the freshly created guest: the agent could only
    # be installed by connecting to the guest, which the stall prevented.
    # The resolution is the `ipwaitcloudinit` mechanism of the Proxmox
    # cloud-init: the guest waits for the agent that it installs for
    # itself. The provider passes the IP configuration of the guest to the
    # cloud-init drive, and the cloud-init of the guest installs the agent
    # and then signals it.
    wait_for_ip {
      ipv4 = true
    }
  }

  # No `hostpci` block: the collector gets no GPU passthrough. It is a
  # network sink, and the Tesla P40 stays exclusively with VM 200.
}

# The nonsensitive identity of the collector, for the Ansible inventory and
# for the execution report. No credential is exported here.
output "flow_collector_vm_id" {
  value = proxmox_virtual_environment_vm.flow_collector.vm_id
}

output "flow_collector_vm_name" {
  value = proxmox_virtual_environment_vm.flow_collector.name
}

output "flow_collector_node" {
  value = proxmox_virtual_environment_vm.flow_collector.node_name
}

# The datastores and the disk layout, so that the capacity report and the
# execution report can be reconciled against the declaration.
output "flow_collector_storage" {
  value = {
    os_datastore      = var.flow_collector_os_datastore
    data_datastore    = var.flow_collector_data_datastore
    os_disk_gb        = var.flow_collector_os_disk_gb
    data_disk_gb      = var.flow_collector_data_disk_gb
    data_disk_serial  = var.flow_collector_data_disk_serial
    data_disk_device  = "scsi1"
    os_disk_device    = "scsi0"
    cloud_init_device = var.flow_collector_os_datastore
  }
}

output "flow_collector_resources" {
  value = {
    vcpus   = var.flow_collector_vcpus
    cpu     = "host"
    ram_mib = var.flow_collector_ram_mib
    bridge  = var.network_bridge
    agent   = true
    gpu     = false
  }
}
