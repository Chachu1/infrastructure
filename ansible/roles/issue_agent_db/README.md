# Issue-agent DB role

Read-only Postgres access for the dedicated `issue-agent` GitHub Actions runner.

Provisioned by `ansible/playbooks/setup-issue-agent.yml` on the `postgres`
host (`10.0.0.20`, database `postgres`) via
`ansible/roles/issue_agent_db/tasks/postgres.yml`.

## Role

`issue_agent_ro` — dedicated login role, password from
`ISSUE_AGENT_PG_PASSWORD`:

- `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`
- `default_transaction_read_only=on`
- `search_path=public, ops_router, pg_catalog`
- `CONNECT` on database `postgres` only
- `USAGE` (no `CREATE`) on schemas `public` and `ops_router`
- `SELECT` on all existing tables in `public` and `ops_router`
- `ALTER DEFAULT PRIVILEGES ... GRANT SELECT ON TABLES` for future tables in
  both schemas created by `pricetracker` (the Price_Tracker migration/table
  owner) or `postgres`
- no `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE`, no sequence usage, no schema
  `CREATE`, no database `CREATE`/`TEMP`

The role password is set/reconciled on every setup run. The shared admin
`PG_DSN` is never delivered to the runner; GitHub provides the job only the
scoped `ISSUE_AGENT_PG_DSN` secret.
