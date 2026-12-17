# Proxy Orchestrator — Phase 0/1 Rollout

**Scope:** WireGuard hub (`wg-hub`, `10.0.0.5`), orchestrator LXC (`proxy-orchestrator`, `10.0.0.80`), Proxmox DNAT/route, and the control-plane service. Node onboarding and consumer integration are later phases.

**Branch:** `feat/proxy-orchestrator` in `Chachu1/infrastructure`.

---

## 1. Pre-flight (one-time)

### GitHub secrets

Create two long random values and add them as repository secrets:

```bash
openssl rand -hex 32   # PROXY_ORCHESTRATOR_ADMIN_TOKEN
openssl rand -hex 32   # PROXY_ORCHESTRATOR_TOKEN
```

| Secret | Used by |
|---|---|
| `PROXY_ORCHESTRATOR_ADMIN_TOKEN` | Dashboard API / admin calls to the orchestrator. **Required** for Phase 1. |
| `PROXY_ORCHESTRATOR_TOKEN` | Consumer lease/report calls. Can stay empty during Phase 1 fake-node tests. |

The deploy workflow injects both into the Ansible environment; the orchestrator role fails if the admin token is empty.

### Hetzner cloud firewall

If a Hetzner firewall is attached to `168.119.81.167`, allow **inbound UDP `51820`**. This is the only public port for the proxy stack.

### DNS

Terraform creates `wg.mhlab.me` as a **DNS-only** A record (`168.119.81.167`, not proxied). Verify after apply:

```bash
dig +short wg.mhlab.me
# 168.119.81.167
```

---

## 2. Apply

Merge the branch to `main` (or run the `Deploy` workflow manually). The pipeline:

1. Terraform creates `wg-hub` (`281`), `proxy-orchestrator` (`282`) and the `flaresolverr` LXC (`283`), the DNS record, and regenerates the inventory.
2. Ansible applies `proxmox_host` (UDP `51820` DNAT + `10.10.0.0/24` route), then `wg-hub`, then `proxy-orchestrator`, and the pinned shared `flaresolverr` role (`10.0.0.81:8191`).

---

## 3. Verify the hub

```bash
ssh root@10.0.0.5

wg show
# interface: wg0
#   public key: ...
#   listening port: 51820

ip -4 addr show wg0
# inet 10.10.0.1/24

ip route | grep 10.10.0.0/24
# 10.10.0.0/24 dev wg0 ...

nft list table inet wg_hub
```

On the Proxmox host:

```bash
ip route | grep 10.10.0.0/24
# 10.10.0.0/24 via 10.0.0.5
iptables -t nat -S PREROUTING | grep 51820
```

External scan: only `51820/udp` should be reachable on `168.119.81.167`; `8080`, `1080`, `8191`, `22` must not be.

---

## 4. Verify the orchestrator

```bash
ssh root@10.0.0.80
systemctl status proxy-orchestrator --no-pager
curl -sS http://10.0.0.80:8080/health
# {"status":"ok","time":"..."}

H="Authorization: Bearer $PROXY_ORCHESTRATOR_ADMIN_TOKEN"
curl -sS -H "$H" "http://10.0.0.80:8080/v1/admin/status?window=7d"
```

The status should show `nodes_total: 0` until a node is onboarded.

---

## 5. Phase 0 connectivity test

On the hub, create a temporary peer:

```bash
/usr/local/sbin/add-node.sh test-client
```

Copy the printed client config to a temporary LXC (or the operator workstation with WireGuard), then:

```bash
wg-quick up wg0
ping -c 3 10.10.0.1
```

From that peer, the orchestrator health endpoint should be reachable:

```bash
curl -sS http://10.0.0.80:8080/health
```

This proves:

- The public UDP `51820` DNAT works.
- The hub forwards `10.10.0.0/24` ↔ `10.0.0.0/24` without NAT.
- The Proxmox route delivers node traffic to the app fleet.

Remove the test peer when done:

```bash
/usr/local/sbin/remove-node.sh test-client
```

---

## 6. Phase 1 fake-node test

From the test peer (`10.10.0.N`), register a fake node:

```bash
curl -sS -X POST http://10.0.0.80:8080/v1/nodes/register \
  -H 'Content-Type: application/json' \
  -d '{"node_id":"test-client","wg_ip":"10.10.0.N",
       "proxy_url":"socks5://10.10.0.N:1080",
       "max_slots":2,"weight":1,"tags":["test"]}'

curl -sS -X POST http://10.0.0.80:8080/v1/nodes/test-client/heartbeat \
  -H 'Content-Type: application/json' \
  -d '{"proxy_ok":true,"egress_ip":"203.0.113.10"}'
```

On the orchestrator, the node should appear in `/v1/admin/status`. The probe will fail until a real SOCKS listener exists; that is expected.

Remove the fake node:

```bash
curl -sS -X DELETE http://10.0.0.80:8080/v1/admin/nodes/test-client -H "$H"
```

---

## 7. Rollback

- Stop the service: `systemctl stop proxy-orchestrator` on `10.0.0.80`.
- Remove the peer: `/usr/local/sbin/remove-node.sh <name>` on `10.0.0.5`.
- Remove the DNAT/route by reverting the `proxmox_host` change and running the playbook.
- Terraform: removing the three service blocks destroys the LXCs. The DNS record is removed with the config.
- Before stopping the orchestrator or removing a node, check for active
  consumers and follow [the worker cutover guide](scrape-attempt-rollout.md).
  Managed workers defer when they cannot get a lease.

---

## 8. Known Phase 0/1 limitations

- `flaresolverr` LXC (`10.0.0.81`) is now configured by the pinned private
  `flaresolverr` Ansible role/playbook; consumer wiring and canary gating are
  documented in `docs/scrape-attempt-rollout.md`.
- Consumer env wiring (`PROXY_ORCHESTRATOR_URL` + consumer-only
  `PROXY_ORCHESTRATOR_TOKEN`, opt-in `SCRAPE_ATTEMPT_LEASES=1`) covers PVL,
  local-scraper, enrichment-worker and both Carrefour units. The
  `SCRAPE_ATTEMPT_LEASE_SERVICES` list enables them one service at a time.
- Node egress-country declaration (`country:AE` etc.) is an explicit deploy
  gate; repository evidence does not establish both sites' egress country.
- `GET /ready` is the private aggregate fleet-readiness probe for monitors
  (HTTP 200/503, healthy node count only; cooldowns/capacity ignored).
- The dashboard/UI is Phase 6 and is not part of this rollout.
