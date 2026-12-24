#!/usr/bin/env python3
"""Map changed repo paths to host playbooks affected in ansible/playbooks/site.yml.

Reads a newline-separated `git diff --name-only` file and prints affected
playbook paths (relative to the ansible dir), one per line. Prints nothing when
only files outside site.yml's scope changed. Exits with `__FULL__` when the
change cannot be safely narrowed.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ANSIBLE_DIR = Path(__file__).resolve().parent.parent
PLAYBOOK_DIR = ANSIBLE_DIR / "playbooks" / "hosts"
ROLES_DIR = ANSIBLE_DIR / "roles"


def role_refs(obj) -> set[str]:
    refs: set[str] = set()
    if isinstance(obj, dict):
        roles = obj.get("roles")
        if isinstance(roles, list):
            for entry in roles:
                if isinstance(entry, str):
                    refs.add(entry)
                elif isinstance(entry, dict):
                    if isinstance(entry.get("role"), str):
                        refs.add(entry["role"])
                    elif isinstance(entry.get("name"), str):
                        refs.add(entry["name"])
        for key in ("include_role", "import_role"):
            val = obj.get(key)
            if isinstance(val, str):
                refs.add(val)
            elif isinstance(val, dict) and isinstance(val.get("name"), str):
                refs.add(val["name"])
        for val in obj.values():
            refs |= role_refs(val)
    elif isinstance(obj, list):
        for val in obj:
            refs |= role_refs(val)
    return refs


def load_doc(path: Path):
    try:
        return list(yaml.safe_load_all(path.read_text()))
    except Exception:
        return []


def collect_role_deps() -> dict[str, set[str]]:
    deps: dict[str, set[str]] = {}
    for role_dir in ROLES_DIR.iterdir():
        if not role_dir.is_dir():
            continue
        refs: set[str] = set()
        for path in role_dir.rglob("*.yml"):
            for doc in load_doc(path):
                refs |= role_refs(doc)
        refs.discard(role_dir.name)
        deps[role_dir.name] = refs
    return deps


def collect_playbook_roles() -> dict[str, set[str]]:
    mapping: dict[str, set[str]] = {}
    for path in sorted(PLAYBOOK_DIR.glob("*.yml")):
        refs: set[str] = set()
        for doc in load_doc(path):
            refs |= role_refs(doc)
        mapping[path.name] = refs
    return mapping


def main() -> int:
    if len(sys.argv) != 2:
        return 0
    raw = Path(sys.argv[1]).read_text().splitlines()
    changed = [line.strip() for line in raw if line.strip()]
    if not changed:
        print("__FULL__")
        return 0

    playbooks = collect_playbook_roles()
    affected_pb: set[str] = set()
    changed_roles: set[str] = set()
    full = False

    for path in changed:
        if path.startswith("terraform/"):
            full = True
            break
        if path.startswith("configs/"):
            full = True
            break
        if not path.startswith("ansible/"):
            # Workflow/docs changes don't need a site run.
            continue
        if path.endswith(".md"):
            continue
        rel = path[len("ansible/") :]
        if rel in ("ansible.cfg", "playbooks/site.yml") or rel.startswith("inventory/"):
            full = True
            break
        if rel.startswith("playbooks/hosts/"):
            name = Path(rel).name
            if name in playbooks:
                affected_pb.add(name)
            else:
                full = True
            continue
        if rel.startswith("playbooks/deploy/vars/"):
            name = Path(rel).stem + ".yml"
            if name in playbooks:
                affected_pb.add(name)
            continue
        if rel.startswith("playbooks/") or rel.startswith("scripts/"):
            # Other playbooks (deploy/maintenance/setup-*) are not part of
            # site.yml; script behavior changes are covered by full review.
            if rel.startswith("scripts/"):
                full = True
                break
            continue
        m = re.match(r"roles/([^/]+)/", rel)
        if m:
            role = m.group(1)
            if (ROLES_DIR / role).is_dir():
                changed_roles.add(role)
            else:
                full = True
                break
            continue
        # Unknown ansible path: fall back to a full run.
        full = True
        break

    if full:
        print("__FULL__")
        return 0

    if changed_roles:
        deps = collect_role_deps()
        affected_roles = set(changed_roles)
        changed_any = True
        while changed_any:
            changed_any = False
            for role, refs in deps.items():
                if role not in affected_roles and refs & affected_roles:
                    affected_roles.add(role)
                    changed_any = True
        for pb, refs in playbooks.items():
            if refs & affected_roles:
                affected_pb.add(pb)

    for pb in sorted(affected_pb):
        print(f"playbooks/hosts/{pb}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
