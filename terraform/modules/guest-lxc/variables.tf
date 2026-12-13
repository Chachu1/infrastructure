variable "node_name" {
  description = "Proxmox node name"
  type        = string
}

variable "vm_id" {
  description = "Container ID (unique per node)"
  type        = number
}

variable "hostname" {
  description = "Container hostname"
  type        = string
}

variable "cores" {
  description = "CPU cores"
  type        = number
}

variable "memory" {
  description = "Memory in MiB"
  type        = number
}

variable "swap" {
  description = "Swap in MiB"
  type        = number
  default     = 0
}

variable "disk" {
  description = "Rootfs size in GiB"
  type        = number
}

variable "datastore_id" {
  description = "Storage ID for the rootfs (site-specific, e.g. lvmthin or local-lvm)"
  type        = string
}

variable "bridge" {
  description = "Guest bridge on the site node (convention: vmbr1)"
  type        = string
}

variable "ip" {
  description = "IPv4 address with prefix, e.g. 10.0.2.10/24"
  type        = string
}

variable "gateway" {
  description = "IPv4 default gateway (normally the site bridge IP)"
  type        = string
}

variable "template_file_id" {
  description = "LXC template, e.g. local:vztmpl/debian-13-standard_13.6-1_amd64.tar.zst"
  type        = string
}

variable "ssh_public_key" {
  description = "SSH public key installed for root"
  type        = string
}

variable "password" {
  description = "Optional root password for the guest (null = key-only template default)"
  type        = string
  default     = null
  sensitive   = true
}

variable "os_type" {
  description = "Provider operating_system type (matches the germany1 root convention)"
  type        = string
  default     = "ubuntu"
}

variable "unprivileged" {
  description = "Run unprivileged (site roots created by hand used the PVE default; germany1 containers are privileged)"
  type        = bool
  default     = false
}

variable "description" {
  description = "Guest description"
  type        = string
  default     = ""
}
