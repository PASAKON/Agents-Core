"""Model-switch transcript bindings (`state/token_collect/bindings.jsonl`).

Order O-20261226-0753-f840 (state/cfo/token-usage-design-2026-12-26.md §9.8).
Ties each provider's transcript_id (Claude session UUID, Codex thread ID, AGY conv UUID)
back to one org (role, lane, session_id, host) so switching providers in one room
attributes every model's tokens to the same lane and session.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_DIR = ROOT / "state" / "token_collect"
BINDINGS_FILENAME = "bindings.jsonl"


def bindings_path(state_dir: Path | None = None) -> Path:
    return (state_dir or DEFAULT_STATE_DIR) / BINDINGS_FILENAME


def load_bindings(state_dir: Path | None = None) -> dict[tuple[str, str], dict[str, Any]]:
    """Return {(provider, transcript_id): metadata} from bindings.jsonl (latest wins)."""
    path = bindings_path(state_dir)
    out: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        prov = str(row.get("provider") or "").strip().lower()
        tid = str(row.get("transcript_id") or "").strip()
        if prov and tid:
            out[(prov, tid)] = row
    return out


def record_binding(
    provider: str,
    transcript_id: str,
    *,
    role: str,
    lane: str,
    session_id: str,
    host: str,
    parent_session: str = "",
    task_id: str = "",
    project: str = "",
    state_dir: Path | None = None,
) -> bool:
    """Append one binding row (mode 0600) if not already recorded with same metadata.

    Best-effort: returns True on write or duplicate skip, False on invalid/error.
    """
    prov = (provider or "").strip().lower()
    tid = (transcript_id or "").strip()
    if not prov or not tid or not role or not lane:
        return False
    dest = bindings_path(state_dir)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        existing = load_bindings(dest.parent).get((prov, tid))
        if existing and (
            existing.get("role") == role
            and existing.get("lane") == lane
            and existing.get("session_id") == session_id
            and existing.get("host") == host
            and existing.get("task_id", "") == task_id
            and existing.get("project", "") == project
        ):
            return True
        rec = {
            "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "provider": prov,
            "transcript_id": tid,
            "role": role,
            "lane": lane,
            "session_id": session_id,
            "host": host,
            "parent_session": parent_session,
            "task_id": task_id,
            "project": project,
        }
        line = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        return True
    except OSError:
        return False
