output "guests" {
  description = "Managed guests on this site (vm_id, hostname, ip)"
  value = {
    for name, guest in module.guests : name => {
      vm_id    = guest.vm_id
      hostname = guest.hostname
      ip       = guest.ip
    }
  }
}
