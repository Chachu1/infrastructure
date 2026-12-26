locals {
  network = {
    bridge  = "vmbr1"
    subnet  = "10.0.0.0/24"
    gateway = "10.0.0.1"
  }

  # LXC templates (on local directory storage)
  lxc_templates = {
    debian = "local:vztmpl/debian-12-standard_12.12-1_amd64.tar.zst"
    ubuntu = "local:vztmpl/ubuntu-24.04-standard_24.04-2_amd64.tar.zst"
  }

  # VM template IDs (auto-updated weekly by cron on Proxmox host)
  vm_templates = {
    debian = 9001
    ubuntu = 9002
  }

  services = {
    # Gateway - Caddy, WireGuard, CoreDNS, nftables
    gateway = {
      vm_id  = 100
      cores  = 4
      memory = 4096
      disk   = 4
      ip     = "10.0.0.10/24"
    }

    uptime-kuma = {
      vm_id  = 251
      cores  = 1
      memory = 1024
      disk   = 10
      ip     = "10.0.0.51/24"
      domain = "uptime.mhlab.me"
      port   = 3001
    }

    postgres = {
      type         = "lxc"
      distro       = "ubuntu"
      vm_id        = 252
      cores        = 8
      memory       = 32768
      disk         = 200
      ip           = "10.0.0.20/24"
      internal_dns = "postgres"
    }

    proxmox = {
      type   = "external"
      ip     = "10.0.0.1"
      domain = "proxmox.mhlab.me"
      port   = 8006
      scheme = "https"
    }

    # App LXCs - 10.0.0.61-69 reserved for application LXCs
    categorizer = {
      vm_id        = 260
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.61/24"
      internal_dns = "categorizer"
    }

    review-api = {
      vm_id        = 261
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.62/24"
      domain       = "prod-match.mhlab.me"
      port         = 8013
      internal_dns = "review-api"
    }

    # ── Full LXC migration services (PRD_LXC_FULL_MIGRATION) ──────────────
    # LXCs are created WITHOUT a `domain` first (Caddy still routes to Coolify
    # at 10.0.0.60). After the app is deployed + health-checked on the LXC, a
    # follow-up commit moves `domain` here to cut traffic over (PRD §8).

    job-tracker-api = {
      vm_id        = 262
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.63/24"
      domain       = "jobs.mhlab.me"
      port         = 8001
      internal_dns = "job-tracker-api"
    }

    dashboard-api = {
      vm_id        = 263
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.64/24"
      domain       = "dashboard-api.mhlab.me"
      port         = 8002
      internal_dns = "dashboard-api"
    }

    transform-worker = {
      vm_id        = 264
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.65/24"
      internal_dns = "transform-worker"
    }

    backfill-ui = {
      vm_id        = 265
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.66/24"
      domain       = "backfill.mhlab.me"
      port         = 8012
      internal_dns = "backfill-ui"
    }

    screenshot-service = {
      vm_id        = 266
      cores        = 2
      memory       = 4096
      disk         = 12
      ip           = "10.0.0.67/24"
      domain       = "screenshots.mhlab.me"
      port         = 8010
      internal_dns = "screenshot-service"
    }

    local-scraper = {
      vm_id        = 267
      cores        = 2
      memory       = 4096
      disk         = 12
      ip           = "10.0.0.68/24"
      internal_dns = "local-scraper"
    }

    # Dedicated Carrefour scraper. Same services/local-scraper code as
    # local-scraper, but runs headed under Xvfb because Carrefour's Akamai
    # protection rejects headless browsers, and on its own queue so Carrefour
    # traffic never competes with the Swas local scraper.
    #
    # Runs TWO headed workers (search scraper + PDP fetcher), each capped at
    # 3 GiB by its systemd unit, hence memory is 6 GiB with 2 GiB swap so a
    # Chromium leak degrades to paging instead of stalling the node on I/O
    # (see Price_Tracker .agents/playbooks/carrefour-lxc-memory.md).
    carrefour-scraper = {
      vm_id        = 272
      cores        = 2
      memory       = 6144
      swap         = 2048
      disk         = 12
      ip           = "10.0.0.74/24"
      internal_dns = "carrefour-scraper"
    }

    enrichment-worker = {
      vm_id        = 268
      cores        = 4
      memory       = 8192
      disk         = 12
      ip           = "10.0.0.69/24"
      internal_dns = "enrichment-worker"
    }

    pdp-enricher = {
      vm_id        = 271
      cores        = 2
      memory       = 4096
      disk         = 12
      ip           = "10.0.0.73/24"
      internal_dns = "pdp-enricher"
    }

    frontend = {
      vm_id        = 269
      cores        = 2
      memory       = 2048
      disk         = 12
      ip           = "10.0.0.70/24"
      domain       = "frontend.mhlab.me"
      port         = 3000
      internal_dns = "frontend"
    }

    # Development preview pair. devfront serves the feature branch and points
    # its BFF at devapi, so auth/scoping/writes can be tested without touching
    # the live frontend or dashboard-api. devapi has no public domain.
    devfront = {
      vm_id        = 275
      cores        = 2
      memory       = 2048
      disk         = 12
      ip           = "10.0.0.77/24"
      domain       = "devfront.mhlab.me"
      port         = 3000
      internal_dns = "devfront"
    }

    devapi = {
      vm_id        = 276
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.78/24"
      internal_dns = "devapi"
    }

    pg-backup = {
      vm_id        = 270
      cores        = 1
      memory       = 1024
      disk         = 10
      ip           = "10.0.0.71/24"
      internal_dns = "pg-backup"
    }

    # Graylog log management (Graylog + MongoDB + OpenSearch via Docker compose)
    graylog = {
      vm_id        = 280
      cores        = 4
      memory       = 16384
      disk         = 60
      ip           = "10.0.0.72/24"
      domain       = "graylog.mhlab.me"
      port         = 9000
      internal_dns = "graylog"
    }

    # Tailoring shop ERP (Flask + SQLite) - tailor.mhlab.me
    tailoring-erp = {
      vm_id        = 273
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.75/24"
      domain       = "tailor.mhlab.me"
      port         = 8004
      internal_dns = "tailor"
    }

    # PVL price-verification worker (issue #106). Internal worker: no public
    # domain/port; it claims price_verification_jobs, re-fetches suspicious
    # PDPs (Playwright + local FlareSolverr, issue #107), and writes proof PNGs
    # to the screenshot bucket (price-proof/ prefix). 8 cores / 16 GiB keeps
    # two Chromium instances (Playwright + FlareSolverr) comfortable.
    pvl-verifier = {
      vm_id        = 274
      cores        = 8
      memory       = 16384
      swap         = 2048
      disk         = 24
      ip           = "10.0.0.76/24"
      internal_dns = "pvl-verifier"
    }

    # ── Proxy orchestrator stack (PRD proxy-orchestrator) ─────────────────
    # Private WireGuard hub. The Proxmox host DNATs UDP 51820 to this LXC and
    # routes 10.10.0.0/24 via it (see ansible/roles/proxmox_host).
    #
    # `proxmox_virtual_environment_container.app` does not set `unprivileged`,
    # and the bpg/proxmox provider defaults it to `false`, so app LXCs are
    # privileged and can use kernel WireGuard (/dev/net/tun + CAP_NET_ADMIN)
    # exactly like the gateway LXC.
    wg-hub = {
      vm_id        = 281
      cores        = 1
      memory       = 512
      disk         = 4
      ip           = "10.0.0.5/24"
      internal_dns = "wg-hub"
    }

    # Control plane only: leases/reports/heartbeats, private bind on :8080.
    # Ubuntu 24.04 gives the service Python 3.12 (repo standard).
    proxy-orchestrator = {
      vm_id        = 282
      cores        = 1
      memory       = 1024
      disk         = 8
      ip           = "10.0.0.80/24"
      distro       = "ubuntu"
      internal_dns = "proxy-orchestrator"
    }

    # Shared FlareSolverr; Chromium egresses through a leased proxy node.
    flaresolverr = {
      vm_id        = 283
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.81/24"
      internal_dns = "flaresolverr"
    }

    # ── Multi-site management pilot (PDM + Headscale) ─────────────────────
    # Standalone-node model: no corosync cluster, no Ceph. PDM and Headscale
    # run as separate VMs on germany1 and are reached over the tailnet /
    # gateway Caddy, never as public PVE/PDM UIs. These VMs were created
    # manually for the pilot and imported into Terraform state afterwards.
    headscale = {
      type         = "vm"
      distro       = "debian"
      vm_id        = 285
      imported     = true
      cores        = 2
      memory       = 2048
      disk         = 50
      ip           = "10.0.0.84/24"
      domain       = "headscale.mhlab.me"
      port         = 8080
      internal_dns = "headscale"
    }

    pdm = {
      type         = "vm"
      distro       = "debian"
      vm_id        = 284
      imported     = true
      cores        = 2
      memory       = 4096
      disk         = 50
      ip           = "10.0.0.85/24"
      internal_dns = "pdm"
    }

    pbs-primary = {
      type         = "vm"
      distro       = "debian"
      vm_id        = 286
      imported     = true
      cores        = 2
      memory       = 4096
      disk         = 500
      ip           = "10.0.0.86/24"
      internal_dns = "pbs-primary"
    }

    headscale-ui = {
      type         = "vm"
      distro       = "debian"
      vm_id        = 287
      imported     = true
      cores        = 2
      memory       = 2048
      disk         = 50
      ip           = "10.0.0.87/24"
      internal_dns = "headscale-ui"
    }

    # ── Matcher Judge/Executor split (issue #85) ──────────────────────────
    # Judge: pure decision producer. Reads `pending` rows from
    # match_review_queue, calls OpenRouter, writes accepted/rejected. Never
    # touches product_groups. Needs only Python + HTTPS egress to OpenRouter.
    llm-drain = {
      vm_id        = 277
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.79/24"
      distro       = "ubuntu"
      internal_dns = "llm-drain"
    }

    # Executor: reconciles accepted decisions (human, LLM or ops) into
    # product_groups, or records an open match_materialize_conflicts row.
    # Colocated with Postgres (10.0.0.20) instead of the GPU host's ~123 ms
    # WAN link to it, so the 500-pair batches stay sub-second.
    group-materializer = {
      vm_id        = 278
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.82/24"
      distro       = "ubuntu"
      internal_dns = "group-materializer"
    }

    # Deterministic normalize-only spec rebuild worker. DB-only; no public
    # domain or HTTP listener. Claims spec_recipe_rebuild_requests and walks
    # the item snapshot in keyset batches. Small footprint.
    spec-rebuild = {
      vm_id        = 279
      cores        = 2
      memory       = 2048
      disk         = 10
      ip           = "10.0.0.83/24"
      internal_dns = "spec-rebuild"
    }

    # Ops router: authenticated webhook ingress + Temporal worker, plus a
    # private Temporal server/UI stack. Temporal uses its own databases
    # (`temporal`, `temporal_visibility`) on the existing Postgres LXC .20.
    # Caddy only exposes the two public webhook paths; `/webhooks/graylog`
    # stays internal and Temporal gRPC/UI bind loopback on the LXC.
    ops-router = {
      vm_id        = 288
      cores        = 2
      memory       = 8192
      disk         = 20
      distro       = "ubuntu"
      ip           = "10.0.0.88/24"
      domain       = "ops.mhlab.me"
      port         = 8014
      internal_dns = "ops-router"
      public_paths = ["/webhooks/sns", "/webhooks/github"]
    }

    # Dedicated runner for the generic Price_Tracker issue agent. Internal
    # only: no domain or Caddy route. The `issueagent` OS user has no sudo,
    # no production SSH keys and only read-only Postgres/Graylog credentials
    # supplied per workflow run. See docs/issue-agent-rollout.md.
    issue-agent = {
      vm_id        = 289
      cores        = 4
      memory       = 12288
      disk         = 30
      distro       = "ubuntu"
      ip           = "10.0.0.89/24"
      internal_dns = "issue-agent"
    }

    # ── GPU-host offload (native systemd LXCs on germany1) ────────────────
    # profile-builder runs both the deterministic profile worker and the
    # refine_profiles.py LLM drain as an extra systemd unit from one release.
    profile-builder = {
      vm_id        = 290
      cores        = 2
      memory       = 4096
      swap         = 1024
      disk         = 20
      distro       = "ubuntu"
      ip           = "10.0.0.90/24"
      internal_dns = "profile-builder"
    }

    # embedding-worker is timer-driven (nightly remote-API encoder + FAISS
    # build). /srv/pt-ml on germany1 is bind-mounted at /opt/pt-ml so the
    # artifacts are shared with matching-worker.
    embedding-worker = {
      vm_id        = 291
      cores        = 4
      memory       = 8192
      swap         = 2048
      disk         = 20
      distro       = "ubuntu"
      ip           = "10.0.0.91/24"
      internal_dns = "embedding-worker"
      mount_points = [
        {
          volume = "/srv/pt-ml"
          path   = "/opt/pt-ml"
          shared = true
        },
      ]
    }

    # matching-worker serves the CPU-only FastAPI matcher on :8010 and runs
    # provenance shipping + nightly review-queue triage timers.
    matching-worker = {
      vm_id        = 292
      cores        = 6
      memory       = 12288
      swap         = 2048
      disk         = 20
      distro       = "ubuntu"
      ip           = "10.0.0.92/24"
      internal_dns = "matching-worker"
      mount_points = [
        {
          volume = "/srv/pt-ml"
          path   = "/opt/pt-ml"
          shared = true
        },
      ]
    }

    # Model research worker: identity resolution + evidence-backed model
    # dossiers. Runs the restricted headless OpenCode CLI (websearch/webfetch
    # only) at concurrency 2; internal-only, no HTTP listener.
    research-enricher = {
      vm_id        = 293
      cores        = 2
      memory       = 4096
      disk         = 12
      distro       = "ubuntu"
      ip           = "10.0.0.93/24"
      internal_dns = "research-enricher"
    }

    # Example VM (uncomment to add a VM service):
    # my-vm = {
    #   type   = "vm"
    #   distro = "ubuntu"    # or "debian" (default)
    #   vm_id  = 300
    #   cores  = 2
    #   memory = 2048
    #   disk   = 50          # minimum 50GB for VMs
    #   ip     = "10.0.0.60/24"
    #   domain = "app.mhlab.me"
    #   port   = 8080
    # }
  }
}
