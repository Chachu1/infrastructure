# Site B (pve2) — per-site Terraform root (Option B: one state per site).
# State lives on the CI runner alongside the germany1 state until the
# backend move (see docs/multi-site-repo-plan.md).
# LAN IP while the node is still at home; switch TF_VAR_proxmox_url to the
# tailnet endpoint (https://100.64.0.8:8006) once the node moves to Site B.

terraform {
  backend "local" {
    path = "/home/runner/terraform-state/site-b.tfstate"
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
  unprivileged     = try(each.value.unprivileged, false)
  description      = try(each.value.description, "")
}
