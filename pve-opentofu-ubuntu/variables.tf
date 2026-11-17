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
