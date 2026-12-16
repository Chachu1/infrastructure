# Site B (pve2) locals. Deployed at Site B 2026-12-16; guest bridge
# 10.0.2.0/24, tailnet 100.64.0.8. vmbr0 is DHCP on the Site B LAN (not
# advertised; only the guest subnet is routed).
#
# Existing personal/manual guests on a node are NOT adopted here unless
# explicitly imported; this root manages only services listed below.

locals {
  node_name = "pve2"

  network = {
    bridge  = "vmbr1"
    subnet  = "10.0.2.0/24"
    gateway = "10.0.2.1"
  }

  storage          = "local-lvm"
  template_file_id = "local:vztmpl/debian-13-standard_13.6-1_amd64.tar.zst"

  services = {
    # Private WireGuard/SOCKS5 proxy node for the proxy-orchestrator fleet.
    proxy-b = {
      vm_id        = 2001
      cores        = 1
      memory       = 1024
      disk         = 4
      ip           = "10.0.2.10/24"
      unprivileged = true
      role         = "proxy_node"
      description  = "WireGuard SOCKS5 proxy node (site-b)"
    }
  }
}
