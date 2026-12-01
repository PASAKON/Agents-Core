#!/usr/bin/env python3
"""Universal 3-App Session Takeover Engine (`Claude` <-> `AGY` <-> `Codex`).

Discovers, ranks, inspects, and prepares immediate continuation briefs across:
- Apps:
  1. `claude` — Claude Desktop App (Code tab) & Claude Code CLI (`~/.claude/projects`, `claude-code-sessions`, `state/locks`)
  2. `agy`    — Antigravity Desktop App / IDE & `agy` CLI (`~/.gemini/antigravity(-cli)`, `conversation_summaries.db`, `state/agy-sessions`)
  3. `codex`  — Codex Desktop App & Codex CLI (`~/.codex/state_*.sqlite`, `session_index.jsonl`, `sessions/**/rollout-*.jsonl`)
- Hosts:
  - `mac`     (`/Users/gob/MoonieXHQ/Agents/Core`)
  - `contabo` (`ssh mooniex-vps`, `/opt/MoonieXHQ/Agents/Core`)
  - `winbox`  (`ssh winbox`, `C:\\Users\\passg\\mooniex\\repo\\MoonieX-Agents`)

Key behaviors:
- Automatically detects which App (`claude` | `agy` | `codex`), host, and session title/project
  the caller is currently running inside.
- Searches the OTHER apps (or an explicitly named app) across all hosts, compares `last_ts`
  across apps, and picks whichever session was genuinely active most recently while showing the
  full cross-app timeline chain.
- Supports both **Full Session Takeover** and **Scoped Sub-Task Slice Takeover** (when the CEO
  asks to pick up only a specific sub-task from another session).
- Redacts bearer tokens / API keys before printing or saving handoff bundles.
"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import difflib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SKILLS_DIR = ROOT / ".claude" / "skills"
AGENTS_SKILLS_DIR = ROOT / ".agents" / "skills"
TAKEOVER_DIR = ROOT / "state" / "takeover"

APPS = ("claude", "agy", "codex")
HOSTS = ("mac", "contabo", "winbox")

APP_LABELS = {
    "claude": "Claude App / Claude Code",
    "agy": "Antigravity (AGY) App / CLI",
    "codex": "Codex App / CLI",
}

# Canonical role & brand alias groups so e.g. "CTO" <-> "CTO (Kavin)" <-> "cto-fresh",
# "BlackLiquidity" <-> "Blackliquidty" <-> "Black Liquidity" <-> "BL", "COO" <-> "SomPong".
ALIAS_GROUPS: dict[str, set[str]] = {
    "cto": {"cto", "ctokavin", "ctofresh", "ctomain", "kavin"},
    "cmo": {"cmo", "cmofresh", "cmomain"},
    "coo": {"coo", "coofresh", "coomain", "coosompong", "sompong", "สมพงษ์"},
    "cfo": {"cfo", "cfofresh", "cfomain"},
    "cgo": {"cgo", "cgofresh", "cgomain"},
    "blackliquidity": {"blackliquidity", "blackliquidty", "bl"},
    "mypasakon": {"mypasakon", "mpk"},
    "jadetally": {"jadetally", "jade"},
    "mooniexcare": {"mooniexcare", "care", "น้องมูน"},
    "ghostrules": {"ghostrules", "redsealarchive", "ช่องผี"},
    "dungeonrunner": {"dungeonrunner"},
}

_SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsbp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{20,}"),
]


def redact_secrets(text: str) -> str:
    """Mask common token formats so transcripts never leak credentials into handoff files."""
    if not text:
        return ""
    out = text
    for pat in _SECRET_PATTERNS:
        if pat.groups:
            out = pat.sub(r"\1[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


# Self-contained cross-platform Python probe executed locally on `mac` or via SSH stdin on
# `contabo` and `winbox` (uses stdlib only).
_UNIVERSAL_PROBE_PY = r'''
import ast, base64, json, os, re, sqlite3, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path

def _decode_req(raw_arg: str) -> dict:
    if not raw_arg:
        return {}
    try:
        padded = raw_arg + "=" * (-len(raw_arg) % 4)
        return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return json.loads(raw_arg)

req = _decode_req(sys.argv[1]) if len(sys.argv) > 1 else {}
mode = req.get("mode", "scan")
apps_filter = set(req.get("apps") or ["claude", "agy", "codex"])
limit_per_app = int(req.get("limit_per_app") or 12)
max_turns = int(req.get("max_turns") or 15)
target_uuid = (req.get("uuid") or "").strip()
target_app = (req.get("app") or "").strip()
subtask_keywords = [k.lower() for k in (req.get("subtask_keywords") or []) if k]

home = Path.home()
candidates_roots = [
    Path("/opt/MoonieXHQ/Agents/Core"),
    Path("/Users/gob/MoonieXHQ/Agents/Core"),
    Path(r"C:\Users\passg\mooniex\repo\MoonieX-Agents"),
]
agents_root = next((p for p in candidates_roots if p.exists()), home)
locks_dir = agents_root / "state" / "locks"
briefs_dir = agents_root / "state" / "ph-briefs"
agy_sess_dir = agents_root / "state" / "agy-sessions"
handoff_dir = agents_root / "state" / "handoff"

SKILL_RE = re.compile(
    r"\b(?:(?:ALL|CTO|CMO|CFO|CGO|COO|CXO|CARE|VIDEO_EDITOR|BROWSER_OPERATOR)_[A-Za-z0-9_.-]+"
    r"|session-(?:open|close|merge|save|list|restart|worktree|change-model)"
    r"|mooniex-run-inbox|relay-login|takeover)\b"
)
CARD_RE = re.compile(r"\b(?:RUN-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}|Q(?:G)?-[0-9]{8}-[0-9]{4}-[0-9a-f]{4})\b")
SECRET_RES = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsbp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{20,}"),
]

def _redact(s: str) -> str:
    if not s:
        return ""
    for pat in SECRET_RES:
        s = pat.sub(r"\1[REDACTED]" if pat.groups else "[REDACTED]", s)
    return s

def _iso_from_any(val, fallback_mtime: float = 0.0) -> tuple[str, float]:
    if val is not None and val != "":
        if isinstance(val, (int, float)) or (isinstance(val, str) and val.isdigit()):
            num = float(val)
            if num > 1e16:      # nanoseconds
                num = num / 1e9
            elif num > 1e12:    # milliseconds
                num = num / 1e3
            if num > 946684800: # > year 2000
                return datetime.fromtimestamp(num, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), num
        if isinstance(val, str):
            s = val.strip()
            if s and not s.startswith("0001-"):
                norm = s.replace(" ", "T")
                if norm.endswith("+00:00"):
                    norm = norm[:-6] + "Z"
                try:
                    dt = datetime.fromisoformat(norm.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    ep = dt.timestamp()
                    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), ep
                except Exception:
                    pass
    if fallback_mtime > 0:
        return datetime.fromtimestamp(fallback_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), fallback_mtime
    return "", 0.0

def _head_lines(path: Path, max_bytes: int = 24576) -> list[str]:
    try:
        with path.open("rb") as fh:
            raw = fh.read(max_bytes).decode("utf-8", errors="replace")
        return [ln for ln in raw.splitlines() if ln.strip()]
    except OSError:
        return []

def _tail_lines(path: Path, max_bytes: int = 262144) -> list[str]:
    try:
        sz = path.stat().st_size
        with path.open("rb") as fh:
            if sz > max_bytes:
                fh.seek(sz - max_bytes)
                fh.readline()
            raw = fh.read().decode("utf-8", errors="replace")
        return [ln for ln in raw.splitlines() if ln.strip()]
    except OSError:
        return []

def _match_subtask(text: str) -> bool:
    if not subtask_keywords or not text:
        return False
    low = text.lower()
    return any(k in low for k in subtask_keywords)

def _git_summary(cwd_str: str) -> dict:
    if not cwd_str:
        return {}
    p = Path(cwd_str)
    if not p.is_dir():
        return {}
    try:
        st = subprocess.run(
            ["git", "-C", str(p), "status", "--short", "--branch"],
            capture_output=True, text=True, timeout=3
        )
        if st.returncode != 0:
            return {}
        lg = subprocess.run(
            ["git", "-C", str(p), "log", "-n", "3", "--oneline"],
            capture_output=True, text=True, timeout=3
        )
        status_lines = [ln for ln in (st.stdout or "").splitlines() if ln.strip()]
        return {
            "branch_line": status_lines[0] if status_lines else "",
            "modified_count": max(0, len(status_lines) - 1),
            "status_sample": status_lines[1:21],
            "recent_commits": [ln for ln in (lg.stdout or "").splitlines() if ln.strip()][:3],
        }
    except Exception:
        return {}

def _find_matching_handoffs(uuid_str: str, short_id: str, project: str, title: str) -> list[dict]:
    if not handoff_dir.is_dir():
        return []
    out = []
    needles = [x.lower() for x in (uuid_str, short_id, project, title) if x and len(x) >= 3]
    # Expand e.g. "CTO (Kavin)" -> "cto"
    for tok in re.findall(r"[A-Za-z0-9]{3,}", f"{project} {title}"):
        needles.append(tok.lower())
    files = sorted(handoff_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:15]
    for hf in files:
        name_low = hf.name.lower()
        try:
            txt = hf.read_text(encoding="utf-8", errors="replace")[:3500]
        except OSError:
            continue
        hay = f"{name_low}\n{txt[:600].lower()}"
        if any(n in hay for n in needles):
            iso, _ = _iso_from_any(None, hf.stat().st_mtime)
            out.append({
                "path": str(hf),
                "name": hf.name,
                "mtime": iso,
                "preview": _redact(txt[:2000]),
            })
            if len(out) >= 2:
                break
    return out

# ---------------------------------------------------------------------------
# 1. CLAUDE APP & CLAUDE CODE SCANNER
# ---------------------------------------------------------------------------
projects_map, owners_map, uuid_map = {}, {}, {}
if locks_dir.exists():
    for p in locks_dir.glob("project_head-*.project*"):
        sid = p.name.split("project_head-", 1)[1].split(".")[0]
        try: projects_map[sid] = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError: pass
    for p in locks_dir.glob("project_head-*.spawned_by*"):
        sid = p.name.split("project_head-", 1)[1].split(".")[0]
        try: owners_map[sid] = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError: pass
    for p in locks_dir.glob("*.uuid"):
        try:
            u = p.read_text(encoding="utf-8", errors="replace").strip()
            if u: uuid_map[u] = p.stem
        except OSError: pass

claude_desktop_titles = {}
claude_desktop_standalone = []
ccs_dirs = [
    home / "Library" / "Application Support" / "Claude" / "claude-code-sessions",
    home / "AppData" / "Roaming" / "Claude" / "claude-code-sessions",
    home / ".config" / "Claude" / "claude-code-sessions",
]
for ccs in ccs_dirs:
    if ccs.is_dir():
        for jf in sorted(ccs.rglob("local_*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:40]:
            try:
                raw = jf.read_bytes()[:65536].decode("utf-8", errors="replace")
                # Fast regex or full parse if small
                if jf.stat().st_size <= 65536:
                    d = json.loads(raw)
                else:
                    d = {}
                    for k in ("sessionId", "cliSessionId", "title", "cwd", "lastActivityAt"):
                        m = re.search(rf'"{k}"\s*:\s*(?:"([^"]*)"|([0-9]+))', raw)
                        if m:
                            d[k] = m.group(1) if m.group(1) is not None else int(m.group(2))
                cli_id = str(d.get("cliSessionId") or "").strip()
                title_v = str(d.get("title") or "").strip()
                if cli_id and cli_id != "None" and title_v:
                    claude_desktop_titles[cli_id] = title_v
                elif d.get("sessionId") and title_v:
                    claude_desktop_standalone.append((jf, d))
            except Exception:
                continue

def _extract_claude_text(content, edited_files: list[str]):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if not isinstance(item, dict):
                continue
            t = item.get("type")
            if t == "text":
                parts.append(item.get("text", ""))
            elif t == "tool_use":
                name = item.get("name", "")
                inp = item.get("input", {}) if isinstance(item.get("input"), dict) else {}
                for fk in ("file_path", "path", "notebook_path"):
                    if inp.get(fk):
                        fp = str(inp[fk])
                        if fp not in edited_files and name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                            edited_files.append(fp)
                if name == "Skill":
                    parts.append(f"[Skill: {inp.get('skill')}]")
                elif name == "Bash":
                    parts.append(f"[Bash: {str(inp.get('command', ''))[:160]}]")
                else:
                    parts.append(f"[Tool: {name} {str(inp)[:120]}]")
        return "\n".join(p for p in parts if p)
    return str(content or "")

def _parse_claude_jsonl(f: Path, detailed: bool = False) -> dict:
    stem = f.stem
    short8 = stem[-8:]
    parent_name = f.parent.name
    task_match = re.search(r"(task-[0-9a-f]{8})", parent_name)

    role_label = uuid_map.get(stem, "")
    project = projects_map.get(short8, "")
    owner = owners_map.get(short8, "")
    desktop_title = claude_desktop_titles.get(stem, "")
    custom_title = ""
    kind = "session"
    if project or role_label.startswith("project_head-"):
        kind = "project_head"
        if not role_label:
            role_label = f"project_head-{short8}"
    elif task_match:
        kind = "worker"
        role_label = task_match.group(1)
        m_role = re.search(r"--([a-z0-9_-]+)--task-[0-9a-f]{8}", parent_name)
        if m_role:
            project = m_role.group(1)
    elif role_label:
        kind = "clevel"
    elif stem.startswith("d405e3e2"):
        kind = "clevel"
        role_label = "cto-fresh"
        project = "CTO Main"

    read_bytes = 1200000 if (detailed and subtask_keywords) else (650000 if detailed else 180000)
    lines = _head_lines(f, 16384) + _tail_lines(f, max_bytes=read_bytes)
    turns = []
    subtask_turns = []
    drained_mail = []
    skills_seen = set()
    cards_seen = set()
    edited_files = []
    quota_stopped = False
    last_ts_raw = None
    cwd = None
    git_branch = None
    seen_line_hashes = set()

    for ln in lines:
        h = hash(ln)
        if h in seen_line_hashes:
            continue
        seen_line_hashes.add(h)
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if obj.get("type") == "custom-title" and obj.get("customTitle"):
            custom_title = str(obj.get("customTitle")).strip()
        if not cwd and obj.get("cwd"):
            cwd = obj.get("cwd")
        if not git_branch and obj.get("gitBranch"):
            git_branch = obj.get("gitBranch")
        if obj.get("timestamp"):
            last_ts_raw = obj.get("timestamp")
        t = obj.get("type")
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        role = msg.get("role")
        txt = _extract_claude_text(msg.get("content"), edited_files)

        for sm in SKILL_RE.findall(ln):
            skills_seen.add(sm)
        for cm in CARD_RE.findall(ln):
            cards_seen.add(cm)

        if t == "api-request-blob" and "Mailbox —" in txt:
            drained_mail.append(_redact(txt.strip()))
        elif t in ("user", "assistant") and txt.strip():
            clean_txt = _redact(txt.strip())
            low_t = clean_txt.lower()
            if "hit your weekly limit" in low_t or "hit your usage limit" in low_t or "hit your 5-hour limit" in low_t:
                quota_stopped = True
            turn_obj = {"role": role or t, "text": clean_txt, "ts": obj.get("timestamp") or ""}
            turns.append(turn_obj)
            if detailed and _match_subtask(clean_txt):
                subtask_turns.append(turn_obj)

    st_mtime = f.stat().st_mtime
    mtime_iso, mtime_ep = _iso_from_any(None, st_mtime)
    last_iso, last_ep = _iso_from_any(last_ts_raw, st_mtime)

    last_non_limit = ""
    for tr in reversed(turns):
        low_tr = tr["text"].lower()
        if "hit your weekly limit" not in low_tr and "hit your 5-hour limit" not in low_tr and "hit your usage limit" not in low_tr:
            last_non_limit = tr["text"].replace("\n", " ")[:200]
            break

    title = custom_title or desktop_title or project or role_label or parent_name[-36:]
    eff_project = project or custom_title or desktop_title or role_label or parent_name[-36:]

    brief_text = ""
    brief_file = briefs_dir / f"project_head-{short8}.md"
    if brief_file.exists():
        try:
            brief_text = _redact(brief_file.read_text(encoding="utf-8", errors="replace")[:4000])
            for sm in SKILL_RE.findall(brief_text):
                skills_seen.add(sm)
        except OSError:
            pass

    info = {
        "app": "claude",
        "uuid": stem,
        "short_id": short8,
        "title": title,
        "kind": kind,
        "role_label": role_label or f"claude-{short8}",
        "project": eff_project,
        "owner": owner,
        "transcript_path": str(f),
        "jsonl_path": str(f),
        "cwd": cwd or str(agents_root),
        "git_branch": git_branch or "",
        "mtime": mtime_iso,
        "last_ts": last_iso or mtime_iso,
        "last_epoch": last_ep or mtime_ep,
        "quota_stopped": quota_stopped,
        "last_summary": last_non_limit,
        "skills": sorted(skills_seen),
        "cards": sorted(cards_seen)[-8:],
        "drained_mailbox_count": len(drained_mail),
        "turn_count_est": len(turns),
    }
    if detailed:
        info["recent_turns"] = turns[-max_turns:]
        info["subtask_turns"] = subtask_turns[-10:]
        info["drained_mailbox"] = drained_mail[-3:]
        info["brief"] = brief_text
        info["edited_files"] = edited_files[-20:]
        info["git_state"] = _git_summary(info["cwd"])
        info["handoff_docs"] = _find_matching_handoffs(stem, short8, eff_project, title)
    return info

def _scan_claude(limit: int) -> list[dict]:
    claude_projects = home / ".claude" / "projects"
    if not claude_projects.is_dir():
        return []
    all_jsonl = sorted(claude_projects.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)
    # Prioritize locked C-level / PH UUIDs + recent jsonl files so cto-fresh/cmo-fresh never age out behind worker tasks
    pinned = [f for f in all_jsonl if f.stem in uuid_map or f.stem[-8:] in projects_map]
    candidates = pinned + [f for f in all_jsonl[:50] if f.stem not in uuid_map and f.stem[-8:] not in projects_map]
    out = []
    seen = set()
    for f in candidates:
        if f.stem in seen:
            continue
        seen.add(f.stem)
        s8 = f.stem[-8:]
        if s8 in projects_map or f.stem in uuid_map or len(out) < limit:
            info = _parse_claude_jsonl(f, detailed=False)
            if info["turn_count_est"] > 0 or info["uuid"] in uuid_map:
                out.append(info)
        if len(out) >= limit + len(pinned):
            break
    out.sort(key=lambda x: x.get("last_epoch") or 0.0, reverse=True)
    return out[: max(limit, len(pinned))]

# ---------------------------------------------------------------------------
# 2. ANTIGRAVITY (AGY APP & AGY CLI) SCANNER
# ---------------------------------------------------------------------------
agy_reg_by_conv = {}
if agy_sess_dir.is_dir():
    for sf in agy_sess_dir.glob("*.json"):
        try:
            d = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
            cid = str(d.get("conversation_id") or "").strip()
            if cid:
                # Prefer project_head-* or most recently updated binding
                prev = agy_reg_by_conv.get(cid)
                if not prev or str(d.get("updated_at") or "") >= str(prev.get("updated_at") or ""):
                    agy_reg_by_conv[cid] = d
        except Exception:
            continue

def _load_agy_db_index() -> dict[str, dict]:
    idx = {}
    for base_name in ("antigravity", "antigravity-cli"):
        base = home / ".gemini" / base_name
        db_path = base / "conversation_summaries.db"
        if not db_path.is_file():
            continue
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            rows = con.execute("""
                SELECT cs.conversation_id, cs.title, fts.title, cs.last_modified_time,
                       cs.workspace_uris, cs.step_count, cs.nesting_depth, cs.killed
                FROM conversation_summaries cs
                LEFT JOIN conversations_fts fts
                  ON fts.conversation_id = cs.conversation_id AND fts.chunk_index = -1
                WHERE cs.killed = 0 AND cs.nesting_depth = 0
                ORDER BY cs.last_modified_time DESC
                LIMIT 60
            """).fetchall()
            con.close()
            for cid, t1, t2, lmt, ws_raw, sc, depth, killed in rows:
                if not cid:
                    continue
                cwd_val = ""
                if ws_raw:
                    try:
                        uris = json.loads(ws_raw)
                        if uris and isinstance(uris, list):
                            u0 = str(uris[0])
                            cwd_val = u0[7:] if u0.startswith("file://") else u0
                    except Exception:
                        pass
                idx[cid] = {
                    "conversation_id": cid,
                    "title": (t1 or t2 or "").strip(),
                    "last_modified_time": lmt,
                    "cwd": cwd_val,
                    "step_count": int(sc or 0),
                    "base_dir": str(base),
                }
        except Exception:
            continue
    return idx

def _clean_agy_user_text(raw: str) -> str:
    if not raw:
        return ""
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", raw, flags=re.DOTALL)
    if m:
        return m.group(1).strip()
    if raw.startswith("# Resuming from a compaction") or "<CONTEXT_SUMMARY>" in raw:
        return ""
    return raw.strip()

def _parse_agy_conversation(cid: str, meta: dict, detailed: bool = False) -> dict | None:
    base_candidates = []
    if meta.get("base_dir"):
        base_candidates.append(Path(meta["base_dir"]))
    base_candidates.extend([home / ".gemini" / "antigravity", home / ".gemini" / "antigravity-cli"])
    brain_dir = next((b / "brain" / cid for b in base_candidates if (b / "brain" / cid).is_dir()), None)
    tr_path = brain_dir / ".system_generated" / "logs" / "transcript.jsonl" if brain_dir else None
    full_tr_path = brain_dir / ".system_generated" / "logs" / "transcript_full.jsonl" if brain_dir else None

    reg = agy_reg_by_conv.get(cid, {})
    short8 = cid[:8]
    title = (meta.get("title") or reg.get("project") or reg.get("box") or "").strip()
    role_label = reg.get("box") or (f"agy-{short8}")
    project = reg.get("project") or title or role_label
    lane = reg.get("lane") or ""
    cwd = meta.get("cwd") or reg.get("cwd") or str(agents_root)

    st_mtime = tr_path.stat().st_mtime if (tr_path and tr_path.is_file()) else 0.0
    last_iso, last_ep = _iso_from_any(meta.get("last_modified_time") or reg.get("updated_at"), st_mtime)

    turns = []
    subtask_turns = []
    skills_seen = set()
    cards_seen = set()
    edited_files = []
    quota_stopped = False

    # Build map of non-truncated content from transcript_full.jsonl tail when detailed
    full_by_step = {}
    if detailed and full_tr_path and full_tr_path.is_file():
        for fln in _tail_lines(full_tr_path, max_bytes=900000):
            try:
                fobj = json.loads(fln)
                if fobj.get("step_index") is not None and fobj.get("content"):
                    full_by_step[str(fobj["step_index"])] = str(fobj["content"])
            except Exception:
                continue

    if tr_path and tr_path.is_file():
        read_bytes = 1200000 if (detailed and subtask_keywords) else (550000 if detailed else 180000)
        for ln in _tail_lines(tr_path, max_bytes=read_bytes):
            for sm in SKILL_RE.findall(ln):
                skills_seen.add(sm)
            for cm in CARD_RE.findall(ln):
                cards_seen.add(cm)
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            ts = obj.get("created_at") or ""
            if ts:
                cand_iso, cand_ep = _iso_from_any(ts, st_mtime)
                if cand_ep > last_ep:
                    last_iso, last_ep = cand_iso, cand_ep
            t = obj.get("type")
            if t == "USER_INPUT":
                utxt = _redact(_clean_agy_user_text(str(obj.get("content") or "")))
                if utxt:
                    tr_item = {"role": "user", "text": utxt, "ts": ts}
                    turns.append(tr_item)
                    if detailed and _match_subtask(utxt):
                        subtask_turns.append(tr_item)
            elif t == "PLANNER_RESPONSE":
                step_key = str(obj.get("step_index") or "")
                raw_c = full_by_step.get(step_key) or str(obj.get("content") or "")
                tc_raw = obj.get("tool_calls")
                if isinstance(tc_raw, str) and tc_raw.strip().startswith("["):
                    try:
                        tc_raw = ast.literal_eval(tc_raw)
                    except Exception:
                        tc_raw = None
                tc_summary = []
                if isinstance(tc_raw, list):
                    for tc in tc_raw:
                        if isinstance(tc, dict):
                            tname = tc.get("name") or ""
                            targs = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                            if tname in ("write_file", "edit_file") and targs.get("Path"):
                                fp = str(targs["Path"]).strip().strip("\"'")
                                if fp and fp not in edited_files:
                                    edited_files.append(fp)
                            if tname == "run_command":
                                tc_summary.append(f"[run_command: {str(targs.get('CommandLine') or '')[:140]}]")
                            elif tname and tname not in ("update_focus", "update_steps"):
                                tc_summary.append(f"[{tname}: {str(targs.get('Path') or targs.get('focus') or '')[:100]}]")
                combined = "\n".join(x for x in [raw_c.strip(), "\n".join(tc_summary)] if x).strip()
                if combined:
                    clean_c = _redact(combined)
                    tr_item = {"role": "assistant", "text": clean_c, "ts": ts}
                    turns.append(tr_item)
                    if detailed and _match_subtask(clean_c):
                        subtask_turns.append(tr_item)
            elif t == "ERROR_MESSAGE":
                err_s = str(obj.get("error") or "").lower()
                if "resource_exhausted" in err_s or "quota" in err_s or "429" in err_s:
                    quota_stopped = True

    artifacts = []
    if brain_dir and brain_dir.is_dir():
        for af in sorted(brain_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:8]:
            artifacts.append(str(af))

    last_summary = ""
    for tr in reversed(turns):
        if tr["text"]:
            last_summary = tr["text"].replace("\n", " ")[:200]
            break

    if not turns and not title and not reg:
        return None

    info = {
        "app": "agy",
        "uuid": cid,
        "short_id": short8,
        "title": title or project or f"AGY {short8}",
        "kind": reg.get("role") or "session",
        "role_label": role_label,
        "project": project,
        "owner": lane,
        "transcript_path": str(tr_path) if tr_path else "",
        "jsonl_path": str(tr_path) if tr_path else "",
        "cwd": cwd,
        "git_branch": "",
        "mtime": last_iso,
        "last_ts": last_iso,
        "last_epoch": last_ep,
        "quota_stopped": quota_stopped,
        "last_summary": last_summary,
        "skills": sorted(skills_seen),
        "cards": sorted(cards_seen)[-8:],
        "artifacts": artifacts,
        "drained_mailbox_count": 0,
        "turn_count_est": len(turns) or int(meta.get("step_count") or 0),
    }
    if detailed:
        info["recent_turns"] = turns[-max_turns:]
        info["subtask_turns"] = subtask_turns[-10:]
        info["drained_mailbox"] = []
        info["brief"] = ""
        info["edited_files"] = edited_files[-20:]
        info["git_state"] = _git_summary(info["cwd"])
        info["handoff_docs"] = _find_matching_handoffs(cid, short8, project, title)
    return info

def _scan_agy(limit: int) -> list[dict]:
    db_idx = _load_agy_db_index()
    seen = set()
    out = []
    for cid, meta in db_idx.items():
        seen.add(cid)
        info = _parse_agy_conversation(cid, meta, detailed=False)
        if info:
            out.append(info)
        if len(out) >= limit:
            break
    # Fallback scan brain dirs if conversation_summaries.db was absent (e.g. headless CLI)
    if len(out) < limit:
        for base_name in ("antigravity", "antigravity-cli"):
            bdir = home / ".gemini" / base_name / "brain"
            if not bdir.is_dir():
                continue
            dirs = sorted(
                [d for d in bdir.iterdir() if d.is_dir() and len(d.name) == 36],
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            for d in dirs[:20]:
                if d.name in seen:
                    continue
                seen.add(d.name)
                info = _parse_agy_conversation(d.name, {"base_dir": str(bdir.parent)}, detailed=False)
                if info:
                    out.append(info)
                if len(out) >= limit:
                    break
    out.sort(key=lambda x: x.get("last_epoch") or 0.0, reverse=True)
    return out[:limit]

# ---------------------------------------------------------------------------
# 3. CODEX APP & CODEX CLI SCANNER
# ---------------------------------------------------------------------------
def _load_codex_index() -> dict[str, dict]:
    codex_dir = home / ".codex"
    idx = {}
    if not codex_dir.is_dir():
        return idx
    # 1) session_index.jsonl
    sidx = codex_dir / "session_index.jsonl"
    if sidx.is_file():
        for ln in _tail_lines(sidx, max_bytes=262144):
            try:
                d = json.loads(ln)
                tid = str(d.get("id") or "").strip()
                if tid:
                    idx.setdefault(tid, {})["thread_name"] = str(d.get("thread_name") or "").strip()
                    idx[tid]["updated_at"] = d.get("updated_at")
            except Exception:
                continue
    # 2) state_*.sqlite threads table (richest metadata: name, title, cwd, git_branch, rollout_path)
    dbs = sorted(codex_dir.glob("state_*.sqlite"), key=lambda x: x.stat().st_mtime, reverse=True)
    for db_path in dbs[:2]:
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            rows = con.execute("""
                SELECT id, name, title, cwd, git_branch, updated_at, rollout_path, thread_source, model
                FROM threads
                WHERE archived = 0 AND (thread_source IS NULL OR thread_source != 'subagent')
                ORDER BY updated_at DESC
                LIMIT 60
            """).fetchall()
            con.close()
            for tid, name, title, cwd, gbr, upd, rpath, tsrc, model in rows:
                if not tid:
                    continue
                rec = idx.setdefault(tid, {})
                if name:
                    rec["name"] = str(name).strip()
                if title:
                    rec["title"] = str(title).strip()
                if cwd:
                    rec["cwd"] = str(cwd).strip()
                if gbr:
                    rec["git_branch"] = str(gbr).strip()
                if upd:
                    rec["updated_at"] = upd
                if rpath:
                    rec["rollout_path"] = str(rpath).strip()
                if model:
                    rec["model"] = str(model).strip()
        except Exception:
            continue
    return idx

def _extract_codex_msg_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                t = item.get("type")
                if t in ("input_text", "output_text", "text"):
                    txt = str(item.get("text") or "")
                    # Skip giant system/developer prompt injections (<INSTRUCTIONS>, <environment_context>)
                    if txt.lstrip().startswith(("<INSTRUCTIONS>", "<environment_context>", "<permissions instructions>")):
                        continue
                    parts.append(txt)
        return "\n".join(p for p in parts if p.strip())
    return ""

def _parse_codex_rollout(tid: str, meta: dict, rpath: Path | None, detailed: bool = False) -> dict | None:
    short8 = tid[-8:] if len(tid) >= 8 else tid
    custom_name = (meta.get("name") or meta.get("thread_name") or "").strip()
    auto_title = (meta.get("title") or "").strip()
    if auto_title.startswith("# Files pasted by the user:"):
        lines_t = [x.strip("# \"'") for x in auto_title.splitlines() if x.strip() and not x.startswith("# Files pasted")]
        auto_title = lines_t[0][:80] if lines_t else ""
    else:
        auto_title = " ".join(auto_title.splitlines()[:2]).strip()[:90]
    title = custom_name or auto_title or f"Codex {short8}"
    cwd = meta.get("cwd") or ""
    git_branch = meta.get("git_branch") or ""

    st_mtime = rpath.stat().st_mtime if (rpath and rpath.is_file()) else 0.0
    last_iso, last_ep = _iso_from_any(meta.get("updated_at"), st_mtime)

    turns = []
    subtask_turns = []
    skills_seen = set()
    cards_seen = set()
    edited_files = []
    quota_stopped = False

    if rpath and rpath.is_file():
        read_bytes = 1200000 if (detailed and subtask_keywords) else (600000 if detailed else 180000)
        lines = _head_lines(rpath, 16384) + _tail_lines(rpath, max_bytes=read_bytes)
        seen_h = set()
        for ln in lines:
            h = hash(ln)
            if h in seen_h:
                continue
            seen_h.add(h)
            for sm in SKILL_RE.findall(ln):
                skills_seen.add(sm)
            for cm in CARD_RE.findall(ln):
                cards_seen.add(cm)
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            ts = obj.get("timestamp") or ""
            if ts:
                c_iso, c_ep = _iso_from_any(ts, st_mtime)
                if c_ep > last_ep:
                    last_iso, last_ep = c_iso, c_ep
            t = obj.get("type")
            p = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            pt = p.get("type")
            if t == "session_meta" and not cwd and p.get("cwd"):
                cwd = str(p.get("cwd"))
            elif t == "turn_context" and not cwd and p.get("cwd"):
                cwd = str(p.get("cwd"))
            elif t == "response_item":
                if pt == "message" and p.get("role") in ("user", "assistant"):
                    mtxt = _redact(_extract_codex_msg_text(p.get("content")).strip())
                    if mtxt:
                        tr_item = {"role": p.get("role"), "text": mtxt, "ts": ts}
                        turns.append(tr_item)
                        if detailed and _match_subtask(mtxt):
                            subtask_turns.append(tr_item)
                elif pt in ("function_call", "custom_tool_call"):
                    fname = str(p.get("name") or "")
                    fargs = str(p.get("arguments") or p.get("input") or "")
                    for pm in re.findall(r"\*\*\* (?:Update|Add) File:\s*([^\r\n]+)", fargs):
                        fp = pm.strip()
                        if fp and fp not in edited_files:
                            edited_files.append(fp)
                    if detailed and fname:
                        short_call = _redact(f"[Tool {fname}: {fargs[:160]}]")
                        if _match_subtask(short_call):
                            subtask_turns.append({"role": "tool", "text": short_call, "ts": ts})
            elif t == "event_msg" and pt in ("error", "stream_error"):
                es = str(p).lower()
                if "usage_limit" in es or "quota" in es or "rate_limit" in es:
                    quota_stopped = True

    last_summary = ""
    for tr in reversed(turns):
        if tr["text"]:
            last_summary = tr["text"].replace("\n", " ")[:200]
            break

    if not turns and not custom_name and not auto_title:
        return None

    project = custom_name or auto_title[:40] or f"codex-{short8}"
    info = {
        "app": "codex",
        "uuid": tid,
        "short_id": short8,
        "title": title,
        "kind": "session",
        "role_label": f"codex-{short8}",
        "project": project,
        "owner": "",
        "transcript_path": str(rpath) if rpath else "",
        "jsonl_path": str(rpath) if rpath else "",
        "cwd": cwd or str(agents_root),
        "git_branch": git_branch,
        "mtime": last_iso,
        "last_ts": last_iso,
        "last_epoch": last_ep,
        "quota_stopped": quota_stopped,
        "last_summary": last_summary,
        "skills": sorted(skills_seen),
        "cards": sorted(cards_seen)[-8:],
        "drained_mailbox_count": 0,
        "turn_count_est": len(turns),
    }
    if detailed:
        info["recent_turns"] = turns[-max_turns:]
        info["subtask_turns"] = subtask_turns[-10:]
        info["drained_mailbox"] = []
        info["brief"] = ""
        info["edited_files"] = edited_files[-20:]
        info["git_state"] = _git_summary(info["cwd"])
        info["handoff_docs"] = _find_matching_handoffs(tid, short8, project, title)
    return info

def _scan_codex(limit: int) -> list[dict]:
    codex_dir = home / ".codex"
    if not codex_dir.is_dir():
        return []
    cidx = _load_codex_index()
    rollouts_by_id = {}
    sess_dir = codex_dir / "sessions"
    if sess_dir.is_dir():
        for rf in sorted(sess_dir.rglob("rollout-*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:60]:
            m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", rf.name)
            if m:
                rollouts_by_id.setdefault(m.group(1), rf)

    all_ids = list(cidx.keys())
    for rid in rollouts_by_id:
        if rid not in cidx:
            all_ids.append(rid)

    out = []
    for tid in all_ids:
        meta = cidx.get(tid, {})
        rpath = Path(meta["rollout_path"]) if meta.get("rollout_path") else rollouts_by_id.get(tid)
        if rpath and not rpath.is_file():
            rpath = rollouts_by_id.get(tid)
        info = _parse_codex_rollout(tid, meta, rpath, detailed=False)
        if info:
            out.append(info)
    out.sort(key=lambda x: x.get("last_epoch") or 0.0, reverse=True)
    return out[:limit]

# ---------------------------------------------------------------------------
# DISPATCH MODE: "scan" vs "inspect_exact"
# ---------------------------------------------------------------------------
if mode == "scan":
    sessions = []
    if "claude" in apps_filter:
        sessions.extend(_scan_claude(limit_per_app))
    if "agy" in apps_filter:
        sessions.extend(_scan_agy(limit_per_app))
    if "codex" in apps_filter:
        sessions.extend(_scan_codex(limit_per_app))
    sessions.sort(key=lambda x: x.get("last_epoch") or 0.0, reverse=True)
    print(json.dumps({"agents_root": str(agents_root), "sessions": sessions}, ensure_ascii=True))

elif mode == "inspect_exact":
    found = None
    if target_app == "claude":
        cp = home / ".claude" / "projects"
        if cp.is_dir():
            for f in cp.rglob("*.jsonl"):
                if f.stem == target_uuid or f.stem.endswith(target_uuid):
                    found = _parse_claude_jsonl(f, detailed=True)
                    break
    elif target_app == "agy":
        db_idx = _load_agy_db_index()
        cid = target_uuid
        if len(cid) < 36:
            cid = next((k for k in db_idx if k.startswith(target_uuid) or k.endswith(target_uuid)), target_uuid)
        found = _parse_agy_conversation(cid, db_idx.get(cid, {}), detailed=True)
    elif target_app == "codex":
        cidx = _load_codex_index()
        tid = target_uuid
        if len(tid) < 36:
            tid = next((k for k in cidx if k.startswith(target_uuid) or k.endswith(target_uuid)), target_uuid)
        meta = cidx.get(tid, {})
        rpath = Path(meta["rollout_path"]) if meta.get("rollout_path") else None
        if not rpath or not rpath.is_file():
            sdir = home / ".codex" / "sessions"
            if sdir.is_dir():
                for rf in sdir.rglob(f"*{tid}*.jsonl"):
                    rpath = rf
                    break
        found = _parse_codex_rollout(tid, meta, rpath, detailed=True)

    if not found:
        print(json.dumps({"error": f"session {target_app}:{target_uuid} not found"}, ensure_ascii=True))
    else:
        print(json.dumps(found, ensure_ascii=True))
'''


def _norm_alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9ก-๙]+", "", (text or "").lower())


def expand_alias_keys(raw: str) -> set[str]:
    """Return normalized token + any matching canonical alias group tokens."""
    n = _norm_alnum(raw)
    if not n:
        return set()
    out = {n}
    # Also split words before normalizing so e.g. "CTO (Kavin)" -> {"cto", "kavin", "ctokavin"}
    words = [_norm_alnum(w) for w in re.findall(r"[A-Za-z0-9]+|[ก-๙]+", raw or "")]
    for w in words:
        if len(w) >= 2:
            out.add(w)
    expanded = set(out)
    for tok in list(out):
        for canon, members in ALIAS_GROUPS.items():
            if tok == canon or tok in members:
                expanded.add(canon)
                expanded.update(members)
    return expanded


def detect_host(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    h = (env.get("ORG_HOST") or "").strip().lower()
    if h in HOSTS:
        return h
    if sys.platform == "darwin":
        return "mac"
    if sys.platform == "win32":
        return "winbox"
    return "contabo"


def _lookup_local_codex_title(thread_id: str) -> tuple[str, str]:
    """Return `(title, cwd)` for a local Codex `thread_id` if present."""
    if not thread_id:
        return "", ""
    codex_dir = Path.home() / ".codex"
    for db_path in sorted(codex_dir.glob("state_*.sqlite"), key=lambda x: x.stat().st_mtime, reverse=True)[:2]:
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
            row = con.execute(
                "SELECT name, title, cwd FROM threads WHERE id = ? LIMIT 1",
                (thread_id,),
            ).fetchone()
            con.close()
            if row:
                name, title, cwd = row
                return str(name or title or "").strip(), str(cwd or "").strip()
        except Exception:
            continue
    sidx = codex_dir / "session_index.jsonl"
    if sidx.is_file():
        try:
            for ln in reversed(sidx.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]):
                d = json.loads(ln)
                if d.get("id") == thread_id and d.get("thread_name"):
                    return str(d["thread_name"]).strip(), ""
        except Exception:
            pass
    return "", ""


def _lookup_local_agy_title(conv_id: str) -> tuple[str, str, str]:
    """Return `(title, project, lane)` for a local AGY `conv_id`."""
    if not conv_id:
        return "", "", ""
    title = ""
    for base_name in ("antigravity", "antigravity-cli"):
        db_path = Path.home() / ".gemini" / base_name / "conversation_summaries.db"
        if not db_path.is_file():
            continue
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)
            row = con.execute(
                """
                SELECT cs.title, fts.title
                FROM conversation_summaries cs
                LEFT JOIN conversations_fts fts
                  ON fts.conversation_id = cs.conversation_id AND fts.chunk_index = -1
                WHERE cs.conversation_id = ?
                LIMIT 1
                """,
                (conv_id,),
            ).fetchone()
            con.close()
            if row:
                title = str(row[0] or row[1] or "").strip()
                if title:
                    break
        except Exception:
            continue

    proj, lane = "", ""
    sess_dir = ROOT / "state" / "agy-sessions"
    if sess_dir.is_dir():
        for sf in sess_dir.glob("*.json"):
            try:
                d = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
                if d.get("conversation_id") == conv_id:
                    proj = str(d.get("project") or "")
                    lane = str(d.get("lane") or "")
                    if sf.stem.startswith("project_head-"):
                        break
            except Exception:
                continue
    return title, proj, lane


def _detect_app_from_proc_tree() -> str:
    """Walk parent PIDs (up to 5 levels) to identify `codex`, `agy`, or `claude`."""
    if sys.platform == "win32":
        return ""
    pid = os.getppid()
    for _ in range(5):
        if pid <= 1:
            break
        try:
            proc = subprocess.run(
                ["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            line = (proc.stdout or "").strip()
            if not line:
                break
            parts = line.split(None, 1)
            ppid = int(parts[0])
            comm = (parts[1] if len(parts) > 1 else "").lower()
            if "codex" in comm:
                return "codex"
            if "antigravity" in comm or "language_server" in comm or comm.endswith("/agy") or comm == "agy":
                return "agy"
            if "claude" in comm:
                return "claude"
            pid = ppid
        except Exception:
            break
    return ""


def detect_self_context(
    *,
    env: dict[str, str] | None = None,
    cwd: Path | str | None = None,
    explicit_app: str | None = None,
    explicit_session: str | None = None,
) -> dict[str, str]:
    """Detect which App (`claude` | `agy` | `codex`), host, session ID, and session title
    this command is currently running inside."""
    env = dict(os.environ) if env is None else dict(env)
    cwd_path = Path(cwd or os.getcwd()).resolve()
    host = detect_host(env)

    app = (explicit_app or "").strip().lower()
    if app not in APPS:
        app = ""

    # Check Codex env BEFORE AGY filesystem fallback so Codex shells on Mac are never misread as AGY!
    if not app:
        if any(env.get(k) for k in ("CODEX_THREAD_ID", "CODEX_CI", "CODEX_SANDBOX", "CODEX_MANAGED_BY_NPM")):
            app = "codex"
        elif any(
            env.get(k)
            for k in (
                "ANTIGRAVITY_CONVERSATION_ID",
                "AGY_CONVERSATION_ID",
                "ANTIGRAVITY_SOURCE_METADATA",
                "ANTIGRAVITY_LS_ADDRESS",
                "ANTIGRAVITY_APP_DATA_DIR",
                "ANTIGRAVITY_CLI_ALIAS",
            )
        ):
            app = "agy"
        elif any(
            env.get(k)
            for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_SESSION_ID", "CXO_SESSION_ID", "CLAUDE_PROJECT_DIR")
        ):
            app = "claude"
        else:
            app = _detect_app_from_proc_tree() or "unknown"

    session_id = (explicit_session or "").strip()
    title = ""
    project = ""
    lane = ""

    if app == "codex":
        if not session_id:
            session_id = (env.get("CODEX_THREAD_ID") or "").strip()
        t_found, _ = _lookup_local_codex_title(session_id)
        title = t_found
    elif app == "agy":
        if not session_id:
            for k in ("ANTIGRAVITY_CONVERSATION_ID", "AGY_CONVERSATION_ID"):
                if env.get(k):
                    session_id = env[k].strip()
                    break
            if not session_id and env.get("ANTIGRAVITY_SOURCE_METADATA"):
                try:
                    meta = json.loads(env["ANTIGRAVITY_SOURCE_METADATA"])
                    session_id = str(((meta.get("tool") or {}).get("conversationId") or "")).strip()
                except Exception:
                    pass
            if not session_id and "PYTEST_CURRENT_TEST" not in env:
                try:
                    from tools import agy_card_run
                    session_id = agy_card_run.detect_conversation_id(env=env) or ""
                except Exception:
                    pass
        title, project, lane = _lookup_local_agy_title(session_id)
    elif app == "claude":
        cxo_sid = (env.get("CXO_SESSION_ID") or "").strip()
        if not session_id:
            session_id = (env.get("CLAUDE_SESSION_ID") or "").strip()
        if not session_id and cxo_sid:
            uf = ROOT / "state" / "locks" / f"{cxo_sid}.uuid"
            if uf.is_file():
                try:
                    session_id = uf.read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    pass
        title = cxo_sid or (env.get("CXO_ROLE") or "").upper()
        lane = (env.get("CXO_ROLE") or "").lower()

    # Fallback project clue from cwd if inside Projects/<Brand>/<Suffix>
    cwd_str = str(cwd_path)
    m_proj = re.search(r"/Projects/([^/]+)(?:/([^/]+))?", cwd_str.replace("\\", "/"))
    if m_proj and not project:
        project = m_proj.group(1)

    return {
        "app": app,
        "host": host,
        "session_id": session_id,
        "title": title,
        "project": project,
        "lane": lane,
        "cwd": cwd_str,
    }


_SOURCE_APP_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("codex", re.compile(r"(?i)(?:จาก|บน|ใน|ของ|from|on|in)\s*(?:แอป\s*|app\s*)?codex(?:\s*app|\s*cli)?\b")),
    ("claude", re.compile(r"(?i)(?:จาก|บน|ใน|ของ|from|on|in)\s*(?:แอป\s*|app\s*)?claude(?:\s*app|\s*code|\s*cli)?\b")),
    ("agy", re.compile(r"(?i)(?:จาก|บน|ใน|ของ|from|on|in)\s*(?:แอป\s*|app\s*)?(?:agy|antigravity)(?:\s*app|\s*cli)?\b")),
]

_HOST_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("contabo", re.compile(r"(?i)(?:จาก|บน|ใน|on|from)\s*(?:contabo|mooniex-vps|vps)\b")),
    ("winbox", re.compile(r"(?i)(?:จาก|บน|ใน|on|from)\s*(?:winbox|windows)\b")),
    ("mac", re.compile(r"(?i)(?:จาก|บน|ใน|on|from)\s*mac\b")),
]

_SUBTASK_SPLIT_RE = re.compile(
    r"(?i)(?:\b(?:only|just\s+the|subtask|focus\s+on)\b|เฉพาะ(?:ส่วน|เรื่อง|งาน|จุด)?|เอาเฉพาะ|เอาแค่|ทำเฉพาะ|ทำแค่|แยกเฉพาะ|งานย่อย(?:เรื่อง|ส่วน)?)\s*(.+)$"
)

_STOPWORDS = {
    "takeover", "take", "over", "resume", "continue", "handoff", "session", "sessions",
    "app", "cli", "code", "desktop", "project", "head", "ph", "role", "work", "task",
    "claude", "codex", "agy", "antigravity", "mac", "contabo", "winbox", "vps",
    "รับช่วงต่อ", "รับงานต่อ", "รับช่วง", "ทำต่อ", "ทำงานต่อ", "ต่อจาก", "ดึงงาน", "ย้ายงาน",
    "จาก", "บน", "ใน", "ของ", "ที่", "ห้อง", "เซสชัน", "เซสชั่น", "แอป", "งาน", "โปรเจค", "โปรเจกต์",
    "ตำแหน่ง", "หน่อย", "ให้หน่อย", "ช่วย", "อยากให้", "เอา", "มาทำต่อ", "เลย", "ครับ", "ค่ะ", "นะ", "ด่วน",
}


_THAI_FILLER_RE = re.compile(
    r"(?:อยากให้|ช่วย|กรุณา|ขอให้|รับช่วงต่องาน|รับช่วงต่อ|รับงานต่อ|ทำงานต่อ|ทำต่อ|ลุยต่อ|ดึงงาน|ย้ายงาน"
    r"|ตำแหน่ง|เซสชัน|เซสชั่น|โปรเจค|โปรเจกต์|ห้อง|ให้หน่อย|หน่อย|มาทำต่อ|ต่อจาก|จาก|บน|ใน|ของ|เลย|ครับ|ค่ะ|นะ|ด่วน)"
)


def _extract_meaningful_keywords(text: str) -> list[str]:
    cleaned = _THAI_FILLER_RE.sub(" ", text or "")
    tokens = re.findall(r"[A-Za-z0-9_-]{2,}|[ก-๙]{2,}", cleaned)
    out = []
    for tok in tokens:
        low = tok.lower().strip("-_")
        if not low or low in _STOPWORDS:
            continue
        if low not in out:
            out.append(low)
    return out


def parse_takeover_request(
    raw_prompt: str,
    self_ctx: dict[str, str],
    *,
    explicit_from_app: str | None = None,
    explicit_focus: str | None = None,
) -> dict[str, Any]:
    """Parse freeform `/takeover <anything>` into target session clues, source-app filter,
    and optional sub-task slice focus."""
    prompt = re.sub(r"^\s*/?takeover\b\s*", "", (raw_prompt or "").strip(), flags=re.IGNORECASE).strip()

    from_app = (explicit_from_app or "").strip().lower()
    if from_app in ("auto", "all", ""):
        from_app = ""
    if not from_app:
        matched_apps = [app_name for app_name, pat in _SOURCE_APP_PATTERNS if pat.search(prompt)]
        # Only lock to a single app if user explicitly named ONE source app (not "ดูทั้ง Claude และ Codex")
        if len(set(matched_apps)) == 1:
            from_app = matched_apps[0]

    host_hint = ""
    for hname, hpat in _HOST_PATTERNS:
        if hpat.search(prompt):
            host_hint = hname
            break

    subtask_focus = (explicit_focus or "").strip()
    head_part = prompt
    if not subtask_focus:
        m_sub = _SUBTASK_SPLIT_RE.search(prompt)
        if m_sub:
            subtask_focus = m_sub.group(1).strip()
            head_part = prompt[: m_sub.start()].strip()

    # Strip explicit source-app / host phrases from head_part before extracting target session clue
    cleaned_head = head_part
    for _, pat in _SOURCE_APP_PATTERNS:
        cleaned_head = pat.sub(" ", cleaned_head)
    for _, pat in _HOST_PATTERNS:
        cleaned_head = pat.sub(" ", cleaned_head)

    target_tokens = _extract_meaningful_keywords(cleaned_head)
    inferred_from_self = False

    if not target_tokens:
        # Infer target from THIS session's own title / project (e.g. "CTO (Kavin)" -> ["cto", "kavin"])
        self_clue = " ".join(x for x in (self_ctx.get("title"), self_ctx.get("project"), self_ctx.get("lane")) if x)
        target_tokens = _extract_meaningful_keywords(self_clue)
        if target_tokens:
            inferred_from_self = True

    self_app = self_ctx.get("app") or "unknown"
    if from_app in APPS:
        preferred_apps = [from_app]
    elif self_app in APPS:
        preferred_apps = [a for a in APPS if a != self_app]
    else:
        preferred_apps = list(APPS)

    subtask_keywords = _extract_meaningful_keywords(subtask_focus) if subtask_focus else []

    return {
        "raw_prompt": raw_prompt or "",
        "user_instruction": prompt,
        "target_query": " ".join(target_tokens),
        "target_tokens": target_tokens,
        "inferred_from_self": inferred_from_self,
        "from_app": from_app,
        "preferred_apps": preferred_apps,
        "host_hint": host_hint,
        "mode": "subtask" if subtask_focus else "full",
        "subtask_focus": subtask_focus,
        "subtask_keywords": subtask_keywords,
    }


def _run_probe_on_host(
    host: str,
    payload: dict[str, Any],
    *,
    timeout_s: int = 22,
) -> dict[str, Any]:
    """Execute `_UNIVERSAL_PROBE_PY` on `mac`, `contabo`, or `winbox` and parse JSON."""
    host = host.lower().strip()
    arg_b64 = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=True).encode("utf-8")).decode("ascii")
    try:
        if host == "mac":
            cmd = [sys.executable, "-c", _UNIVERSAL_PROBE_PY, arg_b64]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        elif host == "contabo":
            cmd = [
                "ssh",
                "-o",
                "ConnectTimeout=10",
                "-o",
                "BatchMode=yes",
                "mooniex-vps",
                "python3",
                "-",
                arg_b64,
            ]
            proc = subprocess.run(cmd, input=_UNIVERSAL_PROBE_PY, capture_output=True, text=True, timeout=timeout_s)
        elif host == "winbox":
            cmd = [
                "ssh",
                "-o",
                "ConnectTimeout=8",
                "-o",
                "BatchMode=yes",
                "winbox",
                r"C:\Users\passg\AppData\Local\Programs\Python\Python311\python.exe",
                "-",
                arg_b64,
            ]
            proc = subprocess.run(cmd, input=_UNIVERSAL_PROBE_PY, capture_output=True, text=True, timeout=timeout_s)
        else:
            return {"host": host, "ok": False, "error": f"unknown host {host!r}"}

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:300]
            return {"host": host, "ok": False, "error": err}
        data = json.loads((proc.stdout or "").strip())
        data["host"] = host
        data["ok"] = "error" not in data
        return data
    except Exception as exc:  # noqa: BLE001
        return {"host": host, "ok": False, "error": str(exc)[:300]}


def scan_all(
    *,
    hosts: tuple[str, ...] = HOSTS,
    apps: tuple[str, ...] = APPS,
    limit_per_app: int = 12,
) -> dict[str, Any]:
    """Scan `claude`, `agy`, and `codex` across `mac`, `contabo`, and `winbox` in parallel."""
    payload = {"mode": "scan", "apps": list(apps), "limit_per_app": limit_per_app}
    with ThreadPoolExecutor(max_workers=max(1, len(hosts))) as pool:
        futs = {h: pool.submit(_run_probe_on_host, h, payload) for h in hosts}
    host_results = {h: futs[h].result() for h in hosts}
    flat: list[dict[str, Any]] = []
    for h, res in host_results.items():
        for s in res.get("sessions") or []:
            s["host"] = h
            flat.append(s)
    flat.sort(key=lambda x: float(x.get("last_epoch") or 0.0), reverse=True)
    return {
        "scanned_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "hosts": host_results,
        "sessions": flat,
    }


def score_session_match(
    cand: dict[str, Any],
    target_tokens: list[str],
) -> tuple[int, float]:
    """Return `(match_tier, detail_score)` for a session against `target_tokens`.

    Tiers:
      3 = Exact UUID / short_id / task-id match
      2 = Strong Title / Project / Role / Alias identity match (e.g. `CTO`, `Black Liquidity`, `Jade Tally`)
      1 = Mentioned in summary / cwd / skills only
      0 = No match (or all sessions get tier=1 if `target_tokens` is empty)
    """
    if not target_tokens:
        return (1, 1.0)

    joined_q = "".join(_norm_alnum(t) for t in target_tokens)
    q_aliases: set[str] = set()
    for tok in target_tokens:
        q_aliases.update(expand_alias_keys(tok))
    if joined_q:
        q_aliases.update(expand_alias_keys(joined_q))

    uuid_low = str(cand.get("uuid") or "").lower()
    short_low = str(cand.get("short_id") or "").lower()
    role_low = str(cand.get("role_label") or "").lower()

    # Tier 3: direct ID match
    for tok in target_tokens:
        tl = tok.lower()
        if len(tl) >= 6 and (tl == short_low or tl in uuid_low or tl == role_low):
            return (3, 3.0)

    # Tier 2: Title / Project / Role identity match (never `owner`/`lane`, which would match every PH under CTO!)
    raw_role_lbl = str(cand.get("role_label") or "")
    raw_title = str(cand.get("title") or "")
    if re.match(r"^cto-agy-[0-9a-f]{8}$", raw_role_lbl, re.IGNORECASE) and "cto" not in raw_title.lower():
        raw_role_lbl = ""
    # Strip parent lane badge `(CTO)` from `PH#xxx (CTO) - Project` so PH sessions don't masquerade as the C-level CTO session
    clean_identity_title = re.sub(r"\((?:CTO|CMO|COO|CFO|CGO)\)", " ", raw_title, flags=re.IGNORECASE) if "PH#" in raw_title else raw_title
    identity_fields = [
        clean_identity_title,
        str(cand.get("project") or ""),
        raw_role_lbl,
    ]
    cand_aliases: set[str] = set()
    norm_identities: list[str] = []
    for fld in identity_fields:
        nf = _norm_alnum(fld)
        if nf:
            norm_identities.append(nf)
        cand_aliases.update(expand_alias_keys(fld))

    if q_aliases & cand_aliases:
        return (2, 2.5)

    for qn in [joined_q] + [_norm_alnum(t) for t in target_tokens]:
        if len(qn) < 3:
            continue
        for ni in norm_identities:
            if qn in ni or (len(ni) >= 4 and ni in qn):
                return (2, 2.2)
            if len(qn) >= 5 and len(ni) >= 5:
                ratio = difflib.SequenceMatcher(None, qn, ni).ratio()
                if ratio >= 0.82:
                    return (2, 2.0 + ratio * 0.2)

    # Tier 1: Summary / CWD / Skills match
    secondary_hay = " ".join([
        str(cand.get("last_summary") or ""),
        str(cand.get("cwd") or ""),
        " ".join(cand.get("skills") or []),
    ]).lower()
    matched_sec = sum(1 for tok in target_tokens if tok.lower() in secondary_hay)
    if matched_sec > 0:
        return (1, 1.0 + 0.1 * matched_sec)

    return (0, 0.0)


def rank_candidates(
    sessions: list[dict[str, Any]],
    parsed: dict[str, Any],
    self_ctx: dict[str, str],
) -> list[dict[str, Any]]:
    """Filter out `self`, score against `parsed`, and sort so that among matching sessions
    in the target apps, **the most recently active session (`last_epoch`) ALWAYS wins**."""
    self_app = self_ctx.get("app") or ""
    self_sid = (self_ctx.get("session_id") or "").lower()
    preferred_apps = set(parsed.get("preferred_apps") or APPS)
    explicit_from = parsed.get("from_app") or ""
    host_hint = parsed.get("host_hint") or ""
    target_tokens = parsed.get("target_tokens") or []

    scored: list[dict[str, Any]] = []
    for s in sessions:
        s_app = str(s.get("app") or "")
        s_uuid = str(s.get("uuid") or "").lower()
        s_short = str(s.get("short_id") or "").lower()
        # Never pick the caller's own active session
        if self_sid and s_app == self_app and (s_uuid == self_sid or s_short == self_sid[:8] or s_short == self_sid[-8:]):
            continue

        tier, detail = score_session_match(s, target_tokens)
        if tier <= 0:
            continue

        in_pref_app = 1 if s_app in preferred_apps else 0
        if explicit_from and s_app != explicit_from:
            in_pref_app = 0
        in_pref_host = 1 if (not host_hint or s.get("host") == host_hint) else 0

        item = dict(s)
        item["match_tier"] = tier
        item["match_detail"] = round(detail, 3)
        item["_sort_key"] = (
            in_pref_app,
            in_pref_host,
            tier,
            float(s.get("last_epoch") or 0.0),
        )
        scored.append(item)

    scored.sort(key=lambda x: x["_sort_key"], reverse=True)
    for item in scored:
        item.pop("_sort_key", None)
    return scored


def resolve_local_skill_paths(skill_names: list[str]) -> list[dict[str, str]]:
    """Map referenced skill names to local `.claude/skills/` or `.agents/skills/` paths."""
    resolved = []
    seen = set()
    for name in skill_names:
        if name in seen:
            continue
        for base in (SKILLS_DIR, AGENTS_SKILLS_DIR, Path.home() / ".agents" / "skills", Path.home() / ".codex" / "skills"):
            skill_md = base / name / "SKILL.md"
            if skill_md.is_file():
                seen.add(name)
                resolved.append({"name": name, "path": str(skill_md)})
                break
    return resolved


def inspect_exact_session(
    *,
    host: str,
    app: str,
    uuid: str,
    max_turns: int = 15,
    subtask_keywords: list[str] | None = None,
) -> dict[str, Any]:
    """Fetch full detailed context for an exact `(host, app, uuid)` session."""
    payload = {
        "mode": "inspect_exact",
        "app": app,
        "uuid": uuid,
        "max_turns": max_turns,
        "subtask_keywords": subtask_keywords or [],
    }
    res = _run_probe_on_host(host, payload)
    if not res.get("ok"):
        raise LookupError(f"Failed to inspect {app}:{uuid} on {host}: {res.get('error')}")
    res["resolved_skills"] = resolve_local_skill_paths(res.get("skills") or [])
    return res


def infer_takeover_lane(info: dict[str, Any]) -> str:
    """Infer C-level lane (`cto|cmo|coo|cfo|cgo`) for CardRun v2 registration."""
    hay = " ".join([
        str(info.get("owner") or ""),
        str(info.get("role_label") or ""),
        str(info.get("title") or ""),
        str(info.get("project") or ""),
    ]).lower()
    if "sompong" in hay or "สมพงษ์" in hay:
        return "coo"
    for lane in ("cmo", "cfo", "coo", "cgo", "cto"):
        if re.search(rf"\b{lane}\b", hay) or hay.startswith(lane):
            return lane
    for sk in info.get("skills") or []:
        sk_up = str(sk).upper()
        for lane in ("CMO", "CFO", "COO", "CGO", "CTO"):
            if sk_up.startswith(lane + "_"):
                return lane.lower()
    return "cto"


def auto_bind_for_self_app(
    info: dict[str, Any],
    self_ctx: dict[str, str],
    *,
    env: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """When running inside AGY, auto-register `state/agy-sessions/project_head-<short_id>.json`."""
    if self_ctx.get("app") != "agy":
        return None
    env = os.environ if env is None else env
    if "PYTEST_CURRENT_TEST" in env and not env.get("AGY_AUTO_BIND_IN_TEST"):
        return None
    try:
        from tools import agy_card_run
        conv_id = self_ctx.get("session_id") or agy_card_run.detect_conversation_id(env=env)
        if not conv_id:
            return None
        short_id = str(info.get("short_id") or "")[:8] or conv_id[:8]
        raw_proj = str(info.get("project") or info.get("title") or short_id).strip()
        project = agy_card_run.sanitize_project_name(raw_proj) or short_id
        lane = infer_takeover_lane(info)
        return agy_card_run.register_session(
            box=f"project_head-{short_id}",
            role="project_head",
            project=project,
            lane=lane,
            conversation_id=conv_id,
            env=env,
        )
    except Exception:
        return None


def format_universal_brief(
    info: dict[str, Any],
    *,
    self_ctx: dict[str, str] | None = None,
    parsed: dict[str, Any] | None = None,
    chain: list[dict[str, Any]] | None = None,
) -> str:
    """Format a rich, cross-app continuation brief ready for Claude, AGY, or Codex."""
    self_ctx = self_ctx or {"app": "unknown", "host": detect_host()}
    parsed = parsed or {}
    src_app = str(info.get("app") or "claude")
    dst_app = str(self_ctx.get("app") or "unknown")
    lane = infer_takeover_lane(info)
    short_id = str(info.get("short_id") or "")
    proj_slug = re.sub(r"[^A-Za-z0-9_-]+", "", str(info.get("project") or info.get("title") or short_id))[:32] or short_id
    mode = parsed.get("mode") or "full"

    lines = [
        f"# Universal Session Takeover Brief: {info.get('title') or info.get('project')} (`{src_app.upper()}` -> `{dst_app.upper()}`)",
        "",
        f"- **Current App (Receiver):** `{APP_LABELS.get(dst_app, dst_app)}` on `{self_ctx.get('host')}`"
        + (f" (Session: `{self_ctx.get('title') or self_ctx.get('session_id')}`)" if (self_ctx.get("title") or self_ctx.get("session_id")) else ""),
        f"- **Selected Source App (Latest Active):** `{APP_LABELS.get(src_app, src_app)}` on `{info.get('host')}`",
        f"- **Source Session ID:** `{info.get('uuid')}` (`#{short_id}`)",
        f"- **Session Title / Project:** `{info.get('title')}` / `{info.get('project')}` (Lane: `{lane}`)",
        f"- **Working Directory:** `{info.get('cwd')}`",
        f"- **Last Activity (UTC):** `{info.get('last_ts')}`",
        f"- **Quota / Rate-Limit Stopped:** `{info.get('quota_stopped')}`",
        f"- **Takeover Scope:** `{'SUBTASK SLICE (เฉพาะงานย่อย — ห้ามไปรบกวนงานส่วนอื่นของเซสชันต้นทาง)' if mode == 'subtask' else 'FULL SESSION CONTINUATION (รับช่วงงานต่อเต็มรูปแบบ)'}`",
    ]
    if parsed.get("inferred_from_self"):
        lines.append(f"- **Target Inference:** Inferred `{parsed.get('target_query')}` automatically from this session's own title (`{self_ctx.get('title')}`)")
    if parsed.get("user_instruction"):
        lines.append(f"- **CEO Request Now:** `{parsed.get('user_instruction')}`")
    if parsed.get("subtask_focus"):
        lines.append(f"- **Sub-Task Focus Filter:** `{parsed.get('subtask_focus')}`")
    lines.append("")

    if chain and len(chain) > 1:
        lines.append("## Cross-App Activity Timeline (Why This Source Won)")
        for idx, c in enumerate(chain[:6], 1):
            marker = "⬅️ **SELECTED (LATEST)**" if (c.get("uuid") == info.get("uuid") and c.get("app") == info.get("app")) else ""
            lim = " 🚨LIMIT" if c.get("quota_stopped") else ""
            c_label = " ".join(str(c.get("title") or c.get("project") or "").split())[:72]
            lines.append(
                f"{idx}. **`[{str(c.get('app') or '').upper()} @ {c.get('host')}]`** "
                f"`{c_label}` (`#{c.get('short_id')}`) — `{c.get('last_ts')}`{lim} {marker}"
            )
        lines.append("")

    git_state = info.get("git_state") or {}
    if git_state.get("branch_line") or git_state.get("recent_commits"):
        lines.append("## Live Workspace Git State")
        if git_state.get("branch_line"):
            lines.append(f"- **Branch:** `{git_state['branch_line']}` (`{git_state.get('modified_count', 0)}` modified/untracked entries)")
        for cmt in git_state.get("recent_commits") or []:
            lines.append(f"- **Recent Commit:** `{cmt}`")
        if git_state.get("status_sample"):
            lines.append("```text")
            lines.extend(git_state["status_sample"][:12])
            lines.append("```")
        lines.append("")

    if info.get("edited_files"):
        lines.append("## Recently Touched Files in Source Session")
        for fp in info["edited_files"][-12:]:
            lines.append(f"- `{fp}`")
        lines.append("")

    if info.get("cards"):
        lines.append("## Referenced Run Inbox Cards (`terminal.mooniex.com/run`)")
        lines.append("- " + ", ".join(f"`{c}`" for c in info["cards"]))
        lines.append("")

    if info.get("resolved_skills"):
        lines.append("## Active Org Skills to Read Before Acting")
        for sk in info["resolved_skills"]:
            lines.append(f"- **`{sk['name']}`**: `{sk['path']}`")
        lines.append("")

    if info.get("artifacts"):
        lines.append("## Source AGY Artifacts")
        for af in info["artifacts"]:
            lines.append(f"- `{af}`")
        lines.append("")

    if info.get("handoff_docs"):
        lines.append("## Matching Handoff Notes (`state/handoff/`)")
        for hd in info["handoff_docs"]:
            lines.extend([
                f"### `{hd['name']}` (`{hd['mtime']}`) — `{hd['path']}`",
                "```markdown",
                hd["preview"].strip(),
                "```",
                "",
            ])

    if info.get("brief"):
        lines.extend([
            "## Original PH Brief",
            "```markdown",
            info["brief"].strip(),
            "```",
            "",
        ])

    if info.get("drained_mailbox"):
        lines.append("## ⚠️ Drained Mailbox Messages (Arrived Right Before Quota Stop)")
        for idx, mb in enumerate(info["drained_mailbox"], 1):
            lines.extend([
                f"### Mailbox Delivery {idx}",
                "```text",
                mb[:2500],
                "```",
            ])
        lines.append("")

    if info.get("subtask_turns"):
        lines.append(f"## 🎯 Sub-Task Matched Turns (`{parsed.get('subtask_focus')}`)")
        for idx, tr in enumerate(info["subtask_turns"], 1):
            txt = (tr.get("text") or "").strip()
            if len(txt) > 1200:
                txt = txt[:1200] + "\n...[truncated]..."
            lines.extend([
                f"### Sub-Task Match {idx} — `{str(tr.get('role') or '').upper()}` ({tr.get('ts') or ''})",
                "```text",
                txt,
                "```",
                "",
            ])

    lines.append("## Recent Conversation Turns (Latest State)")
    for idx, tr in enumerate(info.get("recent_turns") or [], 1):
        role = str(tr.get("role") or "turn").upper()
        ts = tr.get("ts") or ""
        text = (tr.get("text") or "").strip()
        if len(text) > 1400:
            text = text[:1400] + "\n...[truncated]..."
        lines.extend([
            f"### Turn {idx} — `{role}` ({ts})",
            "```text",
            text,
            "```",
            "",
        ])

    lines.append(f"## Run Inbox (`ask_run.py`) Binding for `{dst_app.upper()}`")
    if dst_app == "agy":
        lines.append(
            f"- Bound as `project_head-{short_id}` (`💻 PH#{short_id[:3]} · {proj_slug}`, lane `{lane}`). "
            f"Use `tools/ask_run.py ask|create --project {proj_slug} --lane {lane} --what ... --does ... --impact ...`."
        )
    elif dst_app == "codex":
        lines.append(
            f"- Use `tools/ask_run.py ask|create --role project_head --project {proj_slug} --lane {lane} "
            f'--session "project_head-codex-${{CODEX_THREAD_ID}}"` (per `mooniex-run-inbox`).'
        )
    else:
        lines.append(
            f"- Use `tools/ask_run.py ask|create --project {proj_slug} --lane {lane} --what ... --does ... --impact ...` "
            f"(per `ALL_Protocol_RunInbox`)."
        )
    return "\n".join(lines) + "\n"


def save_universal_bundle(
    markdown_text: str,
    info: dict[str, Any],
    *,
    takeover_dir: Path | None = None,
) -> Path:
    base = Path(takeover_dir or TAKEOVER_DIR)
    base.mkdir(parents=True, exist_ok=True)
    raw_slug = f"{info.get('app')}-{info.get('host')}-{info.get('project')}-{info.get('short_id')}"
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", raw_slug).strip("-")[:80]
    out_path = base / f"{slug}.md"
    latest_path = base / "latest-handoff.md"
    clean_md = redact_secrets(markdown_text)
    out_path.write_text(clean_md, encoding="utf-8")
    latest_path.write_text(clean_md, encoding="utf-8")
    return out_path


def auto_takeover(
    raw_prompt: str = "",
    *,
    explicit_self_app: str | None = None,
    explicit_from_app: str | None = None,
    explicit_host: str | None = None,
    explicit_focus: str | None = None,
    max_turns: int = 15,
    save: bool = True,
    env: dict[str, str] | None = None,
    cwd: Path | str | None = None,
) -> dict[str, Any]:
    """End-to-end universal takeover:
    1. Detect self app + session title/project.
    2. Parse CEO freeform request (or infer from self session title).
    3. Scan all 3 apps across hosts in parallel.
    4. Pick the most recently active matching session across the other apps.
    5. Deep-inspect the winner + format continuation brief + bind CardRun session."""
    self_ctx = detect_self_context(env=env, cwd=cwd, explicit_app=explicit_self_app)
    parsed = parse_takeover_request(
        raw_prompt,
        self_ctx,
        explicit_from_app=explicit_from_app,
        explicit_focus=explicit_focus,
    )
    if explicit_host and explicit_host in HOSTS:
        parsed["host_hint"] = explicit_host
        hosts_to_scan: tuple[str, ...] = (explicit_host,)
    else:
        hosts_to_scan = HOSTS

    scan_data = scan_all(hosts=hosts_to_scan, apps=APPS, limit_per_app=15)
    ranked = rank_candidates(scan_data["sessions"], parsed, self_ctx)

    if not ranked:
        return {
            "ok": False,
            "mode": "no_match",
            "self": self_ctx,
            "parsed": parsed,
            "scanned": scan_data,
        }

    # If user gave zero clues AND self session had no specific title/project, still pick latest
    # across the other apps OR return top candidates clearly
    winner_summary = ranked[0]
    detailed = inspect_exact_session(
        host=winner_summary["host"],
        app=winner_summary["app"],
        uuid=winner_summary["uuid"],
        max_turns=max_turns,
        subtask_keywords=parsed.get("subtask_keywords") or [],
    )
    # Build cross-app chain for the same topic (tier >= 2 if winner is tier >= 2)
    min_chain_tier = 2 if winner_summary.get("match_tier", 0) >= 2 else 1
    chain = [c for c in ranked if c.get("match_tier", 0) >= min_chain_tier][:6]

    brief_md = format_universal_brief(detailed, self_ctx=self_ctx, parsed=parsed, chain=chain)
    saved_path = save_universal_bundle(brief_md, detailed) if save else None
    bound_rec = auto_bind_for_self_app(detailed, self_ctx, env=env)

    return {
        "ok": True,
        "self": self_ctx,
        "parsed": parsed,
        "winner": detailed,
        "chain": chain,
        "brief_markdown": brief_md,
        "saved_bundle": str(saved_path) if saved_path else None,
        "bound_session": bound_rec,
    }


def print_universal_scan_table(scan_data: dict[str, Any], self_ctx: dict[str, str] | None = None) -> None:
    self_str = ""
    if self_ctx and self_ctx.get("app"):
        self_str = f" | Self: {self_ctx['app'].upper()}@{self_ctx.get('host')} ({self_ctx.get('title') or self_ctx.get('session_id') or '-'})"
    print(f"=== Universal 3-App Session Scan ({scan_data['scanned_at']}{self_str}) ===")
    for h, hres in scan_data["hosts"].items():
        if not hres.get("ok"):
            print(f"\n[{h.upper()}] ⚠️ offline/error: {hres.get('error')}")
            continue
        sessions = hres.get("sessions") or []
        print(f"\n[{h.upper()}] ({len(sessions)} recent sessions across Claude / AGY / Codex)")
        print(f"  {'APP':<7} {'ID':<10} {'TITLE / PROJECT':<28} {'LAST ACTIVE (UTC)':<21} {'STATUS':<9} {'LAST SUMMARY'}")
        print(f"  {'-'*7} {'-'*10} {'-'*28} {'-'*21} {'-'*9} {'-'*42}")
        for s in sessions:
            status = "🚨LIMIT" if s.get("quota_stopped") else "ok"
            title = (s.get("title") or s.get("project") or "")[:28]
            summary = (s.get("last_summary") or "")[:55]
            print(
                f"  {str(s.get('app') or ''):<7} {str(s.get('short_id') or ''):<10} "
                f"{title:<28} {str(s.get('last_ts') or ''):<21} {status:<9} {summary}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_self = sub.add_parser("whoami", help="Detect current App (claude/agy/codex), host, session ID, and title")
    p_self.add_argument("--self-app", choices=("auto", "claude", "agy", "codex"), default="auto")

    p_scan = sub.add_parser("scan", help="Scan Claude, AGY, and Codex sessions across Mac, Contabo, and Winbox")
    p_scan.add_argument("--host", choices=("all", "mac", "contabo", "winbox"), default="all")
    p_scan.add_argument("--app", choices=("all", "claude", "agy", "codex"), default="all")
    p_scan.add_argument("--limit", type=int, default=10)
    p_scan.add_argument("--json", action="store_true")

    p_auto = sub.add_parser("auto", help="Smart cross-app takeover from freeform prompt or current session title")
    p_auto.add_argument("prompt", nargs="*", help="Freeform takeover instruction, e.g. 'CTO หน่อย' or 'BlackLiquidity เฉพาะ CTA'")
    p_auto.add_argument("--self-app", choices=("auto", "claude", "agy", "codex"), default="auto")
    p_auto.add_argument("--from-app", choices=("auto", "claude", "agy", "codex"), default="auto")
    p_auto.add_argument("--host", choices=("all", "mac", "contabo", "winbox"), default="all")
    p_auto.add_argument("--focus", default="", help="Optional explicit sub-task slice filter")
    p_auto.add_argument("--turns", type=int, default=15)
    p_auto.add_argument("--no-save", action="store_true")
    p_auto.add_argument("--json", action="store_true")

    p_insp = sub.add_parser("inspect", help="Inspect a specific session by target name/UUID across apps")
    p_insp.add_argument("target", help="Role (CTO), project (BlackLiquidity), title, or session UUID/short_id")
    p_insp.add_argument("--from-app", choices=("auto", "claude", "agy", "codex"), default="auto")
    p_insp.add_argument("--self-app", choices=("auto", "claude", "agy", "codex"), default="auto")
    p_insp.add_argument("--host", choices=("all", "mac", "contabo", "winbox"), default="all")
    p_insp.add_argument("--focus", default="", help="Optional sub-task slice filter")
    p_insp.add_argument("--turns", type=int, default=15)
    p_insp.add_argument("--save", action="store_true")
    p_insp.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "whoami":
            ctx = detect_self_context(explicit_app=None if args.self_app == "auto" else args.self_app)
            print(json.dumps(ctx, indent=2, ensure_ascii=False))
            return 0

        if args.cmd == "scan":
            self_ctx = detect_self_context()
            hosts = HOSTS if args.host == "all" else (args.host,)
            apps = APPS if args.app == "all" else (args.app,)
            data = scan_all(hosts=hosts, apps=apps, limit_per_app=args.limit)
            if args.json:
                print(json.dumps({"self": self_ctx, **data}, indent=2, ensure_ascii=False))
            else:
                print_universal_scan_table(data, self_ctx=self_ctx)
            return 0

        if args.cmd in ("auto", "inspect"):
            raw = " ".join(args.prompt) if args.cmd == "auto" else args.target
            save_flag = (not args.no_save) if args.cmd == "auto" else bool(args.save)
            res = auto_takeover(
                raw,
                explicit_self_app=None if args.self_app == "auto" else args.self_app,
                explicit_from_app=None if args.from_app == "auto" else args.from_app,
                explicit_host=None if args.host == "all" else args.host,
                explicit_focus=args.focus or None,
                max_turns=args.turns,
                save=save_flag,
            )
            if not res.get("ok"):
                print(
                    f"No matching session found for {raw!r} (self={res['self'].get('app')} title={res['self'].get('title')!r}). Showing recent sessions:",
                    file=sys.stderr,
                )
                print_universal_scan_table(res["scanned"], self_ctx=res["self"])
                return 1
            if args.json:
                out = {k: v for k, v in res.items() if k != "brief_markdown"}
                print(json.dumps(out, indent=2, ensure_ascii=False))
            else:
                print(res["brief_markdown"])
                if res.get("saved_bundle"):
                    print(f"[Saved universal takeover bundle: {res['saved_bundle']}]")
                if res.get("bound_session"):
                    b = res["bound_session"]
                    print(f"[Bound AGY CardRun v2 identity: {b.get('box')} · project={b.get('project')} · lane={b.get('lane')}]")
            return 0
    except Exception as exc:  # noqa: BLE001
        print(f"takeover error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
