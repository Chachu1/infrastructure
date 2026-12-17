# Scrape-Attempt Leases & Shared FlareSolverr Rollout

**Scope:** infrastructure wiring for attempt-scoped proxy leases and the pinned
private shared FlareSolverr LXC. Consumer library/worker rollout lives in
`Chachu1/Price_Tracker` (`shared/python/src/price_tracker/utilities/scrape_attempt.py`).

## Source of truth

| Concern | Source of truth | Mirrored/provisioned by |
|---|---|---|
| Shared FlareSolverr LXC / IP / DNS | `terraform/locals.tf` (`flaresolverr`, VMID 283, `10.0.0.81`) | generated `ansible/inventory/hosts.yml` |
| Shared FlareSolverr software | `ansible/roles/flaresolverr` (pinned `flaresolverr_version: "3.5.2"`) | `ansible/playbooks/hosts/flaresolverr.yml`, imported by `site.yml` |
| PVL local FlareSolverr | `ansible/playbooks/hosts/pvl-verifier.yml` (pinned `3.5.2`, `127.0.0.1:8191`) | kept local; PVL does **not** use the shared solver |
| Proxy node declarations (tags, country) | `ansible/roles/proxy_node` + `ansible/inventory/host_vars/proxy-*.yml` / `group_vars/proxy_nodes.yml` | node agent `PROXY_NODE_TAGS` / `PROXY_NODE_COUNTRY` |
| Orchestrator node filtering | `services/proxy-orchestrator/selection.py` (`required_tags` subset check) | no change needed for country filtering |
| Service env (authoritative) | `ansible/playbooks/deploy/vars/<service>.yml` | force-rendered by `playbooks/deploy.yml` on per-service deploy |
| Service env (first provision) | `ansible/playbooks/hosts/<service>.yml` `app_env_vars` | mirrors non-secret deploy vars; `site.yml` does not overwrite existing env |
| Release archive + shared library | `app_archive_paths: ["services/local-scraper", "shared/python", "sql"]` in both local-scraper and Carrefour deploy vars/host playbooks | `playbooks/deploy.yml` and generated `deploy-*.sh` build the venv and run `uv pip install -e shared/python` |
| Orchestrator readiness/liveness | `services/proxy-orchestrator/app.py` (`/health` liveness, `/ready` fleet readiness) | private monitoring only |
| Old solver endpoint | `configs/flaresolverr/` (`192.168.1.207:8191`) | retired route; only retained in flag-off configuration during rollout |

### Consumer env wiring

- `PROXY_ORCHESTRATOR_URL=http://10.0.0.80:8080`
- `PROXY_ORCHESTRATOR_TOKEN` — **consumer token only** (GitHub secret →
  deploy env → `/etc/<service>/env`). Never pass
  `PROXY_ORCHESTRATOR_ADMIN_TOKEN` to app services.
- `SCRAPE_ATTEMPT_LEASES` — opt-in gate read by the Price_Tracker shared
  library; only the exact value `1` enables lease mode. GitHub repository
  variable `SCRAPE_ATTEMPT_LEASE_SERVICES` is a comma-separated list of enabled
  service names, initially empty. Each service keeps its setting across
  routine redeploys. A manual `deploy.yml` run can override that service
  with `-e scrape_attempt_leases_enabled=1`.

| Service | Solver URL in managed mode | Orchestrator env | Flag-off setting |
|---|---|---|---|
| `pvl-verifier` | local `PVL_FLARESOLVERR_URL=http://127.0.0.1:8191` | URL + consumer token + leases | `PVL_PROXY_NODES=socks5://192.168.1.207:1080` |
| `local-scraper` | shared `FLARESOLVERR_URL=http://10.0.0.81:8191` | URL + consumer token + leases | `SCRAPE_PROXY_URL` secret |
| `enrichment-worker` | shared `FLARESOLVERR_URL=http://10.0.0.81:8191` | URL + consumer token + leases | `SCRAPE_PROXY_URL`, `PROXY_RETAILERS` |
| `carrefour-scraper` (both `carrefour-scraper` and `carrefour-pdp` units) | none; headed Chromium | URL + consumer token + leases on **both units** | `SCRAPE_PROXY_URL` |

Swas and Lulu switch solver URL in the same deploy that enables leases. This
avoids routing them through Germany without the required residential exit.
Managed services omit the legacy static proxy settings. Remove the old config
and the `SCRAPE_PROXY_URL` repository variable and secret after the final cutover.

## Node egress-country gate

The shared library requests `required_tags: ["country:<ISO>"]` when a worker
declares an egress country (canonical form `country:AE`). The node agent adds
one canonical `country:XX` tag from `PROXY_NODE_COUNTRY`, preserving existing
`site-a`/`site-b` tags. Existing orchestrator `required_tags` filtering handles
selection; no orchestrator schema/API change is needed.

**Gate:** the repository does not contain evidence that both live proxy sites
(`proxy-a` at Site A and `proxy-b` at Site B) egress in the UAE (`AE`).
Therefore live host_vars do **not** declare `country:AE` by default. After
verifying each node's actual public egress country, declare it explicitly:

```bash
# explicit all-node deploy input
PROXY_NODE_EGRESS_COUNTRY=AE ansible-playbook ansible/playbooks/hosts/proxy-nodes.yml
# or per-node host_vars: proxy_node_egress_country: "AE"
```

Verify the canonical tag is advertised:

```bash
curl -sS -H "Authorization: Bearer $PROXY_ORCHESTRATOR_ADMIN_TOKEN" \
  http://10.0.0.80:8080/v1/admin/status | jq '.nodes[] | {node_id, tags, status, proxy_ok}'
```

Until that gate is satisfied, requesting `required_tags=["country:AE"]` will
return `no_healthy_nodes`/no matching node; keep `SCRAPE_ATTEMPT_LEASES` off.

## FlareSolverr v3.5.2 proxy note

Pinned `3.5.2` was verified in a cached official image with network disabled
and a controlled SOCKS fixture:

- `socks5://...` made the actual proxied request and returned the fixture
  marker.
- `socks5h://...` returned `status=ok` but did **not** send the fixture request
  through the proxy.

Use `socks5://` lease URLs for FlareSolverr (nodes already advertise
`socks5://`), and the worker library normalizes browser/solver proxy URLs to
`socks5`. A **live egress canary is still required** before enabling lease mode
in production.

## Canary runbook

1. **Provision shared solver** (Terraform first if LXC not yet created, then
   Ansible):
   ```bash
   ansible-playbook ansible/playbooks/hosts/flaresolverr.yml
   curl -fsS http://10.0.0.81:8191/health
   ```
   Confirm it listens only on `10.0.0.81:8191` and is not publicly reachable.
2. **Verify node egress country** and apply the explicit country declaration
   (see gate above). Confirm `/ready` stays 200 and nodes report `proxy_ok`.
3. **Deploy the app and prerequisites.** Deploy the Job Tracker deferral
   endpoint before enabling any LXC worker. Apply Price Tracker's
   `sql/082_pdp_scrape_deferral.sql` before enabling a PDP worker.
   Leave `SCRAPE_ATTEMPT_LEASE_SERVICES`
   empty while staging. Smoke-test the shared solver with a leased SOCKS5 exit
   from an app LXC and confirm no admin token enters a consumer env file.
4. **Canary one service at a time.** Start with `pvl-verifier` in the repository
   list. After it passes, add `local-scraper`, `enrichment-worker`, and
   `carrefour-scraper` in order. Check leases and outcomes in `/v1/admin/status`
   or `/metrics`, verify the observed egress for real jobs, and confirm the lease
   returns after each attempt.
5. **If a canary fails, pause the affected work** or redeploy a verified
   reachable configuration. Turning off the gate only restores the previous
   configuration; the home-LAN endpoint is unreachable from Germany.

## Orchestrator readiness (`/ready`)

Private, read-only, no admin token. Returns HTTP 200 with
`{"status":"ready","healthy_nodes":N}` when at least one node is non-disabled,
fresh (heartbeat within timeout) and last-probe healthy; otherwise HTTP 503
with `{"status":"not_ready","healthy_nodes":N}`. Cooldowns and capacity are
ignored (scoped/transient). `/health` remains process liveness only.
