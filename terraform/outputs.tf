# Outputs for Ansible inventory generation
output "ansible_inventory" {
  description = "Ansible inventory in YAML format"
  value = yamlencode({
    all = {
      children = {
        gateway = {
          hosts = {
            gateway = {
              ansible_host = "10.0.0.10"
              ansible_user = "root"
            }
          }
        }
        lxc_apps = {
          hosts = {
            for name, svc in local.services : name => {
              ansible_host = split("/", svc.ip)[0]
              ansible_user = "root"
            } if name != "gateway" && try(svc.type, "lxc") == "lxc"
          }
        }
        vm_apps = {
          hosts = {
            for name, svc in local.services : name => {
              ansible_host = split("/", svc.ip)[0]
              ansible_user = "root"
            } if try(svc.type, "lxc") == "vm"
          }
        }
        apps = {
          children = {
            lxc_apps = {}
            vm_apps  = {}
          }
        }
        # Manually provisioned self-hosted runner LXC (VMID 200, 10.0.0.2).
        # It has no root SSH keys and runs the Ansible job itself, so it is
        # targeted with a local connection; the playbook asserts hostname.
        github_runner = {
          hosts = {
            github-runner = {
              ansible_connection         = "local"
              ansible_python_interpreter = "/usr/bin/python3"
            }
          }
        }
      }
    }
  })
}

output "gateway_ip" {
  description = "Gateway LXC IP address"
  value       = split("/", local.services.gateway.ip)[0]
}

output "app_ips" {
  description = "Application LXC and VM IP addresses"
  value = merge(
    { for name, svc in local.services : name => split("/", svc.ip)[0]
    if name != "gateway" && try(svc.type, "lxc") == "lxc" },
    { for name, svc in local.services : name => split("/", svc.ip)[0]
    if try(svc.type, "lxc") == "vm" }
  )
}

output "services" {
  description = "Service definitions for Ansible (domain, backend_ip, port)"
  value = {
    for name, svc in local.services : name => {
      domain          = svc.domain
      backend_ip      = split("/", svc.ip)[0]
      port            = svc.port
      scheme          = try(svc.scheme, "http")
      app_domains     = try(svc.app_domains, [])
      wildcard_domain = try(svc.wildcard_domain, "")
      public_paths    = try(svc.public_paths, [])
    } if try(svc.domain, "") != ""
  }
}

output "internal_dns" {
  description = "Internal hostnames to add to CoreDNS (internal.mhlab.me zone)"
  value = {
    for name, svc in local.services : svc.internal_dns => split("/", svc.ip)[0]
    if try(svc.internal_dns, "") != ""
  }
}
