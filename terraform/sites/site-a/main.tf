# Site A (pve1) — per-site Terraform root (Option B: one state per site).
# Only guests on the vmbr1 guest bridge (10.0.1.0/24) are managed here.
# Pre-existing personal guests on the home LAN stay manual by decision
# (2026-12-13) and are intentionally not imported.

terraform {
  backend "local" {
    path = "/home/runner/terraform-state/site-a.tfstate"
  }

  required_version = ">= 1.7.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.62"
    }
  }
}

provider "proxmox" {
  endpoint  = var.proxmox_url
  api_token = var.proxmox_api_token
  insecure  = true

  ssh {
    agent       = false
    username    = "root"
    private_key = file("/home/runner/.ssh/id_ed25519")
  }
}

module "guests" {
  source   = "../../modules/guest-lxc"
  for_each = local.services

  node_name        = local.node_name
  vm_id            = each.value.vm_id
  hostname         = each.key
  cores            = each.value.cores
  memory           = each.value.memory
  swap             = try(each.value.swap, 0)
  disk             = each.value.disk
  datastore_id     = local.storage
  bridge           = local.network.bridge
  ip               = each.value.ip
  gateway          = local.network.gateway
  template_file_id = local.template_file_id
  ssh_public_key   = var.ssh_public_key
  password         = var.proxmox_password != "" ? var.proxmox_password : null
  unprivileged     = try(each.value.unprivileged, true)
  description      = try(each.value.description, "")
}
