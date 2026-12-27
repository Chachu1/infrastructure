# proxy_node

Configures a dedicated WireGuard/SOCKS5 proxy node LXC for the
proxy-orchestrator fleet.

- Node keypair is generated on the node (`/etc/wireguard/wg0.key`, mode
  `0600`). Only the public key is sent to `wg-hub`; the hub runs the existing
  idempotent `add-node.sh` to allocate the next `10.10.0.N/32` and reloads
  `wg0` with `wg syncconf`.
- The assigned address is read back from the hub peer fragment and rendered
  into `/etc/wireguard/wg0.conf` and `/etc/proxy-node-agent/env`.
- `dante-server` (`danted`) listens only on the node's WireGuard address
  `10.10.0.N:1080` and permits only the app fleet subnet `10.0.0.0/24`.
  Debian 13 trixie no longer packages `dante-server`, so the role installs the
  pinned Debian pool package (`1.4.4+dfsg2-1+b1`) with a SHA-256 checksum and
  lets apt resolve its dependencies from trixie.
- `services/proxy-node-agent/` is copied to `/opt/proxy-node-agent/` and run
  by `proxy-node-agent.service` as root (it reads `wg show` for handshake age)
  with `/etc/proxy-node-agent/env` (mode `0600`).
- Existing `proxy_node_tags` (`site-a`, `site-b`, `site-c`, ...) are preserved. When
  `proxy_node_egress_country` is declared explicitly (for example
  `PROXY_NODE_EGRESS_COUNTRY=AE` or `-e proxy_node_egress_country=AE`), the
  agent advertises the canonical `country:AE` tag alongside those tags. The
  orchestrator's existing `required_tags` selection filters on that tag; no
  control-plane change is needed. Leave it unset until the node's egress
  country is verified — the repo does not prove either live site egresses in a
  specific country.

## Commands

```bash
ansible-playbook --syntax-check playbooks/hosts/proxy-nodes.yml
PROXY_NODE_EGRESS_COUNTRY=AE ansible-playbook playbooks/hosts/proxy-nodes.yml
```

Verify from the runner:

```bash
curl -fsS --proxy socks5h://10.10.0.11:1080 https://ifconfig.me/ip
```

(Replace the node address with the one shown by `wg show` on `wg-hub`.)
