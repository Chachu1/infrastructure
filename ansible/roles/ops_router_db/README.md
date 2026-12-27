# Ops router DB roles/grants

Least-privilege Postgres setup for `ops-router` on `10.0.0.20`, run by
`playbooks/setup-ops-router.yml` after `Price_Tracker/sql/086_ops_router.sql`
has created schema `ops_router` in the application database (`postgres`).

- `ops_router_app` (`OPS_ROUTER_PG_PASSWORD`):
  - `USAGE` on schema `ops_router`, `search_path=ops_router, pg_catalog`
  - `SELECT, INSERT, UPDATE` on `ops_router.ops_incidents` (no DELETE/TRUNCATE)
  - `SELECT, INSERT` on `ops_router.ops_router_events`
  - `SELECT, INSERT` on `ops_router.ops_router_audit` (append-only; UPDATE/DELETE/TRUNCATE revoked)
  - `USAGE, SELECT` on `ops_router.ops_router_audit_id_seq`
  - no pipeline table grants
- `ops_router_pipeline_ro` (`OPS_ROUTER_PIPELINE_PG_PASSWORD`):
  - `default_transaction_read_only=on`
  - `USAGE` on `public`, `SELECT` on `public.pipeline_runs`,
    `public.pipeline_tasks`, `public.scrape_job_catalog`,
    `public.price_verification_jobs`, `public.price_proof_jobs`,
    `public.products`, `public.match_materialize_conflicts`,
    `public.match_review_queue`, `public.product_groups`,
    `public.product_group_members`
  - no access to schema `ops_router`

Ansible forms runtime DSNs from these passwords:
`OPS_ROUTER_PG_DSN` and `OPS_ROUTER_PIPELINE_PG_DSN`. The shared admin
`PG_DSN` is not delivered to the service.
