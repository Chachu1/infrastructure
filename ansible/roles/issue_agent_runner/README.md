# Issue-agent runner role

Provisions the dedicated internal self-hosted GitHub Actions runner for the
generic Price_Tracker issue agent on the `issue-agent` LXC (`10.0.0.89`,
VMID 289). Applied by `ansible/playbooks/hosts/issue-agent.yml` (imported by
`site.yml`).

- OS user: `issueagent` (dedicated system user, no `sudo`/`admin`/`wheel`/
  `docker` groups, no sudoers drop-in, no SSH keys/authorized keys).
- Toolchain: `git`, `curl`, `jq`, `gh`, Python 3 + venv/build tools,
  `postgresql-client`, Node.js 20 + npm (NodeSource), pinned `uv` `0.14.0`,
  pinned OpenCode CLI `@opencode/cli@2.5.1`.
- Runner: GitHub Actions runner `2.319.1` (SHA-256 verified) installed in
  `/home/issueagent/actions-runner`, registered once to
  `https://github.com/Chachu1/Price_Tracker` as `price-tracker-issue-agent`
  with the custom label `issue-agent` (runner auto-adds `self-hosted`, `Linux`,
  `X64` for the working selector `self-hosted, Linux, X64, issue-agent`).
- Registration uses one-time `GITHUB_RUNNER_TOKEN` from the environment only
  while `/home/issueagent/actions-runner/.runner` is absent; re-runs skip
  registration and do not need the token. The token is never logged.
- Systemd service:
  `actions.runner.Chachu1-Price_Tracker.price-tracker-issue-agent.service`
  running as `issueagent` (verified `User=issueagent`, active/enabled).
- The role creates an empty `_work` workspace and verifies no SSH keys exist in
  the runner user's home. Production credentials (model API key, scoped
  Postgres/Graylog credentials) are supplied per GitHub Actions job, never
  stored on the LXC.

See `docs/issue-agent-rollout.md` for secrets, setup order and verification.
