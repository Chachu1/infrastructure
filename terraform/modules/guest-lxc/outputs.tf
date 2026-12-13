output "vm_id" {
  description = "Container ID"
  value       = proxmox_virtual_environment_container.this.vm_id
}

output "hostname" {
  description = "Container hostname"
  value       = var.hostname
}

output "ip" {
  description = "Container IPv4 address (without prefix)"
  value       = split("/", var.ip)[0]
}
