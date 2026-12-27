# Adding a New Proxmox Node — Site Onboarding Runbook

Last updated: 2026-12-27 (based on the Site C / `pve3` bring-up and move).

Related docs:
- [Multi-site repo plan](multi-site-repo-plan.md)
- [PDM + Headscale pilot](multi-site-pdm-headscale-pilot.md)
- [Proxy orchestrator rollout](proxy-orchestrator-rollout.md)

This is for adding a **standalone** Proxmox VE node (no corosync cluster, no
Ceph). The node joins the tailnet as `tag:pve`, advertises only its guest
subnet, is registered in PDM, and gets its own Terraform root/state and CI
plan/deploy jobs.

## 0. Plan the site first

Never start from the installer until the name and addressing are decided.
Proxmox node names/hostnames are fixed at install time and cannot be renamed.

| Item | Convention | Example (Site C) |
|---|---|---|
| Node hostname / PVE node name | `pve<N>` | `pve3` |
| Site letter/group | `site-<letter>` / `pve_site_<letter>` | `site-c` / `pve_site_c` |
| Guest subnet | `10.0.<index>.0/24` | `10.0.3.0/24` |
| Guest bridge | `vmbr1` at `10.0.<index>.1/24` | `10.0.3.1/24` |
| Proxy guest IP | `10.0.<index>.10/24` | `10.0.3.10/24` |
| Guest VMID convention | e.g. `2001`/`3001`/`4001` | `3001` (`proxy-c`) |
| Terraform root / state | `terraform/sites/site-<letter>` / `site-<letter>.tfstate` | `site-c` |
| GitHub secrets | `PROXMOX_URL_SITE_<LETTER>`, `PROXMOX_TOKEN_SITE_<LETTER>` | `PROXMOX_URL_SITE_C`, `PROXMOX_TOKEN_SITE_C` |
| Headscale tag | `tag:pve` | `pve3` |
| PDM remote ID | `pve<N>` | `pve3` |
| Tailnet IP | assigned at join; **never assume a placeholder** | `100.64.0.6` |

Rules of thumb:
- Every site needs a **unique** guest subnet.
- The site LAN is **not** advertised over the tailnet; advertise only the
  guest subnet (e.g. `10.0.3.0/24`).
- Management is `vmbr0` via DHCP; the node must survive an unknown LAN
  subnet. All automation/PDM/CI uses the tailnet IP.
- Use a single disk with the default ext4/LVM-thin installer layout so
  storage `local-lvm` exists.
- Do not put Headscale preauth keys in an installer ISO. Keys are single-use
  and should be created only at adoption time.

## 1. Build an unattended Proxmox installer USB

Requirements on the workstation/builder: `proxmox-auto-install-assistant`
and `xorriso` (and the official Proxmox VE ISO, checksum verified against the
Proxmox download page).

Create `answer.toml` (mode `600`, contains a password hash and SSH keys — do
not commit it):

```toml
[global]
country = "ae"
fqdn = "pve4.localdomain"
keyboard = "en-us"
mailto = "root@pve4.localdomain"
root-password-hashed = "<sha512-crypt hash>"
root-ssh-keys = ["<admin pubkey>", "<infra-runner pubkey>"]
reboot-mode = "power-off"
timezone = "Asia/Dubai"

[disk-setup]
disk-list = ["sda"]
filesystem = "ext4"

[network]
source = "from-dhcp"

[first-boot]
source = "from-iso"
ordering = "network-online"
```

Notes:
- `disk-list` must be the real system disk (check `lsblk`). On `pve2`/`pve3`
  it was `sda`.
- Injected keys: the admin key (`mohsin@infra`) and the CI runner key
  (`infra-runner` from `/home/runner/.ssh/id_ed25519.pub` on the runner LXC).
- Generate the password hash without writing the plaintext into the file:

```bash
umask 077
openssl rand -base64 24 > /tmp/pve4-root-password.txt
openssl passwd -6 -stdin < /tmp/pve4-root-password.txt
```

Create `first-boot` (executable, mode `755`). It runs once after
install/reboot, fixes the no-subscription apt sources, installs Tailscale and
locales, and does **not** join the tailnet:

```sh
#!/bin/sh
# First-boot hook for new Proxmox VE nodes (runs once, after network is up).
set -eu
exec >>/var/log/first-boot.log 2>&1
set -x
date

rm -f /etc/apt/sources.list.d/pve-enterprise.sources \
      /etc/apt/sources.list.d/pdm-enterprise.sources \
      /etc/apt/sources.list.d/pbs-enterprise.sources \
      /etc/apt/sources.list.d/ceph.sources

if [ ! -f /usr/share/keyrings/proxmox-archive-keyring.gpg ]; then
  curl -fsSL https://enterprise.proxmox.com/debian/proxmox-archive-keyring-trixie.gpg \
    -o /usr/share/keyrings/proxmox-archive-keyring.gpg
fi

cat > /etc/apt/sources.list.d/pve-no-subscription.sources <<'EOF'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
EOF

printf '%s\n' 'deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] https://pkgs.tailscale.com/stable/debian trixie main' \
  > /etc/apt/sources.list.d/tailscale.list

# At network-online time DNS may not be ready yet; retry.
for i in $(seq 1 30); do
  curl -fsSL https://pkgs.tailscale.com/stable/debian/trixie.noarmor.gpg \
    -o /usr/share/keyrings/tailscale-archive-keyring.gpg && break
  echo "tailscale keyring fetch failed (attempt $i), retrying in 10s..."
  sleep 10
done

for i in $(seq 1 30); do
  apt-get update && break
  echo "apt-get update failed (attempt $i), retrying in 10s..."
  sleep 10
done

DEBIAN_FRONTEND=noninteractive apt-get install -y tailscale sudo gnupg ca-certificates curl locales

sed -i 's/^# *ar_AE.UTF-8 UTF-8/ar_AE.UTF-8 UTF-8/' /etc/locale.gen || true
locale-gen en_US.UTF-8 ar_AE.UTF-8 || locale-gen || true
update-locale LANG=en_US.UTF-8 || true

systemctl enable tailscaled || true
echo "first-boot complete $(date)"
```

Build and verify the ISO:

```bash
proxmox-auto-install-assistant validate-answer /tmp/pve4-answer.toml
proxmox-auto-install-assistant prepare-iso /path/to/proxmox-ve_9.3-1.iso \
  --fetch-from iso \
  --answer-file /tmp/pve4-answer.toml \
  --on-first-boot /tmp/pve4-first-boot \
  --output /tmp/pve4-auto.iso
proxmox-auto-install-assistant inspect-iso /tmp/pve4-auto.iso
sha256sum /tmp/pve4-auto.iso
```

Write to the confirmed USB whole-disk device (this erases it):

```bash
lsblk -o NAME,SIZE,TYPE,TRAN,MODEL,MOUNTPOINTS
sudo umount /dev/sdX* 2>/dev/null || true
sudo dd if=/tmp/pve4-auto.iso of=/dev/sdX bs=4M status=progress conv=fsync
sudo sync
```

Boot the node from the USB with no monitor attached. The Proxmox menu
automatically selects Automated Installation. It installs, configures the
SSH keys, runs the first-boot hook once, and powers off. Remove the USB and
power the node back on.

## 2. First login and preflight

Find the node's DHCP lease on the staging LAN, then verify the install:

```bash
ssh root@<lan-ip> '
  hostname -s
  pveversion | head -1
  lsblk
  pvesm status
  command -v tailscale && tailscale version | head -1
  tail -20 /var/log/first-boot.log
  ls -1 /etc/apt/sources.list.d/
'
```

Expected:
- hostname matches the answer file (`pve4`),
- PVE is standalone (`test ! -f /etc/pve/corosync.conf`),
- storage `local-lvm` is active,
- `tailscale` is installed and `tailscaled` is enabled, but **logged out**.

### DHCP gotcha

Even when the answer file says `[network] source = "from-dhcp"`, the
Proxmox installer may write the current lease as a **static** config. Check
`/etc/network/interfaces`. For a node that will move to an unknown LAN, make
`vmbr0` DHCP explicitly:

```bash
ssh root@<lan-ip> 'bash -s' <<'EOF'
set -euo pipefail
stamp="$(date +%Y%m%d-%H%M%S)"
cp -a /etc/network/interfaces "/root/interfaces.static.${stamp}.bak"
cat > /etc/network/interfaces <<'IFACE'
auto lo
iface lo inet loopback

iface enp0s31f6 inet manual

auto vmbr0
iface vmbr0 inet dhcp
	bridge-ports enp0s31f6
	bridge-stp off
	bridge-fd 0

source /etc/network/interfaces.d/*
IFACE
chmod 0644 /etc/network/interfaces
ifquery --list
ifquery vmbr0
EOF
```

Keep the real uplink interface name (`enp0s31f6` on `pve3`; check `ip -brief
link`). Keep `source /etc/network/interfaces.d/*` so the guest bridge
`vmbr1` remains configured. `/etc/hosts` may still contain the old lease IP
after a move; update it after the final LAN/tailnet address is known.

## 3. Adopt the node: guest bridge, tailnet, route, PDM

> Automation note: if `scripts/provision/provision-node.sh` and
> `ansible/playbooks/hosts/pve-node.yml` are present in your checkout, they
> wrap most of this section (preauth key → `pve_node`/`base_user`/
> `tailscale_client` → route approval → PDM token/remote → verification):
>
> ```bash
> LC_ALL=C.UTF-8 ./scripts/provision/provision-node.sh \
>   --host <lan-ip> --hostname pve4 --guest-subnet 10.0.4.0/24
> ```
>
> Ansible requires a UTF-8 locale (`LC_ALL=C` aborts with an encoding error).
> After it finishes, still record the **actual** tailnet IP and update the
> repo placeholders. If the script is not present, perform the equivalent
> steps below.

### 3.1 Node prep

The proven role behavior (from `pve_node`, `base_user`, `tailscale_client`
on the provisioning branch) is:

1. Assert hostname matches `pve<N>`.
2. Remove enterprise apt sources (`pve-enterprise`, `pdm-enterprise`,
   `pbs-enterprise`, `ceph`); install the Proxmox archive keyring and a
   no-subscription `pve-no-subscription.sources` file.
3. Install baseline packages: `sudo`, `gnupg`, `ca-certificates`, `curl`,
   `iptables-persistent`.
4. Set timezone `Asia/Dubai`, generate `en_US.UTF-8` and `ar_AE.UTF-8` and
   default `LANG=en_US.UTF-8`.
5. Persist `net.ipv4.ip_forward=1` (`/etc/sysctl.d/99-pve-node-forward.conf`).
6. Create the guest bridge `/etc/network/interfaces.d/99-guest-bridge`:
   `vmbr1` static `10.0.<index>.1/24`, `bridge-ports none`; bring it up with
   `ifup vmbr1`. The `guest_bridge` role in `guest-bridges.yml` ensures the
   bridge and adds/persists the NAT/forwarding rules for
   `10.0.<index>.0/24` during CI deploy.
7. Create the admin user `mohsin` with passwordless sudo and the admin SSH
   key; leave root key-only (`/etc/pve/priv/authorized_keys` contains admin +
   runner keys).
8. Harden SSH (`PermitRootLogin prohibit-password`,
   `PasswordAuthentication no`, etc.) and add host firewall rules allowing
   SSH from the management `/24` and `100.64.0.0/10`, then drop other TCP/22;
   persist with `iptables-save -f /etc/iptables/rules.v4`.
9. Install/enable Tailscale (if the first-boot hook did not) and check
   `tailscale` is ready to join.

### 3.2 Create a single-use Headscale preauth key

Run on the Headscale VM (`10.0.0.84`):

```bash
ssh root@10.0.0.84 \
  'headscale preauthkeys create --user 1 --tags tag:pve --expiration 24h --output json'
```

Capture the returned key. Do **not** pass `--advertise-tags` on Headscale
`>= 0.28`; tags come from the preauth key. If a failed attempt leaves an
unused key, clean it up:

```bash
ssh root@10.0.0.84 'headscale preauthkeys list'
ssh root@10.0.0.84 'headscale preauthkeys expire --id <unused-id> --force'
```

### 3.3 Join the tailnet and advertise the guest subnet

```bash
ssh root@<lan-ip> '
  tailscale up \
    --login-server=https://headscale.mhlab.me \
    --hostname=pve4 \
    --accept-dns=false \
    --accept-routes=true \
    --advertise-routes=10.0.4.0/24 \
    --authkey=<single-use-key> \
    --timeout=90s
'
```

`tailscale up` can exit non-zero while still registering if DERP health is
pending; verify the real state instead:

```bash
ssh root@<lan-ip> 'tailscale ip -4; tailscale status --json'
ssh root@<lan-ip> 'tailscale debug prefs | grep -E "AdvertiseRoutes|RouteAll|CorpDNS" -A3'
```

Record the **actual** tailnet IP (e.g. `100.64.0.6`). Confirm preferences:
only the guest subnet in `AdvertiseRoutes`, `RouteAll: true`,
`CorpDNS: false`, hostname `pve4`, tag `tag:pve`.

### 3.4 Approve the subnet route

```bash
ssh root@10.0.0.84 'headscale nodes list-routes'
ssh root@10.0.0.84 \
  'headscale nodes approve-routes --identifier <node-id> --routes 10.0.4.0/24'
ssh root@10.0.0.84 'headscale nodes list-routes'
```

Wait until the route shows as `Serving (Primary)`. The node's own tailnet
IP is available over tailnet/PDM/CI; the LAN IP is no longer used.

### 3.5 Register the node in PDM

On the node (root via tailnet or LAN), create a PDM service token and get
the node certificate fingerprint:

```bash
pveum user add pdm-svc@pve --comment "PDM adoption" 2>/dev/null || true
pveum acl modify / --user pdm-svc@pve --role Administrator --propagate 1
pveum user token delete pdm-svc@pve pdm 2>/dev/null || true
pveum user token add pdm-svc@pve pdm --privsep=0 --output-format json
```

Do not echo the token JSON into logs. Combine the returned `full-tokenid` and
`value` and register the remote on PDM (`10.0.0.85`):

```bash
proxmox-datacenter-manager-admin remote add \
  --id pve4 \
  --authid pdm-svc@pve!pdm \
  --token <token-secret> \
  --type pve \
  --nodes hostname=<tailnet-ip>,fingerprint=<sha256-fingerprint>
```

Fingerprint comes from the node's PVE proxy cert:

```bash
f=/etc/pve/nodes/pve4/pveproxy-ssl.pem
[ -f "$f" ] || f=/etc/pve/nodes/pve4/pve-ssl.pem
openssl x509 -in "$f" -noout -fingerprint -sha256 | cut -d= -f2
```

Verify with `proxmox-datacenter-manager-admin remote show pve4` and
`proxmox-datacenter-manager-admin remote version pve4`.

### 3.6 Ensure the CI runner can reach the node

Terraform/Ansible run on the self-hosted runner LXC (`github-runner` on
`germany1`, `10.0.0.2`, user `runner`). The runner key must be in
`/etc/pve/priv/authorized_keys` (it is injected by the installer). Test from
inside the runner, strictly:

```bash
ssh root@10.0.0.1 'pct exec 200 -- su -s /bin/bash runner -c \
  "ssh -i /home/runner/.ssh/id_ed25519 -o BatchMode=yes -o StrictHostKeyChecking=yes root@<tailnet-ip> hostname"'
```

If the tailnet IP was previously used by another node, the runner's
`/root/.ssh/known_hosts` and `/home/runner/.ssh/known_hosts` may contain a
stale host key. Remove the old entry and add the current key (e.g. with
`ssh-keygen -R <ip>` then `ssh-keyscan -t ed25519 <ip>`), preserving file
ownership/modes. Do not leave known-host warnings for CI.

## 4. Prepare Terraform API access, secrets and the template

### 4.1 Proxmox API token for Terraform

Create `terraform@pve!terraform` with Administrator on `/`:

```bash
pveum user add terraform@pve --comment "Terraform CI" 2>/dev/null || true
pveum acl modify / --user terraform@pve --role Administrator --propagate 1
pveum user token delete terraform@pve terraform 2>/dev/null || true
pveum user token add terraform@pve terraform --privsep=0 --output-format json
```

The API token value is `terraform@pve!terraform=<secret>`. Store it directly
in GitHub Secrets; do not commit it or leave it in shell history/logs.

```bash
gh secret set PROXMOX_URL_SITE_D --body "https://<tailnet-ip>:8006"
printf '%s' 'terraform@pve!terraform=<secret>' | gh secret set PROXMOX_TOKEN_SITE_D
gh secret list | grep 'PROXMOX_.*SITE_D'
```

### 4.2 Download the LXC template

The template filename in Terraform (`locals.tf`, `template_file_id`) must
exist on `local`:

```bash
ssh root@<tailnet-ip> '
  pveam update
  pveam download local debian-13-standard_13.6-1_amd64.tar.zst
  pveam list local
'
```

Also verify the API works via tailnet (from the runner or a tailnet host):

```bash
curl -k -sS -H "Authorization: PVEAPIToken=terraform@pve!terraform=<secret>" \
  "https://<tailnet-ip>:8006/api2/json/version"
```

## 5. Scaffold and deploy the site in the repo

Copy the `site-c` pattern for the new site. Run a repo-wide search to find
every place a site is wired in:

```bash
git grep -nE 'site-c|site_c|10\.0\.3|pve3|SITE_C|proxy-c'
```

Files that normally need changes:

| Path | Change |
|---|---|
| `terraform/sites/site-d/{locals.tf,main.tf,outputs.tf,variables.tf,.terraform.lock.hcl}` | Copy from `site-c`; update node name, guest subnet/bridge/gateway, storage (`local-lvm`), template ID, VMIDs, services map, backend state `/home/runner/terraform-state/site-d.tfstate`. |
| `ansible/inventory/group_vars/pve_site_d.yml` | `tailscale_hostname`, `tailscale_tags: [tag:pve]`, `tailscale_advertise_routes: [10.0.4.0/24]`, `tailscale_accept_routes: true`, `guest_bridge_address: 10.0.4.1/24`, `guest_bridge_subnet: 10.0.4.0/24`. |
| `ansible/inventory/host_vars/proxy-d.yml` | `proxy_node_tags: [site-d]`; leave `proxy_node_egress_country` unset until verified. |
| `ansible/inventory/site-d.yml` | Initial inventory fragment for `proxy-d` (`ansible_host: 10.0.4.10`, `ansible_user: root`); CI regenerates it after Terraform apply. |
| `ansible/inventory/hosts.yml` + `.github/workflows/deploy.yml` static host block | Add `pve_site_d` / `pve4` with `ansible_host: <real-tailnet-ip>`, key `/home/runner/.ssh/id_ed25519`. |
| `ansible/playbooks/hosts/guest-bridges.yml` | Add `:pve_site_d` to `hosts:`. |
| `ansible/playbooks/hosts/proxmox-tailscale.yml` | Add `:pve_site_d` to `hosts:`. |
| `ansible/roles/headscale/templates/policy.hujson.j2` | Add bidirectional grants between `10.0.4.0/24` and each existing site subnet (`10.0.0.0/24`, `10.0.1.0/24`, `10.0.2.0/24`, `10.0.3.0/24`) on `tcp:22`, `tcp:8006`, `tcp:8007`, `tcp:5432`. |
| `.github/workflows/plan.yml` | Add `plan_site_d` copied from `plan_site_c`, with the new secret/env names. |
| `.github/workflows/deploy.yml` | Add `site_d` path detection (`terraform/(sites/site-d/\|modules/)`), `terraform_site_d` job, inventory needs/download/commit for `site-d.yml`, ansible needs/conditions, and the static `pve_site_d` host block. |
| `docs/multi-site-repo-plan.md` | Update discovery table, layout and checklist. |

Mesh grant example (repeat both directions for every existing site):

```json
{
  "src": ["10.0.0.0/24"],
  "dst": ["10.0.4.0/24"],
  "ip": ["tcp:22", "tcp:8006", "tcp:8007", "tcp:5432"]
},
{
  "src": ["10.0.4.0/24"],
  "dst": ["10.0.0.0/24"],
  "ip": ["tcp:22", "tcp:8006", "tcp:8007", "tcp:5432"]
}
```

### Deploy safety and CI behavior

1. Open a PR. `plan.yml` should run `plan_site_d` (and existing plans). Verify
   the Site D plan creates only the intended guest(s), and check whether the
   `germany1` root plan has unrelated drift before merging.
2. Apply the Headscale policy (or let the deploy Ansible run do it) and
   confirm it reloads. The role now notifies a `Reload Headscale policy`
   handler; after a manual playbook run or policy edit, verify on the
   Headscale VM:
   ```bash
   ssh root@10.0.0.84 'journalctl -u headscale --since "5 minutes ago" | grep -i "policy reload"'
   ```
   If missing, run `systemctl reload headscale` and confirm
   `Policy reload completed`.
3. Merge the PR. The deploy workflow runs:
   - Terraform per-site apply,
   - inventory job committing `ansible/inventory/site-d.yml` and `hosts.yml`
     (`Update Ansible inventory [skip ci]`),
   - Ansible (`ansible/scripts/run-site-parallel.sh`).
4. **CI change detection gotchas:**
   - A diff containing `terraform/**` plus any non-terraform file currently
     makes the main `terraform` job run too (and `find-affected-playbooks.py`
     treats `terraform/` and `ansible/inventory/` changes as `__FULL__`, so
     Ansible runs the whole fleet, ~6 minutes). Expect this on a site bring-up.
   - Resolve unrelated `germany1` Terraform drift separately if possible so a
     node bring-up does not also restart critical VMs.
   - Touching `ansible/inventory/**` also triggers a full Ansible fleet run.

### Verify the deployed proxy node

From a tailnet host/runner (or via `pve3` `pct exec <vmid>`):

```bash
# host / guest
ssh root@<tailnet-ip> 'pct status <vmid>; pct config <vmid> | grep -E "^(onboot|net0):"'
ssh root@<tailnet-ip> 'pct exec <vmid> -- systemctl is-active wg-quick@wg0 danted proxy-node-agent'
ssh root@<tailnet-ip> 'pct exec <vmid> -- wg show wg0'

# orchestrator (run inside LXC 282 on germany1, or with admin token)
# expect status=healthy, proxy_ok=true, tags include site-<letter>
curl -fsS http://10.0.0.80:8080/ready

# egress via the node's SOCKS listener (from a host with route to 10.10.0.0/24,
# e.g. germany1)
curl -fsS --proxy socks5h://10.10.0.<n>:1080 https://ipinfo.io/json
```

Only after egress is verified, set `proxy_node_egress_country` in
`ansible/inventory/host_vars/proxy-<letter>.yml` (e.g. `"AE"`), merge the
targeted change, and verify the orchestrator shows `country:<ISO>` in
`tags`.

## 6. Relocate the node to its site

The node keeps its tailnet IP, advertised guest subnet, route approval, PDM
remote and Terraform state when moved. Only the management/LAN network
changes.

Before moving:
1. Confirm standalone PVE, only expected guests, `onboot: 1` on guests, and
   host services enabled (`tailscaled`, `pve-guests`, `lxc`).
2. Confirm the proxy guest is idle in orchestrator if applicable; shutting
   it down marks it unhealthy until it returns.
3. Ensure `vmbr0 inet dhcp` in `/etc/network/interfaces` (see §2) and keep
   `/etc/network/interfaces.d/99-guest-bridge` untouched. Validate with
   `ifquery --list` / `ifquery vmbr0`.
4. Stop guests cleanly, then power off:

```bash
ssh root@<tailnet-ip>
pct shutdown <vmid> --timeout 120
systemctl poweroff
```

Wait for full power-off before unplugging. At the new site, plug in power and
network; DHCP will assign a new LAN IP (unknown ranges are fine). It should
reconnect to Headscale as its existing tailnet identity. Note the host SSH
firewall permits only the configured management CIDR(s) plus
`100.64.0.0/10`; if the new LAN is outside the old allow CIDR, manage via
`root@<tailnet-ip>`. `/etc/hosts` still has the old LAN IP; update it after
boot if needed (or point it at the tailnet IP).

Verify after power-on:

```bash
ping <tailnet-ip> / ssh root@<tailnet-ip> 'hostname; pveversion | head -1'
ssh root@<tailnet-ip> 'ip -brief addr; tailscale status; ip route | grep 10.0.<index>'
ssh root@<tailnet-ip> 'pct status <vmid>'
ssh root@<tailnet-ip> 'pct exec <vmid> -- systemctl is-active wg-quick@wg0 danted proxy-node-agent'
```

Then confirm Headscale route still Serving, PDM version reachable, and the
orchestrator reports the proxy healthy again. No Headscale/PDM/CI changes are
needed because they use the tailnet IP.

## 7. Troubleshooting / lessons from Site C

- **Ansible locale error:** `Ansible requires the locale encoding to be
  UTF-8; Detected None.` → run with `LC_ALL=C.UTF-8 LANG=C.UTF-8`.
- **`tailscale up` non-zero:** often the node is registered (`BackendState:
  Running` or `Starting`) while waiting for DERP; verify with `tailscale
  status --json` rather than treating the exit code alone as failure.
- **Route inaccessible from `germany1` host but works from runner:** inter-site
  grants match source `10.0.0.0/24`; `germany1` local traffic sources from
  `100.64.0.1`. Test from the runner LXC (`10.0.0.2`) or a guest in
  `10.0.0.0/24`.
- **Headscale policy edits do not take effect immediately:** Headscale needs
  SIGHUP (`systemctl reload headscale`). The role now notifies the reload
  handler; if applying manually, reload and verify the log line.
- **Stale runner SSH known_hosts:** reused tailnet IPs (`100.64.0.6` was
  previously used) cause `REMOTE HOST IDENTIFICATION HAS CHANGED` in CI.
  Clean `/root/.ssh/known_hosts` and `/home/runner/.ssh/known_hosts` in LXC
  200 and add the current host key; test strict SSH as `runner`.
- **Terraform stuck at `Still modifying... [id=..., 20m...]`:** check
  `pvesh get /nodes/germany1/tasks --output-format json` for a running
  `qmshutdown` task. `pbs-primary` (VM 286) ignored ACPI shutdown and blocked
  the provider. Its QEMU guest agent worked, so clean poweroff completed it:
  `qm guest exec 286 -- /usr/bin/systemctl poweroff` (verify with
  `qm agent 286 ping` first). Then the provider updated and restarted the VM.
- **Debian package pin 404:** `dante-server` is pinned to a Debian pool build
  because trixie removed it from main. Old builds get removed from the pool
  (b1 → 404; current b2 `dante-server_1.4.4+dfsg2-1+b2_amd64.deb`).
  If `proxy-nodes` fails with `curl: (22) ... 404`, check the pool directory,
  download the current `_amd64.deb`, inspect `dpkg-deb -f` deps/version,
  compute `sha256sum`, update
  `ansible/roles/proxy_node/defaults/main.yml` + README, merge, and redeploy.
  This is an Ansible-only change (no Terraform apply).
- **Proxy node egress country:** verify with the SOCKS listener
  (`socks5h://10.10.0.<n>:1080 https://ipinfo.io/json`) and set
  `proxy_node_egress_country` only after verification; keep `site-*` tags
  intact.
- **Secrets hygiene:** `answer.toml`, root password files, API token JSON and
  preauth keys are sensitive. Use mode `600`, never commit them, and never
  paste secret values into logs/docs.

## 8. Rollback / decommission

- **Tailnet:** `tailscale logout` on the node, or delete the node in
  Headscale/Headplane; expire unused preauth keys.
- **Route:** `tailscale set --advertise-routes=` (empty), or remove node in
  Headscale; approval disappears with the node.
- **PDM:** `proxmox-datacenter-manager-admin remote remove <node>` on the PDM
  VM (and remove the `pdm-svc@pve` user/token on the node).
- **Repo/CI:** remove the site jobs/secrets only after deleting/destroying
  Terraform-managed guests; clean up `ansible/inventory/site-<letter>.yml`
  and hosts entry; remove mesh grants for the retired subnet.
- **Network:** restore `/root/interfaces.static.*.bak` if a DHCP conversion
  must be undone, or `/etc/network/interfaces.d/99-guest-bridge` backup if the
  guest bridge was added; persist firewall restore via `/etc/iptables/rules.v4`.
