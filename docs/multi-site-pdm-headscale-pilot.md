# Multi-site Proxmox Pilot — PDM + Headscale (Germany + Home)

Status: pilot deployed 2026-12-11 for `germany1` (Hetzner) and `pve1` (site-a)
only. The remaining NAT sites are added later using this same pattern.
The nodes stay **standalone**: no corosync cluster, no Ceph, no shared storage.

## Decisions locked for the pilot

- Scope: Germany + home only; other sites later.
- Germany host SSH is gated at the **Hetzner firewall** (owner-managed):
  no public `tcp/22` allow rule. The temporary host iptables SSH allowlist
  used during the pilot was removed on 2026-12-11. Break-glass: add a
  temporary Hetzner allow for the current home public IP, or use the
  Hetzner KVM console. WireGuard/tailnet SSH paths do not traverse the
  public TCP/22 rule.
- Headscale is served publicly as `https://headscale.mhlab.me` behind the
  existing gateway Caddy (DNS-only Cloudflare record, UDP 3478 DNATed to the
  Headscale VM for STUN).
- The home LAN (`192.168.1.0/24`) is **not** advertised. Revisit later; the
  planned routed guest subnet for home is a dedicated bridge `10.0.1.0/24`.
- Migrations are offline/restart first over the WAN. Live migration only
  after a successful test and a compatible (generic) guest CPU model.

## Topology

| Node | Role | Private IP | Tailnet IP | Tags |
|---|---|---|---|---|
| `germany1` | PVE host (public 168.119.81.167) | `10.0.0.1` (`vmbr1`) | `100.64.0.1` | `tag:pve` |
| `headscale` | Headscale VM 285 on germany1 | `10.0.0.84` | — (control server, does not join) | — |
| `pdm` | PDM VM 284 on germany1, UI `:8443` tailnet-only | `10.0.0.85` | `100.64.0.3` | `tag:pdm` |
| `pbs-primary` | PBS VM 286 on germany1, UI `:8007`, datastore `/srv/pbs-primary` (500 GiB) | `10.0.0.86` | — (not yet on tailnet) | — |
| `headscale-ui` | Headplane VM 287 on germany1 (Limited Mode, Docker) | `10.0.0.87` | `100.64.0.5` | `tag:ui` |
| `ryzen-mint` | Operator workstation | home LAN | `100.64.0.4` | user `mhlab` (untagged) |
| `pve1` | PVE host (site-a) | `192.168.1.149` (`vmbr0`) | `100.64.0.2` | `tag:pve` |
| `pve2` | PVE host at Site B | Site B DHCP `192.168.1.232` (`vmbr0`); guest bridge `10.0.2.1` (`vmbr1`) | `100.64.0.8` | `tag:pve` |

Existing paths still in place during the pilot:

- Old UniFi/gateway WireGuard tunnel (`192.168.1.0/24` <-> `10.0.0.0/24` via
  gateway LXC): retired 2026-12-17. Public UDP `51820` now belongs to the
  proxy hub.
- Proxy WireGuard hub (`10.10.0.0/24`, UDP 51820) from the proxy-orchestrator
  work. Unrelated to Headscale (`100.64.0.0/10`); they coexist.

## Headscale

- Version: 0.29.8 `.deb` on VM 285 (`/etc/headscale/config.yaml`,
  `/var/lib/headscale/`, policy `/etc/headscale/policy.hujson`).
- `server_url: https://headscale.mhlab.me`, listens on `10.0.0.84:8080`
  behind Caddy; `trusted_proxies: [10.0.0.10/32]` so Caddy-supplied
  `True-Client-IP`/`X-Real-IP` are honoured.
- MagicDNS base domain `tail.mhlab.me`, split DNS for `internal.mhlab.me`
  via `10.0.0.10`. PVE hosts joined with `--accept-dns=false` for the pilot
  so their resolvers are unchanged.
- Embedded DERP is enabled (region 999, hostname-only DERP map — no literal
  `ipv4` — and STUN `3478` DNATed by the `proxmox_host` role, bound
  explicitly to the VM IPv4). External nodes resolve `headscale.mhlab.me`
  through public DNS to Caddy; VMs on germany1's `vmbr1` must map
  `10.0.0.10 headscale.mhlab.me` in `/etc/hosts` (gateway Caddy) to avoid
  the public-IP hairpin (PDM, headscale-ui, and germany1 have this entry).
  Caddy passes the `/derp` WebSocket upgrade. Fixed 2026-12-13: Hetzner
  firewall must allow inbound UDP/3478, and the gateway LXC exempts the
  Headscale VM from masquerade so STUN replies keep their source for the
  host DNAT reversal. `tailscale netcheck` reports the embedded region
  (~110–125 ms from home clients) and receives STUN replies; the Tailscale
  public DERP map remains as fallback. This is what makes CGNAT sites (which
  cannot hole-punch) usable.
- Registration: single-use preauth keys with tags. On Headscale >= 0.28 do
  **not** pass `--advertise-tags` with a preauth key (hard-rejected); tags
  come from the key. Expire unused keys (`headscale preauthkeys expire`).

Grants (deny-by-default):

- `mhlab@` -> `tag:pve` tcp/22, tcp/8006; `mhlab@` -> `tag:pdm` tcp/22, tcp/8443;
  `mhlab@` -> `tag:ui` tcp/3000
- `tag:pdm` -> `tag:pve` tcp/22, tcp/8006
- `tag:pve` -> `tag:pve` tcp/22, tcp/8006; `tag:pve` -> `tag:pdm` tcp/8443
- inter-site guest subnets `10.0.{0,1,2}.0/24` mesh: tcp/22, 8006, 8007, 5432
  (both directions between each site pair); `10.0.0.0/24` -> `tag:pve`
  tcp/22, 8006. Temporary `tcp:5201` iperf grant was removed after the test.
- `*` (all tailnet nodes and approved subnets) -> `10.0.0.0/24` all protocols
  and ports: any tailnet client can reach all germany1 LXCs/VMs by their
  `10.0.0.x` address (added 2026-12-19). Clients must accept routes
  (`tailscale set --accept-routes`), and the gateway LXC postrouting returns
  traffic destined to `100.64.0.0/10`, `10.0.1.0/24`, and `10.0.2.0/24`
  without masquerade so replies keep the guest source IP.
- inbound to the operator workstation (`100.64.0.4/32`) on `tcp:8010` from
  `10.0.0.0/24` and `tag:pve` (added 2026-12-21).

Back up `/etc/headscale` and `/var/lib/headscale` before upgrades.

Web UI (Headplane, Limited Mode): Headscale ships no admin UI. Headplane
runs in Docker on VM 287 at `http://headscale-ui.tail.mhlab.me:3000/admin`
(tailnet-only, plain HTTP inside the WireGuard tunnel). Login uses a
Headscale API key (`headscale apikeys create --expiration 90d`); the pilot
key is stored mode 0600 at `/root/headscale-api-key.txt` on VM 287 with a
copy in `/root/pilot-backups-20261211/` on germany1. Limited Mode covers
nodes/users/ACLs/pre-auth keys via the HTTP API — it cannot edit Headscale
DNS/settings or offer browser SSH (those need Headplane + Headscale on the
same host). The container reaches Headscale via `--add-host
headscale.mhlab.me:10.0.0.10` (gateway Caddy), avoiding the public-IP hairpin.

## PDM

- VM 284, PDM 1.2.x from the `pdm-no-subscription` repo, UI
  `https://100.64.0.3:8443` over the tailnet only (no public Caddy vhost).
  Initial login is `root@pam` with the VM root password; the bootstrap
  password was rotated by the owner on 2026-12-11 and the on-VM copy deleted.
- Remotes: `germany1` (`100.64.0.1`, self-signed cert pinned by fingerprint),
  `pve1` (public Let's Encrypt cert for `pve1.mhlab.me`; the PDM VM resolves
  that name to `100.64.0.2` via `/etc/hosts` and no fingerprint is pinned, so
  rotations are handled by the system trust store), and `pve2` (`100.64.0.8`,
  self-signed cert pinned by fingerprint; reachable after the Site B move).
- Each PVE node has a dedicated `pdm-svc@pve!pdm` API token (Administrator
  role at `/` for the pilot). Token secrets live in PDM's
  `/etc/proxmox-datacenter-manager/remotes.shadow` — never commit them.
  To rotate: create a new token on the PVE node, then
  `proxmox-datacenter-manager-admin remote update <id> --token <new>`.

## Verification performed

- `https://headscale.mhlab.me/health` passes through Caddy.
- All tailnet nodes online; PDM has `germany1`, `pve1` and `pve2` remotes
  configured and their guests. `pve2` API is reachable from the PDM VM
  (`https://100.64.0.8:8006` HTTP 200) after the Site B move.
- Direct paths: germany1 <-> pdm ~1 ms (same host), germany1 <-> pve1 direct
  at the existing internet RTT (~108 ms).
- Public SSH to germany1 is blocked at the Hetzner firewall (verified
  2026-12-11 14:20 UTC: public `22`/`8006`/`8443` timeout, `80`/`443` open,
  Headscale health passes). WG path (`root@10.0.0.1`) and tailnet path work,
  and the PDM UI answers HTTP 200 over the tailnet.
- Offline remote-migration test PASSED (throwaway LXC 900, `pve1 -> germany1`
  with `local-lvm:lvmthin` + `vmbr0:vmbr1` mappings, source deleted):
  1 GiB disk migrated in 15:49 (~1.1 MB/s — the home upload / high-RTT path
  is the bottleneck). On germany1 the guest was re-addressed to
  `10.0.0.90/24` via the gateway LXC, verified host/gateway/internet reach,
  and then destroyed. Plan production migration windows accordingly; live
  migration remains untested by design.
- PBS primary datastore created and registered active as storage
  `pbs-primary` on germany1 (no backup jobs defined yet).
- Site A subnet routing PASSED (2026-12-13): `pve1` guest bridge
  `vmbr1` `10.0.1.1/24` created, advertised and approved; cross-subnet
  grants both ways (tcp/22, 8006, 8007, 5432). Verified with a throwaway
  guest on `vmbr1` (destroyed afterwards): site-a guest → germany host/runner
  ping, tcp/8006 and tcp/5432; germany runner and gateway-LXC guests →
  site-a guest ping/tcp22. The CI runner → `pve1` tailnet route
  (`https://100.64.0.2:8006` and SSH) was also verified working on 2026-12-16.
- Site B moved and verified (2026-12-16): `pve2` DHCP lease at Site B is
  `192.168.1.232/24`; tailnet `100.64.0.8` online; route `10.0.2.0/24`
  Serving; services restored after move; PDM HTTP 200.
- Site-to-site throughput (5s single-stream iperf3, temporary tcp/5201
  grant removed afterwards): Home `pve1` ↔ Site B `pve2` **direct** at
  ~7–8 ms, ~89 Mbps `pve1 -> pve2` and ~49 Mbps `pve2 -> pve1`;
  Germany `germany1` ↔ Site B `pve2` **relayed via public Tailscale DERP
  (`dbi`/`nue`)**, ~138 ms, ~20–24 Mbps both ways. Germany is not on the
  Home↔Site B data path.

## Remaining work

1. PBS: primary VM + `pbs-primary` datastore are deployed and registered as
   storage on germany1. Still pending: backup jobs (germany1 guests first,
   then home over the tailnet once PBS joins the tailnet or the Germany
   subnet is advertised), a secondary PBS at a reliable site, and restore
   tests. Keep pgBackRest for PostgreSQL consistency.
2. Subnet routing (germany <-> site-a done 2026-12-13): both hosts advertise
   their guest subnets (`10.0.0.0/24`, `10.0.1.0/24`), approve them, and
   accept routes; cross-subnet grants cover tcp/22, 8006, 8007, 5432.
   The CI runner's default gateway was fixed to the gateway LXC
   (`10.0.0.10`), and on 2026-12-16 the runner → `pve1` tailnet path
   (`https://100.64.0.2:8006` and SSH) was verified working, so site-a
   inventory and Terraform use the tailnet IP. Still pending: the gateway-LXC
   return-path/no-masquerade fix for `100.64.0.0/10` for arbitrary guests,
   workstation `--accept-routes` for direct guest access, and the separate
   home-LAN decision (advertise nothing by default; UniFi return route vs
   SNAT if ever needed). Repeat the same pattern per new site (unique /24 per
   site, advertise + approve + accept + grants) — see
   `docs/multi-site-repo-plan.md`. Both sites now have path-filtered CI
   Terraform jobs, persistent `terraform@pve!terraform` tokens and per-site
   inventory fragments (`terraform/sites/site-a/`, `terraform/sites/site-b/`).
3. Remove the public `proxmox.mhlab.me` Caddy/DNS route after a soak period,
   then retire the UniFi tunnel route.
4. Repo: move Terraform state off the runner-local file to a locked remote
   backend; finish multi-node inventory/provider parameterization for the
   remaining sites. Pilot VMs 284–287 and the `headscale.mhlab.me` DNS
   record were imported into the runner state on 2026-12-13
   (`imported = true` in locals; no clone/machine drift), so the Terraform
   definitions are in sync and safe to apply from CI.
5. Accounts: named PVE admins with TFA on every node; narrow the PDM token
   roles after capability testing.
6. Operator access: join the workstation/laptop to the tailnet
   (`tag:admin` or user `mhlab`) for PDM UI access.

## Rollback

Additive pilot — nothing above removes the existing UniFi tunnel.

- Stop/destroy VMs 284/285 (PDM/Headscale) on germany1.
- On all PVE hosts (`germany1`, `pve1`, `pve2`): `tailscale down` / remove
  the tailscale apt source.
- Remove the `:3478` DNAT on germany1 (`iptables-save` again), remove the
  Caddy `headscale.mhlab.me` block and the DNS-only record, delete the
  `pdm-svc` tokens/users on the PVE nodes, and adjust the Hetzner firewall
  SSH rule as needed for recovery access.
