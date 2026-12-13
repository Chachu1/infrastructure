# Site B (pve2) locals. The node was deployed manually at home first
# (10.0.2.0/24 guest bridge, tailnet 100.64.0.8); it moves to Site B once
# the setup is proven — only the connection endpoint changes.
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
    # Example (add real services here):
    # my-app = {
    #   vm_id = 2001, cores = 1, memory = 1024, disk = 10
    #   ip = "10.0.2.10/24"
    # }
  }
}
