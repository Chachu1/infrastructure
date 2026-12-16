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

output "proxy_nodes" {
  description = "Proxy node hosts for the Ansible inventory fragment"
  value = {
    for name, svc in local.services : name => {
      ansible_host = split("/", svc.ip)[0]
      ansible_user = "root"
    } if try(svc.role, "") == "proxy_node"
  }
}
