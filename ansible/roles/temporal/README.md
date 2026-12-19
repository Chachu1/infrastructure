# Temporal stack (ops-router LXC)

Private Temporal server + UI backing the `services/ops-router` API/worker.
Runs on the same dedicated LXC as the app, with Postgres on the existing
database host (`10.0.0.20`) using two separate stores:

- `temporal` (main store)
- `temporal_visibility` (visibility store)

The compose stack publishes gRPC on `127.0.0.1:7233` and the UI on
`127.0.0.1:8233` by default, so neither is reachable from the public proxy or
the private LAN. Access the UI with an SSH tunnel when needed.

`site.yml` provisions Docker and starts the containers **only when**
`TEMPORAL_POSTGRES_PASSWORD` is configured; when it is empty the role warns and
skips, so first-time LXC bootstrap never blocks on Temporal/DB setup. The role
never creates databases or applies schema (`SKIP_DB_CREATE=true`,
`SKIP_SCHEMA_SETUP=true`).

Run the explicit optional setup playbook once the LXC exists (it includes this
role, so it also provisions Docker/compose if `site.yml` skipped it):

```bash
cd ansible
export TEMPORAL_POSTGRES_PASSWORD='...'
export OPS_ROUTER_PG_PASSWORD='...'
export OPS_ROUTER_PIPELINE_PG_PASSWORD='...'
ansible-playbook playbooks/setup-ops-router.yml
```

The setup playbook creates the Temporal Postgres role/databases, applies the
pinned Temporal schema via `temporalio/admin-tools`, registers the `ops-router`
namespace, and creates the least-privilege `ops_router` app/pipeline roles and
grants (after `sql/086_ops_router.sql` is applied). It is idempotent.
