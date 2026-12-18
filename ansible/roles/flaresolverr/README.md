# flaresolverr

Provisions the pinned, private shared FlareSolverr instance on LXC
`flaresolverr` (`10.0.0.81`, VMID 283).

- Source of truth for the LXC/DNS: `terraform/locals.tf` (`flaresolverr`).
- Version is pinned to `flaresolverr_version` (default `3.5.2`), native
  systemd with Debian `chromium`/`chromium-driver` + Xvfb (no Docker).
- Binds only to the private LXC address `10.0.0.81:8191`; there is no public
  domain or port. App LXCs reach it over the `10.0.0.0/24` bridge.
- Consumers: `local-scraper`, `enrichment-worker`, and all
  `carrefour-scraper` units (`carrefour-scraper`, `carrefour-scraper-2`,
  `carrefour-pdp`) via `FLARESOLVERR_URL=http://10.0.0.81:8191`.
- `pvl-verifier` keeps its own local solver on `127.0.0.1:8191`
  (`PVL_FLARESOLVERR_URL`) and is intentionally not pointed here.

The legacy Docker-host FlareSolverr (`192.168.1.207:8191`, see
`configs/flaresolverr/`) is retained as a rollback/fallback endpoint.

Version `3.5.2` was tested with a controlled SOCKS fixture: `socks5://` routes
the actual request through the proxy, while `socks5h://` returns `status=ok`
without proxying. Keep solver/browser proxy URLs as `socks5://`; a live egress
canary is still required before enabling lease mode.

## Commands

```bash
ansible-playbook --syntax-check playbooks/hosts/flaresolverr.yml
ansible-playbook playbooks/hosts/flaresolverr.yml
```

Verify from an app LXC or the runner:

```bash
curl -fsS http://10.0.0.81:8191/health
ss -ltnp | grep ':8191'   # must be bound to 10.0.0.81, not 0.0.0.0
```
