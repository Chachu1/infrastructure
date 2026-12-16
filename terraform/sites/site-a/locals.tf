# Site A (pve1) locals. Managed guests live on vmbr1 (10.0.1.0/24) only;
# the pre-existing LAN guests (coolify2, hermes, minecraft, ...) stay
# manual by decision and are not imported.

locals {
  node_name = "pve1"

  network = {
    bridge  = "vmbr1"
    subnet  = "10.0.1.0/24"
    gateway = "10.0.1.1"
  }

  storage          = "local-lvm"
  template_file_id = "local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst"

  services = {
    # Private WireGuard/SOCKS5 proxy node for the proxy-orchestrator fleet.
    proxy-a = {
      vm_id        = 1001
      cores        = 1
      memory       = 1024
      disk         = 4
      ip           = "10.0.1.10/24"
      unprivileged = true
      role         = "proxy_node"
      description  = "WireGuard SOCKS5 proxy node (site-a)"
    }
  }
}
