# Ops Router + Private Temporal Rollout

**Status:** source-controlled, **not applied** to live infrastructure.
**Target host:** dedicated `ops-router` LXC — `10.0.0.88`, VMID 288, 2 vCPU,
8192 MiB RAM, 20 GiB disk, Ubuntu 24.04.
**Public URL:** `https://ops.mhlab.me` (standard HTTPS 443 on Cloudflare/gateway
Caddy) with only `/webhooks/sns` and `/webhooks/github` allowed; the backend is
`10.0.0.88:8014`.
**Internal DNS:** `ops-router.internal.mhlab.me` → `10.0.0.88`.

## What is deployed

| Component | Location | Exposure |
|---|---|---|
| `ops-router` API (`uvicorn main:app --host 0.0.0.0 --port 8014`) | native systemd, `ops-router.service` | Only `/webhooks/sns` and `/webhooks/github` via `https://ops.mhlab.me` → `:8014` |
| `ops-router` Temporal worker (`python -u worker.py`) | native systemd, `ops-router-worker.service` | Internal only, no HTTP listener |
| Temporal server (gRPC `127.0.0.1:7233`) | Docker Compose, `temporal-server` | Loopback on the LXC only |
| Temporal UI (`127.0.0.1:8233`) | Docker Compose, `temporal-ui` | Loopback on the LXC only |
| Temporal Postgres stores | Existing Postgres LXC `10.0.0.20:5432` | Separate databases `temporal` + `temporal_visibility` |
| Ops router app/audit state | Existing Postgres LXC `10.0.0.20:5432` | Dedicated schema `ops_router` in app DB `postgres`; least-privilege roles |

Files:

- `terraform/locals.tf`, `terraform/outputs.tf` — `ops-router` LXC/DNS,
  `domain = ops.mhlab.me`, backend `port = 8014`, and `public_paths` metadata.
- `.github/workflows/deploy.yml` — regenerates `gateway_services.yml` from
  Terraform outputs (including `public_paths`) and forwards new secrets to
  Ansible.
- `ansible/roles/caddy/templates/Caddyfile.j2` — path allowlist rendering.
- `ansible/roles/temporal/` — private Temporal server/UI Docker Compose stack
  (skips provisioning with a warning if `TEMPORAL_POSTGRES_PASSWORD` is unset,
  so it never blocks first LXC bootstrap).
- `ansible/roles/temporal_setup/` — Temporal Postgres role/databases, schema
  and namespace setup.
- `ansible/roles/ops_router_db/` — least-privilege `ops_router_app` and
  `ops_router_pipeline_ro` roles and grants.
- `ansible/playbooks/setup-ops-router.yml` — explicit, optional setup playbook
  combining the two setup roles above (and provisioning Temporal via the
  `temporal` role if site bootstrap skipped it).
- `ansible/playbooks/hosts/ops-router.yml` and
  `ansible/playbooks/deploy/vars/ops-router.yml` — LXC provisioning and app
  deploy wiring.
- `.github/workflows/deploy-app.yml` — allowlists `ops-router` deploys.

## Routing model (Cloudflare → Caddy → LXC)

This follows the existing infrastructure routing model:

1. Terraform `local.services.ops-router` has `domain = "ops.mhlab.me"` and
   `port = 8014`. `terraform/dns.tf` creates the proxied Cloudflare A record
   for `ops.mhlab.me` → Proxmox public IP. `terraform/outputs.tf` emits the
   service (`domain`, `backend_ip`, `port`, `scheme`, `public_paths`).
2. The `deploy.yml` workflow regenerates
   `ansible/inventory/group_vars/gateway_services.yml` from `terraform output
   -json services`; `public_paths` is copied into the `caddy_hosts` entry.
3. The gateway playbook loads `gateway_services.yml` and renders Caddy on
   port 443. `ops.mhlab.me` proxies only the allowlisted paths to
   `10.0.0.88:8014` and returns 404 for everything else.

Rendered block:

```caddyfile
ops.mhlab.me {
    @allowed_paths path /webhooks/sns /webhooks/github
    handle @allowed_paths {
        reverse_proxy 10.0.0.88:8014
    }
    handle {
        respond "Not Found" 404
    }
}
```

Consequences:

- `https://ops.mhlab.me/webhooks/sns` — public (SNS delivers from AWS).
- `https://ops.mhlab.me/webhooks/github` — public (GitHub delivers from GitHub).
- `/webhooks/graylog` — **not public**; Graylog uses the internal address
  `http://ops-router.internal.mhlab.me:8014/webhooks/graylog` (or
  `http://10.0.0.88:8014/webhooks/graylog`).
- `/health`, Temporal UI, Temporal gRPC and everything else — **not public**.
- The Caddy matcher is exact-path; the API only defines `POST` handlers, so
  other methods receive 405 from the app.

Temporal UI is bound to loopback. For operator access use an SSH tunnel, e.g.
from a tailnet/home host:

```bash
ssh -J root@10.0.0.10 root@10.0.0.88 -L 8233:127.0.0.1:8233
# then open http://127.0.0.1:8233
```

To allow private-LAN UI access intentionally, override `temporal_ui_bind` to
`10.0.0.88` before applying; do not add it to Caddy without authentication.

## ops-router app contract (coordinated with Price_Tracker core/GitHub)

Source lives in `Chachu1/Price_Tracker` under `services/ops-router/` and is
released via the normal immutable-release `deploy.yml` path with archive paths
`services/ops-router`, `shared/python`, `sql`.

Entry points:

- API: `uvicorn main:app --host 0.0.0.0 --port 8014` from
  `/opt/ops-router/current/services/ops-router` (`ops-router.service`).
- Worker: `python -u worker.py` from the same directory/venv
  (`ops-router-worker.service`, installed as an `app_extra_units` unit).
- Requirements: `services/ops-router/requirements.txt` (observed deps:
  `fastapi`, `uvicorn[standard]`, `httpx`, `temporalio`, `psycopg[binary]`,
  `PyJWT[crypto]`, `cryptography`, `certifi>=2026.10.19`).
- Source modules: `main.py`, `core.py`, `sns.py`, `github_ops.py`; tests under
  `services/ops-router/tests/`.
- SQL: `sql/086_ops_router.sql` creates schema `ops_router` and tables
  `ops_incidents`, `ops_router_events`, `ops_router_audit` in the application
  database (`postgres`). Apply manually as documented in the migration before
  running the infra DB grant role.

### Environment wired by Ansible

Non-secret (`/etc/ops-router/env` and `/etc/ops-router-worker/env`):

- `APP_ENV=production`, `APP_PORT=8014`
- `TEMPORAL_ADDRESS=127.0.0.1:7233`, `TEMPORAL_NAMESPACE=ops-router`
- `OPS_ROUTER_TASK_QUEUE=ops-router`
- `OPS_SNS_ALLOWED_TOPICS` — comma-separated allowed SNS topic ARNs from
  GitHub variable/secret (e.g. the exact `price-tracker-scraper-alarms` topic
  ARN); empty denies SNS ingress.
- `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, `GITHUB_REPO` (default
  `Chachu1/Price_Tracker`, overridable via repository variable `OPS_GITHUB_REPO`).
- `JOB_TRACKER_URL=http://job-tracker-api.internal.mhlab.me:8001` (CoreDNS
  internal zone record `job-tracker-api.internal.mhlab.me` → `10.0.0.63` from
  generated `dns_records`; fully-qualified avoids short-name/Docker resolver
  ambiguity).
- `OPS_ROUTER_APPROVER_LOGINS` — comma-separated allowed GitHub approver
  logins; defaults to `Chachu1`, override with repository variable.
- `OPS_ROUTER_FORCE_COMPLETE_ENABLED=false` (privileged force-complete stays
  disabled unless explicitly enabled via repository variable).
- `OPS_ROUTER_LLM_ENABLED=false` (bounded LLM hint default off),
  `OPS_ROUTER_LLM_MODEL=deepseek-v4.1-flash`,
  `OPS_ROUTER_LLM_URL=https://opencode.ai/inference/go/openai/v1/chat/completions`.

Secrets (rendered `0600`, from GitHub Actions env; the shared admin `PG_DSN`
is **not** delivered to the service):

- `OPS_ROUTER_PG_DSN` — built as
  `postgresql://ops_router_app:<urlencoded OPS_ROUTER_PG_PASSWORD>@10.0.0.20:5432/postgres`
  (Jinja `urlencode` plus `/` → `%2F` so slash-containing passwords stay in
  userinfo).
- `OPS_ROUTER_PIPELINE_PG_DSN` — built as
  `postgresql://ops_router_pipeline_ro:<urlencoded OPS_ROUTER_PIPELINE_PG_PASSWORD>@10.0.0.20:5432/postgres`
  (same encoding).
- `OPS_GRAYLOG_TOKEN` — shared secret checked against
  `X-Price-Tracker-Graylog-Token`.
- `GITHUB_APP_PRIVATE_KEY` — GitHub App PEM; store with literal `\n` escapes
  in one secret line (no real newlines). The infra value wraps it in double
  quotes (`GITHUB_APP_PRIVATE_KEY="..."`) so the untouched `app_systemd`
  `env.j2` template emits a systemd-quoted value that retains `\n`;
  `github_ops.py` converts the literal escapes at runtime.
- `GITHUB_WEBHOOK_SECRET` — HMAC secret for `X-Hub-Signature-256`.
- `OPS_ROUTER_FORCE_COMPLETE_TOKEN` — scoped bearer accepted only by Job
  Tracker's `/runs/{trigger_id}/force-complete-guarded` endpoint. Forwarded to
  both ops-router and job-tracker-api host/deploy config (the latter as
  `OPS_ROUTER_FORCE_COMPLETE_TOKEN`, alongside
  `OPS_ROUTER_FORCE_COMPLETE_ENABLED` default `false`). The broad
  `JOB_TRACKER_API_TOKEN` is intentionally not delivered to ops-router (it
  remains for other services and job-tracker-api's general API bearer).
- `OPENCODE_API_KEY` (fallback `OPENROUTER_API_KEY`) — optional bounded LLM
  classifier hint.

Required external config also called out by `services/ops-router/README.md`
(lives in Price_Tracker / GitHub, not this repo):

- Apply `sql/086_ops_router.sql` manually to the app DB with admin `PG_DSN`
  before running the infra DB setup role.
- GitHub App installed on `Chachu1/Price_Tracker` only: Issues read/write +
  Metadata read, subscribed to `issue_comment`, webhook URL
  `https://ops.mhlab.me/webhooks/github`.
- `OPS_ROUTER_DEPLOY_ENABLED=true` repository variable after provisioning.
- `OPS_ROUTER_SNS_WEBHOOK_URL=https://ops.mhlab.me/webhooks/sns` in CDK deploy
  environment; SNS raw message delivery disabled.
- If a GitHub delivery fails it must be redelivered from the App history
  (GitHub does not auto-retry).

### Graylog adapter contract (internal)

`POST /webhooks/graylog`, header `X-Price-Tracker-Graylog-Token` matching
`OPS_GRAYLOG_TOKEN`. The API accepts default Graylog event JSON with:

- `event.id`
- `event.event_definition_id` (or root `event_definition_id`)
- `event.timestamp` (must include timezone)
- `event.fields.scraper` (lowercased), `event.fields.country` (uppercased),
  `event.fields.error_class` (lowercased)

Graylog still needs an event definition/HTTP notification configured to call
`http://ops-router.internal.mhlab.me:8014/webhooks/graylog` with the shared
header (Custom HTTP notification, empty body template, backlog disabled). No
live Graylog API mutation is performed by this change.

## Postgres least-privilege grants (existing `.20`)

`ansible/roles/ops_router_db/tasks/postgres.yml` reconciles roles/grants on the
existing Postgres LXC (after migration `086` creates schema/tables):

- **`ops_router_app`** (`OPS_ROUTER_PG_PASSWORD`): login only; `search_path =
  ops_router, pg_catalog`; `USAGE` on schema `ops_router`;
  `SELECT, INSERT, UPDATE` on `ops_router.ops_incidents` (no DELETE/TRUNCATE);
  `SELECT, INSERT` on `ops_router.ops_router_events`;
  `SELECT, INSERT` on `ops_router.ops_router_audit` with
  `UPDATE, DELETE, TRUNCATE` revoked (append-only); `USAGE, SELECT` on
  `ops_router.ops_router_audit_id_seq`; no public pipeline table grants.
- **`ops_router_pipeline_ro`** (`OPS_ROUTER_PIPELINE_PG_PASSWORD`): login only;
  `default_transaction_read_only=on`; `USAGE` on `public` and `SELECT` on
  `public.pipeline_runs`, `public.pipeline_tasks`, `public.scrape_job_catalog`,
  `public.price_verification_jobs`, `public.price_proof_jobs`,
  `public.products`, `public.match_materialize_conflicts`,
  `public.match_review_queue`, `public.product_groups`,
  `public.product_group_members`; no `ops_router` schema access.
- `PUBLIC` loses `ops_router` schema/table/sequence privileges; only the app
  role gets granular grants.

Role names are deployment-specific per `sql/086_ops_router.sql`; these are the
names wired by infra (`ops_router_app`, `ops_router_pipeline_ro`).

## Temporal private stack

- Docker Compose project in `/opt/temporal` on `ops-router`.
- Images pinned to current official Temporal compose versions:
  `temporalio/auto-setup:1.29.1`, `temporalio/ui:2.34.0`,
  `temporalio/admin-tools:1.29.1-tctl-1.18.4-cli-1.5.0`.
- Server connects to existing Postgres `10.0.0.20:5432` using role `temporal`
  and separate databases `temporal` and `temporal_visibility`.
- Server compose runs with `SKIP_DB_CREATE=true`, `SKIP_SCHEMA_SETUP=true`,
  `SKIP_DEFAULT_NAMESPACE_CREATION=true` so routine Ansible runs never mutate
  Postgres/Temporal schema implicitly.
- Only loopback bindings: `127.0.0.1:7233` gRPC, `127.0.0.1:8233` UI.

### First LXC bootstrap is never blocked

`ansible/playbooks/hosts/ops-router.yml` includes the `temporal` role, but the
role checks `TEMPORAL_POSTGRES_PASSWORD`: if empty, it logs a warning and skips
Docker/Temporal provisioning. `common` + `app_systemd` still provision the LXC
user/directories/env/units, so `site.yml` and Terraform provisioning do not
depend on Temporal secrets or DB schema.

### One-time external setup (explicit, optional step)

Apply `Price_Tracker/sql/086_ops_router.sql` first using the admin `PG_DSN`,
then run:

```bash
cd ansible
TEMPORAL_POSTGRES_PASSWORD='<secret>' \
OPS_ROUTER_PG_PASSWORD='<secret>' \
OPS_ROUTER_PIPELINE_PG_PASSWORD='<secret>' \
ansible-playbook playbooks/setup-ops-router.yml
```

This playbook:

1. On `postgres` (`.20`):
   - idempotently creates/synchronizes the `temporal` login role and creates
     `temporal` + `temporal_visibility` databases;
   - verifies `ops_router` schema/tables and pipeline tables exist, then
     creates/reconciles `ops_router_app` and `ops_router_pipeline_ro` with the
     grants above (fails clearly if migration 086 has not been applied).
2. On `ops-router`:
   - includes the `temporal` role (provisions Docker + compose if site
     bootstrap skipped it);
   - initializes/updates Temporal schema in both stores via pinned
     `temporalio/admin-tools`;
   - waits for `temporal operator cluster health` = `SERVING` and creates the
     `ops-router` namespace (7d retention).

Recommended clean order:

1. Configure GitHub secrets/variables (below).
2. Merge infrastructure changes (Terraform creates LXC/DNS/Caddy metadata;
   Ansible provisions base LXC/app units; Temporal provisioning is optional at
   this stage and never blocks).
3. Apply `sql/086_ops_router.sql` with admin `PG_DSN`.
4. Run `playbooks/setup-ops-router.yml` explicitly (Temporal stores/schema/
   namespace + least-privilege DB roles/grants).
5. Trigger a normal `deploy-app` for `ops-router` with a Price_Tracker SHA.

## Required GitHub secrets / variables

| Name | Kind | Purpose |
|---|---|---|
| `TEMPORAL_POSTGRES_PASSWORD` | Secret | Dedicated `temporal` Postgres role password; Temporal compose env + setup playbook |
| `OPS_ROUTER_PG_PASSWORD` | Secret | `ops_router_app` role password; used to build `OPS_ROUTER_PG_DSN` + setup playbook |
| `OPS_ROUTER_PIPELINE_PG_PASSWORD` | Secret | `ops_router_pipeline_ro` role password; used to build `OPS_ROUTER_PIPELINE_PG_DSN` + setup playbook |
| `OPS_ROUTER_FORCE_COMPLETE_TOKEN` | Secret | Scoped bearer for guarded Job Tracker force-complete only; wired to ops-router + job-tracker-api host/deploy env |
| `OPS_GRAYLOG_TOKEN` | Secret | Shared secret for `X-Price-Tracker-Graylog-Token` |
| `OPS_SNS_ALLOWED_TOPICS` | Variable or secret | Comma-separated allowed SNS topic ARNs; must be populated to enable SNS |
| `OPS_GITHUB_APP_ID` | Variable | GitHub App ID (JWT issuer) |
| `OPS_GITHUB_APP_INSTALLATION_ID` | Variable | Installation ID of the App on `Chachu1/Price_Tracker` |
| `OPS_GITHUB_APP_PRIVATE_KEY` | Secret | GitHub App private key PEM (literal `\n` escapes) |
| `OPS_GITHUB_WEBHOOK_SECRET` | Secret | HMAC secret configured on the GitHub App webhook |
| `OPS_GITHUB_REPO` | Variable | `owner/name` for the only writable repo; defaults to `Chachu1/Price_Tracker` |
| `JOB_TRACKER_API_TOKEN` | Existing secret | Broad Job Tracker API bearer for other services; intentionally not passed to ops-router |
| `OPENCODE_API_KEY` | Existing secret | Optional bounded LLM classifier hint |
| `OPS_ROUTER_APPROVER_LOGINS` | Variable | Comma-separated approver GitHub logins; defaults to `Chachu1` |
| `OPS_ROUTER_FORCE_COMPLETE_ENABLED` | Variable | Privileged remediation switch; default `false` on both ops-router and job-tracker-api |
| `OPS_ROUTER_LLM_ENABLED` | Variable | Bounded LLM hint switch; default `false` |
| `PT_INTERNAL_SECRET` | Existing secret | Shared HS256 secret used by ops-router to sign the short-lived `X-PT-Identity` token for dashboard-api blocked-pair safe fixes |
| `DASHBOARD_SERVICE_TOKEN` | Existing secret | Transport bearer forwarded to internal dashboard-api for blocked-pair safe fixes (optional; API writes authorize the signed identity) |
| `OPS_ROUTER_LLM_MODEL` | Variable | Optional model override (default `deepseek-v4.1-flash`) |
| `OPS_ROUTER_LLM_URL` | Variable | Optional endpoint override |
| `PG_DSN` | Existing secret | Admin DSN for manual `sql/086_ops_router.sql` migration/setup only; not passed to service |
| `PRICE_TRACKER_DEPLOY_KEY` | Existing secret | Existing repo deploy key |

## Validation performed (offline)

- `terraform fmt -check -recursive` passed. `terraform validate` in-place fails
  only on the pre-existing provider `file("/home/runner/.ssh/id_ed25519")`
  reference absent on this workstation; validating a `/tmp` copy with that path
  substituted passed (warnings only for deprecated `cloudflare_record.value`).
- Ansible `--syntax-check` passed for `playbooks/site.yml`,
  `playbooks/setup-ops-router.yml`, and `playbooks/deploy.yml` with
  `service=ops-router`.
- YAML parsing passed for inventory, group vars, new roles/playbooks and both
  modified workflows.
- Caddyfile template render check verified `ops.mhlab.me` matches only
  `/webhooks/sns` and `/webhooks/github`, proxies to `10.0.0.88:8014`, and
  excludes `/health`, `/webhooks/graylog`, Temporal, and other hosts; existing
  hosts render unchanged.
- Workflow generator logic checked against Terraform `services` output shape:
  `public_paths` preserved and non-path services unchanged.
- CoreDNS template check confirmed `job-tracker-api.internal.mhlab.me` is
  emitted from `dns_records` (`10.0.0.63`); ops-router env render confirmed the
  FQDN URL, scoped `OPS_ROUTER_FORCE_COMPLETE_TOKEN`, absent broad
  `JOB_TRACKER_API_TOKEN`, and default-off flag. Job-tracker-api host/deploy
  vars render the scoped token and default-off flag; both deploy workflows pass
  the scoped secret and keep the broad token for other services.
- Docker Compose template rendered and `docker compose config -q` passed (no
  containers started, no pulls/live access).
- Shell snippets in `temporal_setup` and `ops_router_db` rendered and
  `bash -n` passed; DSN encoding verified including `/` → `%2F` (and `@`, `%`,
  `+`).
- `app_systemd/templates/env.j2` left untouched; ops-router env render check
  confirmed `GITHUB_APP_PRIVATE_KEY="...\\n..."` is double-quoted in the
  rendered env file while all other keys stay unquoted.
- `site.yml` Temporal role skip path verified: empty
  `TEMPORAL_POSTGRES_PASSWORD` renders warning/skip without failing bootstrap.

## Known gaps / follow-ups

1. **Rollout SHA:** `services/ops-router/` code (`main.py`, `core.py`,
   `requirements.txt`, `sns.py`, `github_ops.py`, tests),
   `services/job-tracker-api/` scoped token/flag handling, and
   `sql/086_ops_router.sql` are landing in Price_Tracker; ensure the deployed
   SHA includes all of them plus `worker.py`.
2. **Graylog notification:** event definition/HTTP notification still must be
   configured in Graylog with the internal URL, payload fields and shared
   header.
3. **GitHub secrets/config:** create the secrets/variables above before merge;
   configure the GitHub App subscription/redelivery expectations and
   Price_Tracker variables `OPS_ROUTER_DEPLOY_ENABLED` / CDK
   `OPS_ROUTER_SNS_WEBHOOK_URL`.
4. **No live apply/plan:** no Terraform apply/plan against live state, no push,
   no service restarts, no DB mutation, no image pulls. Temporal image tags were
   taken from the official compose `.env` and should be checked for registry
   availability/digest policy at rollout.
5. **Inventory generation:** committed inventory files were updated manually to
   match what `deploy.yml` will generate; verify the regenerated diff on the
   next CI run.
6. **Internal firewall:** public exposure is enforced by Caddy's path
   allowlist; 8014 remains reachable from the private `/24` as with other app
   LXCs (needed for Caddy and internal Graylog). Add an LXC nftables allowlist
   later if stricter per-source isolation is desired.
7. **Backups:** verify separate backup/restore coverage for both Temporal
   databases (`temporal`, `temporal_visibility`) through the existing Postgres
   `pg-backup`/pgBackRest procedures; `ops_router` lives in the existing app DB
   already covered by the admin dump.
