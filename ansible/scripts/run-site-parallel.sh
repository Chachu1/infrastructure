#!/usr/bin/env bash
# Run ansible/playbooks/site.yml either targeted (changed paths only) or full,
# running independent per-host playbooks concurrently instead of serially.
#
# Usage:
#   scripts/run-site-parallel.sh [changed-files-list]
#   - no argument: full fleet run (same plays as site.yml)
#   - argument: git diff --name-only output; runs only affected playbooks
#     (prints __FULL__ fallback for unrecognised changes)
#
# Waves (only selected playbooks are run in targeted mode):
#   1. Proxmox host + guest bridges + base user (disjoint PVE/guest targets)
#   2. Remaining guest playbooks + PVE tailnet (bounded worker pool)
#   3. Log shipping on lxc_apps (after guest apt/config work)
set -euo pipefail

ANSIBLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ANSIBLE_DIR"

CONCURRENCY="${ANSIBLE_SITE_CONCURRENCY:-8}"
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
# checks, temporal/ops-router, browser workers) off the critical path tail.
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

sort_parallel_playbooks() {
  local -a names=("$@")
  local name prio skip
  for name in "${PRIORITY_PLAYBOOKS[@]}"; do
    for prio in "${names[@]}"; do
      if [ "$name" = "$prio" ]; then
        echo "playbooks/hosts/${name}.yml"
        break
      fi
    done
  done
  for name in "${names[@]}"; do
    skip=0
    for prio in "${PRIORITY_PLAYBOOKS[@]}"; do
      [ "$name" = "$prio" ] && skip=1 && break
    done
    if [ "$skip" -eq 0 ]; then
      echo "playbooks/hosts/${name}.yml"
    fi
  done
}

run_selected() {
  local -a wave1=() wave2_names=() wave2=()
  local pb name
  for pb in "$@"; do
    name="$(basename "$pb" .yml)"
    case "$name" in
      proxmox|guest-bridges|base) wave1+=("$pb") ;;
      proxmox-tailscale) wave2_names+=("$name") ;;
      log-shipping) : ;;
      *) wave2_names+=("$name") ;;
    esac
  done
  mapfile -t wave2 < <(sort_parallel_playbooks "${wave2_names[@]}")

  echo "=== Wave 1/3: PVE host, guest bridges, base user ==="
  run_parallel "${wave1[@]}"
  echo "=== Wave 2/3: Remaining host playbooks (parallel=${CONCURRENCY}) ==="
  run_parallel "${wave2[@]}"
  if printf '%s\n' "$@" | grep -qx 'playbooks/hosts/log-shipping.yml'; then
    echo "=== Wave 3/3: Log shipping ==="
    run_playbook playbooks/hosts/log-shipping.yml
  fi
}

if [ "${1:-}" = "__FULL__" ]; then
  ALL=1
elif [ -n "${1:-}" ] && [ -f "${1}" ]; then
  mapfile -t targets < <(python3 scripts/find-affected-playbooks.py "$1")
  if [ "${#targets[@]}" -eq 0 ]; then
    echo "No site.yml playbooks affected by the changed files."
    exit 0
  fi
  if [ "${targets[0]}" = "__FULL__" ]; then
    ALL=1
  else
    ALL=0
  fi
else
  ALL=1
fi

if [ "$ALL" -eq 1 ]; then
  mapfile -t targets < <(
    find playbooks/hosts -maxdepth 1 -name '*.yml' -printf 'playbooks/hosts/%f\n' \
      | sort
  )
fi

echo "Running ${#targets[@]} playbook(s) (concurrency=${CONCURRENCY}, forks=${ANSIBLE_FORKS})"
run_selected "${targets[@]}"
echo "All selected playbooks completed."
