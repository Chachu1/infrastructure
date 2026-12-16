#!/usr/bin/env python3
"""Render a site Terraform proxy_nodes JSON output into an Ansible fragment."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml


def render(proxy_nodes: dict[str, dict[str, str]]) -> dict:
    hosts: dict[str, dict[str, str]] = {}
    for name in sorted(proxy_nodes):
        node = proxy_nodes[name]
        hosts[name] = {
            "ansible_host": node["ansible_host"],
            "ansible_user": node.get("ansible_user", "root"),
        }
    return {"proxy_nodes": {"hosts": hosts}}


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(
            f"usage: {argv[0]} INPUT_JSON OUTPUT_YML",
            file=sys.stderr,
        )
        return 2
    input_path = Path(argv[1])
    output_path = Path(argv[2])
    proxy_nodes = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(proxy_nodes, dict):
        raise SystemExit("proxy_nodes output must be a JSON object")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        yaml.safe_dump(render(proxy_nodes), sort_keys=True),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
