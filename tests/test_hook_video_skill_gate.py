"""Unit tests for scripts/hook-video-skill-gate.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "scripts" / "hook-video-skill-gate.py"


def _run(event: dict, home: Path, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env.pop("VIDEO_GATE", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(event),
        capture_output=True, text=True, env=env,
    )


def test_blocks_render_before_reading_golden_card(tmp_path: Path):
    ev = {"session_id": "s1", "tool_name": "Bash", "tool_input": {"command": "python3 tools/mypasakon_engine.py --spec ep.json --out o.mp4"}}
    r = _run(ev, tmp_path)
    assert r.returncode == 2
    assert "GOLDEN_CARD.md" in r.stderr


def test_allows_doctor_and_preflight_without_arming(tmp_path: Path):
    for cmd in ("python3 tools/video_env_doctor.py --json", "python3 tools/video_preflight.py --spec ep.json"):
        ev = {"session_id": "s2", "tool_name": "Bash", "tool_input": {"command": cmd}}
        assert _run(ev, tmp_path).returncode == 0


def test_read_golden_card_arms_gate_for_12h(tmp_path: Path):
    arm = {"session_id": "s3", "tool_name": "Read", "tool_input": {"file_path": "/repo/config/channels/mypasakon/GOLDEN_CARD.md"}}
    assert _run(arm, tmp_path).returncode == 0
    render = {"session_id": "s3", "tool_name": "Bash", "tool_input": {"command": "python3 tools/mypasakon_engine.py --spec ep.json --out o.mp4"}}
    assert _run(render, tmp_path).returncode == 0
    # Other channel (BL) stays unarmed until its own card is read
    bl_render = {"session_id": "s3", "tool_name": "Bash", "tool_input": {"command": "python3 tools/bl_compose.py --beats b.json"}}
    assert _run(bl_render, tmp_path).returncode == 2


def test_escape_hatch_video_gate_off(tmp_path: Path):
    ev = {"session_id": "s4", "tool_name": "Bash", "tool_input": {"command": "python3 tools/bl_compose.py --beats b.json"}}
    assert _run(ev, tmp_path, extra_env={"VIDEO_GATE": "off"}).returncode == 0
