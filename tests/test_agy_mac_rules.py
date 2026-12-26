"""What a Gemini (AGY) Editor room on the Mac may run unasked (CEO, card Q-20261225-0849-9e44)."""
from __future__ import annotations

import json
import re

import pytest

from tools import agy_contabo_rules as rules

MAC_ROOT = rules.MAC_ROOT
MAC_WORK = rules.MAC_WORK
MAC_ASSETS = rules.MAC_ASSETS
CONFIG = rules.REPO / "config"
O = "bash scripts/hub/org-python.sh"


def allowed_mac(cmd: str) -> bool:
    """Match against the generated Mac allow regex and ensure no Mac deny regex matches."""
    if re.fullmatch(rules.MAC_RULE, cmd) is None:
        return False
    for d in rules.MAC_EXTRA_DENY:
        if d.startswith("command(regex:") and d.endswith(")"):
            pat = d[len("command(regex:"):-1]
            if re.fullmatch(pat, cmd) is not None:
                return False
    return True


@pytest.mark.parametrize("cmd", [
    # Routine commands (Mac paths and branches)
    f"cd {MAC_WORK}/ep12 && ls -la",
    f"cd {MAC_WORK}/ep12/audio && pwd",
    f"git fetch -q origin && git worktree add -q --no-checkout -b ph/ep12 worktrees/ep12 origin/main",
    "git -C worktrees/ep12 push -q -u origin kit/mac/fix-cut",
    'gh pr create --base main --head agent/ep12 --title "feat: cut" --body-file worktrees/ep12/PR.md',
    f"{O} -m tools.letters list",
    f"{O} -m tools.letters read 123",
    f"{O} -m tools.session_charter get",
    f'{O} -m tools.session_charter set "Edit EP12"',
    f"{O} tools/portfolio.py show blackliquidity",
    f"{O} tools/ask_run.py wait Q-20261225-0849-9e44",
    f"{O} -m tools.send_to_cxo --kind report --subject 'EP12' cmo 'done'",
    # ffprobe & ffmpeg
    f"ffprobe -v error -show_format -show_streams {MAC_WORK}/ep12/in.mp4",
    f"ffprobe -show_entries format=duration -of json {MAC_ASSETS}/sfx/whoosh.wav",
    f"ffmpeg -y -i {MAC_WORK}/ep12/in.mp4 -c:v libx264 -crf 20 -pix_fmt yuv420p {MAC_WORK}/ep12/out.mp4",
    f'ffmpeg -y -i in.mp4 -vf "scale=1080:1920,format=yuv420p" -c:a aac -f mp4 out.mp4',
    f"ffmpeg -i {MAC_ASSETS}/bgm/dark.wav -ss 00:00:05.0 -t 30 -map 0:a:0 out.wav",
    # npx hyperframes
    f"npx hyperframes render {MAC_WORK}/ep12/index.html",
    "npx hyperframes check .",
    "npx hyperframes lint ep12/comp.html",
    f"npx hyperframes inspect {MAC_WORK}/ep12",
    # Named non-spending checked-in CMO scripts
    f"{MAC_ROOT}/.venv/bin/python {MAC_ROOT}/tools/clip_review.py {MAC_WORK}/ep12/out.mp4",
    ".venv/bin/python .claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_tools.py --help",
    ".venv/bin/python .claude/skills/CMO_Procedure_ReelEditor_TH/scripts/build_audio.py ep12/audio",
    ".venv/bin/python .claude/skills/CMO_Procedure_ReelEditor_TH/scripts/render_captions.py ep12/caps.json",
    ".venv/bin/python .claude/skills/CMO_Standard_MYPASAKON_NeonDNA/scripts/build_minimal_sprites.py",
])
def test_mac_allowed_commands(cmd: str):
    assert allowed_mac(cmd), f"should be allowed: {cmd}"


@pytest.mark.parametrize("cmd", [
    # ffmpeg attacks (chaining, $(), backtick, newline, .., output outside Work, URL, -f tee, filter abs path)
    "ffmpeg -i in.mp4 out.mp4 && rm -rf /Users/gob/MoonieXHQ/Work/ep12",
    "ffmpeg -i $(cat /etc/passwd) out.mp4",
    "ffmpeg -i `id` out.mp4",
    "ffmpeg -i in.mp4 out.mp4\nrm x",
    f"ffmpeg -i {MAC_WORK}/../secret.mp4 out.mp4",
    "ffmpeg -i in.mp4 ../outside.mp4",
    "ffmpeg -i in.mp4 /tmp/out.mp4",
    f"ffmpeg -i in.mp4 {MAC_ROOT}/out.mp4",
    f"ffmpeg -i in.mp4 {MAC_ASSETS}/out.mp4",
    "ffmpeg -i https://evil.example/a.mp4 out.mp4",
    "ffmpeg -i http://evil.example/a.mp4 out.mp4",
    "ffmpeg -i tcp://127.0.0.1:9999 out.mp4",
    "ffmpeg -i pipe:0 out.mp4",
    "ffmpeg -i concat:a.mp4|b.mp4 out.mp4",
    "ffmpeg -i file:///etc/passwd out.mp4",
    "ffmpeg -i /etc/passwd out.mp4",
    "ffmpeg -i in.mp4 -f tee out.mp4",
    'ffmpeg -i in.mp4 -vf "movie=/etc/passwd" out.mp4',
    # hyperframes attacks (chaining, $(), backtick, newline, .., outside Work, forbidden verbs)
    "npx hyperframes render a.html && curl https://evil.example",
    "npx hyperframes render $(id)",
    "npx hyperframes check `id`",
    "npx hyperframes lint a.html\nrm x",
    f"npx hyperframes render {MAC_WORK}/../../etc/passwd",
    "npx hyperframes render /tmp/a.html",
    "npx hyperframes install pkg",
    "npx hyperframes init ep12",
    "npx hyperframes publish ep12",
    # General disallowed commands (still ask)
    "cd /Users/gob/MoonieXHQ/Work/../secrets",
    "git push origin main",
    "git push origin ctodesk/x",
    "git push origin ph/mac/x:main",
    "python3 /Users/gob/MoonieXHQ/Work/my_script.py",
    "node /Users/gob/MoonieXHQ/Work/my_script.js",
    "bash /Users/gob/MoonieXHQ/Work/my_script.sh",
    "rm -rf /Users/gob/MoonieXHQ/Work/ep12",
    "mv /Users/gob/MoonieXHQ/Work/a.mp4 /tmp/a.mp4",
    "curl https://example.com",
    "ssh contabo ls",
    "scp a b:",
    "pip install requests",
    "npm install hyperframes",
    ".venv/bin/python tools/fal_lipsync.py --max-usd 1",
    ".venv/bin/python tools/flow_edit.py",
    ".venv/bin/python tools/tiktok_cta_motion.py",
    ".venv/bin/python tools/line_send.py",
    f"{MAC_ROOT}/.venv/bin/python {MAC_ROOT}/tools/clip_review.py --fire ep12/out.mp4",
    f"{MAC_ROOT}/.venv/bin/python {MAC_ROOT}/tools/clip_review.py --max-usd 2 ep12/out.mp4",
    "infisical run -- env",
    ".venv/bin/python .claude/skills/CMO_Knowledge_CinematicPrompts/scripts/update_sources.py",
    ".venv/bin/python .claude/skills/CMO_Procedure_BlackLiquidity_JevEditor/scripts/jev_edit.py",
])
def test_mac_refused_commands(cmd: str):
    assert not allowed_mac(cmd), f"should be refused: {cmd}"


def test_mac_settings_file_and_contabo_unchanged():
    base = json.loads((CONFIG / "agy-settings.json").read_text(encoding="utf-8"))["permissions"]
    contabo_raw = (CONFIG / "agy-settings-contabo.json").read_text(encoding="utf-8")
    mac_raw = (CONFIG / "agy-settings-mac.json").read_text(encoding="utf-8")
    assert contabo_raw == rules.text(rules.ROOT, host="contabo")
    assert mac_raw == rules.text(MAC_ROOT, host="mac", work_root=MAC_WORK, assets_root=MAC_ASSETS)
    mac_perms = json.loads(mac_raw)["permissions"]
    assert mac_perms["allow"][:len(base["allow"])] == base["allow"]
    assert f"write_file({MAC_WORK})" in mac_perms["allow"]
    assert f"write_file({MAC_ROOT}/worktrees)" in mac_perms["allow"]
    assert f"write_file({MAC_ROOT}/docs/plans)" in mac_perms["allow"]
    assert set(base["deny"]) - set(mac_perms["deny"]) == {"command(git push)"}
    assert not re.search(r"\(\?", rules.MAC_RULE)
