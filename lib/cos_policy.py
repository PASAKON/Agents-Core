"""What a COS (SomPong) may hand to a worker -- one list, enforced in code.

CEO card Q-20261013-1948-4a33 (option 1, 2026-10-13 20:01Z): SomPong may create and
delegate its own research workers -- researcher, data_analyst, browser_operator --
and never a code role ("CTO ไว้ดูแลเรื่อง Coding ในองค์กรอย่างเดียว").

Enforced at three places, each of which refuses on its own:
  1. runners/coo_gate.py -- the only process that holds the COS's hub credential; its
     create_task and delegate_task ops call check_role() before touching the hub, and the
     root dispatcher (runners/coo_dispatch.py) checks again before it starts a worker.
  2. lib.db.create_task -- every Python path that inserts a task row (the org MCP
     registry, runners/cto.py, the COS gate) calls check_role() first.
  3. deploy/coo-gate/org_coo_role.sql -- the org_coo_guard trigger refuses any tasks row
     the Postgres role org_coo writes unless owner_role='coo' and role is in this list.
Keep this tuple and the SQL list identical (tests/test_coo_gate.py checks it).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from typing import Iterable, Mapping
from zoneinfo import ZoneInfo

COS_ROLE = "coo"  # stored hub value stays 'coo' until Phase C
COS_WORKER_ROLES = ("researcher", "data_analyst", "browser_operator")
# SomPong may start or resume a missing peer C-level on Contabo (CEO pick #18, 2026-10-26),
# never itself (mooniex-sompong.service supervises coo). Built from the full 5-role C-level
# roster minus COS_ROLE so runtime code never carries a partial roster literal.
COS_RESPAWN_ROLES = tuple(r for r in ("cto", "cmo", "cgo", "cfo", "coo") if r != COS_ROLE)
COS_RESPAWN_HOST = "contabo"
RESPAWN_WINDOW_S = 10 * 60
RESPAWN_MAX_PER_WINDOW = 1
RESPAWN_MAX_PER_THAI_DAY = 3
# Peer C-level + PM Worker letters from SomPong (#1074, COS request 2026-12-27):
# cto, cmo, cgo, cfo, cawo (#195) and project_manager only (never coo, ceo, or project_head).
# Built from the full 6-role C-level roster so runtime code never carries a partial roster literal.
COS_LETTER_ROLES = tuple(
    r for r in ("cto", "cmo", "cgo", "cfo", "coo", "cawo") if r != COS_ROLE
) + ("project_manager",)
COS_LETTER_KINDS = ("question", "blocker", "report", "fyi")
COS_LETTER_SUBJECT_MAX = 120
COS_LETTER_MESSAGE_MAX = 2000
COS_LETTER_WINDOW_S = 3600
COS_LETTER_MAX_PER_WINDOW = 25
THAI_TZ = ZoneInfo("Asia/Bangkok")


class CosRoleRefused(PermissionError):
    """A COS-owned task asked for a role outside COS_WORKER_ROLES."""


class CosRespawnRefused(CosRoleRefused):
    """A COS respawn request named a role outside COS_RESPAWN_ROLES or a non-Contabo host."""


class CosLetterRefused(CosRoleRefused):
    """A COS letter request named a role outside COS_LETTER_ROLES or kind outside COS_LETTER_KINDS."""


def check_role(owner_role: str | None, role: str) -> None:
    """Raise CosRoleRefused when a cos/coo-owned task names any other role.

    Other owners pass untouched: this guard narrows the COS, nobody else."""
    if (owner_role or "").strip().lower() not in (COS_ROLE, "cos"):
        return
    if role not in COS_WORKER_ROLES:
        raise CosRoleRefused(
            f"role {role!r} refused for a coo task: SomPong may delegate only "
            f"{', '.join(COS_WORKER_ROLES)} (CEO card Q-20261013-1948-4a33). "
            f"Code work goes to a CTO: SendMessage it the brief.")


def check_respawn(role: str, host: str = COS_RESPAWN_HOST) -> None:
    """Raise CosRespawnRefused unless role is in COS_RESPAWN_ROLES and host is contabo."""
    if role not in COS_RESPAWN_ROLES:
        raise CosRespawnRefused(
            f"role {role!r} refused for respawn_clevel: SomPong may respawn only "
            f"{', '.join(COS_RESPAWN_ROLES)}")
    if host != COS_RESPAWN_HOST:
        raise CosRespawnRefused(
            f"host {host!r} refused for respawn_clevel: other hosts wait for Run Inbox P2")


def check_letter(role: str, kind: str) -> None:
    """Raise CosLetterRefused unless role is in COS_LETTER_ROLES and kind is in COS_LETTER_KINDS."""
    if role not in COS_LETTER_ROLES:
        raise CosLetterRefused(
            f"role {role!r} refused for clevel_letter: SomPong may send letters only to "
            f"{', '.join(COS_LETTER_ROLES)}")
    if kind not in COS_LETTER_KINDS:
        raise CosLetterRefused(
            f"kind {kind!r} refused for clevel_letter: kind must be one of "
            f"{', '.join(COS_LETTER_KINDS)}")


def _parse_ts(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def respawn_rate_limit_reason(
    events: Iterable[Mapping[str, object]],
    role: str,
    *,
    now: float | datetime | str | None = None,
    exclude_id: int | None = None,
) -> str | None:
    """Return a refusal reason if `role` exceeds <=1 per 10 min or <=3 per Thai day."""
    now_dt = _parse_ts(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)
    now_thai_date = now_dt.astimezone(THAI_TZ).date()
    in_window = 0
    in_thai_day = 0
    events = list(events)
    # A request with a done event is settled: it counts once at its start (started: true) or not
    # at all (refused before launch). A request with no done event yet counts, so a pending or
    # uncertain launch keeps its slot (fail closed).
    settled_requests = set()
    for ev in events:
        if ev.get('kind') != 'coo_respawn_done':
            continue
        p = ev.get('payload')
        if isinstance(p, str):
            try:
                p = json.loads(p)
            except ValueError:
                continue
        if isinstance(p, Mapping) and p.get('request_id') is not None:
            settled_requests.add(p.get('request_id'))
    for ev in events:
        if exclude_id is not None and ev.get("id") == exclude_id:
            continue
        raw_payload = ev.get("payload")
        if isinstance(raw_payload, str):
            try:
                payload = json.loads(raw_payload)
            except ValueError:
                continue
        elif isinstance(raw_payload, Mapping):
            payload = raw_payload
        else:
            continue
        if not isinstance(payload, Mapping):
            continue
        # A done event without `started` (written before that key existed) counts when ok.
        if ev.get('kind') == 'coo_respawn_done' and payload.get('started', payload.get('ok')) is not True:
            continue
        if ev.get('kind') != 'coo_respawn_done' and ev.get('id') in settled_requests:
            continue
        ev_dt = _parse_ts(ev.get("ts"))
        uncertain = ev_dt is None or ev_dt > now_dt
        age_s = 0 if uncertain else (now_dt - ev_dt).total_seconds()
        if payload.get('role') == role and age_s < RESPAWN_WINDOW_S:
            in_window += 1
        if uncertain or ev_dt.astimezone(THAI_TZ).date() == now_thai_date:
            in_thai_day += 1
    if in_window >= RESPAWN_MAX_PER_WINDOW:
        return (f"rate limit: role {role!r} already has {in_window} respawn request(s) in the last "
                f"10 minutes (max {RESPAWN_MAX_PER_WINDOW} per 10 min)")
    if in_thai_day >= RESPAWN_MAX_PER_THAI_DAY:
        return (f"rate limit: globally already has {in_thai_day} respawns today in "
                f"Asia/Bangkok (max {RESPAWN_MAX_PER_THAI_DAY} per Thai day)")
    return None


def letter_rate_limit_reason(
    rows: Iterable[Mapping[str, object]],
    session_id: str,
    now: float | datetime | str | None = None,
    *,
    exclude_id: int | None = None,
) -> str | None:
    """Return a refusal reason if `session_id` exceeds <=25 letters per hour."""
    now_dt = _parse_ts(now) if now is not None else datetime.now(timezone.utc)
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)
    in_window = 0
    for ev in rows:
        if exclude_id is not None and ev.get("id") == exclude_id:
            continue
        if ev.get("kind") not in (None, "coo_letter_request"):
            continue
        raw_payload = ev.get("payload")
        if isinstance(raw_payload, str):
            try:
                payload = json.loads(raw_payload)
            except ValueError:
                in_window += 1
                continue
        elif isinstance(raw_payload, Mapping):
            payload = raw_payload
        else:
            in_window += 1
            continue
        if not isinstance(payload, Mapping):
            in_window += 1
            continue
        by_session = payload.get("by_session")
        if by_session is None:
            by_session = payload.get("session_id")
        if by_session != session_id:
            continue
        ev_dt = _parse_ts(ev.get("ts"))
        uncertain = ev_dt is None or ev_dt > now_dt
        age_s = 0.0 if uncertain else (now_dt - ev_dt).total_seconds()
        if age_s < COS_LETTER_WINDOW_S:
            in_window += 1
    if in_window >= COS_LETTER_MAX_PER_WINDOW:
        return (
            f"rate limit: session {session_id!r} already has {in_window} letter request(s) "
            f"in the last hour (max {COS_LETTER_MAX_PER_WINDOW} per hour)"
        )
    return None


# Legacy aliases kept until Phase C completes (O-20261227-0235-6bba).
COO_ROLE = COS_ROLE
COO_WORKER_ROLES = COS_WORKER_ROLES
COO_RESPAWN_ROLES = COS_RESPAWN_ROLES
COO_RESPAWN_HOST = COS_RESPAWN_HOST
COO_LETTER_ROLES = COS_LETTER_ROLES
COO_LETTER_KINDS = COS_LETTER_KINDS
COO_LETTER_SUBJECT_MAX = COS_LETTER_SUBJECT_MAX
COO_LETTER_MESSAGE_MAX = COS_LETTER_MESSAGE_MAX
COO_LETTER_WINDOW_S = COS_LETTER_WINDOW_S
COO_LETTER_MAX_PER_WINDOW = COS_LETTER_MAX_PER_WINDOW
CooRoleRefused = CosRoleRefused
CooRespawnRefused = CosRespawnRefused
CooLetterRefused = CosLetterRefused
