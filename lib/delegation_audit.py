"""Zero-prose append-only audit log for spawn, delegate, and wake attempts (#208).

Records deterministic closed-schema events to `state/patrol/delegation_attempts.jsonl`
(overridable via `ORG_DELEGATION_AUDIT_PATH` or `path=`). Uses `O_DIRECTORY | O_NOFOLLOW`
on the parent directory and `O_NOFOLLOW | O_APPEND` relative to `dir_fd` so non-sticky
shared directories under `state/` cannot redirect writes through symlinks.
"""
from __future__ import annotations

try:
    import fcntl
except ImportError:  # pragma: no cover -- non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_AUDIT_PATH = ROOT / "state" / "patrol" / "delegation_attempts.jsonl"

ALLOWED_ACTIONS = frozenset(
    {
        "spawn_ph",
        "spawn_ph_card",
        "spawn_ph_mesh",
        "send_to_cxo",
        "send_to_cxo_spawn",
        "send_to_agy",
        "send_to_agy_reply",
    }
)
ALLOWED_OUTCOMES = frozenset({"ok", "wake_held", "wake_failed", "refused", "error"})
ALLOWED_REASON_CODES = frozenset(
    {
        "none",
        "wake_succeeded",
        "wake_held_debounce_or_fyi",
        "wake_reload_timeout",
        "wake_failed_other",
        "no_shadow_tab",
        "mesh_dispatch_disabled",
        "unauthorized_hop_or_owner",
        "target_not_found",
        "host_fill_limit",
        "ceo_hold",
        "duplicate_project_ph",
        "flag_off",
        "invalid_args",
        "transport_error",
    }
)

TASK_ID_RE = re.compile(r"^[A-Za-z0-9_#./:-]{1,80}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_#./:@-]{1,80}$")
_EMBEDDED_TASK_RE = re.compile(
    r"(?:\b(?:PM-\d{8}-\d{3}|O-\d{8}-\d{4}-[0-9a-f]{4}|CO-\d+|"
    r"Q-\d{8}-\d{4}-[0-9a-f]{4}|RUN-\d{8}-\d{4}-[0-9a-f]{4}|PR#\d+)\b|(?<![A-Za-z0-9])#(\d{2,5})\b)"
)


def audit_path(path: Path | str | None = None) -> Path:
    if path is not None:
        return Path(path)
    env_override = os.environ.get("ORG_DELEGATION_AUDIT_PATH", "").strip()
    if env_override:
        return Path(env_override)
    return DEFAULT_AUDIT_PATH


def validate_task_id(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    if not TASK_ID_RE.fullmatch(cleaned):
        raise ValueError(f"invalid --task-id {raw!r}: must match {TASK_ID_RE.pattern}")
    return cleaned


def extract_safe_task_id(
    explicit: str | None,
    subject_or_project: str | None = None,
) -> str | None:
    if explicit is not None:
        cleaned = str(explicit).strip()
        if cleaned and TASK_ID_RE.fullmatch(cleaned):
            return cleaned
    text = str(subject_or_project or "").strip()
    if not text:
        return None
    match = _EMBEDDED_TASK_RE.search(text)
    if not match:
        return None
    if match.group(1):
        return f"#{match.group(1)}"
    token = match.group(0)
    return token if TASK_ID_RE.fullmatch(token) else None


def classify_exception_reason(exc: BaseException) -> str:
    """Map an exception strictly to a closed ALLOWED_REASON_CODES value."""
    msg = str(exc or "").lower()
    if "shadow tab" in msg:
        return "no_shadow_tab"
    if "org_mesh_dispatch" in msg:
        return "mesh_dispatch_disabled"
    if isinstance(exc, PermissionError) or "hop" in msg or "owner" in msg or "not allowed" in msg:
        return "unauthorized_hop_or_owner"
    if "already holds" in msg or "already has a live" in msg or "duplicate" in msg:
        return "duplicate_project_ph"
    if "ceo_hold" in msg or "hold" in msg:
        return "ceo_hold"
    if "fill" in msg or "resource" in msg or "over 90%" in msg or "at 90%" in msg or "at 80%" in msg:
        return "host_fill_limit"
    if "org_ph_roles" in msg or "flag" in msg:
        return "flag_off"
    if isinstance(exc, TimeoutError) or "timeout" in msg or "timed out" in msg:
        return "wake_reload_timeout"
    if "not found" in msg or "no active" in msg or "no live" in msg:
        return "target_not_found"
    if isinstance(exc, ValueError):
        return "invalid_args"
    return "transport_error"


def _clean_token(value: Any, *, max_len: int = 80) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len or not _SAFE_TOKEN_RE.fullmatch(cleaned):
        cleaned = re.sub(r"[^A-Za-z0-9_#./:@-]", "_", cleaned)[:max_len]
    return cleaned or None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_attempt(
    *,
    action: str,
    outcome: str,
    reason_code: str = "none",
    actor: str | None = None,
    target: str | None = None,
    host: str | None = None,
    task_id: str | None = None,
    letter_id: str | None = None,
    ts_utc: str | None = None,
    path: Path | str | None = None,
) -> bool:
    """Append one closed-schema JSONL row using O_NOFOLLOW + dir_fd + flock.

    Best-effort fail-safe: returns False on I/O or symlink refusal without raising.
    """
    if action not in ALLOWED_ACTIONS:
        raise ValueError(f"unsupported audit action: {action!r}")
    if outcome not in ALLOWED_OUTCOMES:
        raise ValueError(f"unsupported audit outcome: {outcome!r}")
    if reason_code not in ALLOWED_REASON_CODES:
        raise ValueError(f"unsupported audit reason_code: {reason_code!r}")

    safe_task_id = extract_safe_task_id(task_id)
    row: dict[str, Any] = {
        "action": action,
        "actor": _clean_token(actor),
        "host": _clean_token(host, max_len=40),
        "letter_id": _clean_token(letter_id, max_len=80),
        "outcome": outcome,
        "reason_code": reason_code,
        "target": _clean_token(target, max_len=80),
        "task_id": safe_task_id,
        "ts_utc": ts_utc or _utc_now_iso(),
    }
    payload = (json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")

    target_path = audit_path(path)
    parent = target_path.parent
    dir_fd = -1
    file_fd = -1
    try:
        parent.mkdir(parents=True, exist_ok=True)
        dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        dir_fd = os.open(str(parent), dir_flags)
        file_flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_APPEND
            | getattr(os, "O_NOFOLLOW", 0)
        )
        file_fd = os.open(target_path.name, file_flags, 0o664, dir_fd=dir_fd)
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            return False
        if fcntl is not None:
            fcntl.flock(file_fd, fcntl.LOCK_EX)
        try:
            view = memoryview(payload)
            written = 0
            while written < len(view):
                written += os.write(file_fd, view[written:])
        finally:
            if fcntl is not None:
                fcntl.flock(file_fd, fcntl.LOCK_UN)
        return True
    except OSError:
        return False
    finally:
        if file_fd >= 0:
            try:
                os.close(file_fd)
            except OSError:
                pass
        if dir_fd >= 0:
            try:
                os.close(dir_fd)
            except OSError:
                pass
