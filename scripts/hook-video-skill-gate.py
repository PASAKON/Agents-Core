#!/usr/bin/env python3
"""PreToolUse hook — require reading the channel's GOLDEN_CARD.md / BRAND_LOCK.json before rendering.

Mirrors scripts/hook-gdrive-skill-gate.py (same ~/.gateguard/ marker + 12h TTL + exit 2 block).
Works identically across Claude Code, AGY Paseo (hook-agy-guard-bridge.py), Codex Paseo
(hook-codex-guard-bridge.py), and AGY Desktop App (.agents/hooks.json) once wired by CTO.

Escape hatch for genuine repair only: VIDEO_GATE=off.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

ARMED_FOR_S = 12 * 3600

CHANNEL_RULES = {
    "mypasakon": {
        "arm_tokens": (
            "config/channels/mypasakon/GOLDEN_CARD.md",
            "config/channels/mypasakon/BRAND_LOCK.json",
        ),
        "cmd_re": re.compile(
            r"mypasakon_engine\.py|MYPASAKON.*(?:render|build|gen)\.py|bitunix.*(?:render|build)\.py|fxtm.*(?:render|build)\.py",
            re.IGNORECASE,
        ),
        "label": "config/channels/mypasakon/GOLDEN_CARD.md and BRAND_LOCK.json",
    },
    "black_liquidity": {
        "arm_tokens": (
            "config/channels/black_liquidity/GOLDEN_CARD.md",
            "config/channels/black_liquidity/BRAND_LOCK.json",
        ),
        "cmd_re": re.compile(
            r"bl_compose\.py|bl_merge\.py|render_ep\d+\.py|build_cut\.py",
            re.IGNORECASE,
        ),
        "label": "config/channels/black_liquidity/GOLDEN_CARD.md and BRAND_LOCK.json",
    },
}


def _marker_path(channel: str, sid: str) -> Path:
    safe_sid = re.sub(r"[^A-Za-z0-9_.-]", "_", sid)[:64] or "nosession"
    return Path.home() / ".gateguard" / f"video-skill-{channel}-{safe_sid}.ok"


def _is_armed(marker: Path) -> bool:
    if not marker.exists():
        return False
    try:
        return (time.time() - float(marker.read_text(encoding="utf-8").strip() or 0)) < ARMED_FOR_S
    except ValueError:
        return False


def main() -> int:
    try:
        ev = json.load(sys.stdin)
    except Exception:
        return 0
    if os.environ.get("VIDEO_GATE", "").strip().lower() == "off":
        return 0

    sid = str(ev.get("session_id") or "nosession")
    tool = str(ev.get("tool_name") or "")
    inp = ev.get("tool_input") or {}
    cmd = str(inp.get("command") or "")
    fp = str(inp.get("file_path") or "")

    # Arm when reading the channel's GOLDEN_CARD.md or BRAND_LOCK.json
    if tool in ("Read", "Bash"):
        hay = fp if tool == "Read" else cmd
        for ch, cfg in CHANNEL_RULES.items():
            if any(tok in hay for tok in cfg["arm_tokens"]):
                m = _marker_path(ch, sid)
                m.parent.mkdir(parents=True, exist_ok=True)
                m.write_text(str(time.time()), encoding="utf-8")
                return 0

    if tool != "Bash" or not cmd:
        return 0
    # Never block read-only --help / doctor / preflight checks
    if re.search(r"video_env_doctor\.py|video_preflight\.py|--help\b|-h\b", cmd):
        return 0

    for ch, cfg in CHANNEL_RULES.items():
        if cfg["cmd_re"].search(cmd):
            if not _is_armed(_marker_path(ch, sid)):
                sys.stderr.write(
                    f"BLOCKED — Video Consistency Gate ({ch}): read {cfg['label']} "
                    f"before running a render/build script in this session.\n\n"
                    f"Open both files first (Read), verify the channel's locked colors/fonts/HUD/RedZone, "
                    f"then retry this exact command.\n"
                )
                return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
