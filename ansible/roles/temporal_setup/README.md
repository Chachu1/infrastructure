# Temporal setup (ops-router)

Optional external setup role for the private Temporal stack on `ops-router`.
Not imported by `site.yml`; invoked by `playbooks/setup-ops-router.yml`.

Tasks:

- `postgres.yml` — runs on the Postgres LXC (`.20`): creates the `temporal`
  login role and two separate databases (`temporal`, `temporal_visibility`).
- `schema.yml` — runs on `ops-router`: uses the pinned `temporalio/admin-tools`
  image to initialize/update the Temporal schema in both databases.
- `namespace.yml` — waits for Temporal gRPC (`127.0.0.1:7233`) to report
  `SERVING` and registers the `ops-router` namespace.

Requires `TEMPORAL_POSTGRES_PASSWORD` in the environment when run.
