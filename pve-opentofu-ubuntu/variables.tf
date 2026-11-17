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

variable "memory_mb" {
  type    = number
  default = 32768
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
