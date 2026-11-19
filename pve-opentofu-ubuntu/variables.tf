variable "node_name" {
  description = "Exact Proxmox VE node name"
  type        = string
  default     = "pve"
}

variable "vm_name" {
  type    = string
  default = "ubuntu-inference-01"
}

variable "vm_id" {
  type    = number
  default = 200
}

variable "vcpus" {
  type    = number
  default = 8
}

variable "disk_gb" {
  type    = number
  default = 100
}

# The dedicated model/data disk. It is attached as scsi1 and is deliberately
# independent of the 100 GB root disk on scsi0.
variable "model_disk_gb" {
  description = "Size of the dedicated model/data disk in GB"
  type        = number
  default     = 300
}

variable "model_disk_datastore" {
  description = "Proxmox storage that holds the dedicated model/data disk"
  type        = string
  default     = "tank"
}

variable "model_disk_serial" {
  description = "Stable serial identifier of the model/data disk, used by the guest to discover it"
  type        = string
  default     = "polystrata-models"
}

variable "vm_datastore" {
  type    = string
  default = "tank"
}

variable "network_bridge" {
  type    = string
  default = "vmbr0"
}

variable "ssh_public_key_path" {
  description = "Local absolute path or ~ path to an existing SSH public key"
  type        = string
}

# --- Flow collector VM (ACT-NETFLOW-LAB-01) -------------------------------
#
# The collector is a separate resource in the same project and state file.
# Its identity is deliberately distinct from the inference VM, so that the
# two lifecycles never interfere.

variable "flow_collector_vm_name" {
  description = "Name of the NetFlow laboratory collector VM"
  type        = string
  default     = "ubuntu-flow-collector-01"
}

variable "flow_collector_vm_id" {
  description = "Proxmox VM ID of the collector. Verified free on the node before the apply."
  type        = number
  default     = 201
}

# The candidate allocation in the ACT was 8 vCPU / 16 GiB. The capacity
# audit showed that the host has 88 logical CPUs of which only a handful
# are committed, but that the *inference* VM already holds 8 vCPU and that
# the collector's own measured workload (nfcapd + nfdump + Kafka +
# ClickHouse) is not yet known. 6 vCPU is therefore chosen: it covers the
# expected path with AVX2 headroom while leaving the largest possible
# share of the host free for VM 200. The decision is revisited in the
# ACT-02 calibration, where the real ingestion rate is measured.
variable "flow_collector_vcpus" {
  description = "Number of vCPU cores for the collector VM"
  type        = number
  default     = 6
}

variable "flow_collector_ram_mib" {
  description = "RAM of the collector VM in MiB"
  type        = number
  default     = 16384
}

variable "flow_collector_os_disk_gb" {
  description = "Size of the collector operating-system disk in GB"
  type        = number
  default     = 32
}

variable "flow_collector_data_disk_gb" {
  description = "Size of the collector data disk in GB"
  type        = number
  default     = 128
}

variable "flow_collector_os_datastore" {
  description = "Proxmox storage that holds the collector OS disk, the EFI disk and the cloud-init drive"
  type        = string
  default     = "tank"
}

variable "flow_collector_data_datastore" {
  description = "Proxmox storage that holds the dedicated collector data disk"
  type        = string
  default     = "tank"
}

variable "flow_collector_data_disk_serial" {
  description = "Stable serial identifier of the collector data disk, used by the guest to discover it"
  type        = string
  default     = "flow-collector-data"
}

# The size in bytes of the pinned Canonical cloud image
# `ubuntu-24.04-server-cloudimg-amd64.img` of the 24.04 release 20261017.
# It is the `Content-Length` that Canonical's release directory publishes
# for that file, and it was confirmed against the image staged on the node.
variable "flow_collector_cloud_image_size_bytes" {
  description = "Expected size in bytes of the pinned Canonical 24.04 cloud image"
  type        = number
  default     = 621284352
}

