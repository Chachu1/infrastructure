# Handoff: Infrastructure Repo

**Last updated:** 2026-12-25
**Repo:** https://github.com/Chachu1/infrastructure (private)
**Local path:** `/home/mohsin/Documents/git_repos/infrastructure/`

---

## Current State

Infrastructure is fully deployed and operational. Application traffic is routed by the
gateway Caddy directly to service LXCs (Coolify is out of the public path for app
domains — see below).

| Service | Status | URL |
|---------|--------|-----|
| Proxmox host | Running | 168.119.81.167:8006 |
| Gateway (vm_id=100) | Running | 10.0.0.10 (Caddy/CoreDNS/WireGuard/nftables) |
| Uptime Kuma (vm_id=251) | Running | https://uptime.mhlab.me |
| GitHub Runner (vm_id=200) | Running | 10.0.0.2 |
| Postgres (vm_id=252) | Running | 10.0.0.20:5432 |
| App LXCs (10.0.0.61–89) | Running | jobs/screenshots/backfill/dashboard-api/frontend/devfront/devapi/prod-match/graylog/tailor + Judge/Executor/spec-rebuild + support VMs |
| ML/profile LXCs (10.0.0.90–92) | Running | `profile-builder` (290), `embedding-worker` (291), `matching-worker` (292); shared `/srv/pt-ml` bind mount |
| Cloudflare DNS | Active | per-service A records → 168.119.81.167 (proxied) |

### Routing cutover (2026-08-25)

Application domains (`jobs`, `screenshots`, `backfill`, `dashboard-api`, `frontend`,
`prod-match`) were moved off Coolify's Traefik and onto the gateway Caddy → dedicated
LXC fleet.

**Coolify decommissioned:** VM 300 (`10.0.0.60`) was removed from
`terraform/locals.tf`, taking `coolify.mhlab.me` and `*.backend.mhlab.me` with it.
The gateway's Caddy no longer has any Coolify site blocks.

### ML/profile GPU-host offload to germany1 (2026-12-25)

Production matching and profile workloads moved off the legacy LAN GPU host
(`192.168.1.171`, `Ryzen-mint`, RTX 4090) to native-systemd LXCs on `germany1`:

- **`profile-builder` (10.0.0.90, VMID 290):** units `profile-builder.service`
  (`worker.py`) and `profile-refine.service` (`refine_profiles.py --loop
  --limit 200 --concurrency 8 --max-attempts 3 --cost-cap-usd 1.00
  --idle-sleep 300`), sharing one release/venv/env; polls PostgreSQL
  `profile_rebuild_queue`.
- **`embedding-worker` (10.0.0.91, VMID 291):** timer-driven
  (`embedding-worker.service` is `/usr/bin/sleep infinity`).
  `embedding-nightly.timer` runs `pipelines/matcher/scripts/run_nightly.sh` at
  `01:30 UTC` (`05:30 Asia/Dubai`), before the `02:00 UTC` matcher tick. Uses
  remote `google/gemini-embedding-001` via OpenRouter/`ml/embedding_client.py`
  at 1024 dims, builds `encodings/normalized-v3` and `faiss/normalized-v3`
  (no torch/sentence-transformers).
- **`matching-worker` (10.0.0.92, VMID 292):** CPU-only FastAPI matcher on
  `:8010` (`/health` reports `gpus: 0`), active rankers `models/v8`, artifacts
  `normalized-v3`; also runs `ship-provenance.timer` every 5 min and
  `triage-nightly.timer` at `04:00 UTC`.
- **Shared artifacts:** host directory `/srv/pt-ml` on `germany1` is bind-
  mounted at `/opt/pt-ml` into both `embedding-worker` and `matching-worker`;
  app users/groups use uid/gid `1500`. Keep `normalized-v2` / `v7` directories
  until the active tree is verified (roll forward only).
- **Wiring:** `job-tracker-api` points `MATCHER_V3_API_URL` at
  `http://10.0.0.92:8010` (`MATCHER_V3_ENABLED=true`,
  `MATCHER_TRIGGER_ENABLED=false`). Deploys use the normal `deploy-app`
  dispatch for `profile-builder`, `embedding-worker`, `matching-worker`,
  `group-materializer`, `llm-drain` and `spec-rebuild`.
- **Legacy GPU host:** the old `matching-worker-v3-1`, `profile-builder-1` and
  `refine-drain-1` containers are stopped for production and old user crons
  were removed. `ollama-1` remains only as a local dev/OpenCode helper, not
  production pipeline. Rollback/runbook lives in
  `Price_Tracker/.agents/playbooks/deploy-matching-worker-v3.md`.

---

## What Was Done

### Infrastructure
1. Created private GitHub repo `Chachu1/infrastructure`
2. Terraform provisions 3 LXC containers on Proxmox via `bpg/proxmox` provider
3. Cloudflare DNS A records created automatically (proxied)
4. DNAT rules forward ports 80/443 to gateway, 51820 for WireGuard

### Configuration
5. Caddy reverse proxy with auto-TLS (HTTP-01 challenge) on gateway
6. CoreDNS for internal DNS (*.internal.mhlab.me → 10.0.0.x)
7. WireGuard client connecting to home network (192.168.12.0/24)
8. nftables firewall on gateway (ports 22, 80, 443, private subnets)
9. Uptime Kuma deployed via Docker Compose on container 251

### CI/CD
10. GitHub Actions workflows: plan (PR), apply (push to main), ansible (ansible changes)
11. Ansible inventory auto-generated from Terraform outputs
12. `gateway_services.yml` auto-generated with `caddy_hosts` and `dns_records`

---

## Key Decisions & Gotchas

| Topic | Decision | Why |
|-------|----------|-----|
| Caddy TLS | HTTP-01 challenge | Standard Caddy package; no Cloudflare DNS plugin needed |
| WireGuard AllowedIPs | `192.168.12.0/24` only | `0.0.0.0/0` breaks reply routing → Cloudflare 522 |
| Docker Compose | v2 plugin (`docker compose`) | v1 (`docker-compose`) not installed on Debian 12 |
| AppArmor | `security_opt: apparmor:unconfined` | Docker in LXC requires unconfined AppArmor |
| Cloudflare resource | `cloudflare_record` (not `cloudflare_dns_record`) | Correct Terraform resource type |
| Ansible lineinfile | Use `copy` module for multi-line content | `lineinfile` doesn't support `content` parameter |

---

## Environment Details

- **Proxmox node name:** `server` (not default `pve`)
- **Domain:** `mhlab.me`
- **DNS provider:** Cloudflare (proxied A records)
- **Private subnet:** `10.0.0.0/24` (vmbr1)
- **WireGuard subnet:** `192.168.12.0/24` (home network)
- **WireGuard gateway IP:** `192.168.12.2`
- **Shared ML artifacts:** `/srv/pt-ml` on `germany1` → `/opt/pt-ml` in LXCs `.91`/`.92`
  (uid/gid `1500`; `encodings/normalized-v3`, `faiss/normalized-v3`,
  `models/v8`, `provenance/`)
- **Legacy GPU host:** `192.168.1.171` (`Ryzen-mint`, RTX 4090) — retired from
  production 2026-12-25; local/rollback only
- **State backend:** Terraform Cloud (org: mhlab, workspace: proxmox-infra)

---

## SSH Access

```bash
# From local machine
ssh root@168.119.81.167              # Proxmox host

# From Proxmox host
pct enter 100                        # Gateway
pct enter 251                        # Uptime Kuma
pct enter 200                        # GitHub Runner
pct exec 290 -- systemctl status profile-builder profile-refine --no-pager
pct exec 291 -- systemctl status embedding-worker embedding-nightly.timer --no-pager
pct exec 292 -- systemctl status matching-worker ship-provenance.timer triage-nightly.timer --no-pager

# From gateway
ssh root@10.0.0.51                   # Uptime Kuma
ssh root@192.168.12.1                # Home network (via WireGuard)
```

---

## Common Tasks

### Adding a new service
1. Edit `terraform/locals.tf` — add entry with `vm_id`, `ip`, `domain`, `port`
2. Push to `main` — Terraform creates LXC + DNS, Ansible configures Caddy + CoreDNS

### Checking uptime-kuma
```bash
pct exec 251 -- docker ps
pct exec 251 -- curl -s -o /dev/null -w '%{http_code}' http://localhost:3001
```

### Checking Caddy
```bash
pct exec 100 -- systemctl status caddy
pct exec 100 -- journalctl -u caddy -f
```

### Checking WireGuard
```bash
pct exec 100 -- wg show
pct exec 100 -- ip rule list
```

---

## Key Files

| File | Purpose |
|------|---------|
| `terraform/locals.tf` | Service definitions (source of truth) |
| `terraform/dns.tf` | Cloudflare DNS records |
| `terraform/outputs.tf` | Ansible inventory generation |
| `ansible/inventory/group_vars/gateway_services.yml` | Auto-generated Caddy + DNS config |
| `ansible/roles/caddy/templates/Caddyfile.j2` | Caddy reverse proxy config |
| `ansible/roles/wireguard/templates/wg0.conf.j2` | WireGuard client config |
| `ansible/roles/uptime_kuma/templates/docker-compose.yml.j2` | Uptime Kuma container |
| `ansible/roles/gateway_network/templates/nftables.conf.j2` | Firewall rules |
| `docs/infrastructure-design.md` | Full design document |
| `docs/infrastructure-reference.md` | Operational reference |

---

## Suggested Skills

- `implement` — When adding new services or infrastructure
- `diagnosing-bugs` — If Terraform/Ansible issues arise during deployment
- `research` — If you need to look up Proxmox provider docs or Ansible module details
