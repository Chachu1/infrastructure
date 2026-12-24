# Issue Agent Runner Rollout

**Status:** source-controlled, **not applied** to live infrastructure.
**Target host:** dedicated `issue-agent` LXC — `10.0.0.89`, VMID `289`,
4 vCPU, 12288 MiB RAM, 30 GiB disk, Ubuntu 24.04.
**Exposure:** internal only (no `domain`, no Caddy route, no public DNS record).
**Internal DNS:** `issue-agent.internal.mhlab.me` → `10.0.0.89`.
**Runners:** three GitHub Actions self-hosted runner processes on the LXC,
registered to `Chachu1/Price_Tracker` with auto labels `self-hosted, Linux, X64`:
- `price-tracker-issue-agent` (`/home/issueagent/actions-runner`) — custom label `issue-agent`
- `price-tracker-issue-agent-2` (`/home/issueagent/actions-runner-2`) — custom label `issue-agent`
- `price-tracker-issue-verify` (`/home/issueagent/actions-runner-verify`) — custom label `issue-verify`

**Services:** `actions.runner.Chachu1-Price_Tracker.<runner-name>.service` for
each runner, running as dedicated OS user `issueagent` (no sudo/admin groups,
no SSH authorized keys/private keys, no production credentials stored on the
LXC).

---

## What is provisioned

### 1. Terraform / inventory

- `terraform/locals.tf` adds the `issue-agent` internal LXC:
  VMID `289`, `10.0.0.89/24`, Ubuntu 24.04, 4 cores, 12288 MiB RAM, 30 GiB disk,
  `internal_dns = "issue-agent"`. No `domain`/`port`, so no Cloudflare DNS or
  Caddy route is generated.
- `terraform/outputs.tf` generic outputs automatically emit `issue-agent` in
  `ansible_inventory` (`lxc_apps`), `app_ips`, and `internal_dns`; committed
  `ansible/inventory/hosts.yml` and `group_vars/gateway_services.yml` are
  updated to match CI generation.

### 2. Host provisioning: `ansible/playbooks/hosts/issue-agent.yml`

Imported by `ansible/playbooks/site.yml` after `ops-router`; also runnable
standalone. Uses `common` + `issue_agent_runner` role:

- Creates dedicated `issueagent` system user/group with no supplementary
  `sudo`/`admin`/`wheel`/`docker` groups, no sudoers drop-in and no SSH keys.
- Installs base toolchain: `git`, `curl`, `ca-certificates`, `jq`, `unzip`,
  `gh` (GitHub CLI apt repo), Python 3 + venv + pip + dev headers,
  `build-essential`, `pkg-config`, `libpq-dev`, `postgresql-client`.
- Installs Node.js `>= 20` + npm from NodeSource (`setup_20.x`). Checked:
  `@opencode/cli@2.5.1` declares no `engines` constraint; Node 20 is the repo
  standard and satisfies the package's `os: linux`, `cpu: x64` metadata.
- Installs pinned `uv` `0.14.0` at `/usr/local/bin/uv`.
- Installs pinned OpenCode CLI globally: `npm install -g @opencode/cli@2.5.1`.
- Installs pinned GitHub Actions runner `2.339.1` (SHA-256 verified archive)
  under `/home/issueagent/actions-runner`, `/home/issueagent/actions-runner-2`,
  and `/home/issueagent/actions-runner-verify`, owned by `issueagent`.
- Registers each runner once using `GITHUB_RUNNER_TOKEN` (one-time registration
  token). Registration is skipped when a runner's `.runner` already exists, so
  re-runs are idempotent and do **not** require the token. Token is passed via
  Ansible task environment/argv with `no_log: true` and never logged or
  persisted. Labels yield `self-hosted, Linux, X64, issue-agent` for the two
  issue-agent runners and `self-hosted, Linux, X64, issue-verify` for the
  verification runner.
- Installs/starts the systemd services via `./svc.sh install issueagent` and
  verifies each unit's `User=issueagent` and `active`/`enabled` state.
- Verifies `issueagent` has no privileged groups and no SSH keys/authorized
  keys in its home; creates an empty `_work` runner workspace directory.
- `.github/workflows/deploy.yml` forwards `GITHUB_RUNNER_TOKEN` from repository
  secrets to the `site.yml` Ansible step for first registration.

### 3. Read-only Postgres: `ansible/roles/issue_agent_db`

Run explicitly by `ansible/playbooks/setup-issue-agent.yml` on `postgres`
(`10.0.0.20`, DB `postgres`) after `Price_Tracker/sql/086_ops_router.sql`
(already prerequisite for `setup-ops-router.yml`):

- Creates/reconciles login role `issue_agent_ro` with password from
  `ISSUE_AGENT_PG_PASSWORD`:
  `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`.
- Role defaults: `default_transaction_read_only=on`;
  `search_path=public, ops_router, pg_catalog`.
- `CONNECT` on database `postgres`; `USAGE` (no `CREATE`) on `public` and
  `ops_router`; `CREATE` revoked from the role and `PUBLIC` on both schemas.
- `SELECT` on all existing tables in `public` and `ops_router`; all table and
  sequence write privileges revoked.
- `ALTER DEFAULT PRIVILEGES ... GRANT SELECT ON TABLES` for future tables in
  `public` and `ops_router` created by `pricetracker` (the migration/table
  owner) and `postgres`.
- Verifies using `issue_agent_ro` credentials that session read-only is `on`,
  schema CREATE is denied, `SELECT` works and write privileges are absent.
- Admin `PG_DSN` is never delivered to the runner; only the scoped
  `ISSUE_AGENT_PG_DSN` secret is provided to the issue-agent workflow.

### 4. Read-only Graylog: `ansible/roles/issue_agent_graylog`

Run explicitly by `ansible/playbooks/setup-issue-agent.yml` on `graylog`
(`10.0.0.72`, Graylog 6.1.16) via `ensure_graylog_reader.py`:

- Reads Graylog admin password locally from root-only
  `/opt/graylog/.secrets` (`ROOT=`; never printed, never copied off the host,
  never supplied to the runner) and calls the loopback API
  `http://127.0.0.1:9000` with admin Basic auth.
- Creates/reconciles local user `GRAYLOG_READ_USER` (default
  `issue-agent-reader`) with password from `GRAYLOG_READ_PASSWORD` (min 16
  chars), the built-in `Reader` role plus the minimum read-only additions
  (`searches:relative`, `searches:absolute`, `searches:keyword`,
  `streams:read`), and account enabled. It grants `view` on the default stream
  (preserving existing grantees) so searches can see messages. Admin/write roles
  are removed if previously assigned.
- Only rotates the password when authentication with the configured reader
  credential fails; otherwise re-runs report `changed=false`.
- Verifies the reader can call `/api/system` and search messages via
  `/api/search/universal/relative`, and that role-management `/api/roles`
  returns `403` (not admin/config capable).
- Workflow contract consumes `GRAYLOG_READ_USER` + `GRAYLOG_READ_TOKEN` where
  `GRAYLOG_READ_TOKEN` is the reader **password used as the HTTP Basic auth
  password**. No Graylog PAT is auto-created (keeping rotation/re-run simple
  and avoiding an unmanageable plaintext token output). PAT creation is
  reliable if ever needed (`POST /api/users/{userId}/tokens/{name}` after
  resolving userId), but would require manual secret copy and a token-aware
  client; password Basic auth is what this rollout provisions.

Manual fallback if API provisioning is unavailable: log in to
`https://graylog.mhlab.me` as admin → System → Users and Teams → create/edit
local user `issue-agent-reader` → assign the built-in `Reader` role and add
permissions `searches:relative`, `searches:absolute`, `searches:keyword`,
`streams:read` → share the **Default Stream** with `view` capability → enable
account → set password equal to `GRAYLOG_READ_PASSWORD`. Never place admin
credentials on the runner.

### 5. Setup playbook: `ansible/playbooks/setup-issue-agent.yml`

Explicit, optional setup (like `setup-ops-router.yml`), **not** imported by
`site.yml`; safe to re-run for password rotation/grant reconciliation. Runs the
Postgres play on `postgres` and the Graylog play on `graylog`.

---

## Required secrets / variables

### Infrastructure repo (`Chachu1/infrastructure`)

| Name | Kind | Required | Purpose |
|---|---|---|---|
| `ISSUE_AGENT_PG_PASSWORD` | Secret | Setup playbook | Password for Postgres role `issue_agent_ro`; generate 32+ random chars. Also used to construct Price_Tracker `ISSUE_AGENT_PG_DSN`. |
| `GRAYLOG_READ_PASSWORD` | Secret | Setup playbook | Password for Graylog user `issue-agent-reader` (min 16 chars); same value is Price_Tracker `GRAYLOG_READ_TOKEN`. |
| `GRAYLOG_READ_USER` | Variable | Optional | Override Graylog username; default `issue-agent-reader` (must match Price_Tracker). |
| `ISSUE_AGENT_RUNNER_TOKEN` | Secret | First registration only | One-time GitHub runner registration token for `Chachu1/Price_Tracker` (Repo → Settings → Actions → Runners → New self-hosted runner). Short-lived; forwarded by `deploy.yml` to Ansible as `GITHUB_RUNNER_TOKEN`; can be removed after `.runner` exists. |

Generate values locally (do not echo into logs):

```bash
openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 40   # ISSUE_AGENT_PG_PASSWORD
openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 32   # GRAYLOG_READ_PASSWORD
```

### Price_Tracker repo (`Chachu1/Price_Tracker`)

| Name | Kind | Required | Purpose |
|---|---|---|---|
| `OPS_AGENT_MODEL_API_KEY` | Secret | User adds | OpenCode Go model API key for the generic issue agent. Never stored on the runner; injected per job. |
| `ISSUE_AGENT_PG_DSN` | Secret | Yes | `postgresql://issue_agent_ro:<urlencoded password>@10.0.0.20:5432/postgres`. Do not use the admin `PG_DSN`. |
| `GRAYLOG_READ_USER` | Variable | Yes | `issue-agent-reader` (must match infra `GRAYLOG_READ_USER`). |
| `GRAYLOG_READ_TOKEN` | Secret | Yes | Same value as infra `GRAYLOG_READ_PASSWORD` (Basic auth password for `GRAYLOG_READ_USER`). |
| `GRAYLOG_URL` | Variable | Optional | Default `http://10.0.0.72:9000` (internal Graylog API). |

Build the URL-encoded DSN without leaking the password in shell history, e.g.:

```bash
python3 - <<'PY' >/tmp/issue_agent_pg_dsn
import os, urllib.parse
pw = os.environ["ISSUE_AGENT_PG_PASSWORD"]
print(f"postgresql://issue_agent_ro:{urllib.parse.quote(pw, safe='')}@10.0.0.20:5432/postgres")
PY
gh secret set ISSUE_AGENT_PG_DSN --repo Chachu1/Price_Tracker < /tmp/issue_agent_pg_dsn
rm -f /tmp/issue_agent_pg_dsn
```

Other Price_Tracker secrets:

```bash
gh secret set OPS_AGENT_MODEL_API_KEY --repo Chachu1/Price_Tracker
gh secret set GRAYLOG_READ_TOKEN --repo Chachu1/Price_Tracker   # paste GRAYLOG_READ_PASSWORD
gh variable set GRAYLOG_READ_USER --repo Chachu1/Price_Tracker --body "issue-agent-reader"
gh variable set GRAYLOG_URL --repo Chachu1/Price_Tracker --body "http://10.0.0.72:9000"
```

Repository workflow permission: the workflow opens draft PRs with the job's
`github.token`, so enable **Settings → Actions → General → Workflow permissions
→ Allow GitHub Actions to create and approve pull requests**. Default workflow
permissions can stay read-only because `.github/workflows/issue-agent.yml`
declares explicit `contents: write`, `pull-requests: write`, and `issues: write`
scopes. The equivalent API call is:

```bash
gh api --method PUT repos/Chachu1/Price_Tracker/actions/permissions/workflow \
  -f default_workflow_permissions=read \
  -F can_approve_pull_request_reviews=true
```

### Workflow contract in Price_Tracker

- Issue-agent/review jobs: `runs-on: [self-hosted, Linux, X64, issue-agent]`
  (two runners: `price-tracker-issue-agent`, `price-tracker-issue-agent-2`).
- Pre-/post-merge verification jobs: `runs-on: [self-hosted, Linux, X64, issue-verify]`
  (one dedicated runner: `price-tracker-issue-verify`).
- Job env needs `OPS_AGENT_MODEL_API_KEY`, `ISSUE_AGENT_PG_DSN`,
  `GRAYLOG_READ_USER` + `GRAYLOG_READ_TOKEN`, optional `GRAYLOG_URL`.
- Runner LXC is internal-only (`10.0.0.89`): it can reach Postgres
  `10.0.0.20:5432` and Graylog `10.0.0.72:9000` over the private network and
  egress to GitHub/OpenCode over the gateway; there is no inbound route.
- The runner user must remain free of production SSH keys, AWS/admin
  credentials, `PG_DSN`, GitHub App private keys and Graylog admin secrets.

---

## Exact rollout order

1. **Configure infrastructure secrets/variables** in `Chachu1/infrastructure`:
   `ISSUE_AGENT_PG_PASSWORD`, `GRAYLOG_READ_PASSWORD`; optional
   `GRAYLOG_READ_USER`; and a fresh one-time `GITHUB_RUNNER_TOKEN` (needed
   whenever any runner's `.runner` is absent — including adding the second
   issue-agent runner and the verification runner).
2. **Configure Price_Tracker secrets/variables** (table above), including the
   URL-encoded `ISSUE_AGENT_PG_DSN` and `OPS_AGENT_MODEL_API_KEY` added by the
   user.
3. **Merge `feat/issue-agent-runner` to `main`** (or run Terraform/Ansible
   manually):
   - Terraform creates `issue-agent` (VMID 289, `10.0.0.89`) and CoreDNS
     record `issue-agent.internal.mhlab.me`.
   - `site.yml` runs `hosts/issue-agent.yml`, installs tools, registers
     missing runners (`price-tracker-issue-agent`, `price-tracker-issue-agent-2`,
     `price-tracker-issue-verify`) to `Chachu1/Price_Tracker`, and starts their
     systemd services as `issueagent`.
   - If `GITHUB_RUNNER_TOKEN` was missing/expired, obtain a fresh token and run
     manually:
     ```bash
     cd ansible
     GITHUB_RUNNER_TOKEN='<one-time-token>' \
       ansible-playbook playbooks/hosts/issue-agent.yml
     ```
     Once `.runner` exists, re-runs do not need a token.
4. **Provision read-only Postgres + Graylog access** explicitly (after the
   LXC apply; does not depend on the runner being online):
   ```bash
   cd ansible
   ISSUE_AGENT_PG_PASSWORD='<same as infra secret>' \
   GRAYLOG_READ_PASSWORD='<same as infra secret>' \
   ansible-playbook playbooks/setup-issue-agent.yml
   ```
   Optional override: `GRAYLOG_READ_USER='issue-agent-reader'`.
   Prerequisite: `Price_Tracker/sql/086_ops_router.sql` has created schema
   `ops_router` on Postgres (already satisfied by the existing ops-router
   rollout).
5. **Verify** (see below) before enabling/running the Price_Tracker
   issue-agent workflow on the `issue-agent` runner.

### Rotation

- Postgres/Graylog passwords: change the infra secret + corresponding
  Price_Tracker secret (`ISSUE_AGENT_PG_DSN` / `GRAYLOG_READ_TOKEN`) and re-run
  `playbooks/setup-issue-agent.yml` with the new env values. The DB play
  reconciles `ALTER ROLE ... PASSWORD`; the Graylog script rotates only when
  auth with the new configured password rejects.
- Runner re-registration: remove/rename the service or machine from GitHub
  Runners, remove that runner's directory `.runner` file (e.g.
  `/home/issueagent/actions-runner-2/.runner`), set a fresh
  `GITHUB_RUNNER_TOKEN` and re-run `playbooks/hosts/issue-agent.yml`.

---

## Verification

### Runner + toolchain (from admin/Proxmox host)

```bash
ssh root@10.0.0.1

for runner in price-tracker-issue-agent price-tracker-issue-agent-2 price-tracker-issue-verify; do
  unit="actions.runner.Chachu1-Price_Tracker.${runner}.service"
  pct exec 289 -- systemctl status "$unit" --no-pager
  pct exec 289 -- systemctl is-active "$unit"
  pct exec 289 -- systemctl show -p User --value "$unit"
  # expect: active and issueagent
done

pct exec 289 -- bash -lc '
  id issueagent
  id -nG issueagent                     # must not include sudo/admin/wheel/docker
  node --version                        # v20.x or newer
  npm --version
  uv --version                          # uv 0.14.0
  opencode --version                    # 2.5.1
  gh --version | head -1
  psql --version
  find /home/issueagent -type f \
    \( -name authorized_keys -o -name "id_*" -o -name "*.pem" \) \
    ! -path "/home/issueagent/actions-runner/*" -print
'
```

GitHub UI: `Chachu1/Price_Tracker` → Settings → Actions → Runners should show
`price-tracker-issue-agent` and `price-tracker-issue-agent-2` with labels
`self-hosted`, `Linux`, `X64`, `issue-agent`, and `price-tracker-issue-verify`
with `self-hosted`, `Linux`, `X64`, `issue-verify`. Also verify no admin keys
exist for `issueagent` (`runuser -u issueagent -- sudo -n true` must fail) and
each runner has its own empty `_work` directory.

### Postgres read-only (from the runner or any private-LXC host)

```bash
# As root on the issue-agent LXC; use the GitHub secret value only in env.
PGPASSWORD='<ISSUE_AGENT_PG_PASSWORD>' psql \
  "postgresql://issue_agent_ro@10.0.0.20:5432/postgres" -At \
  -c "SHOW default_transaction_read_only; SHOW search_path; SELECT count(*) FROM public.pipeline_runs;"
# expect on | public, ops_router, pg_catalog | non-negative count

# Write must fail (read-only transaction and no table write grant):
PGPASSWORD='<ISSUE_AGENT_PG_PASSWORD>' psql \
  "postgresql://issue_agent_ro@10.0.0.20:5432/postgres" \
  -c "INSERT INTO public.pipeline_runs DEFAULT VALUES;"   # expected: cannot execute INSERT in a read-only transaction
```

If called from the runner, use the injected `$ISSUE_AGENT_PG_DSN` instead of
hardcoding/echoing the password.

### Graylog read-only (without printing the secret)

```bash
# On the issue-agent LXC / runner; Basic auth uses GRAYLOG_READ_USER + password.
curl -fsS -u "$GRAYLOG_READ_USER:$GRAYLOG_READ_TOKEN" \
  "${GRAYLOG_URL:-http://10.0.0.72:9000}/api/system" | jq -r .version
curl -fsS -u "$GRAYLOG_READ_USER:$GRAYLOG_READ_TOKEN" \
  "${GRAYLOG_URL:-http://10.0.0.72:9000}/api/search/universal/relative?query=*&range=300&limit=1" \
  | jq '.messages | length'
# Must be denied (expect 403), proving not admin/config-capable:
curl -sS -o /dev/null -w '%{http_code}\n' \
  -u "$GRAYLOG_READ_USER:$GRAYLOG_READ_TOKEN" \
  "${GRAYLOG_URL:-http://10.0.0.72:9000}/api/roles"
```

---

## Offline validation performed

- `terraform fmt -check -recursive` and `terraform validate` on a `/tmp`
  scratch copy with the provider SSH key path substituted (same limitation as
  prior rollout: `/home/runner/.ssh/id_ed25519` is absent on this workstation);
  checked generated inventory/output shape includes `issue-agent`.
- `ansible-playbook --syntax-check` on `playbooks/site.yml`,
  `playbooks/hosts/issue-agent.yml`, and `playbooks/setup-issue-agent.yml`.
- YAML parsing for all modified/new playbooks, role defaults/tasks, inventory
  and `deploy.yml` workflow; shell snippets syntax-checked with `bash -n`
  (shellcheck not installed on this workstation).
- Graylog provisioning script `py_compile` + mocked HTTP API test for
  create, idempotent re-run, role/perm reconciliation, password rotation,
  search verification and denied admin API; no live Graylog mutation.
- No live Terraform apply/plan against state, no Ansible run against live
  hosts, no DB/Graylog mutation, no runner registration and no commit/push.

## Known gaps / follow-ups

- **Price_Tracker issue-agent workflow:** the workflow consuming
  `OPS_AGENT_MODEL_API_KEY`, `ISSUE_AGENT_PG_DSN`,
  `GRAYLOG_READ_USER`/`GRAYLOG_READ_TOKEN` and targeting the
  `issue-agent` label lives in `Chachu1/Price_Tracker` and is not part of this
  infra repo.
- **Browser:** no Chromium/Playwright browser is preinstalled on the runner to
  keep the image lean (~30 GiB disk); workflows that need browser tests should
  install the project-pinned Playwright browser during the job (or add a
  pinned browser follow-up if test timing requires it).
- **Graylog PAT:** password Basic auth is provisioned; PAT creation is
  supported by Graylog 6.1 but not automated because the plaintext token cannot
  be written to a Price_Tracker GitHub secret from this playbook without a
  separate GitHub admin token. Use the documented manual UI fallback if a PAT
  is required later.
- **Live token/secret values:** `GITHUB_RUNNER_TOKEN` is one-time and
  short-lived; configure it before relying on automated `site.yml`, or run
  `hosts/issue-agent.yml` manually with a fresh token. `OPS_AGENT_MODEL_API_KEY`
  is added by the user in Price_Tracker.
- **Filebeat/log shipping:** because `issue-agent` is an `lxc_apps` member,
  existing `hosts/log-shipping.yml` will install Filebeat on it on `site.yml`
  (no secrets; standard fleet behavior). If log shipping from the runner is
  not desired, exclude it in a follow-up.
- **Maintenance:** existing weekly `maintenance.yml` targets `lxc_apps`, so it
  will apt-update the runner LXC like other app hosts. Build caches created by
  CI jobs under `_work` are not automatically pruned by `app_maintenance`
  (which targets `/opt`); add a runner-specific cleanup if disk usage grows.
