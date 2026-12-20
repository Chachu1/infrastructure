# Issue-agent Graylog role

Dedicated read-only Graylog user for the generic Price_Tracker issue agent.

Provisioned by `ansible/playbooks/setup-issue-agent.yml` on the Graylog LXC
(`graylog`, `10.0.0.72`, VMID 280) via
`ansible/roles/issue_agent_graylog/files/ensure_graylog_reader.py`.

- User: `GRAYLOG_READ_USER` (default `issue-agent-reader`)
- Password: `GRAYLOG_READ_PASSWORD` (min 16 chars; same value is configured as
  the Price_Tracker `GRAYLOG_READ_TOKEN` secret and used as the HTTP Basic
  auth password)
- Role: built-in `Reader`, plus the minimum read-only additions
  `searches:relative`, `searches:absolute`, `searches:keyword`, and
  `streams:read`, with `view` on the Default Stream so searches can see
  messages. Permissions are read-only:
  `messages:read`, `messages:analyze`, `fieldnames:read`, `inputs:read`,
  `messagecount:read`, `system:read`, `metrics:read`, etc. No `users:*`,
  `roles:*`, pipeline/input/dashboard/event-definition writes.
- Account must be enabled and a regular local user (not Admin, not an
  external/LDAP account).
- Provisioning script reads the Graylog admin password locally from
  root-only `/opt/graylog/.secrets` (never printed, never copied off the
  Graylog LXC, never delivered to the runner).

Idempotency: the script checks roles/permissions/account status, verifies the
read-only password by authenticating, and only updates/rotates when needed. It
verifies `/api/system` + `/api/search/universal/relative` return 200 and
`/api/roles` returns 403 for the reader.

Manual fallback: in the Graylog UI (`https://graylog.mhlab.me`, admin login)
open System → Users and Teams, create/edit local user `issue-agent-reader`,
give it ONLY the built-in `Reader` role and enable it. Set the same password as
`GRAYLOG_READ_PASSWORD`. Do not use admin credentials on the runner.
