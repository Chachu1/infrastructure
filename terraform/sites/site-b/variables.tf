variable "proxmox_url" {
  description = "Proxmox API endpoint for pve2 at Site B, e.g. https://100.64.0.8:8006"
  type        = string
}

variable "proxmox_api_token" {
  description = "API token (user@realm!tokenid=secret) for the terraform user on pve2"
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
