# Deployment Speed & Runtime Resource Study

**Date:** 2026-12-24
**Scope:** Current Proxmox LXC + Terraform + Ansible + GitHub Actions delivery model.
**Goal:** Reduce deployment time and runtime resource/speed cost without harming isolation or rollback safety.

---

## Executive summary

**LXC itself is not the bottleneck.** The containers run near-native speed, and the existing
immutable-release + symlink rollback model is sound. The measured pain comes from **delivery
orchestration**:

1. **A single self-hosted runner serialises all app deploys.** On 2026-12-24, 15 services were
   dispatched at `10:05:00`. The 15 Ansible jobs took **45 s on average** (range 35–81 s), but the
   last service finished at `10:16:47` — **11 m 46 s wall time**, of which **up to 667 s was queue
   wait**. About **89% of the batch wall time was spent waiting for the runner**, not deploying.
2. **`site.yml` applies the entire fleet for any Ansible change.** A docs + one-role commit on
   2026-12-23 ran for **14 m 40 s** across 39 imported host playbooks. `base_user` alone took
   164 s, log shipping 117 s, and each host's configure play ~10 s; plays for single hosts cannot
   run in parallel.
3. **Fresh LXCs start from a stock OS template** and bootstrap Python/sudo/uv/Chromium packages on
   first use. New-service provisioning took **22 m 17 s** end-to-end (Terraform 2 m, Ansible 17 m).
4. **Worker restarts spend 10–40 s waiting on graceful shutdown.** `TimeoutStopSec=30` is reached
   on several workers; Carrefour's three units serialise the full timeout.
5. **Per-LXC build artifacts and aggressive cache cleanup.** Every deploy clears the `uv` cache
   (because 10–12 GiB roots filled up), so the next release re-downloads dependencies. The 15 app
   LXCs also duplicate OS, Python/Node, and Chromium installations.
6. **Configured limits are heavily over-subscribed on `germany1`.** 29 Terraform-managed LXCs + the
   manual runner LXC + 4 VMs request **82 vCPU / 153.5 GiB RAM** limits on a **12-thread / 62 GiB**
   host. Idle allocations are not reserved memory, but peaks can contend, and the sizing is not
   grounded in measured usage.

**Recommendation:** Keep LXC as the runtime. Fix the delivery path first (multi-runner or batched
parallel deploys, path-targeted Ansible, golden LXC template, gracefully-short restarts, bounded
caches). Then, if runtime cost is the priority, consolidate small companion services into fewer
LXCs with per-unit systemd limits. Only consider OCI/Compose or Kubernetes after those wins.

**Realistic targets:**

| Metric | Today | Target |
|---|---|---|
| Single service deploy (warm) | 30–77 s Ansible | ≤ 30 s |
| 15-service batch deploy | 11 m 46 s | ≤ 3 min (4 concurrent jobs) |
| Small `ansible/` change | 14 m 40 s | ≤ 2 min (targeted host/role only) |
| New LXC + first config | ~22 min | ≤ 5 min |
| Idle fleet memory/disk | 30 LXCs, 141.5 GiB RAM limits, 574 GiB disk | Consolidate small workers; measure and right-size |

---

## 1. Measured baseline

### 1.1 Per-service deploy (`deploy-app.yml` → `playbooks/deploy.yml`)

From the 2026-12-24 10:05 dispatch (15 parallel runs, one per service), using job start/end
timestamps and Ansible log task timestamps:

| Service | Active job | Queue wait |
|---|---:|---:|
| carrefour-scraper | 81 s | 543 s |
| pvl-verifier | 69 s | 398 s |
| spec-rebuild | 55 s | 250 s |
| enrichment-worker | 51 s | 307 s |
| local-scraper | 50 s | 39 s |
| group-materializer | 40 s | 171 s |
| backfill-ui | 40 s | 90 s |
| transform-worker | 39 s | 130 s |
| pdp-enricher | 39 s | 626 s |
| ops-router | 38 s | 467 s |
| dashboard-api | 37 s | 360 s |
| review-api | 37 s | 667 s |
| categorizer | 37 s | 212 s |
| job-tracker-api | 35 s | 2 s |
| llm-drain | 34 s | 507 s |

- Wall time for the batch: **11 m 46 s** (created 10:05:00, last job completed 10:16:47).
- Sum of active job time: **682 s**; mean 45.5 s.
- Maximum queue wait: **667 s**.
- All jobs ran on `github-runner` — one self-hosted runner process, so one job at a time.
- Deploy workflow creates the job only after ~2–3 s; the rest is Ansible.

Inside the Ansible deploy, the repeated fixed overhead is significant even when the release
already exists/builds quickly:

- `Gathering Facts`: 2–6 s.
- `app_systemd : Install base runtime packages` (`apt`, `update_cache: yes`): 3–7 s on every
  deploy, because `deploy.yml` re-includes the provisioning role.
- `Fetch latest refs`: 3–5 s of git fetch from GitHub via SSH.
- `Build release venv`: ~3 s warm path (fast; PyPI from Hetzner is not the main cost).
- `Restart <service>`: 2–30 s. The biggest outliers are the `TimeoutStopSec=30` workers:
  pvl-verifier 30 s, spec-rebuild 22 s, enrichment-worker 18 s, local-scraper 16 s.
- `Restart extra units` (carrefour-scraper): **41 s** for two extra units, plus 2 s for the main
  unit.

Notable measurement caveat: these timings are for a re-deploy where releases and browser
binaries already exist/cache quickly. Fresh browser/Node builds and first-time provisioning are
slower; the numbers above already prove the queue dominates the batch case.

### 1.2 Whole-infrastructure deploy (`site.yml`)

Run 51364829871 (2026-12-23), triggered by `7d708c6` — a commit that only changed
`ansible/roles/ops_router_db/**` and docs:

- Run wall time: **14 m 40 s** (`15:09:12` → `15:24:13`).
- Changes detection: 7 s; no Terraform; Ansible job: `15:09:24` → `15:24:12` (14 m 48 s).
- `site.yml` imports **39 host playbooks**, each usually with separate Bootstrap + Configure
  plays, and each Configure play targets **one host**. Plays run in order, not concurrently.

Play-time breakdown (top costs):

| Play | Time | Why |
|---|---:|---|
| `Base user for LXCs and VM` | 164 s | `hosts: gateway:lxc_apps:vm_apps` (33 hosts), default `forks=5`; `apt install sudo` with `update_cache: true` runs in waves (`Install sudo` alone 96 s). |
| `Configure log shipping` | 117 s | Filebeat role on all `lxc_apps`, including adding the Elastic APT repo with `update_cache: true` and installing packages per host. |
| `Bootstrap *` plays | ~1–2 s each, 30+ hosts | Wait-for-SSH + raw Python check + `setup:` repeated per host. |
| `Configure *` plays | ~10 s each, ~29 hosts | Per-host serial; each re-runs `common` (apt cache/packages, fail2ban, unused auto-upgrades) plus app role. |
| `Configure proxy nodes` | 64 s | Per-node proxy agent role with package/source copy. |
| `Configure ops-router` | 26 s | Temporal Docker stack role. |
| `Configure issue-agent runner` | 22 s | Runner setup + checks. |

Also note: `7d708c6` changed `ops_router_db`, which is only used by the manual
`playbooks/setup-ops-router.yml` — **not imported by `site.yml`**. The 15-minute run could not
have applied that change. Path targeting would both speed this up and surface the gap (see
§6).

### 1.3 New infrastructure provisioning

Run 50516113118 (2026-12-19, "Provision the ops router LXC and Temporal"):

| Stage | Time |
|---|---:|
| Waiting for the single runner before `changes` started | 169 s |
| `changes` | 7 s |
| `terraform` (create 1 LXC + DNS) | 117 s |
| `inventory` | 10 s |
| `ansible` (`site.yml`, full fleet) | **17 m 9 s** |
| End-to-end from trigger | **22 m 17 s** |

The 2 m 49 s pre-queue is another symptom of the single runner. The majority of active time is
the same fleet-wide `site.yml` cost, not Terraform.

### 1.4 Existing disk/cache constraints (from `docs/lxc-disk-space-audit-2026-11-13.md`)

- Per-app roots were 10–12 GiB, causing 85–100% usage before cleanup.
- `uv` caches had grown to **37.9 GB** fleet-wide, `npm` cache ~1 GB on frontend, Playwright
  browser revisions accumulated to 2 GB, per-app bare repos ~500 MB each.
- The current remediation:
  - post-deploy cleanup clears the `uv` cache on every successful deploy;
  - weekly maintenance clears caches and prunes old Playwright revisions/releases;
  - monthly aggressive mode runs git gc/fstrim.
- Host thin pool is only ~8.6% used (~6.9 TiB free). The 10–12 GiB root size is a
  policy choice, not a host capacity limit — and it forces the every-deploy cache wipe that
  makes the next deploy re-download packages.

---

## 2. Resource / runtime baseline

Configured from `terraform/locals.tf`:

| Group | Count | vCPU limits | RAM limits | Swap | Disk |
|---|---:|---:|---:|---:|---:|
| Terraform-managed LXCs | 29 | 74 | 141.5 GiB | 4 GiB | 574 GiB |
| VMs (Headscale/PDM/PBS/UI) | 4 | 8 | 12 GiB | 0 | 650 GiB |
| Manual `github-runner` LXC | 1 | 4 | 4 GiB (+1 GiB swap) | 1 GiB | 20 GiB |
| **Total configured limits** | **34** | **82** | **153.5 GiB** | 4 GiB | 1224 GiB |

Host `germany1` has **12 threads / 62 GiB RAM** (`docs/multi-site-repo-plan.md`).

- **CPU overcommit:** 82 vCPU limits vs 12 threads ≈ **6.8×**. LXC `cores` is a per-container
  CPU cap; unused caps don't cost runtime, but a burst across several browser workers can
  contend.
- **Memory:** 153.5 GiB of max limits vs 62 GiB physical ≈ **2.5×**. LXC memory is a cgroup
  max, not a reservation, so idle guests don't consume it — but there is no headroom against
  a simultaneous peak across Postgres (32 GiB limit), pvl-verifier (16), graylog (16),
  enrichment (8), ops-router (8), issue-agent (8), carrefour (6+2 swap).
- **Idle overhead per LXC:** a full Debian/Ubuntu userspace with its own systemd, sshd,
  fail2ban, unattended-upgrades, journal, APT caches, Python/Node toolchains, and often
  Chromium. 30 LXCs duplicate this 30 times.
- **Runtime speed:** LXC uses the host kernel directly — no hypervisor overhead. CPU-bound
  workers and Chromium are not slower because they are in LXC. The per-container 2-core cap
  is a real cap for a busy worker though; actual CPU/memory utilization was not measured in
  this study (see Phase 0).

---

## 3. Root causes, ranked by impact

1. **Single runner serialises app deploys** — biggest cause of 10+ minute multi-service
   releases; ~89% of the observed batch was queue wait.
2. **Fleet-wide, serially played `site.yml` for every infra change** — 15 min for a one-file
   change; 39 imports, one-host plays, default `forks=5`, repeated apt work.
3. **Stock template + repeated bootstrap** — every host runs wait-for-SSH/raw Python/apt
   Python/facts; fresh hosts install base packages and toolchains on demand.
4. **Worker shutdown timeouts** — 16–30 s per restart on several workers; 41 s for Carrefour
   extra units, serial per unit.
5. **Per-host build/cache cleanup** — `uv cache clean --force` every deploy due to small roots;
   duplicated caches/toolchains and ~500 MB bare repos per app; frontend `npm ci && build`
   per LXC rather than building once.
6. **Fleet sprawl and unmeasured right-sizing** — 30 LXCs for 15 app services plus supporting
   roles; configured maxima are far above the host; small services each pay a full OS tax.

---

## 4. Options

### Option A — Stay on LXC, fix delivery orchestration (recommended first)

Keep the runtime and immutable-release model; change how deploys are triggered and how Ansible
runs.

**A1. Add runner concurrency (days)**
- Register 2–4 self-hosted runner services (same LXC or a dedicated small LXC) with the same
  `proxmox` label; GitHub then runs up to N jobs concurrently.
- The runner LXC is only an orchestrator (SSH/Ansible); it is mostly idle while remote LXCs
  build. Give it 8 cores/4 GiB if running several concurrent jobs, and cap concurrency to
  ~4–6 so the 12-thread host does not get flooded by simultaneous builds.
- Alternative if more runners are undesirable: have Price_Tracker dispatch **one** `deploy-batch`
  event and run a single job that launches the per-service Ansible runs in parallel with a
  concurrency cap. More code, but no extra runner processes.

**A2. Target Ansible work; stop running `site.yml` for everything (days)**
- Map changed paths to affected playbooks/hosts in the Deploy workflow:
  - `playbooks/deploy/vars/<svc>.yml` or `playbooks/hosts/<svc>.yml` → that host only;
  - role change → the host(s) that include the role, or a group `--limit`;
  - `ansible/roles/ops_router_db/**` / `temporal_setup` → explicit
    `setup-ops-router.yml --limit postgres` (or whichever host needs it), not `site.yml`;
  - global/common changes → full fleet.
- Also allow `workflow_dispatch` with an optional `limit`/`playbook` input for ad-hoc runs.
- Side benefit: roles that are only in manual setup playbooks are no longer silently skipped
  behind a successful 15-minute `site.yml` run.

**A3. Make infra runs fast when they do run (1–2 weeks)**
- Extract Bootstrap and `common` into shared group plays (`hosts: gateway:lxc_apps:vm_apps`) so
  Ansible runs them in parallel across hosts instead of repeating per-host, and raise
  `forks` for those plays (e.g. 15–20) while keeping apt concurrency bounded (Ansible can use
  `throttle` on apt tasks).
- Enable fact caching or avoid re-running `setup:` per play.
- Move per-host app vars from playbook `vars:` into `host_vars/<host>.yml` if grouping
  `app_systemd` into one play. This is the structural change that would cut the per-host
  ~10 s configure plays from ~290 s serial to a few parallel batches.
- Guard expensive idempotent tasks so they don't re-run on every pass: `common` apt tasks
  already use `cache_valid_time`, but `update_cache: true` in `base_user`/filebeat forces
  cache updates; remove `update_cache` once the repo/package is installed or rely on the
  weekly maintenance apt update.
- Expect: full fleet run from ~15 min to ~3–5 min; targeted changes from ~15 min to < 2 min.

**A4. Golden LXC template / pre-baked base image (1–2 weeks)**
- Build a versioned Debian/Ubuntu `tar.zst` template (uploaded to `local:vztmpl`, referenced
  by `local.lxc_templates`) containing python3, sudo, git, curl, uv, fail2ban, filebeat, etc.
  Keep a browser variant with Chromium libs + Xvfb+Node for browser/frontend hosts.
- New LXCs boot ready for `app_systemd`; removes the 1–2 s bootstrap and multi-minute fresh
  apt installs from provisioning.
- Add a small template-refresh job (quarterly or on base package security changes); don't
  bake secrets.

**A5. Faster restarts / zero-downtime swap (days)**
- Find why workers ignore SIGTERM until the 30 s `TimeoutStopSec` expires; either handle the
  signal in the worker or reduce `TimeoutStopSec` for workers that are safe to terminate faster
  (e.g. 5–10 s). For Carrefour, restart the three units in parallel (or use systemd target
  reload) instead of serial `loop`.
- If true zero-downtime is needed for HTTP services, blue/green on a second port behind Caddy
  or overlapping units is a separate, larger project; for workers, a short restart is usually
  acceptable.

**A6. Rethink build/cache placement (1–2 weeks)**
- Enlarge app root disks modestly (e.g. 16–20 GiB; thin pool has ~6.9 TiB free) and replace the
  every-deploy `uv cache clean --force` with bounded cleanup (`uv cache prune` or size-capped
  periodic cleanup) so next deploys resolve locally. The current cleanup exists because the
  small roots filled; the host can afford a few GB per app.
- Keep Playwright browser revisions in a shared host bind mount / read-only location where
  versions allow; keep per-app bare repos out of each root or use shallow/partial fetches if
  repo size is still a problem.
- For `frontend`/`devfront`, build once in CI (`npm ci && npm run build`) and ship the build
  output rather than building on each LXC. A local wheelhouse / internal PyPI mirror is a
  lower-priority alternative since warm `uv` builds are already ~3 s.

### Option B — Consolidate LXC fleet (2–4 weeks)

Keep LXC (better isolation and simpler than Kubernetes) but run several small services per LXC
using systemd units with per-unit memory/CPU limits.

- **Keep dedicated:** `gateway`, `postgres`, `graylog`, `uptime-kuma`, `github-runner`,
  `issue-agent`, and each browser-heavy worker (`carrefour-scraper`, `pvl-verifier`,
  `enrichment-worker`, `screenshot-service`, `local-scraper`, `flaresolverr`).
- **Consolidate candidates:** small API/control-plane workers that share a similar lifecycle
  and are not browser-heavy — e.g. `categorizer`, `transform-worker`, `spec-rebuild`,
  `group-materializer`, `llm-drain`, and possibly `review-api`/`job-tracker-api`/`dashboard-api`
  (keep devfront/devapi isolated as the preview pair).
- **Benefits:** fewer OS copies, one Python/uv install per LXC, fewer Ansible targets, less
  per-LXC idle RAM/disk, and fewer configured memory maxima. Runtime speed is unchanged or
  slightly better (less idle overhead, burst capacity shared within the LXC).
- **Costs/risks:** a leak/crash affects co-located services; systemd `MemoryMax`/`CPUQuota`
  must be set per unit; deploy blast radius per host is larger; port/IP layout changes; you
  must move vars to host/unit level. This is a medium refactor, not a quick win.

### Option C — OCI images + Docker Compose on fewer hosts (3–6 weeks)

Build one image per service in CI (GHCR or local registry), deploy with
`docker compose pull && docker compose up -d` from a small number of LXC/VM hosts.

- **Pros:** build dependencies once, immutable OCI layers, fast pull/up, shared base layers,
  clear per-service limits, rollback by image tag, mature ecosystem. Eliminates per-LXC OS and
  dependency duplication.
- **Cons:** requires Dockerfiles and CI work in Price_Tracker; Docker inside Proxmox LXC needs
  nesting/AppArmor/keyctl privileges (already true for graylog/uptime-kuma, but moving all app
  LXCs to privileged Docker hosts widens the blast radius); browser images are large; existing
  native-systemd env/secret templating must be ported; Stateful Postgres/Graylog should stay
  native/dedicated. Deploy speed wins are real but migration cost is substantial.
- **Best phased use:** containerise new or stateless services first; use for frontend/devfront
  or APIs; keep browser workers native until there is a clear image-build win.

### Option D — Kubernetes / k3s / Nomad (not recommended now)

- Benefits only when there are many nodes/multi-site scheduling needs and a team to operate
  ingress, storage, images, and control plane.
- On a single 12-thread/62 GiB host, control-plane overhead and complexity add runtime cost
  with little deployment benefit over Option A/B. Nested containers in LXC add AppArmor/cgroup
  friction. Revisit only if the fleet grows to multiple active PVE nodes with shared workloads.

### Option E — VMs or microVMs (not recommended for app fleet)

- VMs add hypervisor overhead and slower provisioning (already used for orchestration/storage
  roles). LXC already gives near-native speed.
- MicroVM isolation (Firecracker/Kata) is useful for untrusted multi-tenant code, not for
  these owned services; it would add tooling without addressing the queue/serial-Ansible
  bottlenecks.

### Option comparison

| Option | Deploy speed gain | Runtime resource gain | Runtime speed | Effort | Risk |
|---|---|---|---|---|---|
| **A. Fix LXC delivery** | **Very high** (minutes → seconds for batch) | Low–medium (template, disk/cache) | Neutral | Low–medium | Low |
| **B. Consolidate LXCs** | Medium (fewer targets) | **High** (OS/deps/idle) | Neutral/slightly better | Medium | Medium |
| **C. OCI + Compose** | High (pull/up after build) | High (shared layers) | Similar | High | Medium–high (migration) |
| **D. Kubernetes** | Medium | Worse on 1 host | Neutral | Very high | High |
| **E. VMs/microVMs** | Worse | Worse | Slightly worse | High | Medium |

---

## 5. Recommendation & roadmap

### Phase 0 — Measure before resizing (1 day)
On `germany1`, capture per-guest actual usage over a normal day so consolidation/right-sizing
is evidence-based:

```bash
# Host CPU/RAM/load, and per-guest memory/CPU from cgroup (run from PVE host)
pvesh get /nodes/germany1/status --output-format yaml
for id in $(pct list | awk 'NR>1 {print $1}'); do
  echo "== $id =="
  pct exec "$id" -- free -m 2>/dev/null || true
done
```

Also inspect `lvs`/`df` per container and host `node_load1`/PSI (`/proc/pressure/*`).

### Phase 1 — Quick wins (days, low risk)
1. Add 3–4 runner services or a batched parallel deploy path; cap at ~4–6 concurrent deploys.
   Verify `github-runner` LXC has enough RAM/CPU (it is already 8 cores / 4 GiB
   RAM / 1 GiB swap / 20 GiB disk).
2. Path-target the Deploy workflow (host/role mapping + explicit `setup-ops-router` /
   `setup-issue-agent` triggers). Do not run `site.yml` for a single-service role change.
3. Fix the worker restart waits: investigate SIGTERM handling, lower `TimeoutStopSec` where
   safe, restart Carrefour's extra units in parallel.
4. Add `workflow_dispatch` inputs to run a specific playbook/limit.

### Phase 2 — Structural delivery improvements (1–2 weeks)
5. Build a golden LXC template (base + browser variant) and point `lxc_templates` at it.
6. Refactor `site.yml` bootstrap/common into group plays; move app vars to host vars and run
   `app_systemd` as a group play; raise `forks` and throttle apt. Add fact caching only if
   fact staleness is acceptable.
7. Enlarge app roots enough to stop wiping the `uv` cache every deploy; switch to `uv cache
   prune`/bounded cleanup; consider shared Playwright storage; build frontend in CI.

### Phase 3 — Consolidation / image strategy (2–4 weeks)
8. Right-size `cores`/`memory`/swap from Phase 0 data; remove unused limits.
9. Merge the 5–6 small non-browser services into 1–2 LXCs with systemd unit-level limits.
10. Evaluate OCI images for the next new/stateless service (or start with frontend/devfront
    if CI build is easy). Decide after measuring whether the remaining per-LXC build cost
    justifies Dockerfiles.

### Do not do yet
- Do not migrate the whole fleet to Kubernetes or VMs.
- Do not consolidate Postgres, gateway, Graylog, or browser workers with small APIs.

---

## 6. Side findings / caveats

- **Correctness gap surfaced by path analysis:** `ansible/roles/ops_router_db/**` is only
  referenced by `ansible/playbooks/setup-ops-router.yml`, which is intentionally not imported
  by `site.yml`. Commit `7d708c6` changed that role; the Deploy workflow still ran `site.yml`
  successfully for 14 m 40 s and did not apply the change. Any role changes under manual setup
  playbooks need a workflow trigger or must be run explicitly.
- **The GitHub Actions runner is a single point of failure** for all deploys and maintenance.
  Multiple runner services should run as distinct systemd units with the same labels; they
  can share one LXC if sized appropriately.
- **Measured timings are from a warm re-deploy.** First-time browser/Node builds and fresh
  LXC provisioning are slower; that strengthens the case for the golden template and CI-built
  frontend artifacts, but exact fresh-build timings still need one instrumented run.
- **Not measured:** live per-container CPU/memory/IO use, actual host peak/swap pressure, and
  per-task timings outside the sampled runs. Phase 0 closes that gap before any consolidation.
- **All numbers in §1 are from GitHub Actions API/logs on 2026-12-24** (deploy batch) and
  **2026-12-23** (`site.yml` run), with task timings parsed from the Ansible log timestamps.

---

## Appendix — key files

| File | Relevance |
|---|---|
| `.github/workflows/deploy-app.yml` | Single job per service; runs on `[self-hosted, proxmox]`; allowlist. |
| `.github/workflows/deploy.yml` | Path filter only detects `ansible/**` globally; runs `site.yml` for all hosts. |
| `ansible/ansible.cfg` | No `forks`, no fact cache; pipelining/ControlPersist enabled. |
| `ansible/playbooks/site.yml` | 39 imported host playbooks; serial single-host plays. |
| `ansible/playbooks/deploy.yml` | Re-runs `app_systemd` provisioning tasks per deploy; health waits; cache cleanup. |
| `ansible/roles/app_systemd/templates/app.service.j2` | `TimeoutStopSec=30`, `RestartSec=5`. |
| `ansible/roles/base_user/tasks/main.yml` | `apt install sudo` with `update_cache: true` on all hosts. |
| `ansible/roles/filebeat/tasks/main.yml` | Elastic repo + package install per host with cache update. |
| `terraform/locals.tf` | All service sizing; 82 vCPU / 153.5 GiB configured limits. |
| `docs/lxc-disk-space-audit-2026-11-13.md` | Root cause of the 10–12 GiB disk pressure and cache cleanup policy. |
