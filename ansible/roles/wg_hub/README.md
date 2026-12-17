# wg_hub

Private WireGuard hub for proxy nodes. Runs on the privileged `wg-hub` LXC
(`10.0.0.5`) with kernel WireGuard via `wg-quick@wg0`.

- Hub tunnel address: `10.10.0.1/24`
- Listen port: `51820/udp`
- Public endpoint: `wg.mhlab.me:51820` (`168.119.81.167`)
- Node subnet: `10.10.0.0/24`; nodes get `10.10.0.11` .. `10.10.0.250`

**UDP 51820 is the only public port.** SSH, SOCKS, the orchestrator and
FlareSolverr are reachable only from the internal `10.0.0.0/24` bridge. The
Proxmox host owns the DNAT (`51820` -> `10.0.0.5:51820`) and the
`10.10.0.0/24 via 10.0.0.5` route; both live in the `proxmox_host` role.

## Layout

| Path | Owner | Purpose |
|---|---|---|
| `/etc/wireguard/wg0.interface.conf` | Ansible | `[Interface]` block (address, port, private key, PostUp/PostDown) |
| `/etc/wireguard/peers.d/*.conf` | `add-node.sh` / `remove-node.sh` | One `[Peer]` fragment per node |
| `/etc/wireguard/wg0.conf` | `render-wg-conf.sh` | Generated: interface file + all peer fragments, mode `600` |
| `/etc/wireguard/hub-private.key` | generated on the hub once | Hub private key, mode `600`, never in git |
| `/etc/wireguard/hub-public.key` | Ansible | Derived hub public key (safe to read) |
| `/etc/wireguard/clients/*.key` | `add-node.sh` (optional flow) | Node private key generated on the hub, mode `600`; delete after copying |
| `/usr/local/sbin/{add-node,remove-node,render-wg-conf,list-nodes}.sh` | Ansible | Peer management |
| `/etc/nftables.d/wg-hub.nft` | Ansible | Hub input/forward policy |

Ansible writes the interface file, the firewall policy, and the scripts. It
**never writes or deletes peer fragments**, so a deploy cannot drop a node.
`render-wg-conf.sh` rebuilds `wg0.conf` and, when `wg0` is up, applies it with
`wg syncconf` (no tunnel teardown, existing peers untouched).

## Onboarding a node

Preferred (node keeps its private key):

```bash
# On the node
wg genkey | tee /etc/wireguard/wg0.key | wg pubkey
chmod 600 /etc/wireguard/wg0.key
# Send only the public key to the hub
```

```bash
# On the hub (10.0.0.5)
/usr/local/sbin/add-node.sh node-b-nas <NODE_PUBLIC_KEY>
```

Convenience flow (hub generates the keypair and prints a complete config):

```bash
/usr/local/sbin/add-node.sh node-b-nas
```

This saves the private key to `/etc/wireguard/clients/node-b-nas.key` (mode
`600`) and prints the client config once. Copy it to the node immediately and
delete the hub copy with `shred -u`. Production nodes should use the
node-generated key flow so the hub never holds a node private key.

`add-node.sh`:

1. Validates `NAME` (`^[a-z0-9][a-z0-9-]{0,30}$`) and the public key.
2. Allocates the first free `10.10.0.N/32` by reading `peers.d/*.conf`.
3. Refuses duplicate names and duplicate public keys.
4. Writes `peers.d/NAME.conf` atomically (mode `600`) and reloads `wg0`.
5. Prints the client config, next steps, and the shown-once warning.

Client config produced for `10.10.0.N`:

```ini
[Interface]
Address = 10.10.0.N/32
PrivateKey = <node private key>

[Peer]
PublicKey = <hub public key>
Endpoint = wg.mhlab.me:51820
AllowedIPs = 10.0.0.0/24,10.10.0.0/24
PersistentKeepalive = 25
```

Then on the node: install the config at `/etc/wireguard/wg0.conf` (mode `600`),
`systemctl enable --now wg-quick@wg0`, bind the SOCKS listener to
`10.10.0.N:1080`, and start the node agent (it registers with the orchestrator
automatically). No orchestrator config change is needed.

## Removing a node

```bash
/usr/local/sbin/remove-node.sh node-b-nas
```

Deletes the fragment, reloads `wg0`, and prints the result. The node loses
tunnel access immediately. Then remove it from the orchestrator registry (UI:
*Remove from registry*, or `DELETE /v1/admin/nodes/{node_id}`). Delete any
leftover `/etc/wireguard/clients/NAME.key`.

## Verification

On the hub:

```bash
wg show                                    # interface wg0, listening port 51820, peers
wg show wg0 latest-handshakes              # fresh epoch = tunnel is up
nft list table inet wg_hub                 # input/forward policy
ip -4 addr show wg0                        # inet 10.10.0.1/24
ip route                                   # 10.10.0.0/24 dev wg0
list-nodes.sh                              # peer -> address -> last handshake
```

From an app LXC (with the Proxmox host route in place):

```bash
curl --socks5 10.10.0.N:1080 https://ifconfig.me   # node egress IP
ssh root@10.10.0.N                                 # Phase 0 / management only
ping -c1 10.10.0.N
```

From outside: `nmap -sU -p 51820 168.119.81.167` should be the only open port
on the public IP; `8080`, `1080`, `8191` and `22` must not answer.

Ansible:

```bash
cd ansible
ansible-playbook --syntax-check playbooks/hosts/wg-hub.yml
ansible-playbook playbooks/hosts/wg-hub.yml
```

The playbook bootstraps Python, applies the role, then asserts `wg0` is up on
`10.10.0.1/24` with listening port `51820`, the `wg_hub` nftables table exists
with the UDP rule, and the `10.10.0.0/24` route is present.

## Firewall

Input: loopback, established/related, UDP `51820`, SSH from `10.0.0.0/24`, and
ICMP; everything else is dropped.

Forward: established/related, ICMP, nodes -> `10.0.0.80:8080` (orchestrator),
app fleet -> node TCP `1080`, and SSH from `10.0.0.0/24` to nodes (Phase 0 /
management, commented in the file); everything else is dropped. There is no
NAT, so node source addresses are preserved and the orchestrator can identify a
node by its `10.10.0.N` source address. `10.0.0.81` (FlareSolverr) is inside
`10.0.0.0/24`, so its node access is covered by the same rule.

Output: accept.

## Notes

- The private key is generated on the hub once (`wg genkey`), stored mode
  `600`, read back by Ansible with `slurp`/`no_log`, and never committed or
  rendered from a variable. The public key is derived with `wg pubkey`.
- Kernel WireGuard is expected in the privileged LXC. If it is unavailable,
  the plan's fallback is `wireguard-go` with the same addresses and peers.
- `PostUp` enables `ip_forward` and loads `/etc/nftables.d/wg-hub.nft`;
  `PostDown` deletes the `inet wg_hub` table. The nft file is idempotent
  (add+delete), so it is safe to reload or include from `/etc/nftables.conf`.
- UDP `51820` previously belonged to the old gateway/home WireGuard client
  (`server.mhlab.me:51820`, subnet `192.168.12.0/24`). That client is retired
  and the public port now belongs to this hub. The old home server may still
  listen on its own endpoint, but Germany no longer forwards the port to it.
