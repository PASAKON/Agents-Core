#!/usr/bin/env python3
"""Safe non-family COS self-wake checkpoint pipe (tools/cos_checkpoint.py).

Why this exists:
- LungNote reminders posted through `172.18.0.1:8644/v1/wake` arrive as
  `role="family"` (by design: `mcp__lungnote__add_todo` is permitted during a
  Family Turn, so promoting reminders to `ceo` would let a family-chat prompt
  injection schedule an ungated turn).
- This pipe's write subcommands (`add`, `cancel`) run through
  `bash scripts/hub/org-python.sh -m tools.cos_checkpoint ...`, which BOTH
  `SomPong/hooks/family_gate.py` (Claude) and `scripts/paseo/cos_family_gate.py`
  (AGY/Codex) block inside every Family Turn. This module also enforces a
  defense-in-depth family-turn and role check (`coo`/`cto` only) and rejects
  any `<channel` text in `label` or `note`.
- `tick` (run every 60 s by `deploy/systemd/org-cos-checkpoint.timer`) delivers
  due checkpoints purely via `lib.mailbox.send` + `agent_transport.paseo_wake`
  (fallback `tools.mail_wake.wake`) using marker label `COS-CHECKPOINT` — never
  via `172.18.0.1:8644/v1/wake`.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

try:
    import grp
except ImportError:  # pragma: no cover - Windows
    grp = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TH_TZ = ZoneInfo("Asia/Bangkok")
SCHEMA_VERSION = "cos-checkpoints.v1"
DEFAULT_STORE_PATH = Path(
    os.environ.get("ORG_COS_CHECKPOINTS_PATH")
    or str(ROOT / "state" / "cos-checkpoints" / "checkpoints.json")
)
MAX_NOTE_CHARS = 1000
STALE_EXPIRE_S = 72 * 3600
WAKE_LABEL = "COS-CHECKPOINT"
ALLOWED_WRITE_ROLES = frozenset({"coo", "cto"})
VALID_ORIGINS = ("cxo", "ceo")
_ORDER_REF_RE = re.compile(r"^(?:(?:Q|RUN|O|CO)-\S+|tg-\d+|ceo-\S+)$")
_APPROVED_CARD_RE = re.compile(r"^(?:RUN|Q)-\d{8}-\d{4}-[0-9a-f]{4}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_CP_ID_RE = re.compile(r"^CP-\d{8}-\d{4}-[0-9a-f]{4}$")
_CHANNEL_LOWER = "<channel"


class CheckpointError(ValueError):
    """User input or state validation error (exit 2)."""


class CheckpointForbidden(PermissionError):
    """Role or family-gate refusal (exit 2)."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _iso_th(dt: datetime) -> str:
    return dt.astimezone(TH_TZ).isoformat(timespec="seconds")


def _parse_dt(raw: str) -> datetime:
    s = str(raw or "").strip()
    if not s:
        raise CheckpointError("timestamp is required")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise CheckpointError(f"invalid ISO timestamp: {raw!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TH_TZ)
    return dt.astimezone(timezone.utc)


def _parse_due_at(raw: str, *, now: datetime) -> datetime:
    s = str(raw or "").strip()
    if not s:
        raise CheckpointError("--at is required")
    hhmm = s.removesuffix("-TH").removesuffix("-th").strip()
    if _HHMM_RE.fullmatch(hhmm):
        hh, mm = (int(x) for x in hhmm.split(":"))
        now_th = now.astimezone(TH_TZ)
        cand = now_th.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now_th:
            cand += timedelta(days=1)
        return cand.astimezone(timezone.utc)
    return _parse_dt(s)


def _next_daily_due(repeat_daily_th: str, *, after: datetime) -> datetime:
    if not _HHMM_RE.fullmatch(repeat_daily_th):
        raise CheckpointError(f"invalid --repeat-daily-th {repeat_daily_th!r} (expected HH:MM)")
    hh, mm = (int(x) for x in repeat_daily_th.split(":"))
    ref_th = after.astimezone(TH_TZ)
    cand = ref_th.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if cand <= ref_th:
        cand += timedelta(days=1)
    return cand.astimezone(timezone.utc)


def _validate_label(label: str) -> str:
    clean = str(label or "").strip()
    if _CHANNEL_LOWER in clean.lower():
        raise CheckpointForbidden("label must not contain '<channel'")
    if not _LABEL_RE.fullmatch(clean):
        raise CheckpointError(f"invalid --label {label!r} (use slug [A-Za-z0-9][A-Za-z0-9_.-]{{0,63}})")
    return clean


def _validate_note(note: str) -> str:
    clean = str(note or "").strip()
    if not clean:
        raise CheckpointError("--note must be non-empty")
    if _CHANNEL_LOWER in clean.lower():
        raise CheckpointForbidden("note must not contain '<channel'")
    if len(clean) > MAX_NOTE_CHARS:
        raise CheckpointError(f"--note exceeds {MAX_NOTE_CHARS} chars ({len(clean)})")
    return clean


def _sanitize_outbound_text(text: str) -> str:
    return re.sub(r"<channel", "[blocked-tag]", str(text or ""), flags=re.IGNORECASE)


def _load_cos_family_gate() -> Any:
    paseo_dir = str(ROOT / "scripts" / "paseo")
    if paseo_dir not in sys.path:
        sys.path.insert(0, paseo_dir)
    import cos_family_gate  # type: ignore[import-not-found]
    return cos_family_gate


def check_write_allowed(
    action: str,
    *,
    environ: dict[str, str] | None = None,
    gate_fn: Callable[[str, dict[str, Any], str], tuple[bool, str, bool]] | None = None,
) -> tuple[str, str]:
    """Defense-in-depth role + non-family-turn gate for `add` and `cancel`.

    Returns `(role, session_id)`. Raises `CheckpointForbidden` (exit 2) when refused.
    """
    env = os.environ if environ is None else environ
    role = (env.get("CXO_ROLE") or "").strip().lower()
    if role not in ALLOWED_WRITE_ROLES:
        raise CheckpointForbidden(
            f"cos_checkpoint {action} allows roles {sorted(ALLOWED_WRITE_ROLES)} only (got {role or 'unset'!r})"
        )
    sid = (env.get("CXO_SESSION_ID") or env.get("ORG_SESSION_ID") or env.get("CTO_SESSION_ID") or "").strip()
    if env.get("SOMPONG_COO_SESSION") == "1":
        if env.get("ORG_COS_UNIFIED_GATE") != "1" and gate_fn is None:
            raise CheckpointForbidden(
                "cos_checkpoint refused: SOMPONG_COO_SESSION=1 without ORG_COS_UNIFIED_GATE=1"
            )
        checker = gate_fn or _load_cos_family_gate().check_cos_tool
        cmd = f"bash scripts/hub/org-python.sh -m tools.cos_checkpoint {action}"
        ok, reason, is_family = checker("Bash", {"command": cmd}, str(ROOT))
        if is_family or not ok:
            raise CheckpointForbidden(reason or "cos_checkpoint is forbidden during a Family Turn")
    return role, sid


def _sompong_gid() -> int | None:
    if grp is None or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    try:
        return grp.getgrnam("sompong").gr_gid
    except (KeyError, OSError):
        return None


def _open_store_dir_fd(store_path: Path) -> int | None:
    parent = store_path.parent
    if parent.is_symlink():
        raise CheckpointForbidden(f"checkpoint directory is a symlink: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    if os.open not in getattr(os, "supports_dir_fd", set()):  # pragma: no cover - non-POSIX fallback
        return None
    o_dir = getattr(os, "O_DIRECTORY", 0)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | o_dir | getattr(os, "O_NONBLOCK", 0)
    try:
        dfd = os.open(str(parent), flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise CheckpointForbidden(f"checkpoint directory is a symlink or not a directory: {parent}") from exc
        raise CheckpointForbidden(f"cannot safely open checkpoint directory {parent}: {exc}") from exc
    try:
        st = os.fstat(dfd)
        if not stat.S_ISDIR(st.st_mode):
            raise CheckpointForbidden(f"checkpoint parent is not a directory: {parent}")
        gid = _sompong_gid()
        if gid is not None and hasattr(os, "fchown") and hasattr(os, "fchmod"):
            try:
                os.fchown(dfd, -1, gid)
                os.fchmod(dfd, 0o2770)
            except OSError:
                pass
        return dfd
    except Exception:
        os.close(dfd)
        raise


def _chmod_group_rw_fd(fd: int) -> None:
    gid = _sompong_gid()
    if hasattr(os, "fchmod"):
        try:
            if gid is not None and hasattr(os, "fchown"):
                os.fchown(fd, -1, gid)
            os.fchmod(fd, 0o660)
        except OSError:
            pass


@contextmanager
def _store_lock(store_path: Path) -> Iterator[None]:
    dfd = _open_store_dir_fd(store_path)
    lock_path = store_path.with_suffix(store_path.suffix + ".lock")
    lock_target = f"{store_path.name}.lock" if dfd is not None else str(lock_path)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        try:
            fd = os.open(lock_target, flags, 0o660, dir_fd=dfd) if dfd is not None else os.open(lock_target, flags, 0o660)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise CheckpointForbidden(f"checkpoint lockfile is a symlink: {lock_path}") from exc
            raise CheckpointForbidden(f"cannot open checkpoint lockfile {lock_path}: {exc}") from exc
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise CheckpointForbidden(f"checkpoint lockfile is not a single-link regular file: {lock_path}")
        _chmod_group_rw_fd(fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        if fd is not None:
            os.close(fd)
        if dfd is not None:
            os.close(dfd)


def _read_store_unlocked(store_path: Path) -> list[dict[str, Any]]:
    dfd = _open_store_dir_fd(store_path)
    target = store_path.name if dfd is not None else str(store_path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd: int | None = None
    try:
        try:
            fd = os.open(target, flags, dir_fd=dfd) if dfd is not None else os.open(target, flags)
        except FileNotFoundError:
            return []
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise CheckpointForbidden(f"checkpoint store is a symlink: {store_path}") from exc
            raise CheckpointForbidden(f"cannot read checkpoint store {store_path}: {exc}") from exc
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise CheckpointForbidden(f"checkpoint store is not a single-link regular file: {store_path}")
        with os.fdopen(os.dup(fd), "r", encoding="utf-8") as fh:
            raw = fh.read()
    finally:
        if fd is not None:
            os.close(fd)
        if dfd is not None:
            os.close(dfd)
    if not raw.strip():
        return []
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise CheckpointError(f"corrupt checkpoint store schema in {store_path}")
    return [dict(item) for item in data["items"] if isinstance(item, dict)]


def _write_store_unlocked(store_path: Path, items: list[dict[str, Any]]) -> None:
    dfd = _open_store_dir_fd(store_path)
    payload = json.dumps({"schema_version": SCHEMA_VERSION, "items": items}, ensure_ascii=False, indent=2) + "\n"
    tmp_name = f".{store_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    tmp_target = tmp_name if dfd is not None else str(store_path.parent / tmp_name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        try:
            existing_st = (
                os.stat(store_path.name, dir_fd=dfd, follow_symlinks=False)
                if dfd is not None
                else os.lstat(store_path)
            )
            if stat.S_ISLNK(existing_st.st_mode) or not stat.S_ISREG(existing_st.st_mode):
                raise CheckpointForbidden(f"checkpoint store is a symlink or non-regular file: {store_path}")
        except FileNotFoundError:
            pass
        fd = (
            os.open(tmp_target, flags, 0o660, dir_fd=dfd)
            if dfd is not None
            else os.open(tmp_target, flags, 0o660)
        )
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise CheckpointForbidden(f"checkpoint temp file is not a single-link regular file: {tmp_name}")
            _chmod_group_rw_fd(fd)
            data = payload.encode("utf-8")
            view = memoryview(data)
            sent = 0
            while sent < len(view):
                sent += os.write(fd, view[sent:])
            os.fsync(fd)
        except Exception:
            os.close(fd)
            try:
                if dfd is not None:
                    os.unlink(tmp_name, dir_fd=dfd)
                else:
                    (store_path.parent / tmp_name).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        os.close(fd)
        if dfd is not None:
            os.replace(tmp_name, store_path.name, src_dir_fd=dfd, dst_dir_fd=dfd)
            try:
                os.fsync(dfd)
            except OSError:
                pass
        else:
            os.replace(store_path.parent / tmp_name, store_path)
    finally:
        if dfd is not None:
            os.close(dfd)


def require_ceo_unlock(
    action: str,
    approved_card: str | None,
    environ: dict[str, str] | None = None,
) -> str:
    """Enforce hard lock on origin=='ceo' items: require valid RUN/Q card AND ORG_CEO_ROUTINE_UNLOCK=1."""
    env = os.environ if environ is None else environ
    card = str(approved_card or "").strip()
    if not _APPROVED_CARD_RE.fullmatch(card) or str(env.get("ORG_CEO_ROUTINE_UNLOCK") or "").strip() != "1":
        raise CheckpointForbidden(
            f"CEO-locked checkpoint cannot be {action} without --approved-card <RUN/Q-YYYYMMDD-HHMM-xxxx> "
            "AND ORG_CEO_ROUTINE_UNLOCK=1 on a CEO /run card"
        )
    return card


def _validate_origin_and_ref(origin: str, order_ref: str | None) -> tuple[str, str | None]:
    clean_origin = str(origin or "cxo").strip().lower()
    if clean_origin not in VALID_ORIGINS:
        raise CheckpointError(f"invalid --origin {origin!r} (expected one of {VALID_ORIGINS})")
    clean_ref = str(order_ref or "").strip() or None
    if clean_origin == "ceo":
        if not clean_ref or not _ORDER_REF_RE.fullmatch(clean_ref):
            raise CheckpointError(
                "--order-ref is required for --origin ceo (Q-/RUN-/O-/CO-/tg-<digits>/ceo-...)"
            )
    elif clean_ref is not None and _CHANNEL_LOWER in clean_ref.lower():
        raise CheckpointForbidden("order_ref must not contain '<channel'")
    return clean_origin, clean_ref


def add_checkpoint(
    *,
    at: str,
    label: str,
    note: str,
    repeat_daily_th: str | None = None,
    origin: str = "cxo",
    order_ref: str | None = None,
    store_path: Path = DEFAULT_STORE_PATH,
    now: datetime | None = None,
    environ: dict[str, str] | None = None,
    gate_fn: Callable[[str, dict[str, Any], str], tuple[bool, str, bool]] | None = None,
) -> dict[str, Any]:
    role, sid = check_write_allowed("add", environ=environ, gate_fn=gate_fn)
    clean_origin, clean_ref = _validate_origin_and_ref(origin, order_ref)
    clean_label = _validate_label(label)
    clean_note = _validate_note(note)
    ref_now = (now or _utc_now()).astimezone(timezone.utc)
    due_dt = _parse_due_at(at, now=ref_now)
    repeat_val: str | None = None
    if repeat_daily_th is not None and str(repeat_daily_th).strip():
        repeat_val = str(repeat_daily_th).strip()
        if not _HHMM_RE.fullmatch(repeat_val):
            raise CheckpointError(f"invalid --repeat-daily-th {repeat_val!r} (expected HH:MM)")
    due_th = due_dt.astimezone(TH_TZ)
    cp_id = f"CP-{due_th:%Y%m%d-%H%M}-{secrets.token_hex(2)}"
    item: dict[str, Any] = {
        "id": cp_id,
        "due_at": _iso_utc(due_dt),
        "repeat_daily_th": repeat_val,
        "label": clean_label,
        "note": clean_note,
        "origin": clean_origin,
        "order_ref": clean_ref,
        "created_by_role": role,
        "created_by_session": sid,
        "created_at": _iso_utc(ref_now),
        "status": "pending",
        "fired_at": None,
    }
    with _store_lock(store_path):
        items = _read_store_unlocked(store_path)
        items.append(item)
        _write_store_unlocked(store_path, items)
    return item


def list_checkpoints(
    *,
    status: str = "pending",
    store_path: Path = DEFAULT_STORE_PATH,
) -> list[dict[str, Any]]:
    with _store_lock(store_path):
        items = _read_store_unlocked(store_path)
    if status == "all":
        return items
    return [it for it in items if str(it.get("status") or "") == status]


def update_checkpoint(
    cp_id: str,
    *,
    at: str | None = None,
    repeat_daily_th: str | None = None,
    note: str | None = None,
    approved_card: str | None = None,
    store_path: Path = DEFAULT_STORE_PATH,
    now: datetime | None = None,
    environ: dict[str, str] | None = None,
    gate_fn: Callable[[str, dict[str, Any], str], tuple[bool, str, bool]] | None = None,
) -> dict[str, Any]:
    check_write_allowed("update", environ=environ, gate_fn=gate_fn)
    target = str(cp_id or "").strip()
    if not _CP_ID_RE.fullmatch(target):
        raise CheckpointError(f"invalid checkpoint id {cp_id!r}")
    if at is None and repeat_daily_th is None and note is None:
        raise CheckpointError("update requires at least one of --at, --repeat-daily-th, or --note")
    ref_now = (now or _utc_now()).astimezone(timezone.utc)
    with _store_lock(store_path):
        items = _read_store_unlocked(store_path)
        found: dict[str, Any] | None = None
        for it in items:
            if str(it.get("id") or "") == target:
                found = it
                break
        if found is None:
            raise CheckpointError(f"checkpoint not found: {target}")
        if found.get("status") in ("fired", "cancelled"):
            raise CheckpointError(f"checkpoint cannot be updated (status={found.get('status')}): {target}")
        if str(found.get("origin") or "cxo") == "ceo":
            card = require_ceo_unlock("updated", approved_card, environ=environ)
            found["last_approved_card"] = card
        if at is not None:
            found["due_at"] = _iso_utc(_parse_due_at(at, now=ref_now))
        if repeat_daily_th is not None:
            rep = str(repeat_daily_th).strip()
            if not rep:
                found["repeat_daily_th"] = None
            else:
                if not _HHMM_RE.fullmatch(rep):
                    raise CheckpointError(f"invalid --repeat-daily-th {rep!r} (expected HH:MM)")
                found["repeat_daily_th"] = rep
        if note is not None:
            found["note"] = _validate_note(note)
        found["updated_at"] = _iso_utc(ref_now)
        _write_store_unlocked(store_path, items)
        return dict(found)


def cancel_checkpoint(
    cp_id: str,
    *,
    approved_card: str | None = None,
    store_path: Path = DEFAULT_STORE_PATH,
    now: datetime | None = None,
    environ: dict[str, str] | None = None,
    gate_fn: Callable[[str, dict[str, Any], str], tuple[bool, str, bool]] | None = None,
) -> dict[str, Any]:
    check_write_allowed("cancel", environ=environ, gate_fn=gate_fn)
    target = str(cp_id or "").strip()
    if not _CP_ID_RE.fullmatch(target):
        raise CheckpointError(f"invalid checkpoint id {cp_id!r}")
    ref_now = (now or _utc_now()).astimezone(timezone.utc)
    with _store_lock(store_path):
        items = _read_store_unlocked(store_path)
        found: dict[str, Any] | None = None
        for it in items:
            if str(it.get("id") or "") == target:
                found = it
                break
        if found is None:
            raise CheckpointError(f"checkpoint not found: {target}")
        if found.get("status") == "fired":
            raise CheckpointError(f"checkpoint already fired: {target}")
        if str(found.get("origin") or "cxo") == "ceo":
            card = require_ceo_unlock("cancelled", approved_card, environ=environ)
            found["approved_card"] = card
        found["status"] = "cancelled"
        found["cancelled_at"] = _iso_utc(ref_now)
        _write_store_unlocked(store_path, items)
        return dict(found)


def _default_coo_sid() -> str | None:
    from lib import roles
    return roles.current_lane_clevel("coo")


def _default_send_letter(sid: str, subject: str, body: str, letter_id: str) -> Path:
    from lib import mailbox
    return mailbox.send(
        "coo",
        sid,
        body,
        "system",
        "cos-checkpoint",
        kind="report",
        subject=subject,
        letter_id=letter_id,
    )


def _default_wake_coo(sid: str) -> dict[str, Any]:
    from tools import agent_transport, mail_wake
    woke = agent_transport.paseo_wake("coo", sid, WAKE_LABEL, "cos_checkpoint")
    if woke is not None:
        return {"transport": "paseo_wake", "woke": bool(woke)}
    res = mail_wake.wake(f"coo-{sid}", WAKE_LABEL)
    return {"transport": "mail_wake", "woke": bool(res.get("woke")), "reason": res.get("reason", "")}


def tick_checkpoints(
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    dry_run: bool = False,
    now: datetime | None = None,
    coo_sid_fn: Callable[[], str | None] | None = None,
    send_fn: Callable[[str, str, str, str], Any] | None = None,
    wake_fn: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ref_now = (now or _utc_now()).astimezone(timezone.utc)
    resolve_sid = coo_sid_fn or _default_coo_sid
    sender = send_fn or _default_send_letter
    waker = wake_fn or _default_wake_coo

    fired: list[dict[str, Any]] = []
    expired: list[str] = []
    deferred: list[dict[str, str]] = []
    dirty = False

    with _store_lock(store_path):
        items = _read_store_unlocked(store_path)
        for it in items:
            if str(it.get("status") or "") != "pending":
                continue
            try:
                due_dt = _parse_dt(str(it.get("due_at") or ""))
            except CheckpointError:
                continue
            if due_dt > ref_now:
                continue

            cp_id = str(it.get("id") or "")
            repeat_val = str(it.get("repeat_daily_th") or "").strip() or None
            age_s = (ref_now - due_dt).total_seconds()

            if age_s > STALE_EXPIRE_S:
                expired.append(cp_id)
                if not dry_run:
                    if repeat_val and _HHMM_RE.fullmatch(repeat_val):
                        it["due_at"] = _iso_utc(_next_daily_due(repeat_val, after=ref_now))
                        it["expired_missed_at"] = _iso_utc(ref_now)
                    else:
                        it["status"] = "expired"
                        it["expired_at"] = _iso_utc(ref_now)
                    dirty = True
                continue

            sid = resolve_sid()
            if not sid:
                deferred.append({"id": cp_id, "reason": "coo_unavailable"})
                continue

            safe_label = _sanitize_outbound_text(str(it.get("label") or "checkpoint"))[:64]
            safe_note = _sanitize_outbound_text(str(it.get("note") or ""))[:MAX_NOTE_CHARS]
            subject = f"COS checkpoint: {safe_label}"[:80]
            body = (
                f"COS scheduled checkpoint ({cp_id}, label={safe_label}, due={_iso_th(due_dt)}):\n"
                f"{safe_note}"
            )
            if _CHANNEL_LOWER in subject.lower() or _CHANNEL_LOWER in body.lower():
                raise CheckpointForbidden("outbound checkpoint text unexpectedly contained '<channel'")
            letter_id = f"cp-{cp_id}-{due_dt:%Y%m%d%H%M}"

            wake_res: dict[str, Any] = {"transport": "dry_run", "woke": False}
            if not dry_run:
                sender(sid, subject, body, letter_id)
                wake_res = waker(sid)
                it["fired_at"] = _iso_utc(ref_now)
                if repeat_val and _HHMM_RE.fullmatch(repeat_val):
                    it["due_at"] = _iso_utc(_next_daily_due(repeat_val, after=ref_now))
                else:
                    it["status"] = "fired"
                dirty = True

            fired.append({
                "id": cp_id,
                "label": safe_label,
                "coo_session": sid,
                "subject": subject,
                "letter_id": letter_id,
                "repeat_daily_th": repeat_val,
                "wake": wake_res,
            })

        if dirty and not dry_run:
            _write_store_unlocked(store_path, items)

    return {
        "checked_at": _iso_utc(ref_now),
        "dry_run": bool(dry_run),
        "fired_count": len(fired),
        "fired": fired,
        "expired_count": len(expired),
        "expired": expired,
        "deferred_count": len(deferred),
        "deferred": deferred,
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="schedule a non-family COS checkpoint (coo/cto only, blocked in family turns)")
    p_add.add_argument("--at", required=True, help="ISO8601 timestamp or HH:MM[-TH] in Asia/Bangkok")
    p_add.add_argument("--repeat-daily-th", default=None, help="optional daily Asia/Bangkok HH:MM recurrence")
    p_add.add_argument("--label", required=True, help="short slug [A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
    p_add.add_argument("--note", required=True, help="checkpoint note (<=1000 chars; '<channel' refused)")
    p_add.add_argument("--origin", choices=VALID_ORIGINS, default="cxo", help="cxo (autonomous) or ceo (hard-locked)")
    p_add.add_argument("--order-ref", default=None, help="required when --origin ceo (Q-/RUN-/O-/CO-/tg-<digits>/ceo-...)")
    p_add.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH, help="override checkpoint JSON store path")
    p_add.add_argument("--json", action="store_true", help="emit JSON output")

    p_list = sub.add_parser("list", help="list scheduled COS checkpoints")
    p_list.add_argument("--status", choices=("pending", "fired", "cancelled", "expired", "all"), default="pending")
    p_list.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH, help="override checkpoint JSON store path")
    p_list.add_argument("--json", action="store_true", help="emit JSON output")

    p_upd = sub.add_parser("update", help="update a pending COS checkpoint (origin=ceo requires CEO /run unlock)")
    p_upd.add_argument("id", help="checkpoint id (CP-YYYYMMDD-HHMM-xxxx)")
    p_upd.add_argument("--at", default=None, help="new ISO8601 timestamp or HH:MM[-TH]")
    p_upd.add_argument("--repeat-daily-th", default=None, help="new daily Asia/Bangkok HH:MM (empty clears)")
    p_upd.add_argument("--note", default=None, help="updated checkpoint note")
    p_upd.add_argument("--approved-card", default=None, help="RUN/Q card id (required with ORG_CEO_ROUTINE_UNLOCK=1 for origin=ceo)")
    p_upd.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH, help="override checkpoint JSON store path")
    p_upd.add_argument("--json", action="store_true", help="emit JSON output")

    p_cancel = sub.add_parser("cancel", help="cancel a pending COS checkpoint (coo/cto only, blocked in family turns)")
    p_cancel.add_argument("id", help="checkpoint id (CP-YYYYMMDD-HHMM-xxxx)")
    p_cancel.add_argument("--approved-card", default=None, help="RUN/Q card id (required with ORG_CEO_ROUTINE_UNLOCK=1 for origin=ceo)")
    p_cancel.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH, help="override checkpoint JSON store path")
    p_cancel.add_argument("--json", action="store_true", help="emit JSON output")

    p_tick = sub.add_parser("tick", help="deliver due checkpoints via mailbox + paseo_wake (COS-CHECKPOINT)")
    p_tick.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH, help="override checkpoint JSON store path")
    p_tick.add_argument("--dry-run", action="store_true", help="report due items without sending or mutating store")
    p_tick.add_argument("--now", default=None, help="optional ISO8601 UTC override")
    p_tick.add_argument("--json", action="store_true", help="emit JSON output")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "add":
            item = add_checkpoint(
                at=args.at,
                label=args.label,
                note=args.note,
                repeat_daily_th=args.repeat_daily_th,
                origin=args.origin,
                order_ref=args.order_ref,
                store_path=args.store,
            )
            print(json.dumps(item, ensure_ascii=False, indent=2) if args.json else f"{item['id']} due={item['due_at']} label={item['label']}")
            return 0
        if args.command == "list":
            items = list_checkpoints(status=args.status, store_path=args.store)
            if args.json:
                print(json.dumps({"items": items, "count": len(items)}, ensure_ascii=False, indent=2))
            else:
                for it in items:
                    rep = f" daily={it['repeat_daily_th']}" if it.get("repeat_daily_th") else ""
                    print(f"{it['id']} [{it['status']}] due={it['due_at']}{rep} label={it['label']} :: {it['note']}")
            return 0
        if args.command == "update":
            item = update_checkpoint(
                args.id,
                at=args.at,
                repeat_daily_th=args.repeat_daily_th,
                note=args.note,
                approved_card=args.approved_card,
                store_path=args.store,
            )
            print(json.dumps(item, ensure_ascii=False, indent=2) if args.json else f"updated {item['id']}")
            return 0
        if args.command == "cancel":
            item = cancel_checkpoint(args.id, approved_card=args.approved_card, store_path=args.store)
            print(json.dumps(item, ensure_ascii=False, indent=2) if args.json else f"cancelled {item['id']}")
            return 0
        if args.command == "tick":
            ref_now = _parse_dt(args.now) if args.now else None
            res = tick_checkpoints(store_path=args.store, dry_run=bool(args.dry_run), now=ref_now)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
    except (CheckpointError, CheckpointForbidden) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
