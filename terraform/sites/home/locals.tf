# Home (pve1) locals. Managed guests live on vmbr1 (10.0.1.0/24) only;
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
    # Example (add real services here):
    # my-app = {
    #   vm_id = 1001, cores = 1, memory = 1024, disk = 10
    #   ip = "10.0.1.10/24"
    # }
  }
}
