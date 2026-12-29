#!/usr/bin/env python3
"""Report files shared by open PRs and Contabo's unpublished local main.

Salvaged from PR #672 (AUDIT-283133-IMPL) so PR-open and developer preflight
checks catch overlapping files before merge time.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
from pathlib import Path


def run(repo=None, *, contabo=None, out=print) -> int:
    repo = Path(repo or Path.cwd())
    owners: dict[str, set[str]] = {}

    def add(path: str, owner: str) -> None:
        owners.setdefault(path, set()).add(owner)

    try:
        result = subprocess.run(
            ["gh", "pr", "list", "--limit", "1000", "--json", "number,headRefName,files"],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )
        for pr in json.loads(result.stdout):
            for entry in pr["files"]:
                add(entry["path"], f"#{pr['number']}")
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        out("kit_overlap: could not read open PRs")

    if contabo is None:
        contabo = os.environ.get("ORG_HOST", socket.gethostname()).lower().startswith("contabo")
    if contabo:
        try:
            result = subprocess.run(
                ["git", "log", "-m", "--no-renames", "--format=", "--name-only", "-z", "origin/main..main"],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            )
            for path in result.stdout.split("\0"):
                cleaned = path.strip("\n")
                if cleaned:
                    add(cleaned, "contabo-local")
        except (OSError, subprocess.CalledProcessError):
            out("kit_overlap: could not read local main")

    for path in sorted(owners, key=lambda p: (not p.startswith(".claude/skills/"), p)):
        if len(owners[path]) >= 2:
            out(f"{path} | {', '.join(sorted(owners[path]))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
