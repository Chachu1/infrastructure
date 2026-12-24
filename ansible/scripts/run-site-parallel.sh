#!/usr/bin/env bash
# Run the same plays as ansible/playbooks/site.yml, but run independent
# per-host playbooks concurrently instead of serially.
# (CI `Deploy` workflow uses this instead of `ansible-playbook site.yml`.)
#
# Waves:
#   1. Disjoint PVE host config + guest bridges + base user on all guests
#   2. Every remaining per-host playbook in parallel (bounded by
#      ANSIBLE_SITE_CONCURRENCY); PVE tailnet clients run here too because
#      they only target the PVE hosts, not the guests.
#   3. Log shipping on lxc_apps (after guest apt/config work).
#
# Each playbook writes to its own log, so concurrent output stays readable and
# failed playbooks print their full log.
set -euo pipefail

ANSIBLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ANSIBLE_DIR"

CONCURRENCY="${ANSIBLE_SITE_CONCURRENCY:-16}"
LOG_DIR="${ANSIBLE_SITE_LOG_DIR:-/tmp/ansible-site-logs}"
rm -rf "$LOG_DIR"
mkdir -p "$LOG_DIR"
export LOG_DIR
export ANSIBLE_FORKS="${ANSIBLE_FORKS:-24}"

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

# Longest-first ordering keeps the ~1-minute playbooks (proxy-nodes/health
# checks, temporal/ops-router, browser workers) from starting at the end of
# the wave and extending the critical path.
PRIORITY_PLAYBOOKS=(
  proxy-nodes
  tailoring-erp
  ops-router
  issue-agent
  pvl-verifier
  postgres
  headscale-ui
  carrefour-scraper
  pbs-primary
  gateway
  pdm
)

echo "=== Wave 1/3: PVE host, guest bridges, base user ==="
run_parallel \
  playbooks/hosts/proxmox.yml \
  playbooks/hosts/guest-bridges.yml \
  playbooks/hosts/base.yml

echo "=== Wave 2/3: Remaining host playbooks + PVE tailnet (parallel=${CONCURRENCY}) ==="
mapfile -t all_playbooks < <(
  find playbooks/hosts -maxdepth 1 -name '*.yml' -printf '%f\n' \
    | sed 's/\.yml$//' \
    | sort \
    | grep -Ev '^(proxmox|proxmox-tailscale|guest-bridges|base|log-shipping)$'
)
ordered=()
for name in "${PRIORITY_PLAYBOOKS[@]}"; do
  if printf '%s\n' "${all_playbooks[@]}" | grep -qx "$name"; then
    ordered+=("playbooks/hosts/${name}.yml")
  fi
done
for name in "${all_playbooks[@]}"; do
  skip=0
  for prio in "${PRIORITY_PLAYBOOKS[@]}"; do
    [ "$name" = "$prio" ] && { skip=1; break; }
  done
  [ "$skip" -eq 0 ] && ordered+=("playbooks/hosts/${name}.yml")
done
# PVE tailnet targets only the hypervisors; disjoint from guest playbooks.
ordered+=("playbooks/hosts/proxmox-tailscale.yml")
run_parallel "${ordered[@]}"

echo "=== Wave 3/3: Log shipping ==="
ansible-playbook playbooks/hosts/log-shipping.yml

echo "All site playbooks completed."
