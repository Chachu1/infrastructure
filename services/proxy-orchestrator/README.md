# Proxy Orchestrator

Private control plane for the WireGuard proxy node fleet. It does **not** carry
proxy traffic: consumers ask it for a node, then connect to that node's SOCKS5
listener over WireGuard.

- FastAPI + uvicorn, Python 3.12.
- SQLite via the stdlib `sqlite3` module (no ORM), WAL mode, one lock.
- Node authentication is the WireGuard source address (`10.10.0.N`); there is
  no per-node token.
- Consumer and admin endpoints use separate bearer tokens.
- The process is expected to bind a private address only (`10.0.0.80:8080` in
  production).

## Layout

```
app.py           create_app(settings) + module-level app = create_app()
config.py        env-driven Settings dataclass
db.py            schema + Store (nodes, leases, cooldowns, affinities, events)
models.py        pydantic request/response models
selection.py     pure node selection + cooldown policy
probe.py         minimal async SOCKS5 canary probe
tests/           pytest suite
```

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PROXY_ORCHESTRATOR_DB` | `./proxy-orchestrator.db` | SQLite state file; parent dirs are created. Fallback: `PROXY_ORCHESTRATOR_DB_PATH` |
| `PROXY_ORCHESTRATOR_TOKEN` | *(empty)* | Consumer bearer token; empty makes consumer endpoints return 500 |
| `PROXY_ORCHESTRATOR_ADMIN_TOKEN` | *(empty)* | Admin/status/metrics bearer token; empty returns 500 |
| `PROXY_ORCHESTRATOR_NODE_SUBNET` | `10.10.0.0/24` | WireGuard node subnet |
| `PROXY_ORCHESTRATOR_HEARTBEAT_TIMEOUT_S` | `90` | A node is stale after this long without a heartbeat |
| `PROXY_ORCHESTRATOR_HEARTBEAT_INTERVAL_S` | `25` | Value returned to agents at registration |
| `PROXY_ORCHESTRATOR_LEASE_TTL_DEFAULT_S` | `600` | Lease TTL when the request omits `ttl_s` |
| `PROXY_ORCHESTRATOR_LEASE_TTL_MAX_S` | `7200` | TTL cap for create/extend |
| `PROXY_ORCHESTRATOR_LEASE_REAPER_INTERVAL_S` | `30` | Expired-lease cleanup interval |
| `PROXY_ORCHESTRATOR_RETENTION_DAYS` | `7` | Event retention |
| `PROXY_ORCHESTRATOR_EVENT_PRUNE_INTERVAL_S` | `3600` | Event pruning interval |
| `PROXY_ORCHESTRATOR_ENABLE_PROBE` | `true` | Background canary probe loop. Fallback: `PROXY_ORCHESTRATOR_PROBE_ENABLED` |
| `PROXY_ORCHESTRATOR_PROBE_INTERVAL_S` | `60` | Probe loop interval |
| `PROXY_ORCHESTRATOR_CANARY` | `ifconfig.me:80` | `host:port` canary; overrides the two values below. Fallback: `PROXY_ORCHESTRATOR_PROBE_CANARY` |
| `PROXY_ORCHESTRATOR_PROBE_CANARY_HOST` | `ifconfig.me` | Canary host |
| `PROXY_ORCHESTRATOR_PROBE_CANARY_PORT` | `80` | Canary port |
| `PROXY_ORCHESTRATOR_PROBE_TIMEOUT_S` | `10` | Per-probe timeout |
| `PROXY_ORCHESTRATOR_LOG_LEVEL` | `INFO` | Log level name (uvicorn configures handlers) |

Preferred names win when both a preferred and a fallback variable are set.
Tests set tokens explicitly and disable the background probe.

## Local run

```bash
cd services/proxy-orchestrator
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

export PROXY_ORCHESTRATOR_DB=/tmp/proxy-orchestrator.db
export PROXY_ORCHESTRATOR_TOKEN=dev-consumer-token
export PROXY_ORCHESTRATOR_ADMIN_TOKEN=dev-admin-token
export PROXY_ORCHESTRATOR_ENABLE_PROBE=false

.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8080
```

Production runs the same module under systemd with the DB on persistent storage
and the bind address `10.0.0.80`. Run a single uvicorn worker: SQLite is local
state and the process uses one serialized connection.

## Authentication

- **Node endpoints** (`/v1/nodes/*`): no bearer token. The source address must
  be in the node subnet and match the registered `wg_ip` (register) or the
  node's stored `wg_ip` (heartbeat). A hub/gateway address (`10.10.0.1`) cannot
  be registered.
- **Consumer endpoints** (`/v1/leases*`): `Authorization: Bearer
  $PROXY_ORCHESTRATOR_TOKEN`.
- **Admin endpoints** (`/v1/admin/*`, `/status`, `/metrics`):
  `Authorization: Bearer $PROXY_ORCHESTRATOR_ADMIN_TOKEN`.
- `/health` is unauthenticated process liveness for private monitoring only.
- `/ready` is unauthenticated, read-only fleet readiness for private monitors
  (no node details): HTTP 200 with `{"status":"ready","healthy_nodes":N}` when
  at least one non-disabled, fresh, last-probe-healthy node exists; HTTP 503
  with `{"status":"not_ready","healthy_nodes":N}` otherwise. Cooldowns and
  capacity are ignored because they are scoped/transient.
- An empty required token produces HTTP 500 with the missing variable name, so
  a misconfigured deployment fails loudly instead of accepting requests.

Admin mutations record an audit event. The actor defaults to `dashboard-api`
and can be overridden with `X-Actor`.

## API examples

Register a node (run from the node, so the source IP is its WireGuard address):

```bash
curl -sS -X POST http://10.0.0.80:8080/v1/nodes/register \
  -H 'Content-Type: application/json' \
  -d '{
    "node_id": "node-a",
    "wg_ip": "10.10.0.11",
    "proxy_url": "socks5://10.10.0.11:1080",
    "max_slots": 40,
    "weight": 3,
    "tags": ["uae", "home"],
    "version": "1.0.0"
  }'
# {"node_id":"node-a","heartbeat_interval_s":25}
```

Heartbeat:

```bash
curl -sS -X POST http://10.0.0.80:8080/v1/nodes/node-a/heartbeat \
  -H 'Content-Type: application/json' \
  -d '{"slots_in_use": 3, "cpu": 12.5, "mem": 41.0,
       "uptime_s": 3600, "tunnel_handshake_age_s": 12,
       "proxy_ok": true, "egress_ip": "203.0.113.10"}'
# {"ok":true,"server_time":"2026-11-21T12:00:00Z"}
```

Lease a node:

```bash
curl -sS -X POST http://10.0.0.80:8080/v1/leases \
  -H "Authorization: Bearer $PROXY_ORCHESTRATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
    "client_id": "carrefour-scraper-10.0.0.74",
    "retailer": "carrefour",
    "country": "UAE",
    "task_id": "scrape#1732200000#carrefour#UAE#TV",
    "slots": 6,
    "ttl_s": 1800,
    "affinity_key": "scrape#1732200000#carrefour#UAE#TV"
  }'
# 201 {"lease_id":"8f3c...","node_id":"node-b",
#      "proxy_url":"socks5://10.10.0.12:1080",
#      "expires_at":"2026-11-21T12:30:00Z"}
# 503 {"reason":"all_nodes_cooling","retry_after_s":1800}
```

Report an outcome (repeatable per lease):

```bash
curl -sS -X POST http://10.0.0.80:8080/v1/leases/8f3c.../report \
  -H "Authorization: Bearer $PROXY_ORCHESTRATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"outcome":"blocked","http_status":403,"detail":"akamai challenge"}'
# {"ok":true,"cooldown_until":"2026-11-21T12:30:00Z"}
```

Outcomes: `success`, `blocked`, `rate_limited`, `transport_error`, `empty`.

Extend:

```bash
curl -sS -X POST http://10.0.0.80:8080/v1/leases/8f3c.../extend \
  -H "Authorization: Bearer $PROXY_ORCHESTRATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"ttl_s": 1200}'
# {"expires_at":"2026-11-21T12:40:00Z"}
```

Release (returns capacity immediately and drops the lease's affinity):

```bash
curl -sS -X POST http://10.0.0.80:8080/v1/leases/8f3c.../release \
  -H "Authorization: Bearer $PROXY_ORCHESTRATOR_TOKEN"
# {"ok":true,"released":true}
# unknown/released lease -> 404 {"detail":"lease not found"}
```

Admin examples:

```bash
H="Authorization: Bearer $PROXY_ORCHESTRATOR_ADMIN_TOKEN"

curl -sS "http://10.0.0.80:8080/v1/admin/status?window=7d" -H "$H"
curl -sS "http://10.0.0.80:8080/v1/admin/events?limit=50" -H "$H"
curl -sS "http://10.0.0.80:8080/v1/admin/timeseries?hours=168&bucket=6h" -H "$H"

curl -sS -X POST http://10.0.0.80:8080/v1/admin/nodes/node-a/drain -H "$H" \
  -H 'Content-Type: application/json' -d '{"disabled":true,"reason":"maintenance"}'

curl -sS -X POST http://10.0.0.80:8080/v1/admin/nodes/node-a/cooldown -H "$H" \
  -H 'Content-Type: application/json' \
  -d '{"scope":"retailer","retailer":"carrefour","country":"UAE",
       "duration_s":1800,"reason":"manual block"}'

curl -sS -X POST http://10.0.0.80:8080/v1/admin/nodes/node-a/cooldown/clear \
  -H "$H" -H 'Content-Type: application/json' -d '{"scope":"all"}'

curl -sS -X PATCH http://10.0.0.80:8080/v1/admin/nodes/node-a -H "$H" \
  -H 'Content-Type: application/json' -d '{"weight":2,"max_slots":20}'

curl -sS -X POST http://10.0.0.80:8080/v1/admin/nodes/node-a/probe -H "$H"

curl -sS -X DELETE http://10.0.0.80:8080/v1/admin/nodes/node-a -H "$H"
```

`DELETE` removes only the registry entry. It does **not** revoke WireGuard.

## Selection and cooldowns

A node is eligible only when it has a fresh heartbeat, is not disabled, has
`proxy_ok`, is not cooling for the requested `(retailer, country)`, and has
`active_slots + requested <= max_slots`. `required_tags` must all be present.
An `affinity_key` pins the task to its existing node while that node remains
eligible; otherwise the node with the lowest
`(active_slots + requested) / weight` wins, with a random tie-break.

| Outcome | Scope | Cooldown |
|---|---|---|
| `blocked` | node + retailer + country | 1800 s, doubling per streak, capped at 21600 s |
| `rate_limited` | node + retailer + country | 600 s |
| `transport_error` | entire node | 120 s |
| `empty` | none | — |
| `success` | — | clears the retailer cooldown and resets the streak |

Manual cooldowns use the same table with `source=manual`. Reports on
`blocked`/`rate_limited` also delete the lease's affinity, so a retry can fail
over to another node. If every eligible node is cooling, leases return HTTP 503
with `reason="all_nodes_cooling"` and a `retry_after_s`.

## Background tasks

- Expired leases are deleted every 30 s (configurable), releasing capacity and
  removing their affinities. The reaper records `lease` events with
  `outcome="expire"`.
- Events older than `RETENTION_DAYS` are pruned on startup and hourly.
- When probing is enabled, every 60 s each non-drained node is probed through
  its SOCKS5 listener to the canary; `proxy_ok`, `egress_ip` and `latency_ms`
  are updated. `POST /v1/admin/nodes/{id}/probe` runs one probe on demand.

## Tests

```bash
cd services/proxy-orchestrator
python3.12 -m venv /tmp/proxy-orchestrator-venv
/tmp/proxy-orchestrator-venv/bin/pip install -r requirements-dev.txt
/tmp/proxy-orchestrator-venv/bin/python -m pytest -q
```

Tests use a temporary SQLite file, explicit tokens, the probe loop disabled, and
a dependency override for `app.client_ip` to simulate `10.10.0.x` sources.

## Notes and assumptions

- Timestamps in API responses are UTC ISO 8601 (`YYYY-MM-DDTHH:MM:SSZ`).
- `proxy_url` accepts only `socks5://` and `socks5h://`, with no credentials or
  path. The design has no SOCKS authentication; WireGuard plus source
  allowlists are the security boundary.
- The events table stores one row per register, per lease creation/extension/
  release/expiry, per report, per probe, and per admin action. Heartbeat rows
  are written only on state changes (stale recovery, `proxy_ok`, egress IP, or
  version change).
- `POST /v1/leases/{lease_id}/release` deletes the lease and its affinity
  atomically. Releasing an unknown or already-released lease returns 404.
- A re-register preserves an admin drain. The node must be undrained explicitly
  after maintenance.
- Registration refreshes the node's advertised `weight`, `max_slots`, `tags`
  and `version`; an admin `PATCH` therefore lasts until the agent registers
  again.
- Lease TTLs are clamped to `LEASE_TTL_MAX_S`; extension always counts from
  "now" and rejects an already-expired lease.
- Admin `cooldown/clear` with `scope="all"` clears every row for that node;
  with `scope="retailer"` it clears that retailer (all countries, or one
  country when supplied).
- `/metrics` is Prometheus text derived from the DB and requires the admin
  token. No token is ever written to logs or response bodies.
