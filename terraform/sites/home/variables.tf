variable "proxmox_url" {
  description = "Proxmox API endpoint for pve1, e.g. https://192.168.1.149:8006 (LAN via gateway) or https://100.64.0.2:8006 (tailnet)"
  type        = string
}

variable "proxmox_api_token" {
  description = "API token (user@realm!tokenid=secret) for the terraform user on pve1"
  type        = string
  sensitive   = true
}

variable "ssh_public_key" {
  description = "SSH public key installed into guests"
  type        = string
}

variable "proxmox_password" {
  description = "Optional guest root password (empty = key-only template default)"
  type        = string
  default     = ""
  sensitive   = true
}
