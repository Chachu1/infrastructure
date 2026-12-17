# FlareSolverr local fixture

This Compose file runs the pinned FlareSolverr image for local testing. It
binds to `127.0.0.1:8191`.

```bash
docker compose up -d
curl -fsS http://127.0.0.1:8191/health
```

Production uses the private shared LXC at `10.0.0.81:8191` for
`local-scraper` and `enrichment-worker`, and PVL keeps its own loopback solver.
Provision the shared service through Ansible and follow
[the consumer cutover guide](../../docs/scrape-attempt-rollout.md).
The old tunnel from Germany to the home Docker host was retired.
