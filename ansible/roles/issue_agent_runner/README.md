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
- Runners: GitHub Actions runner `2.339.1` (SHA-256 verified) installed in
  three separate directories, each registered once to
  `https://github.com/Chachu1/Price_Tracker` (runners auto-add `self-hosted`,
  `Linux`, `X64`):
  - `price-tracker-issue-agent` → `/home/issueagent/actions-runner`, custom
    label `issue-agent`
  - `price-tracker-issue-agent-2` → `/home/issueagent/actions-runner-2`,
    custom label `issue-agent`
  - `price-tracker-issue-verify` → `/home/issueagent/actions-runner-verify`,
    custom label `issue-verify`
- Registration uses one-time `GITHUB_RUNNER_TOKEN` from the environment only
  while a runner's `.runner` file is absent; re-runs skip registered runners and
  do not need the token. The token is never logged.
- Systemd services:
  - `actions.runner.Chachu1-Price_Tracker.price-tracker-issue-agent.service`
  - `actions.runner.Chachu1-Price_Tracker.price-tracker-issue-agent-2.service`
  - `actions.runner.Chachu1-Price_Tracker.price-tracker-issue-verify.service`
  each running as `issueagent` (verified `User=issueagent`, active/enabled).
- The role creates an empty `_work` workspace per runner and verifies no SSH
  keys exist in the runner user's home. Production credentials (model API key,
  scoped Postgres/Graylog credentials) are supplied per GitHub Actions job,
  never stored on the LXC.

See `docs/issue-agent-rollout.md` for secrets, setup order and verification.
