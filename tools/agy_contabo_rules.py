"""The routine commands a Gemini (AGY) room on Contabo or Mac runs without asking the CEO.

CEO, 25 Dec 2026, card Q-20261224-2138-dbf6 (Contabo) and card Q-20261225-0849-9e44 (Mac Editor rooms):
ledger, mail, code tests, saving code and opening a PR run unasked; on the Mac, local editing commands
(cd Work, ffmpeg/ffprobe, npx hyperframes render|check|lint|inspect, and named non-spending CMO scripts)
also run unasked. Every other command still asks.

`config/agy-settings-contabo.json` is `config/agy-settings.json` plus the Contabo rules.
`config/agy-settings-mac.json` is `config/agy-settings.json` plus the Mac rules.
agy matches a rule against the whole command line, and its regex engine has no lookahead.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ROOT = "/opt/MoonieXHQ/Agents/Core"
MAC_ROOT = "/Users/gob/MoonieXHQ/Agents/Core"
MAC_WORK = "/Users/gob/MoonieXHQ/Work"
MAC_ASSETS = "/Users/gob/MoonieXHQ/Assets"

# One argument: a quoted string without expansion, or a bare word without any shell character.
ARG = r"""("[^"$`\\\n\r]*"|'[^'\n\r]*'|[^\s;&|`$<>(){}'"\\*?~]+)"""
NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
FILE = r"(\.claude/|\./)?[A-Za-z0-9_/][A-Za-z0-9_./-]*"

# Path segment that is never "." or ".." (written without lookahead for agy's regex engine).
SEG = r"(\.[A-Za-z0-9_-][A-Za-z0-9_.-]*|\.\.[A-Za-z0-9_.-]+|[A-Za-z0-9_][A-Za-z0-9_.-]*)"
REL_PATH = rf"{SEG}(/{SEG})*"

# Checked-in local CMO scripts (no network, no spend, no send; excluded: update_sources.py,
# build_v6_1/2/3_*, jev_edit*.py, build.sh, tonemap*, pick.py, render_lib.py, timeline_*.py).
MAC_CUT_SCRIPTS = (
    "tools/clip_review.py",
    ".claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_modular_palette.py",
    ".claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_tools.py",
    ".claude/skills/CMO_Procedure_BlackLiquidity_HookCover/scripts/frame_bl_movie_poster_cover.py",
    ".claude/skills/CMO_Procedure_ReelEditor_TH/scripts/build_audio.py",
    ".claude/skills/CMO_Procedure_ReelEditor_TH/scripts/render_captions.py",
    ".claude/skills/CMO_Procedure_ReelEditor_TH/scripts/render_cards.py",
    ".claude/skills/CMO_Procedure_ReelEditor_TH/scripts/render_cover.py",
    ".claude/skills/CMO_Procedure_ReelEditor_TH/scripts/render_overlay_video.py",
    ".claude/skills/CMO_Standard_MYPASAKON_NeonDNA/scripts/assemble_minimal_15s.py",
    ".claude/skills/CMO_Standard_MYPASAKON_NeonDNA/scripts/build_clean_flow_start.py",
    ".claude/skills/CMO_Standard_MYPASAKON_NeonDNA/scripts/build_minimal_sprites.py",
)

# Safe ffmpeg muxer formats for `-f <fmt>` (never tee, lavfi, concat, http, pipe, ...).
FF_FORMATS = (
    "mp4|mov|mkv|webm|wav|mp3|aac|flac|m4a|ogg|opus|image2|null|rawvideo|s16le|f32le|"
    "matroska|mpegts|srt|ass|webvtt|ffmetadata"
)

# Extra deny patterns for Mac (deny beats allow in agy).
MAC_EXTRA_DENY = (
    r"command(regex:.*--fire\b.*)",
    r"command(regex:.*--max-usd\b.*)",
    r"command(regex:.*-f\s+tee\b.*)",
    r"command(regex:.*\binfisical\b.*)",
)


def build_rule(
    root: str = ROOT,
    *,
    host: str = "contabo",
    work_root: str | None = None,
    assets_root: str | None = None,
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Build (rule_regex, write_allows, extra_denies) for a host root."""
    tree = rf"({root}/)?worktrees/{NAME}"
    branch_prefixes = "(ctodesk|ph|agent|kit/contabo)" if host == "contabo" else "(ph|agent|kit/mac)"
    branch = rf"{branch_prefixes}/{NAME}"          # never main, never a refspec
    py = rf"bash ({root}/)?scripts/hub/org-python\.sh "
    git = rf"git( -C {tree})? "

    def _tool(name: str) -> str:
        return py + rf"(-m tools\.{name}|tools/{name}\.py) "

    cd_targets = rf"({root}|{tree})"
    extra_segments: list[str] = []
    writes = [f"write_file({root}/worktrees)", f"write_file({root}/docs/plans)"]
    extra_denies: tuple[str, ...] = ()

    if host == "mac":
        wroot = work_root or MAC_WORK
        aroot = assets_root or MAC_ASSETS
        work_path = rf"{wroot}(/{SEG})*"
        in_abs_path = rf"({wroot}|{root}|{aroot})(/{SEG})*"
        cd_targets = rf"({root}|{tree}|{work_path})"
        writes.append(f"write_file({wroot})")
        extra_denies = MAC_EXTRA_DENY

        # Safe ffmpeg/ffprobe flag: any `-<flag>` except bare `-f` (checked separately against FF_FORMATS).
        ff_flag = r"-([A-EG-Za-eg-z][A-Za-z0-9_:.-]*|f[A-Za-z0-9_:.-]+)"
        ff_num = r"[0-9]+(:[0-9.a-zA-Z]+)*"
        ff_word = r"[A-Za-z_][A-Za-z0-9_.+%=-]*"
        # Quoted filter/metadata string: no "/" so filters cannot read another file by absolute path.
        ff_quoted = r"""("[^"$`\\\n\r/]*"|'[^'\n\r/]*')"""
        ff_in = rf"({in_abs_path}|{REL_PATH})"
        ff_out = rf"({work_path}|{REL_PATH})"
        ff_arg = rf"(-f ({FF_FORMATS})|{ff_flag}|{ff_num}|{ff_word}|{ff_quoted}|{ff_in})"
        hf_arg = rf"({work_path}|{REL_PATH}|\.|--[A-Za-z][A-Za-z0-9-]*|-[A-Za-z]|[0-9]+(\.[0-9]+)?x[0-9]+|[0-9]+(\.[0-9]+)?)"
        script_pat = "|".join(re_escape(s) for s in MAC_CUT_SCRIPTS)
        cut_arg = rf"({in_abs_path}|{REL_PATH}|--[A-Za-z][A-Za-z0-9-]*|-[A-Za-z]|[0-9]+(\.[0-9]+)?)"

        extra_segments = [
            rf"ffprobe( {ff_arg})+",
            rf"ffmpeg( {ff_arg})+ {ff_out}",
            rf"npx hyperframes (render|check|lint|inspect)( {hf_arg})*",
            rf"({root}/)?\.venv/bin/python ({root}/)?({script_pat})( {cut_arg})*",
        ]

    segments = (
        rf"cd {cd_targets}",
        rf"(ls|cat|head|tail|wc|grep|pwd|date|echo)( {ARG})*",
        git + rf"(status|log|show|diff|rev-parse|ls-files)( {ARG})*",
        # ledger and mail
        _tool("session_charter") + rf"(get|set {ARG})",
        _tool("letters") + rf"(list|read)( {ARG})*",
        _tool("portfolio") + rf"(show|beat|milestone|block|unblock|report|monitor)( {ARG})*",
        _tool("ask_run") + rf"(wait|list|tail)( {ARG})*",
        _tool("client_copy_card") + rf"{ARG}( {ARG})*",
        _tool("mooniex_poster") + rf"(submit|update-media|status|watch-card)( {ARG})*",
        _tool("org_pipes") + rf"(list|check)( {ARG})*",
        _tool("send_to_cxo") + rf"(--(from|subject) {ARG} |--kind (message|ask|blocker|report|answer|fyi) "
                               rf"|--prio (normal|urgent) )*(cto|cmo|cgo|cfo|coo|cawo) {ARG}",
        rf"bash ({root}/)?scripts/live-sessions\.sh",
        rf"bash ({root}/)?scripts/tab-title\.sh {ARG}",
        # tests
        rf"({root}/)?\.venv/bin/python -m pytest( [A-Za-z0-9_./:=-]+)*",
        # saving code
        r"git fetch( -q)? origin( main)?",
        rf"git worktree add( -q)?( --no-checkout)? -b {branch} worktrees/{NAME} origin/main",
        rf"git -C {tree} sparse-checkout set( [A-Za-z0-9_][A-Za-z0-9_/-]*)+",
        rf"git -C {tree} checkout( -q)?",
        git + rf"add( {FILE})+",
        git + rf"commit( -q)?( -[mF] {ARG})+",
        # opening a PR
        rf"gitleaks git --no-banner --log-opts=origin/main\.\.{branch}",
        git + rf"push( -q)?( -u)? origin {branch}",
        rf"gh pr create --base main --head {branch} --title {ARG} --body(-file)? {ARG}",
        rf"gh (pr (view|checks|diff|list)|run view)( {ARG})*",
        *extra_segments,
    )
    one = "(" + "|".join(segments) + r")( 2>&1)?( \| (head|tail)( -(n )?[0-9]+)?)?"
    rule = rf"^{one}(( && | ?; ?){one})*$"
    return rule, tuple(writes), extra_denies


def re_escape(s: str) -> str:
    import re
    return re.escape(s)


RULE, WRITES, _ = build_rule(ROOT, host="contabo")
MAC_RULE, MAC_WRITES, _ = build_rule(MAC_ROOT, host="mac", work_root=MAC_WORK, assets_root=MAC_ASSETS)


def settings(
    root: str = ROOT,
    *,
    host: str = "contabo",
    work_root: str | None = None,
    assets_root: str | None = None,
) -> dict:
    base = json.loads((REPO / "config" / "agy-settings.json").read_text(encoding="utf-8"))
    perms = base["permissions"]
    rule, writes, extra_denies = build_rule(root, host=host, work_root=work_root, assets_root=assets_root)
    perms["allow"] += [f"command(regex:{rule})", *writes]
    # A deny beats an allow. Without this one, a push that the rule does not name asks the CEO.
    perms["deny"].remove("command(git push)")
    if extra_denies:
        perms["deny"] += list(extra_denies)
    return base


def text(
    root: str = ROOT,
    *,
    host: str = "contabo",
    work_root: str | None = None,
    assets_root: str | None = None,
) -> str:
    return json.dumps(settings(root, host=host, work_root=work_root, assets_root=assets_root),
                      indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    targets = sys.argv[1:] or ["contabo", "mac"]
    if "contabo" in targets:
        (REPO / "config" / "agy-settings-contabo.json").write_text(text(ROOT, host="contabo"), encoding="utf-8")
    if "mac" in targets:
        (REPO / "config" / "agy-settings-mac.json").write_text(
            text(MAC_ROOT, host="mac", work_root=MAC_WORK, assets_root=MAC_ASSETS), encoding="utf-8"
        )
