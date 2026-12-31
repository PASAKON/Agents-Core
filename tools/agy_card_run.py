#!/usr/bin/env python3
"""CardRun requester & automatic session wake for Antigravity (AGY) CLI / IDE.

Bridges MoonieX Run Inbox (`tools/ask_run.py`, `terminal.mooniex.com/run`) and
`tools/mail_wake.py` to standalone, interactive, and `/takeover` AGY sessions across
Contabo, Mac, and Winbox — with zero Claude Code ($20 Pro) usage.

How it works:
1. Raising a card from AGY (`create` or `ask`):
   - Auto-detects the active AGY `--conversation <uuid>` (from `--conversation`,
     `AGY_CONVERSATION_ID`, or the newest `<uuid>` directory in
     `~/.gemini/antigravity/brain/`).
   - Auto-fills `--role` (default `cto` or `CXO_ROLE`/`AGY_ROLE`) and
     `--session <role>-<sid>` (default `<role>-agy-<uuid[:8]>`), so `ask_run.py`
     works out of the box without `cxo-claude.sh` env vars.
   - Registers `state/agy-sessions/<box>.json` binding the mailbox `<box>` to
     the AGY `conversation_id`, working directory, model, and mode.
   - Submits the Command Card (`RUN-...`) or Question Card (`Q-...` / `QG-...`)
     through `tools/ask_run.py`.
2. Automatic session wake when the CEO taps Run / Deny / Answer on `/run`:
   - On Contabo (the Hub): Console's `notify.js` drops the result letter into
     `state/inbox/<box>/` and runs `python -m tools.mail_wake <box>`.
     `mail_wake.py` detects `state/agy-sessions/<box>.json` and spawns a
     detached runner (`--run-agy`) that drains the letter (with full CEO notes
     and command output tail) and resumes the exact AGY conversation via
     `agy -p "<result>" --conversation <uuid>` with automatic model quota
     fallback (`claude-opus-5-5-high` -> `gemini-4-argon-high` ->
     `claude-sonnet-5-5-high` -> `gemini-3.8-flash-high`).
   - On Mac or Winbox (Peer Hosts): `create` and `ask` automatically spawn a
     detached background watcher (`watch <card_id> --box <box>`) that polls
     the hub (`ask_run.wait_result`), writes the verified result letter into the
     local `state/inbox/<box>/`, and wakes the local AGY conversation the moment
     the card finishes.
"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mailbox  # noqa: E402
from tools import ask_run, ph_brain  # noqa: E402

AGY_SESSIONS_DIR = ROOT / "state" / "agy-sessions"
DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"
DEFAULT_CLI_BRAIN_DIR = Path.home() / ".gemini" / "antigravity-cli" / "brain"
DEFAULT_CLI_CONV_DIR = Path.home() / ".gemini" / "antigravity-cli" / "conversations"

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_BOX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_CARD_ID_RE = re.compile(r"^(?:RUN-[A-Za-z0-9][A-Za-z0-9-]{3,63}|Q(?:G)?-[0-9]{8}-[0-9]{4}-[0-9a-f]{4})$")
_PROJECT_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_LEGACY_CXO_AGY_RE = re.compile(r"^(?:cto|cmo|coo|cfo|cgo|cawo)-agy-([A-Za-z0-9._-]+)$", re.IGNORECASE)
_CXO_LANES = ("cto", "cmo", "coo", "cfo", "cgo", "cawo")
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

DEFAULT_MODEL = ph_brain.PRIMARY_MODEL
DEFAULT_MODE = "accept-edits"
WAKE_TIMEOUT_S = 300
NOTE_MAX = 2000
TAIL_MAX_CHARS = 3000


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_host(env: dict | None = None) -> str:
    """Return canonical host id (`contabo`, `mac`, `winbox`)."""
    env = os.environ if env is None else env
    h = (env.get("ORG_HOST") or "").strip().lower()
    if h in ("contabo", "mac", "winbox"):
        return h
    if sys.platform == "darwin":
        return "mac"
    if sys.platform == "win32":
        return "winbox"
    return "contabo"


def detect_conversation_id(
    explicit: str | None = None,
    *,
    env: dict | None = None,
    brain_dir: Path | None = None,
) -> str | None:
    """Resolve active AGY conversation UUID from flag, env, or ~/.gemini/antigravity(-cli)/brain/."""
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.environ if env is None else env
    for key in ("AGY_CONVERSATION_ID", "ANTIGRAVITY_CONVERSATION_ID"):
        val = (env.get(key) or "").strip()
        if val:
            return val
    raw_meta = (env.get("ANTIGRAVITY_SOURCE_METADATA") or "").strip()
    if raw_meta:
        try:
            meta = json.loads(raw_meta)
            meta_cid = ((meta.get("tool") or {}).get("conversationId") or "").strip()
            if meta_cid:
                return meta_cid
        except (ValueError, AttributeError):
            pass

    search_dirs: list[Path] = []
    if brain_dir is not None:
        search_dirs.append(Path(brain_dir))
    else:
        app_data = (env.get("ANTIGRAVITY_APP_DATA_DIR") or "").strip()
        if app_data:
            search_dirs.append(Path(app_data) / "brain")
        search_dirs.extend([DEFAULT_BRAIN_DIR, DEFAULT_CLI_BRAIN_DIR, DEFAULT_CLI_CONV_DIR])

    candidates: list[tuple[float, str]] = []
    for base in search_dirs:
        if not base.is_dir():
            continue
        try:
            for child in base.iterdir():
                if child.is_symlink():
                    continue
                if child.is_dir() and _UUID_RE.fullmatch(child.name):
                    try:
                        candidates.append((child.stat().st_mtime, child.name))
                    except OSError:
                        continue
                elif child.is_file() and child.suffix == ".pb" and _UUID_RE.fullmatch(child.stem):
                    try:
                        candidates.append((child.stat().st_mtime, child.stem))
                    except OSError:
                        continue
        except OSError:
            continue
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


def find_session_by_conversation(
    conversation_id: str | None,
    sessions_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Find the active `state/agy-sessions/*.json` matching `conversation_id`,
    preferring `project_head-*` records with a `project` over legacy `cto-agy-*` records."""
    cid = (conversation_id or "").strip()
    if not cid:
        return None
    base = Path(sessions_dir or AGY_SESSIONS_DIR)
    if base.is_symlink() or not base.is_dir():
        return None
    matches: list[tuple[int, str, dict[str, Any]]] = []
    for path in base.glob("*.json"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("parked"):
            continue
        if str(data.get("conversation_id") or "").strip() != cid:
            continue
        box = str(data.get("box") or path.stem)
        role = str(data.get("role") or "").lower()
        is_ph = role == "project_head" or box.startswith("project_head-")
        has_named_sid = is_ph and not box.startswith("project_head-agy-")
        has_project = bool(data.get("project"))
        score = (4 if has_named_sid else 2 if is_ph else 0) + (1 if has_project else 0)
        matches.append((score, str(data.get("updated_at") or ""), data))
    if not matches:
        return None
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return matches[0][2]


def sanitize_project_name(raw: str | None) -> str | None:
    """Return a Console-valid project identifier (`/^[A-Za-z0-9_-]{1,40}$/`) or None."""
    if not raw:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "", str(raw).strip())[:40]
    return cleaned if cleaned and _PROJECT_RE.fullmatch(cleaned) else None


def normalize_lane(raw: str | None) -> str | None:
    """Return canonical C-level lane (`cto|cmo|coo|cfo|cgo|cawo`) or None."""
    val = (raw or "").strip().lower()
    return val if val in _CXO_LANES else None


def resolve_identity(
    session: str | None = None,
    role: str | None = None,
    conversation_id: str | None = None,
    *,
    env: dict | None = None,
    brain_dir: Path | None = None,
    cwd: Path | None = None,
    sessions_dir: Path | None = None,
) -> tuple[str, str, str, str | None]:
    """Return `(box, role, session_id, conversation_id)` for an AGY session.

    Per CEO rule (2026-11-16): AGY sessions never send cards as CTO or CMO; they send
    as `project_head` (`💻 PH#<id> · <Project>`) unless an explicit non-AGY C-level
    session (`cmo-e785343f`) is passed directly.
    """
    env = os.environ if env is None else env
    conv_id = detect_conversation_id(conversation_id, env=env, brain_dir=brain_dir)

    # Worker guard: if running as a delegated worker (env WORKER_TASK_ID or inside a worker worktree),
    # resolve as the worker role + task id so ask_run's role gates enforce worker boundaries.
    worker_task = (env.get("WORKER_TASK_ID") or "").strip()
    worker_role = (env.get("WORKER_ROLE") or "").strip().lower()
    if not worker_task and (cwd is not None or (env is os.environ and "PYTEST_CURRENT_TEST" not in env)):
        wt = ask_run._detect_worktree_worker(cwd)
        if wt:
            worker_role, worker_task = wt[0], wt[1]
    if worker_task and not session and not role:
        w_role = worker_role or "dev"
        return f"{w_role}-{worker_task}", w_role, worker_task, conv_id

    explicit_session = (session or env.get("ORG_SESSION_ID") or env.get("ORG_SESSION_NAME") or "").strip()
    explicit_role = (role or env.get("CXO_ROLE") or env.get("ORG_ROLE") or env.get("AGY_ROLE") or "").strip().lower()

    if explicit_session:
        part_role, sep, part_sid = explicit_session.partition("-")
        if sep and part_role and part_sid:
            p_role = part_role.lower()
            if p_role in ("project_head", "ph"):
                return f"project_head-{part_sid}", "project_head", part_sid, conv_id
            resolved_role = explicit_role or p_role
            if explicit_session.startswith(resolved_role + "-"):
                box = explicit_session
                sid = explicit_session[len(resolved_role) + 1 :]
            else:
                box = f"{resolved_role}-{explicit_session}"
                sid = explicit_session
            return box, resolved_role, sid, conv_id
        sid = explicit_session
        resolved_role = explicit_role if explicit_role and explicit_role not in _CXO_LANES else "project_head"
        return f"{resolved_role}-{sid}", resolved_role, sid, conv_id

    # Check if this conversation_id is already bound in state/agy-sessions/
    if conv_id and (sessions_dir is not None or "PYTEST_CURRENT_TEST" not in os.environ or env.get("AGY_AUTO_BIND_IN_TEST")):
        bound = find_session_by_conversation(conv_id, sessions_dir=sessions_dir)
        if bound:
            b_box = str(bound.get("box") or "")
            b_sid = str(bound.get("session_id") or "")
            if b_box.startswith("project_head-") and b_sid:
                return b_box, "project_head", b_sid, conv_id

    env_sid = (env.get("CXO_SESSION_ID") or env.get("CTO_SESSION_ID") or "").strip()
    if env_sid:
        for prefix in ("project_head-", "ph-", "cto-", "cmo-", "coo-", "cfo-", "cgo-", "cawo-"):
            if env_sid.startswith(prefix):
                env_sid = env_sid[len(prefix) :]
                break
        sid = env_sid
    elif conv_id:
        short = re.sub(r"[^A-Za-z0-9._-]", "", conv_id[:8]) or "session"
        sid = f"agy-{short}"
    else:
        sid = "agy-main"
    resolved_role = "project_head"
    box = f"{resolved_role}-{sid}"
    return box, resolved_role, sid, conv_id


def _validate_box(box: str) -> str:
    clean = (box or "").strip()
    if not _BOX_RE.fullmatch(clean):
        raise ValueError(f"invalid mailbox name {box!r}")
    return clean


def session_path(box: str, sessions_dir: Path | None = None) -> Path:
    clean = _validate_box(box)
    base = Path(sessions_dir or AGY_SESSIONS_DIR)
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{clean}.json"


def load_session(box: str, sessions_dir: Path | None = None) -> dict[str, Any] | None:
    """Read `state/agy-sessions/<box>.json` safely (refuses symlinks)."""
    try:
        clean = _validate_box(box)
    except ValueError:
        return None
    base = Path(sessions_dir or AGY_SESSIONS_DIR)
    if base.is_symlink():
        return None
    path = base / f"{clean}.json"
    if not path.is_file():
        m_leg = _LEGACY_CXO_AGY_RE.fullmatch(clean)
        if m_leg:
            path = base / f"project_head-agy-{m_leg.group(1)}.json"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("parked"):
        return None
    conv_id = str(data.get("conversation_id") or "").strip()
    if not conv_id:
        return None
    return data


def register_session(
    *,
    box: str | None = None,
    role: str | None = None,
    project: str | None = None,
    lane: str | None = None,
    conversation_id: str | None = None,
    model: str | None = None,
    mode: str | None = None,
    cwd: str | Path | None = None,
    add_dirs: list[str] | None = None,
    card_id: str | None = None,
    sessions_dir: Path | None = None,
    env: dict | None = None,
    brain_dir: Path | None = None,
) -> dict[str, Any]:
    """Create or update `state/agy-sessions/<box>.json`."""
    resolved_box, resolved_role, sid, conv_id = resolve_identity(
        session=box,
        role=role,
        conversation_id=conversation_id,
        env=env,
        brain_dir=brain_dir,
        sessions_dir=sessions_dir,
    )
    existing = load_session(resolved_box, sessions_dir=sessions_dir) or {}
    final_conv = conv_id or existing.get("conversation_id")
    if not final_conv:
        raise ValueError(
            f"cannot determine AGY conversation_id for {resolved_box}; "
            "pass --conversation <uuid> or set AGY_CONVERSATION_ID"
        )
    sib_by_conv = find_session_by_conversation(final_conv, sessions_dir=sessions_dir) or {}
    work_dir = str(Path(cwd or existing.get("cwd") or sib_by_conv.get("cwd") or Path.cwd()).resolve())
    dirs = list(add_dirs or existing.get("add_dirs") or [work_dir, str(ROOT)])
    dedup_dirs: list[str] = []
    for d in dirs:
        if d and d not in dedup_dirs:
            dedup_dirs.append(d)

    cards = list(existing.get("cards") or [])
    if card_id and card_id not in cards:
        cards.append(card_id)
        cards = cards[-50:]

    env_map = ({} if "PYTEST_CURRENT_TEST" in os.environ else os.environ) if env is None else env
    ls_address = (env_map.get("ANTIGRAVITY_LS_ADDRESS") or existing.get("ls_address") or sib_by_conv.get("ls_address") or "").strip() or None
    csrf_token = (env_map.get("ANTIGRAVITY_CSRF_TOKEN") or existing.get("csrf_token") or sib_by_conv.get("csrf_token") or "").strip() or None
    agentapi_exe = (env_map.get("ANTIGRAVITY_AGENTAPI_EXE") or existing.get("agentapi_exe") or sib_by_conv.get("agentapi_exe") or "").strip() or None
    project_id = (env_map.get("ANTIGRAVITY_PROJECT_ID") or existing.get("project_id") or sib_by_conv.get("project_id") or "").strip() or None
    app_data_dir = (env_map.get("ANTIGRAVITY_APP_DATA_DIR") or existing.get("app_data_dir") or sib_by_conv.get("app_data_dir") or "").strip() or None
    trajectory_id = (env_map.get("ANTIGRAVITY_TRAJECTORY_ID") or existing.get("trajectory_id") or sib_by_conv.get("trajectory_id") or "").strip() or None

    resolved_project = sanitize_project_name(
        project
        or existing.get("project")
        or sib_by_conv.get("project")
        or env_map.get("AGY_PROJECT")
    )
    resolved_lane = normalize_lane(
        lane
        or existing.get("lane")
        or sib_by_conv.get("lane")
        or env_map.get("AGY_LANE")
        or (role if normalize_lane(role) else None)
        or env_map.get("AGY_ROLE")
    )

    # When invoked from a PreInvocation hook (where ANTIGRAVITY_LS_ADDRESS is not in os.environ),
    # inherit LS connection details from any sibling active session on the same host.
    if (not ls_address or not csrf_token) and "PYTEST_CURRENT_TEST" not in os.environ:
        base_dir = Path(sessions_dir or AGY_SESSIONS_DIR)
        if base_dir.is_dir() and not base_dir.is_symlink():
            for sib in sorted(base_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                if sib.is_symlink():
                    continue
                with contextlib.suppress(OSError, ValueError):
                    sdata = json.loads(sib.read_text(encoding="utf-8"))
                    if isinstance(sdata, dict) and sdata.get("ls_address") and sdata.get("csrf_token"):
                        ls_address = ls_address or str(sdata["ls_address"])
                        csrf_token = csrf_token or str(sdata["csrf_token"])
                        agentapi_exe = agentapi_exe or sdata.get("agentapi_exe")
                        project_id = project_id or sdata.get("project_id")
                        app_data_dir = app_data_dir or sdata.get("app_data_dir")
                        break

    record: dict[str, Any] = {
        **existing,
        "box": resolved_box,
        "role": resolved_role,
        "session_id": sid,
        "conversation_id": final_conv,
        "host": detect_host(env),
        "cwd": work_dir,
        "model": model or existing.get("model") or DEFAULT_MODEL,
        "mode": mode or existing.get("mode") or DEFAULT_MODE,
        "add_dirs": dedup_dirs,
        "cards": cards,
        "parked": False,
        "created_at": existing.get("created_at") or _now_iso(),
        "updated_at": _now_iso(),
    }
    if resolved_project:
        record["project"] = resolved_project
    if resolved_lane:
        record["lane"] = resolved_lane
    if ls_address:
        record["ls_address"] = ls_address
    if csrf_token:
        record["csrf_token"] = csrf_token
    if agentapi_exe:
        record["agentapi_exe"] = agentapi_exe
    if project_id:
        record["project_id"] = project_id
    if app_data_dir:
        record["app_data_dir"] = app_data_dir
    if trajectory_id:
        record["trajectory_id"] = trajectory_id

    path = session_path(resolved_box, sessions_dir=sessions_dir)
    if path.is_symlink():
        raise OSError(f"refusing symlinked session file {path}")
    tmp = path.with_suffix(f".json.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    tmp.replace(path)
    return record


def extract_letter_extras(letter: dict[str, Any], shown_body: str = "") -> str:
    """Return full CEO notes and command output tail not already shown in `shown_body`."""
    lines: list[str] = []
    frm = letter.get("from")
    is_run_inbox = isinstance(frm, dict) and frm.get("role") == "run-inbox"

    if is_run_inbox:
        notes: list[tuple[str, str, str]] = []
        ans = letter.get("answer")
        if isinstance(ans, dict) and isinstance(ans.get("text"), str) and ans["text"].strip():
            notes.append(("note", str(letter.get("id") or "?"), ans["text"]))
        questions = letter.get("questions")
        if isinstance(questions, list):
            for q in questions:
                if isinstance(q, dict):
                    q_ans = q.get("answer")
                    if isinstance(q_ans, dict) and isinstance(q_ans.get("text"), str) and q_ans["text"].strip():
                        notes.append(("note", str(q.get("id") or "?"), q_ans["text"]))
        if isinstance(letter.get("question"), str) and letter["question"].strip():
            # For an ask-back letter, `question` is the CEO's question; for a Q- card, `body` already holds it
            if letter.get("kind") == "ask_back" or " asks on " in shown_body:
                notes.append(("question", str(letter.get("id") or "?"), letter["question"]))
        if isinstance(letter.get("comment"), str) and letter["comment"].strip():
            notes.append(("note", str(letter.get("card_id") or letter.get("id") or "?"), letter["comment"]))
        if isinstance(letter.get("cancel_reason"), str) and letter["cancel_reason"].strip():
            notes.append(("cancel reason", str(letter.get("id") or letter.get("card_id") or "?"), letter["cancel_reason"]))

        for what, card, text in notes:
            if text in shown_body:
                continue
            clean = text[:NOTE_MAX].encode("utf-8", "replace").decode("utf-8")
            lines.append(f"    > CEO {what} in full ({card}):")
            lines.extend(f"    > {ln}" for ln in clean.splitlines())
            if len(text) > NOTE_MAX:
                lines.append(f"    > ...[cut at {NOTE_MAX} of {len(text)} chars]")

    if is_run_inbox:
        img_paths = ask_run.ensure_record_comment_images(letter, best_effort=True)
        if img_paths:
            img_line = ask_run.format_attached_images_line(img_paths)
            if img_line and img_line not in shown_body:
                lines.append(f"    {img_line}")

    tail = letter.get("tail") or letter.get("output_tail")
    if isinstance(tail, str) and tail.strip() and tail.strip() not in shown_body:
        clean_tail = tail.strip()
        if len(clean_tail) > TAIL_MAX_CHARS:
            clean_tail = "...[truncated]\n" + clean_tail[-TAIL_MAX_CHARS:]
        lines.append("    --- command output tail ---")
        lines.extend(f"    {ln}" for ln in clean_tail.splitlines())

    return ("\n" + "\n".join(lines)) if lines else ""


def format_wake_prompt(box: str, letters: list[dict[str, Any]]) -> str:
    """Build the prompt sent to `agy --conversation <uuid>` when woken by mailbox letters."""
    blocks: list[str] = []
    peer_senders: list[str] = []
    for lt in letters:
        frm = lt.get("from") if isinstance(lt.get("from"), dict) else {}
        frm_role = str(frm.get("role") or "").strip()
        frm_sid = str(frm.get("session_id") or "").strip()
        if frm_role and frm_role not in ("run-inbox", "hub") and frm_sid:
            s_box = f"{frm_role}-{frm_sid}"
            if s_box not in peer_senders:
                peer_senders.append(s_box)
        tag_prefix = "[RUN-INBOX CARD RESULT] " if frm_role == "run-inbox" else ""
        head = " ".join(
            f"{tag_prefix}[{lt.get('id', '?')}] {str(lt.get('kind') or 'message').upper()} from "
            f"{frm.get('role', '?')} {frm.get('session_id', '?')} · {lt.get('sent_at', '')}".split()
        )
        body = str(lt.get("body") or "")
        extra = extract_letter_extras(lt, body)
        blocks.append(f"{head}\n{body}{extra}")

    joined = "\n\n".join(blocks)
    if len(joined) > 6000:
        note = f"\n…[cut at 6000 chars; full letters are in state/inbox/{box}/read/]"
        joined = joined[: 6000 - len(note)] + note

    reply_block = ""
    if peer_senders:
        reply_lines = [
            f"To reply to `{s_box}`, run:\n"
            f'  bash scripts/hub/org-python.sh tools/send_to_cxo.py {s_box} "<reply>"\n'
            f'  (or cross-host: bash scripts/hub/org-python.sh tools/send_to_agy.py reply {s_box} "<reply>" --from {box})'
            for s_box in peer_senders
        ]
        reply_block = "\n\n" + "\n".join(reply_lines)

    return (
        f"[RUN-INBOX / MAILBOX WAKE for AGY session `{box}`]\n"
        f"{len(letters)} new letter(s) arrived and were drained from `state/inbox/{box}/`:\n\n"
        f"{joined}\n\n"
        f"Continue the task in this session based on the CEO's response / command output above."
        f"{reply_block}"
    )


DEFAULT_AGENTAPI_EXE_MAC = "/Applications/Antigravity.app/Contents/Resources/bin/language_server"
DEFAULT_DAEMON_DIR = Path.home() / ".gemini" / "antigravity" / "daemon"


def _is_ls_address_listening(ls_address: str, timeout_s: float = 0.25) -> bool:
    """Return True if `ls_address` (`localhost:<port>` or `127.0.0.1:<port>`) accepts TCP connections."""
    raw = (ls_address or "").strip()
    if ":" not in raw:
        return False
    host_part, _, port_part = raw.rpartition(":")
    host = "127.0.0.1" if host_part in ("", "localhost", "127.0.0.1") else host_part
    try:
        port = int(port_part)
    except ValueError:
        return False
    if port <= 0 or port > 65535:
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout_s)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def discover_live_app_hub(
    *,
    daemon_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Auto-discover the currently running Antigravity Desktop App Hub (`hub_<port>.json`),
    verifying both PID liveness (`os.kill(pid, 0)`) and TCP port readiness so App restarts
    never leave `state/agy-sessions/*.json` stranded on dead ports."""
    env_map = os.environ if env is None else env
    if daemon_dir is None and "PYTEST_CURRENT_TEST" in env_map and not env_map.get("AGY_DISCOVER_HUB_IN_TEST"):
        return None
    ddir = Path(daemon_dir or DEFAULT_DAEMON_DIR)
    if not ddir.is_dir() or ddir.is_symlink():
        return None
    try:
        hub_files = sorted(ddir.glob("hub_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None

    for hf in hub_files:
        if hf.is_symlink():
            continue
        try:
            data = json.loads(hf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        pid = int(data.get("pid") or 0)
        http_port = int(data.get("httpPort") or 0)
        csrf = str(data.get("csrfToken") or "").strip()
        if pid <= 0 or http_port <= 0 or not csrf:
            continue
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        ls_addr = f"localhost:{http_port}"
        if not _is_ls_address_listening(ls_addr):
            continue
        return {
            "ls_address": ls_addr,
            "csrf_token": csrf,
            "pid": pid,
            "ls_version": str(data.get("lsVersion") or ""),
            "app_data_dir": str(ddir.parent),
        }
    return None


def _call_agentapi_send_message(
    prompt: str,
    *,
    conversation_id: str,
    ls_address: str,
    csrf_token: str,
    agentapi_exe: str | None = None,
    project_id: str | None = None,
    app_data_dir: str | None = None,
    title: str = "CardRun Wake",
    timeout_s: int = 30,
) -> dict[str, Any]:
    """Deliver a reactive wakeup message into a live Antigravity Desktop App / LS conversation."""
    exe = (
        agentapi_exe
        or os.environ.get("ANTIGRAVITY_AGENTAPI_EXE")
        or (DEFAULT_AGENTAPI_EXE_MAC if Path(DEFAULT_AGENTAPI_EXE_MAC).is_file() else None)
    )
    if not exe or not Path(exe).is_file():
        return {
            "ok": False,
            "returncode": 127,
            "conversation_id": conversation_id,
            "response": f"agentapi binary not found ({exe!r})",
        }

    cmd = [exe, "agentapi", "send-message", "--title", title, conversation_id, prompt]
    env = dict(os.environ)
    env["ANTIGRAVITY_LS_ADDRESS"] = ls_address
    env["ANTIGRAVITY_CSRF_TOKEN"] = csrf_token
    env["ANTIGRAVITY_CONVERSATION_ID"] = conversation_id
    env["ANTIGRAVITY_PROJECT_ID"] = project_id or "default-cli-project"
    if app_data_dir:
        env["ANTIGRAVITY_APP_DATA_DIR"] = app_data_dir

    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "returncode": 124,
            "conversation_id": conversation_id,
            "response": f"agentapi send-message timed out after {timeout_s}s",
        }
    except OSError as e:
        return {
            "ok": False,
            "returncode": 127,
            "conversation_id": conversation_id,
            "response": f"cannot start agentapi: {e}",
        }

    out = (proc.stdout or proc.stderr or "").strip()
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "conversation_id": conversation_id,
        "response": out or "delivered via agentapi send-message",
    }


def _call_agy_cli(
    prompt: str,
    *,
    conversation_id: str,
    model: str,
    mode: str = DEFAULT_MODE,
    cwd: str | Path = ROOT,
    add_dirs: list[str] | None = None,
    timeout_s: int = WAKE_TIMEOUT_S,
    agy_bin: str | None = None,
    app_data_dir: str | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run one `agy -p <prompt> --conversation <uuid>` invocation and parse its output."""
    binary = agy_bin or ph_brain.resolve_agy_bin()
    cmd = [
        binary,
        "-p",
        prompt,
        "--conversation",
        conversation_id,
        "--model",
        model,
        "--mode",
        mode,
        "--output-format",
        "json",
    ]
    for d in add_dirs or [str(cwd), str(ROOT)]:
        if d and Path(d).exists():
            cmd.extend(["--add-dir", str(d)])

    run_cwd = str(cwd) if cwd and Path(cwd).is_dir() else str(ROOT)
    run_env = dict(os.environ if env is None else env)
    run_env.setdefault("HOME", os.path.expanduser("~"))
    run_env["AGY_CONVERSATION_ID"] = conversation_id
    if app_data_dir:
        run_env["ANTIGRAVITY_APP_DATA_DIR"] = str(app_data_dir)
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            cwd=run_cwd,
            env=run_env,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "returncode": 124,
            "model": model,
            "conversation_id": conversation_id,
            "response": f"agy timed out after {timeout_s}s",
            "limit_hit": None,
            "timed_out": True,
        }
    except OSError as e:
        return {
            "ok": False,
            "returncode": 127,
            "model": model,
            "conversation_id": conversation_id,
            "response": f"cannot start agy: {e}",
            "limit_hit": None,
        }

    parsed = ph_brain._parse_agy_json(proc.stdout)
    combined = "\n".join(
        p for p in (proc.stdout, proc.stderr, (parsed or {}).get("response") or "") if p
    )
    limit_hit = ph_brain.is_quota_limit_text(combined)
    conv_out = (parsed or {}).get("conversation_id") or conversation_id
    response = (parsed or {}).get("response")
    if response is None:
        response = (proc.stdout or proc.stderr or "").strip()

    ok = (
        proc.returncode == 0
        and limit_hit is None
        and bool(response)
        and "jetski: no output produced" not in combined
    )
    return {
        "ok": ok,
        "returncode": proc.returncode,
        "model": model,
        "conversation_id": conv_out,
        "response": response,
        "limit_hit": limit_hit,
    }


def wake_session(
    box: str,
    *,
    letters: list[dict[str, Any]] | None = None,
    sessions_dir: Path | None = None,
    inbox_root: Path | None = None,
    snapshot_path: Path | None = None,
    agy_bin: str | None = None,
    timeout_s: int = WAKE_TIMEOUT_S,
) -> dict[str, Any]:
    """Drain `state/inbox/<box>/` (if `letters` not passed) and wake the registered AGY session."""
    rec = load_session(box, sessions_dir=sessions_dir)
    if rec is None:
        return {"ok": False, "box": box, "reason": "no-agy-session"}

    role, _, sid = box.partition("-")
    if not sid:
        return {"ok": False, "box": box, "reason": "invalid-box"}

    if letters is None:
        letters = mailbox._drain_envelope(role, sid, inbox_root)
    if not letters:
        return {"ok": True, "box": box, "reason": "idle", "woke": False}

    prompt = format_wake_prompt(box, letters)
    last_res: dict[str, Any] = {}

    if agy_bin is None:
        candidate_endpoints: list[tuple[str, str]] = []
        if rec.get("ls_address") and rec.get("csrf_token"):
            candidate_endpoints.append((str(rec["ls_address"]), str(rec["csrf_token"])))
        live_hub = discover_live_app_hub()
        if live_hub:
            hub_pair = (str(live_hub["ls_address"]), str(live_hub["csrf_token"]))
            if hub_pair not in candidate_endpoints:
                # Prefer the verified live Hub first if the saved port is dead!
                if candidate_endpoints and not _is_ls_address_listening(candidate_endpoints[0][0]):
                    candidate_endpoints.insert(0, hub_pair)
                else:
                    candidate_endpoints.append(hub_pair)

        for cand_ls, cand_csrf in candidate_endpoints:
            api_res = _call_agentapi_send_message(
                prompt,
                conversation_id=rec["conversation_id"],
                ls_address=cand_ls,
                csrf_token=cand_csrf,
                agentapi_exe=rec.get("agentapi_exe"),
                project_id=rec.get("project_id"),
                app_data_dir=rec.get("app_data_dir"),
                title=f"CardRun Wake ({box})",
                timeout_s=min(timeout_s, 30),
            )
            last_res = api_res
            if api_res.get("ok"):
                rec["ls_address"] = cand_ls
                rec["csrf_token"] = cand_csrf
                rec["last_wake_at"] = _now_iso()
                rec["last_wake_ok"] = True
                rec["last_wake_method"] = "agentapi"
                rec["last_response_preview"] = (api_res.get("response") or "")[:500]
                try:
                    path = session_path(box, sessions_dir=sessions_dir)
                    path.write_text(json.dumps(rec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                except OSError:
                    pass
                return {
                    "ok": True,
                    "woke": True,
                    "box": box,
                    "reason": "ok",
                    "method": "agentapi",
                    "model": rec.get("model") or DEFAULT_MODEL,
                    "conversation_id": rec["conversation_id"],
                    "response": api_res.get("response") or "",
                }

    models = ph_brain.select_model_chain(
        rec.get("model") or DEFAULT_MODEL,
        snapshot_path=snapshot_path,
    )

    for model in models:
        res = _call_agy_cli(
            prompt,
            conversation_id=rec["conversation_id"],
            model=model,
            mode=rec.get("mode") or DEFAULT_MODE,
            cwd=rec.get("cwd") or ROOT,
            add_dirs=rec.get("add_dirs"),
            timeout_s=timeout_s,
            agy_bin=agy_bin,
        )
        last_res = res
        if res["ok"]:
            rec["active_model"] = model
            rec["last_wake_at"] = _now_iso()
            rec["last_wake_ok"] = True
            rec["last_response_preview"] = (res.get("response") or "")[:500]
            try:
                path = session_path(box, sessions_dir=sessions_dir)
                path.write_text(json.dumps(rec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            except OSError:
                pass
            return {
                "ok": True,
                "woke": True,
                "box": box,
                "reason": "ok",
                "model": model,
                "conversation_id": res.get("conversation_id") or rec["conversation_id"],
                "response": res.get("response") or "",
            }
        if not res.get("limit_hit"):
            break

    # Requeue so unread letters are never lost if AGY failed to run
    mailbox.send(
        role,
        sid,
        "[agy-wake fallback: AGY session could not take the turn; letters restored]\n" + prompt,
        "hub",
        "agy-wake",
        root=inbox_root,
    )
    return {
        "ok": False,
        "woke": False,
        "box": box,
        "reason": "failed",
        "error": last_res.get("response") or "agy invocation failed",
    }


def record_to_letter(card_id: str, rec: dict[str, Any], box: str, *, inbox_root: Path | None = None) -> Path | None:
    """Write a hub card result record (`RUN-...`, `Q-...`, `QG-...`) into local `state/inbox/<box>/`
    if no unread letter for `card_id` is already waiting there."""
    role, _, sid = box.partition("-")
    if not role or not sid:
        return None
    root = Path(inbox_root or mailbox.INBOX_ROOT)
    box_dir = root / box
    if box_dir.is_dir():
        for f in box_dir.glob("*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if data.get("id") == card_id or card_id in str(data.get("body") or ""):
                    return f
            except (OSError, ValueError):
                continue

    local_imgs = ask_run.ensure_record_comment_images(rec, best_effort=True)
    comment_imgs = ask_run.extract_comment_image_items(rec)
    status = str(rec.get("status") or "done")
    cancel_reason = rec.get("cancel_reason").strip() if isinstance(rec.get("cancel_reason"), str) else ""
    if card_id.startswith("Q-"):
        ans = rec.get("answer") if isinstance(rec.get("answer"), dict) else {}
        if status == "cancelled":
            reason_bit = f" — reason: \"{cancel_reason[:120]}\"" if cancel_reason else ""
            body = f"{card_id} cancelled by the CEO on /run{reason_bit} — {rec.get('question') or ''}".strip()
        else:
            ch = ans.get("choice")
            label = ans.get("label") or (f"option {int(ch) + 1}" if ch is not None else "(comment only — no option selected)")
            note = ans.get("text") or ""
            slip = ans.get("slip") if isinstance(ans.get("slip"), dict) else None
            slip_bit = f" [slip: {slip['url']}]" if slip and slip.get("url") else ""
            body = f"{card_id} {status}: {label}" + (f" — \"{note[:120]}\"" if note else "") + slip_bit
        extra = {"kind": "question", "status": status, "question": rec.get("question"), "answer": ans}
        if isinstance(rec.get("payout"), dict):
            extra["payout"] = rec["payout"]
    elif card_id.startswith("QG-"):
        qs = rec.get("questions") if isinstance(rec.get("questions"), list) else []
        answered = sum(1 for q in qs if isinstance(q, dict) and q.get("status") == "answered")
        body = f"{card_id} {status}: {answered}/{len(qs)} answered"
        extra = {"kind": "question_batch", "status": status, "questions": qs}
    else:
        exit_code = rec.get("exit_code")
        tail = rec.get("output_tail") or ""
        code_str = f" (exit {exit_code})" if exit_code is not None else ""
        reason_bit = f" — reason: \"{cancel_reason[:120]}\"" if status == "cancelled" and cancel_reason else ""
        body = f"{card_id} {status}{code_str}{reason_bit}: {rec.get('why') or rec.get('command') or ''}".strip()
        extra = {"kind": "result", "status": status, "exit_code": exit_code, "tail": tail}
        if isinstance(rec.get("comment"), str) and rec["comment"].strip():
            extra["comment"] = rec["comment"].strip()
    if comment_imgs:
        extra["comment_images"] = comment_imgs
    if local_imgs:
        extra["local_comment_images"] = local_imgs
    if cancel_reason:
        extra["cancel_reason"] = cancel_reason
    if status == "cancelled":
        extra["silent_cancel"] = True

    letter_path = mailbox.send(role, sid, body, "run-inbox", "hub", root=root)
    try:
        payload = json.loads(letter_path.read_text(encoding="utf-8"))
        payload.update(extra)
        payload["card_id"] = card_id
        for key in ("requester", "lane", "role", "agy_conversation_id", "conversation_id"):
            if key in rec:
                payload[key] = rec[key]
        letter_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        pass
    return letter_path


def watch_card(
    card_id: str,
    box: str,
    *,
    interval_s: float = 5.0,
    max_wait_s: float = 86400.0,
    sessions_dir: Path | None = None,
    inbox_root: Path | None = None,
    agy_bin: str | None = None,
) -> dict[str, Any]:
    """Poll the hub until `card_id` reaches a terminal state, then deliver & wake `box`."""
    deadline = time.monotonic() + max(1.0, float(max_wait_s))
    last_rec: dict[str, Any] = {"id": card_id}
    while time.monotonic() < deadline:
        left = max(1.0, deadline - time.monotonic())
        chunk = min(600.0, left)
        try:
            res = ask_run.wait_result(card_id, max_wait_s=chunk, interval_s=interval_s)
        except Exception as e:
            return {"ok": False, "card_id": card_id, "box": box, "reason": f"wait_error: {e}"}
        last_rec = res
        if res.get("terminal"):
            letter_path = record_to_letter(card_id, res, box, inbox_root=inbox_root)
            if str(res.get("status") or "") == "cancelled":
                # Silent cancel: deposit letter for next user prompt/wake without waking the AI immediately
                return {
                    "ok": True,
                    "card_id": card_id,
                    "box": box,
                    "status": "cancelled",
                    "silent_cancel": True,
                    "wake": {"ok": True, "woke": False, "box": box, "reason": "silent-cancel"},
                }
            try:
                letter = json.loads(letter_path.read_text(encoding="utf-8")) if letter_path else None
            except (OSError, ValueError):  # another inbox consumer may already have read it
                letter = None
            wake_res = wake_session(
                box,
                sessions_dir=sessions_dir,
                inbox_root=inbox_root,
                agy_bin=agy_bin,
            )
            if not wake_res.get("woke") and letter:
                from tools import card_answer_fallback

                wake_res["fallback"] = card_answer_fallback.deliver(box, [letter])
            return {
                "ok": bool(wake_res.get("ok")),
                "card_id": card_id,
                "box": box,
                "status": res.get("status"),
                "wake": wake_res,
            }
    return {"ok": False, "card_id": card_id, "box": box, "reason": "timeout", "last": last_rec}


def spawn_card_watcher(
    card_id: str,
    box: str,
    *,
    sessions_dir: Path | None = None,
) -> int | None:
    """Start a detached background watcher (`watch <card_id> --box <box>`) for peer hosts."""
    base = Path(sessions_dir or AGY_SESSIONS_DIR)
    base.mkdir(parents=True, exist_ok=True)
    log_path = base / f"watch-{box}-{card_id}.log"
    if log_path.is_symlink():
        raise OSError(f"refusing symlinked watcher log {log_path}")
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _NOFOLLOW, 0o600)
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "watch",
                card_id,
                "--box",
                box,
            ],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=fd,
            stderr=fd,
            start_new_session=True,
            close_fds=True,
        )
        return proc.pid
    finally:
        os.close(fd)


def _extract_flag(argv: list[str], flag: str) -> tuple[str | None, list[str]]:
    """Extract `--flag val` or `--flag=val` from `argv`, returning `(value, remaining_argv)`."""
    val: str | None = None
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            out.extend(argv[i:])
            break
        if tok == flag and i + 1 < len(argv):
            val = argv[i + 1]
            i += 2
            continue
        if tok.startswith(flag + "="):
            val = tok.split("=", 1)[1]
            i += 1
            continue
        out.append(tok)
        i += 1
    return val, out


def _extract_bool_flag(argv: list[str], flag: str) -> tuple[bool, list[str]]:
    found = False
    out: list[str] = []
    for i, tok in enumerate(argv):
        if tok == "--":
            out.extend(argv[i:])
            break
        if tok == flag:
            found = True
            continue
        out.append(tok)
    return found, out


def _has_flag(argv: list[str], flag: str) -> bool:
    for tok in argv:
        if tok == "--":
            break
        if tok == flag or tok.startswith(flag + "="):
            return True
    return False


def _inject_before_double_dash(argv: list[str], extra: list[str]) -> list[str]:
    if "--" in argv:
        idx = argv.index("--")
        return argv[:idx] + extra + argv[idx:]
    return argv + extra


def _parse_created_card_id(stdout_text: str) -> str | None:
    """Extract `RUN-...`, `Q-...`, or `QG-...` from `ask_run.py` stdout."""
    text = (stdout_text or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            cid = obj.get("id") or obj.get("group_id")
            if isinstance(cid, str) and _CARD_ID_RE.fullmatch(cid):
                return cid
    except ValueError:
        pass
    for line in text.splitlines():
        token = line.strip().split()[0] if line.strip() else ""
        if _CARD_ID_RE.fullmatch(token):
            return token
    return None


def run_passthrough(
    verb: str,
    raw_args: list[str],
    *,
    sessions_dir: Path | None = None,
    env: dict | None = None,
    brain_dir: Path | None = None,
) -> int:
    """Run `ask_run.py create|ask` with AGY identity injection, session registration & watcher."""
    conv_flag, args = _extract_flag(raw_args, "--conversation")
    model_flag, args = _extract_flag(args, "--agy-model")
    mode_flag, args = _extract_flag(args, "--agy-mode")
    force_watch, args = _extract_bool_flag(args, "--watch")
    no_watch, args = _extract_bool_flag(args, "--no-watch")

    # Peek at --session, --role, --project, and --lane if caller passed them
    peek_session, _ = _extract_flag(args, "--session")
    peek_role, _ = _extract_flag(args, "--role")
    peek_project, _ = _extract_flag(args, "--project")
    peek_lane, _ = _extract_flag(args, "--lane")
    is_dry_run = _has_flag(args, "--dry-run")

    box, role, _sid, conv_id = resolve_identity(
        session=peek_session,
        role=peek_role,
        conversation_id=conv_flag,
        env=env,
        brain_dir=brain_dir,
        sessions_dir=sessions_dir,
    )

    existing = (
        load_session(box, sessions_dir=sessions_dir)
        or (find_session_by_conversation(conv_id, sessions_dir=sessions_dir) if conv_id else None)
        or {}
    )
    resolved_project = sanitize_project_name(
        peek_project
        or existing.get("project")
        or (env or os.environ).get("AGY_PROJECT")
    )
    resolved_lane = normalize_lane(
        peek_lane
        or existing.get("lane")
        or (peek_role if normalize_lane(peek_role) else None)
        or (env or os.environ).get("AGY_LANE")
        or (env or os.environ).get("AGY_ROLE")
    )

    injected: list[str] = []
    if not _has_flag(args, "--role"):
        injected.extend(["--role", role])
    if not _has_flag(args, "--session"):
        injected.extend(["--session", box])
    if resolved_project and not _has_flag(args, "--project"):
        injected.extend(["--project", resolved_project])
    if resolved_lane and not _has_flag(args, "--lane"):
        injected.extend(["--lane", resolved_lane])

    final_args = _inject_before_double_dash(args, injected)

    if not is_dry_run and conv_id:
        register_session(
            box=box,
            role=role,
            project=resolved_project,
            lane=resolved_lane,
            conversation_id=conv_id,
            model=model_flag,
            mode=mode_flag,
            sessions_dir=sessions_dir,
            env=env,
            brain_dir=brain_dir,
        )

    buf_out = io.StringIO()
    prev_flag = os.environ.get("_AGY_PASSTHROUGH_ACTIVE")
    os.environ["_AGY_PASSTHROUGH_ACTIVE"] = "1"
    try:
        with contextlib.redirect_stdout(buf_out):
            rc = ask_run.main([verb, *final_args])
    finally:
        if prev_flag is None:
            os.environ.pop("_AGY_PASSTHROUGH_ACTIVE", None)
        else:
            os.environ["_AGY_PASSTHROUGH_ACTIVE"] = prev_flag

    out_text = buf_out.getvalue()
    if out_text:
        sys.stdout.write(out_text)
        sys.stdout.flush()

    if rc == 0 and not is_dry_run:
        card_id = _parse_created_card_id(out_text)
        if card_id and conv_id:
            rec = register_session(
                box=box,
                role=role,
                project=resolved_project,
                lane=resolved_lane,
                conversation_id=conv_id,
                model=model_flag,
                mode=mode_flag,
                card_id=card_id,
                sessions_dir=sessions_dir,
                env=env,
                brain_dir=brain_dir,
            )
            host = rec.get("host") or detect_host(env)
            should_watch = (force_watch or host != "contabo") and not no_watch
            if should_watch:
                pid = spawn_card_watcher(card_id, box, sessions_dir=sessions_dir)
                print(
                    f"[agy_card_run] Registered {box} -> AGY {conv_id} (watcher pid={pid} for {card_id})",
                    file=sys.stderr,
                )
            else:
                print(
                    f"[agy_card_run] Registered {box} -> AGY {conv_id} (hub mail_wake active for {card_id})",
                    file=sys.stderr,
                )
    return rc


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip())
        print(
            "\nSubcommands:\n"
            "  create [ask_run create flags...] [--project NAME] [--lane LANE] [--conversation UUID] [--watch|--no-watch]\n"
            "  ask    [ask_run ask flags...]    [--project NAME] [--lane LANE] [--conversation UUID] [--watch|--no-watch]\n"
            "  register [--session BOX] [--role ROLE] [--project NAME] [--lane LANE] [--conversation UUID] [--model MODEL]\n"
            "  wake   <box> [--timeout SECONDS]\n"
            "  watch  <card_id> --box <box> [--interval SECONDS] [--max-wait SECONDS]\n"
            "  status [--json]\n"
            "  wait | list | cancel | tail  (passed through to tools/ask_run.py)"
        )
        return 0

    verb = argv[0]
    rest = argv[1:]

    if verb in ("create", "ask"):
        return run_passthrough(verb, rest)

    if verb in ("wait", "list", "cancel", "tail"):
        return ask_run.main([verb, *rest])

    if verb == "register":
        p = argparse.ArgumentParser(prog="tools/agy_card_run.py register")
        p.add_argument("--session", "--box", dest="box", help="mailbox name <role>-<id>")
        p.add_argument("--role", help="PH role (default: project_head)")
        p.add_argument("--project", default=None, help="Taken-over or active project name (e.g. CnDrama)")
        p.add_argument("--lane", default=None, help="C-level lane (cto | cmo | coo | cfo | cgo | cawo)")
        p.add_argument("--conversation", help="AGY conversation UUID (default: auto-detect)")
        p.add_argument("--model", default=None, help=f"preferred AGY model (default: {DEFAULT_MODEL})")
        p.add_argument("--mode", default=None, help=f"AGY mode (default: {DEFAULT_MODE})")
        p.add_argument("--cwd", default=None, help="working directory for wake runs")
        p.add_argument("--json", action="store_true")
        args = p.parse_args(rest)
        try:
            rec = register_session(
                box=args.box,
                role=args.role,
                project=args.project,
                lane=args.lane,
                conversation_id=args.conversation,
                model=args.model,
                mode=args.mode,
                cwd=args.cwd,
            )
        except Exception as e:
            print(f"agy_card_run: {e}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(rec, indent=2, ensure_ascii=False))
        else:
            proj_tag = f" project={rec.get('project')}" if rec.get("project") else ""
            lane_tag = f" lane={rec.get('lane')}" if rec.get("lane") else ""
            print(
                f"Registered {rec['box']}{proj_tag}{lane_tag} -> conversation {rec['conversation_id']} "
                f"({rec['model']} on {rec['host']})"
            )
        return 0

    if verb == "wake":
        p = argparse.ArgumentParser(prog="tools/agy_card_run.py wake")
        p.add_argument("box", help="mailbox name <role>-<id>")
        p.add_argument("--timeout", type=int, default=WAKE_TIMEOUT_S)
        p.add_argument("--json", action="store_true")
        args = p.parse_args(rest)
        res = wake_session(args.box, timeout_s=args.timeout)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(f"wake {args.box}: {res.get('reason')} (woke={res.get('woke')})")
        return 0 if res.get("ok") else 1

    if verb == "watch":
        p = argparse.ArgumentParser(prog="tools/agy_card_run.py watch")
        p.add_argument("card_id", help="RUN-... | Q-... | QG-...")
        p.add_argument("--box", required=True, help="mailbox name <role>-<id>")
        p.add_argument("--interval", type=float, default=5.0)
        p.add_argument("--max-wait", type=float, default=86400.0)
        args = p.parse_args(rest)
        res = watch_card(args.card_id, args.box, interval_s=args.interval, max_wait_s=args.max_wait)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if verb == "status":
        p = argparse.ArgumentParser(prog="tools/agy_card_run.py status")
        p.add_argument("--json", action="store_true")
        args = p.parse_args(rest)
        sessions: list[dict[str, Any]] = []
        if AGY_SESSIONS_DIR.is_dir():
            for f in sorted(AGY_SESSIONS_DIR.glob("*.json")):
                rec = load_session(f.stem)
                if rec:
                    sessions.append(rec)
        if args.json:
            print(json.dumps(sessions, indent=2, ensure_ascii=False))
        elif not sessions:
            print("(no registered AGY sessions)")
        else:
            for s in sessions:
                print(
                    f"{s['box']:<22} conv={s['conversation_id']}  model={s.get('model')}  "
                    f"host={s.get('host')}  cards={len(s.get('cards') or [])}"
                )
        return 0

    print(f"agy_card_run: unknown verb {verb!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
