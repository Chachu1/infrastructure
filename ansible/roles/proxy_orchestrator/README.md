# proxy_orchestrator

Deploys the proxy node control plane (FastAPI, `app:app`) to the
`proxy-orchestrator` LXC at `10.0.0.80`. The service is bound to the private
address only and is never reachable from the internet.

- Source: `services/proxy-orchestrator/` in this repo (copied to
  `/opt/proxy-orchestrator/current/`)
- Venv: `/opt/proxy-orchestrator/venv`
- Unit: `proxy-orchestrator.service` (uvicorn, `Restart=always`)
- Env: `/etc/proxy-orchestrator/env` (mode `0600`)
- SQLite state: `/var/lib/proxy-orchestrator/state.db`
- Logs: journal (`/var/log/proxy-orchestrator/` is created for future use)
- Firewall: `/etc/nftables.conf` — drop by default; 22 and 8080 from
  `10.0.0.0/24`, 8080 also from `10.10.0.0/24`

## Environment

Tokens are read on the controller from the process environment (GitHub secrets
in CI) and rendered into the env file. They are never stored in git.

| Variable | Default | Notes |
|---|---|---|
| `app_name` | `proxy-orchestrator` | Unit, user and service name |
| `app_user` / `app_group` | `proxy-orchestrator` | System user with no login shell |
| `app_dir` | `/opt/proxy-orchestrator` | App root |
| `app_current` | `/opt/proxy-orchestrator/current` | Working directory |
| `app_venv` | `/opt/proxy-orchestrator/venv` | Virtualenv |
| `app_bind` | `10.0.0.80` | Private listen address |
| `app_port` | `8080` | API port |
| `app_db` | `/var/lib/proxy-orchestrator/state.db` | SQLite state |
| `app_source` | `<repo>/services/proxy-orchestrator` | Resolved via `role_path` |
| `app_pip_min_version` | `26.2.2` | Repo pip floor (emSign CA incident) |

Rendered into `/etc/proxy-orchestrator/env`:

| Variable | Value |
|---|---|
| `PROXY_ORCHESTRATOR_TOKEN` | `lookup('env', 'PROXY_ORCHESTRATOR_TOKEN')` — consumer bearer, may be empty in Phase 1 (warns) |
| `PROXY_ORCHESTRATOR_ADMIN_TOKEN` | `lookup('env', 'PROXY_ORCHESTRATOR_ADMIN_TOKEN')` — **required**, the role fails if empty |
| `PROXY_ORCHESTRATOR_DB` | `/var/lib/proxy-orchestrator/state.db` |
| `PROXY_ORCHESTRATOR_HEARTBEAT_TIMEOUT_S` | `90` |
| `PROXY_ORCHESTRATOR_CANARY` | `ifconfig.me:80` |
| `PROXY_ORCHESTRATOR_PROBE_INTERVAL_S` | `60` |
| `PROXY_ORCHESTRATOR_ENABLE_PROBE` | `true` |

## Deploy

```bash
cd ansible
export PROXY_ORCHESTRATOR_ADMIN_TOKEN=...   # required
export PROXY_ORCHESTRATOR_TOKEN=...         # optional in Phase 1
ansible-playbook playbooks/hosts/proxy-orchestrator.yml
```

The play bootstraps SSH/Python, applies the role, waits for `/health`, and
asserts that `ss -ltnp` shows a listener on `10.0.0.80:8080`.

The role is idempotent: the venv is created once, `pip install -r` runs only
when `requirements.txt` changed (or the venv was just created), and the
service restarts only on source, `requirements.txt`, env or unit changes. A
health check inside the role retries for ~60 s and only warns, so a slow first
start does not fail provisioning.

## Logs and checks

```bash
journalctl -u proxy-orchestrator -f          # service logs
journalctl -u proxy-orchestrator -n 200 --no-pager
systemctl status proxy-orchestrator
curl -fsS http://10.0.0.80:8080/health
ss -ltnp | grep 8080
nft list ruleset
```

## Notes

- The playbook is wired into `site.yml` (`import_playbook:
  hosts/proxy-orchestrator.yml`) and can still be run standalone:
  `ansible-playbook playbooks/hosts/proxy-orchestrator.yml`.
- The service source is copied as a single `current/` directory; a change under
  `services/proxy-orchestrator/` restarts the service. `.venv`, `__pycache__`
  and `tests` are not filtered; they are harmless in the release.
- To roll back, restore the previous `/etc/nftables.conf` backup or stop the
  unit (`systemctl disable --now proxy-orchestrator`); the LXC has no other
  workloads.
