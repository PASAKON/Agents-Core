"""The names of org chats in Paseo: the ones lib/session_names.py writes for every other session.

The app's list shows the title of the chat's workspace, not the chat's own name. Paseo names a workspace after
its git branch, so without this every chat reads "main". Nothing here may stop a start, a switch or a close:
whatever fails is left for the next `tick`, which the host's watchdog calls.
"""
from __future__ import annotations

import re
import sys
import time

from tools import paseo_ph

LEARNING = " — กำลังย้ายเข้า"
EVERY_S = 10 * 60
# What the kit called a C-level's chat before 24 Dec 2026.
_OLD = re.compile(r"[A-Z]{3}(?: \(\w+\))? #[0-9a-f]{8}(?: \(learning\))?")
_next = 0.0


def _host() -> str | None:
    from lib.config import self_host
    try:
        return self_host()
    except Exception:  # noqa: BLE001 -- an unknown host only leaves its emoji out
        return None


def clevel(role: str, learning: bool = False) -> str:
    from lib.config import clevel_name, persona_for
    return clevel_name(role, persona_for(role), _host()) + (LEARNING if learning else "")


def project_head(sid: str, lane: str, project: str) -> str:
    from lib.config import ph_session_name
    return ph_session_name(sid, lane, project, _host())


def worker(role: str, sid: str, lane: str, work_name: str,
           host: str | None = None, *, max_body: int | None = None) -> str:
    from lib import session_names
    return session_names.worker_name(role, sid, lane, work_name,
                                     host=(host if host is not None else _host()),
                                     max_body=max_body)


def _rows(kind: str) -> list[dict] | None:
    """Paseo's unarchived chats ("agent") or workspaces; None = it did not answer."""
    r = paseo_ph._run(kind, "ls", "--json")
    rows = paseo_ph._json(r.stdout) if r is not None and r.returncode == 0 else None
    return [x for x in rows if isinstance(x, dict)] if isinstance(rows, list) else None


def _workspace(aid: str, chats: list[dict] | None) -> str | None:
    """The workspace that holds this chat and no other one."""
    ws = next((c.get("workspaceId") for c in chats or [] if c.get("id") == aid), None)
    return ws if ws and sum(c.get("workspaceId") == ws for c in chats) == 1 else None


def _warn(what: str, e: Exception) -> None:
    print(f"[paseo_names] {what}: {type(e).__name__}", file=sys.stderr)


def give(aid: str, name: str) -> None:
    """Name the chat and its workspace."""
    try:
        paseo_ph._run("agent", "update", aid, "--name", name)
        ws = _workspace(aid, _rows("agent"))
        if ws:
            paseo_ph._run("workspace", "rename", ws, name)
    except Exception as e:  # noqa: BLE001
        _warn("rename", e)


def close(aid: str, *flags: str):
    """Archive the chat, then its workspace when no other chat is in it. Returns Paseo's answer for the chat.
    Only a workspace that is a plain folder: one with a worktree of its own may hold work."""
    ws = None
    try:
        ws = _workspace(aid, _rows("agent"))
    except Exception as e:  # noqa: BLE001
        _warn("close", e)
    r = paseo_ph._run("agent", "archive", aid, *flags, timeout=60)
    try:
        if ws and r is not None and r.returncode == 0:
            left = _rows("agent")
            local = any(w.get("workspaceId") == ws and w.get("isolation") == "local" for w in _rows("workspace") or [])
            if local and left is not None and not any(c.get("workspaceId") == ws for c in left):
                paseo_ph._run("workspace", "archive", ws)
    except Exception as e:  # noqa: BLE001
        _warn("close", e)
    return r


def tick(locks_dir=None) -> list[str]:
    """Name the workspaces of org chats that have no name of their own yet. A name a person typed stays."""
    global _next
    claims = {}
    for path in sorted((locks_dir or paseo_ph.LOCKS_DIR).glob("*.paseo")):
        role, _, sid = path.stem.rpartition("-")
        aid = paseo_ph.read_claim(sid, locks_dir, role)
        if aid and paseo_ph._ID_RE.fullmatch(aid):
            claims[aid] = role
    if not claims or time.monotonic() < _next:
        return []
    _next = time.monotonic() + EVERY_S
    chats = _rows("agent")
    spaces = {w.get("workspaceId"): w for w in _rows("workspace") or []}
    done = []
    for chat in chats or []:
        aid = chat.get("id")
        if aid not in claims:
            continue
        ws = _workspace(aid, chats)
        space = spaces.get(ws)
        if not space:
            continue
        folder = str(space.get("cwd") or "").rstrip("/").rsplit("/", 1)[-1]
        if str(space.get("name") or "").strip() not in {"", "-", "main", folder, space.get("project")}:
            continue
        name = str(chat.get("name") or "").strip()
        if name in {"", "-", "main"} or _OLD.fullmatch(name):
            from lib import session_names
            if claims[aid] == paseo_ph.PH:
                continue            # its lane and project are in the name it was started with
            if claims[aid] in session_names.WORKER_FULL_ROLE:
                continue            # its lane and work name come from its startup record/metadata
            give(aid, name := clevel(claims[aid]))
        else:
            paseo_ph._run("workspace", "rename", ws, name)
        done.append(name)
    return done
