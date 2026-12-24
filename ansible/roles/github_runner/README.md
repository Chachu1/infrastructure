# github_runner role

Provisions the self-hosted GitHub Actions runner pool on the manually managed
`github-runner` LXC (VMID 200, `10.0.0.2`, 8 cores / 4096 MiB RAM / 1024 MiB
swap / 20 GiB disk).

- Installs/registers the additional proxmox slots `github-runner-2`,
  `github-runner-3`, and `github-runner-4` (each in its own
  `/home/runner/actions-runner-*` directory with its own `_work` and `_diag`).
- The pre-existing `github-runner` instance in
  `/home/runner/actions-runner` is verified and left untouched when already
  registered (the Ansible job itself runs on this LXC, so it must never
  restart its own runner).
- All four proxmox runners advertise `self-hosted`, `Linux`, `X64`, `proxmox`.
  The existing `catalogue-publisher` runner is a separate service and label,
  managed outside this role.
- Runner binaries are pinned to the release + SHA-256 in `defaults/main.yml`.
- Registration uses `INFRA_RUNNER_TOKEN` only while a runner's `.runner` file
  is absent. Generate a short-lived token with:
  `gh api -X POST repos/Chachu1/infrastructure/actions/runners/registration-token`
  and pass it in the environment; never log or commit it.

Applied by `ansible/playbooks/hosts/github-runner.yml`, imported by
`site.yml`. The inventory targets `github_runner` with
`ansible_connection: local` because this playbook runs inside the runner LXC;
the playbook asserts the local hostname is `github-runner`.
