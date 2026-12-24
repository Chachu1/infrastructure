#!/usr/bin/env bash
# Atomically install a GitHub Actions secret into the runner's SSH directory.
#
# Multiple runner processes share /home/runner on the github-runner LXC, and
# concurrent jobs all write the same SSH key paths. Truncating those paths in
# place can make a parallel job read an empty/partial key. Writing a temp file
# in the same directory and renaming it into place is atomic, so readers only
# ever see a complete key.
#
# Usage: install-runner-ssh-key.sh <destination> <env-var-name> [mode]
set -euo pipefail

dest="${1:?destination path required}"
var="${2:?environment variable name required}"
mode="${3:-600}"

value="${!var:-}"
if [ -z "$value" ]; then
  echo "install-runner-ssh-key: $var is empty; refusing to write $dest" >&2
  exit 1
fi

dir="$(dirname "$dest")"
mkdir -p "$dir"
chmod 700 "$dir"

tmp="$(mktemp "$dir/.$(basename "$dest").XXXXXX")"
trap 'rm -f "$tmp"' EXIT
printf '%s\n' "$value" > "$tmp"
chmod "$mode" "$tmp"
mv -f "$tmp" "$dest"
trap - EXIT
