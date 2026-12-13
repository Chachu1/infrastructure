# Multi-site Repo Plan — one notebook per site

Status: approved 2026-12-13. Decisions locked:

- **Hybrid per-site Terraform roots** (Option B): germany1 keeps its existing
  root/state; each remote site gets its own small root + state file, sharing
  the `terraform/modules/guest-lxc` (and later `guest-vm`) modules.
- **`pve2` moves to Site B soon.** It was brought up at home first for setup;
  only the connection endpoint changes when it moves.
- **Existing personal guests on `pve1` stay manual** — not imported, not
  managed by this repo. Only new `vmbr1` guests are code-managed.
- **Blanket inter-site mesh grants** on service ports (tcp/22, 8006, 8007,
  5432) between site subnets, generated for every directed site pair.

## Why not one big workspace

One workspace = one state file and one apply for all sites. A hang or failure
at a remote WAN site blocks Germany deploys, every run refreshes every node,
and losing the single state file loses everything. Per-site roots isolate
failures, apply fast, and each site can be offline without affecting others.
The cost is a little more structure (shared modules keep code DRY).

## Discovery snapshot (2026-12-13)

| Node | PVE | CPU/RAM | Storage | Guest bridge | Tailnet | Notes |
|---|---|---|---|---|---|---|
| germany1 | 9.2.10 | 12T / 62 GiB | `lvmthin` (~6.9 TiB free) | `vmbr1` 10.0.0.1/24 | 100.64.0.1 | TF-managed; gateway LXC fronts guests |
| pve1 (home) | 9.2.20 | 4T / 62 GiB | `local-lvm` | `vmbr1` 10.0.1.1/24 | 100.64.0.2 | Personal LAN guests stay manual |
| pve2 (Site B) | 9.3.1 | 4T / 7.6 GiB | `local-lvm` (fresh) | `vmbr1` 10.0.2.1/24 | 100.64.0.8 | Empty, at home LAN 192.168.1.160 for now |

All nodes: NTP synced, standalone (no corosync/Ceph), Headscale clients with
`tag:pve`, guest subnets advertised + approved.

## Per-site standard (checklist for every new node)

1. PVE ≥ 9.x, NTP synced, runner SSH key (`id_ed25519`) authorized.
2. Guest bridge `vmbr1` = `10.0.<site>.1/24` (Ansible: `guest_bridge` role).
3. Tailscale host client: advertise site subnet, accept routes
   (Ansible: `tailscale_client` role, `pve_<site>` group_vars).
4. Approve route in Headscale; add mesh grants for the site subnet.
5. Terraform site root under `terraform/sites/<site>/` with API token
   (`terraform@pve` user per node; secret in GitHub Secrets per site),
   storage/template locals, empty `services` map to start.
6. Ansible inventory: `pve_<site>` group (host connection via tailnet IP,
   or LAN IP while co-located), appended by the deploy workflow.
7. PBS storage defined on the node → germany PBS `10.0.0.86:8007`;
   backup jobs per node (central PBS, retention on the datastore).
8. Verify: host online in PDM (add as remote), guest-to-guest ping +
   service port across sites, one backup + restore test.

## Layout

```text
terraform/
  <germany1 root: existing files + imports>   # state: terraform-state/terraform.tfstate
  modules/guest-lxc/                          # shared LXC module
  sites/
    home/                                     # state: terraform-state/home.tfstate
    site-b/                                   # state: terraform-state/site-b.tfstate
ansible/
  inventory/hosts.yml                         # germany TF output + appended site hosts
  inventory/group_vars/pve_home.yml, pve_site_b.yml, proxmox_host.yml
  roles/guest_bridge/                         # vmbr1 per site
  roles/tailscale_client/                     # join + advertise/accept routes
  playbooks/hosts/guest-bridges.yml
  playbooks/hosts/proxmox-tailscale.yml       # hosts: proxmox_host:pve_home:pve_site_b
docs/multi-site-repo-plan.md                  # this file
docs/multi-site-pdm-headscale-pilot.md        # pilot runbook (live state)
```

## Phases

- [x] **0. Discovery** — pve1/pve2 inventoried (above); runner key works on
  both (pve1 via LAN through gateway, pve2 via tailnet).
- [x] **1. Scaffolding** — modules + site roots + mesh grants + guest-bridge
  role; germany root unchanged (plan stays clean).
- [ ] **2. Site-B proof** — code-deploy a throwaway LXC on pve2 from the
  runner, verify cross-site reachability, destroy via Terraform.
- [ ] **3. Home guests** — first real service on pve1 `vmbr1` via `sites/home`.
- [ ] **4. CI per site** — path-filtered jobs per site root, GitHub Secrets
  per site (`PROXMOX_URL_<SITE>`, `PROXMOX_TOKEN_<SITE>`), inventory
  fragments merged per site.
- [ ] **5. State safety** — nightly backup of `/home/runner/terraform-state/`
  to PBS; move backends to locked remote storage together.
- [ ] **Later** — guest-vm module for the first VM service; brownfield
  adoption per guest (only with maintenance windows); PDM remains the
  migration tool between these independently managed nodes.
