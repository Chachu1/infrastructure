resource "proxmox_virtual_environment_container" "app" {
  for_each = {
    for name, svc in local.services : name => svc
    if name != "gateway" && try(svc.type, "lxc") == "lxc"
  }

  node_name = var.proxmox_node
  vm_id     = each.value.vm_id

  initialization {
    hostname = each.key

    ip_config {
      ipv4 {
        address = each.value.ip
        gateway = split("/", local.services.gateway.ip)[0]
      }
    }

    user_account {
      keys     = [trimspace(var.ssh_public_key)]
      password = var.proxmox_password
    }
  }

  cpu {
    cores = each.value.cores
  }

  memory {
    dedicated = each.value.memory
    swap      = try(each.value.swap, 0)
  }

  disk {
    datastore_id = var.disk_storage
    size         = each.value.disk
  }

  dynamic "mount_point" {
    for_each = try(each.value.mount_points, [])
    content {
      volume = mount_point.value.volume
      path   = mount_point.value.path
      shared = try(mount_point.value.shared, false)
    }
  }

  network_interface {
    name   = "eth0"
    bridge = local.network.bridge
  }

  operating_system {
    template_file_id = local.lxc_templates[try(each.value.distro, "debian")]
    type             = "ubuntu"
  }

  features {
    nesting = true
  }

  started = true
}
