#!/usr/bin/env python3
"""Off-by-default PreToolUse hook blocking direct runs of undeclared one-off paid scripts.

Inactive unless ORG_SPEND_GATE_ON=1. Reads banned script paths from
config/spend-retirable-scripts.txt (seeded from docs/plans/cto-28-paid-files-audit-2026-12-26.md §1.4)
and points callers to declared spend pipes in config/spend-tools.txt.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RETIRABLE_FILE = ROOT / "config" / "spend-retirable-scripts.txt"
ALLOWED_TOOLS = frozenset({"Bash", "run_command", "shell", "local_shell", "exec_command"})


def load_retirable_scripts(path: Path | None = None) -> tuple[str, ...]:
    src = RETIRABLE_FILE if path is None else path
    try:
        lines = src.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    return tuple(ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#"))


def _command_text(payload: dict) -> str:
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    for src in (ti, args):
        for key in ("command", "CommandLine", "cmd"):
            val = src.get(key)
            if isinstance(val, str):
                return val
            if isinstance(val, list) and all(isinstance(x, str) for x in val):
                return " ".join(val)
    return ""


def _tool_name(payload: dict) -> str:
    call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    return str(call.get("name") or payload.get("tool_name") or "").strip()


def decide(payload: dict, environ: dict | None = None, *, retirable_path: Path | None = None) -> tuple[int, str]:
    env = os.environ if environ is None else environ
    if env.get("ORG_SPEND_GATE_ON") != "1":
        return 0, ""
    if _tool_name(payload) not in ALLOWED_TOOLS:
        return 0, ""
    cmd = _command_text(payload)
    if not cmd:
        return 0, ""
    for rel in load_retirable_scripts(retirable_path):
        pat = re.compile(r"(?:^|[\s/'\"])" + re.escape(rel) + r"(?:$|[\s'\"])")
        if pat.search(cmd):
            return 2, (
                f"spend-tools-gate: blocked undeclared one-off paid script {rel!r}. "
                "Use a declared capped pipe listed in config/spend-tools.txt instead."
            )
    return 0, ""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return 0
    except ValueError:
        return 0
    code, msg = decide(payload)
    if code == 2:
        print(msg, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
