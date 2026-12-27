# Site C (pve3) locals. Guest bridge 10.0.3.0/24; tailnet identity is
# assigned when the node joins Headscale. vmbr0 is DHCP on the Site C LAN
# (not advertised; only the guest subnet is routed).

locals {
  node_name = "pve3"

  network = {
    bridge  = "vmbr1"
    subnet  = "10.0.3.0/24"
    gateway = "10.0.3.1"
  }

  storage          = "local-lvm"
  template_file_id = "local:vztmpl/debian-13-standard_13.6-1_amd64.tar.zst"

  services = {
    # Private WireGuard/SOCKS5 proxy node for the proxy-orchestrator fleet.
    proxy-c = {
      vm_id        = 3001
      cores        = 1
      memory       = 1024
      disk         = 4
      ip           = "10.0.3.10/24"
      unprivileged = true
      role         = "proxy_node"
      description  = "WireGuard SOCKS5 proxy node (site-c)"
    }
  }
}
