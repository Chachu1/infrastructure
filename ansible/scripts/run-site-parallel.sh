#!/usr/bin/env bash
# Run the same plays as ansible/playbooks/site.yml, but run independent
# per-host playbooks concurrently instead of serially.
# (CI `Deploy` workflow uses this instead of `ansible-playbook site.yml`.)
#
# Waves:
#   1. Proxmox host config + remote-site guest bridges (disjoint PVE hosts)
#   2. PVE tailnet clients (runs after wave 1 apt/bridge work)
#   3. Base user on all guests (optimised to skip apt when sudo exists)
#   4. Every per-host playbook in parallel (bounded by ANSIBLE_SITE_CONCURRENCY)
#   5. Log shipping on lxc_apps (after host apt/config work)
#
# Each playbook writes to its own log, so concurrent output stays readable and
# failed playbooks print their full log.
set -euo pipefail

ANSIBLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ANSIBLE_DIR"

CONCURRENCY="${ANSIBLE_SITE_CONCURRENCY:-8}"
LOG_DIR="${ANSIBLE_SITE_LOG_DIR:-/tmp/ansible-site-logs}"
rm -rf "$LOG_DIR"
mkdir -p "$LOG_DIR"
export LOG_DIR
export ANSIBLE_FORKS="${ANSIBLE_FORKS:-12}"

run_playbook() {
  local pb="$1"
  local name log rc
  name="$(basename "$pb" .yml)"
  log="${LOG_DIR}/${name}.log"
  echo ">>> START ${pb}"
  if ansible-playbook "$pb" >"$log" 2>&1; then
    echo "<<< PASS ${pb}"
    tail -n 4 "$log" | sed "s/^/    [${name}] /"
  else
    rc=$?
    echo "<<< FAIL ${pb} (exit ${rc})"
    sed "s/^/    [${name}] /" "$log"
    return "$rc"
  fi
}
export -f run_playbook

run_parallel() {
  local -a pbs=("$@")
  if [ "${#pbs[@]}" -eq 0 ]; then
    return 0
  fi
  printf '%s\n' "${pbs[@]}" \
    | xargs -P "$CONCURRENCY" -n 1 bash -c 'run_playbook "$1"' _
}

SERIAL_PLAYBOOKS='^(proxmox|proxmox-tailscale|guest-bridges|base|log-shipping)\.yml$'

echo "=== Wave 1/5: Proxmox host + guest bridges ==="
run_parallel \
  playbooks/hosts/proxmox.yml \
  playbooks/hosts/guest-bridges.yml

echo "=== Wave 2/5: PVE tailnet ==="
ansible-playbook playbooks/hosts/proxmox-tailscale.yml

echo "=== Wave 3/5: Base user on all guests ==="
ansible-playbook playbooks/hosts/base.yml

echo "=== Wave 4/5: Per-host playbooks (parallel=${CONCURRENCY}) ==="
mapfile -t host_playbooks < <(
  find playbooks/hosts -maxdepth 1 -name '*.yml' -printf '%f\n' \
    | sort \
    | grep -Ev "$SERIAL_PLAYBOOKS" \
    | sed 's#^#playbooks/hosts/#'
)
run_parallel "${host_playbooks[@]}"

echo "=== Wave 5/5: Log shipping ==="
ansible-playbook playbooks/hosts/log-shipping.yml

echo "All site playbooks completed."
