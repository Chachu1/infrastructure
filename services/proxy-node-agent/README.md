# Proxy Node Agent

Small Python 3.12 stdlib service that runs on each proxy node LXC. It
registers the node with the private proxy orchestrator over WireGuard and sends
periodic heartbeats. It does not carry proxy traffic and has no authentication
token: the orchestrator identifies the node by its WireGuard source address.

## Files

- `agent.py` — registration, heartbeat loop, retry/re-register handling
- `config.py` — environment-driven `Settings`
- `health.py` — CPU/memory/uptime, WireGuard handshake age, local SOCKS check
- `tests/` — pytest suite

## Environment

| Variable | Default | Meaning |
|---|---|---|
| `PROXY_NODE_ID` | *(required)* | Node ID (`proxy-a`, `proxy-b`) |
| `PROXY_NODE_WG_IP` | *(required)* | Node's WireGuard IPv4 address |
| `PROXY_NODE_ORCHESTRATOR_URL` | `http://10.0.0.80:8080` | Private orchestrator base URL |
| `PROXY_NODE_PROXY_URL` | `socks5://<wg_ip>:1080` | Proxy URL advertised to the orchestrator |
| `PROXY_NODE_TAGS` | *(empty)* | Comma-separated tags (existing `site-*` tags are preserved) |
| `PROXY_NODE_COUNTRY` | *(empty)* | Optional ISO 3166-1 alpha-2 egress country; adds canonical `country:XX` tag (e.g. `country:AE`) |
| `PROXY_NODE_MAX_SLOTS` | `1` | Capacity advertised at registration |
| `PROXY_NODE_WEIGHT` | `1.0` | Selection weight |
| `PROXY_NODE_VERSION` | `0.1.0` | Runtime version reported in heartbeats |
| `PROXY_NODE_WG_INTERFACE` | `wg0` | Interface queried for latest handshake |
| `PROXY_NODE_SOCKS_HOST` | `<wg_ip>` | Local SOCKS bind host to health-check |
| `PROXY_NODE_SOCKS_PORT` | `1080` | Local SOCKS port |
| `PROXY_NODE_REQUEST_TIMEOUT_S` | `5` | HTTP request timeout |
| `PROXY_NODE_HEARTBEAT_INTERVAL_S` | `25` | Initial interval; registration response overrides it |
| `PROXY_NODE_RETRY_MIN_S` | `2` | Initial retry delay |
| `PROXY_NODE_RETRY_MAX_S` | `30` | Maximum retry delay |

The heartbeat intentionally omits `proxy_ok`/`egress_ip` while local SOCKS is
healthy so the orchestrator's canary probe owns those fields; it reports
`proxy_ok=false` only when the local SOCKS listener fails. If a heartbeat gets
`404` because the orchestrator registry was reset, the agent re-registers.

## Tests

```bash
python3.12 -m venv /tmp/proxy-node-agent-venv
/tmp/proxy-node-agent-venv/bin/pip install -r requirements-dev.txt
/tmp/proxy-node-agent-venv/bin/python -m pytest -q
```
