"""Unified read-only presence resolver across hub live_sessions, local Paseo rooms, and shadow tabs.

ORG-283133 S1 (PM-20261229-002):
- Never publishes AGY/Codex rooms into hub `live_sessions` (`scripts/live-sessions.sh` is SendMessage-only).
- Never hard-codes the five C-level lanes: resolves every role in `lib.roles` including `project_head`
  and `project_manager`.
- `job` is descriptive only (e.g. CtoDesk/CtoTools are Developer work): grants no role or right.
- Claim file (`state/locks/<role>-<sid>.paseo`) and Paseo labels (`org.role`, `org.sid`) MUST agree.
  A mismatch is `unknown`, never `live`. A label alone proves nothing.
- Failed/timed-out Paseo or hub reads, or expired records, are `unknown`, never `closed` or offline.
- At most one `paseo agent ls --json` per run via short-TTL in-process cache.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

from lib import roles

ROOT = Path(__file__).resolve().parent.parent
LOCKS_DIR = ROOT / "state" / "locks"
DEFAULT_TTL_S = 15.0
STATES: tuple[str, ...] = ("live", "asleep", "closed", "unknown")
_BOX_RE = re.compile(r"^([a-z][a-z_]{1,31})-([A-Za-z0-9][A-Za-z0-9-]{0,63})$")
_CLAIM_FILE_RE = re.compile(r"^([a-z][a-z_]{1,31})-([A-Za-z0-9][A-Za-z0-9-]{0,63})\.paseo$")
_LIVE_STATUSES: frozenset[str] = frozenset({"running", "idle"})
_CLOSED_STATUSES: frozenset[str] = frozenset({"archived", "exited", "stopped"})
_ASLEEP_STATUSES: frozenset[str] = frozenset({"closed"})
_CLOSED_SESSION_STATUSES: frozenset[str] = frozenset({"closed", "saved", "force_saved", "abandoned"})


def _read_session_statuses(
    session_status_fn: Callable[[], dict[str, str]] | None,
) -> tuple[bool, dict[str, str], str]:
    """Read `{role-sid: status}` through `tools.session_status.list_sessions()`.

    Never swallows failures silently: returns `(ok, statuses, error_type)` so a
    failed read stays visible in the snapshot and absent boxes stay `unknown`.
    """
    if session_status_fn is not None:
        try:
            raw = session_status_fn()
            return True, {str(k): str(v).strip().lower() for k, v in (raw or {}).items()}, ""
        except Exception as exc:  # noqa: BLE001
            return False, {}, f"session_status_error:{type(exc).__name__}"
    try:
        from tools import session_status
        rows = session_status.list_sessions()
        out: dict[str, str] = {}
        for rd in rows:
            role = str(rd.get("role") or "").strip().lower()
            sid = str(rd.get("session_id") or "").strip()
            st = str(rd.get("status") or "").strip().lower()
            if role and sid and st:
                out[f"{role}-{sid}"] = st
        return True, out, ""
    except Exception as exc:  # noqa: BLE001
        return False, {}, f"session_status_error:{type(exc).__name__}"


def _active_pointer_sid(lane: str, locks_dir: Path) -> str:
    try:
        raw = (locks_dir / f"{lane}-active").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if raw.startswith(f"{lane}-"):
        return raw[len(lane) + 1:]
    return raw

# Short-TTL process-local cache: key -> (monotonic_ts, (ok, rows_or_reason))
_PASEO_CACHE: dict[str, tuple[float, tuple[bool, list[dict[str, Any]] | str]]] = {}


@dataclass(frozen=True)
class PresenceRecord:
    role: str
    sid: str
    job: str
    project: str
    provider: str
    host: str
    state: str
    source: str
    verified_at: str
    expires_at: str | None
    reason: str = ""
    activity: str = ""

    @property
    def box(self) -> str:
        return f"{self.role}-{self.sid}"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["box"] = self.box
        return d


def clear_cache() -> None:
    """Clear the process-local `agent ls` cache (used by tests and explicit refreshes)."""
    _PASEO_CACHE.clear()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _self_host() -> str:
    try:
        from lib import config
        return str(config.self_host())
    except Exception:
        return str(os.environ.get("ORG_HOST") or "contabo").strip().lower() or "contabo"


def _allowed_roles() -> frozenset[str]:
    return frozenset({*roles.c_level_roles(), roles.PH_ROLE, roles.PM_ROLE})


def _infer_provider(agent: dict[str, Any]) -> str:
    raw = str(agent.get("provider") or agent.get("backend") or agent.get("engine") or "").strip().lower()
    if not raw:
        labels = agent.get("labels") or {}
        if isinstance(labels, dict):
            raw = str(labels.get("org.provider") or "").strip().lower()
    if "agy" in raw or "antigravity" in raw or "gemini" in raw:
        return "agy"
    if "codex" in raw or "openai" in raw:
        return "codex"
    if "shadow" in raw:
        return "shadow"
    if "claude" in raw or "anthropic" in raw:
        return "claude"
    return raw or "unknown"


def _paseo_agent_ls(
    *,
    cache_key: str,
    ttl_s: float = DEFAULT_TTL_S,
    runner: Callable[[], list[dict[str, Any]] | None] | None = None,
) -> tuple[bool, list[dict[str, Any]] | str]:
    now_mono = time.monotonic()
    cached = _PASEO_CACHE.get(cache_key)
    if cached is not None and (now_mono - cached[0]) < max(0.0, ttl_s):
        return cached[1]

    if runner is not None:
        try:
            rows = runner()
        except Exception as exc:  # noqa: BLE001
            val: tuple[bool, list[dict[str, Any]] | str] = (False, f"paseo_error:{type(exc).__name__}")
        else:
            if isinstance(rows, list):
                val = (True, [r for r in rows if isinstance(r, dict)])
            else:
                val = (False, "paseo_timeout_or_none")
    else:
        try:
            from tools import paseo_ph
            res = paseo_ph._run("agent", "ls", "--json", timeout=20)
            if res is None:
                val = (False, "paseo_timeout")
            elif res.returncode != 0:
                val = (False, f"paseo_rc_{res.returncode}")
            else:
                parsed = json.loads(res.stdout or "[]")
                val = (True, [r for r in parsed if isinstance(r, dict)]) if isinstance(parsed, list) else (False, "paseo_bad_json")
        except Exception as exc:  # noqa: BLE001
            val = (False, f"paseo_error:{type(exc).__name__}")

    _PASEO_CACHE[cache_key] = (now_mono, val)
    return val


def _paseo_active_here(locks_dir: Path, runner: Callable[[], list[dict[str, Any]] | None] | None) -> bool:
    if runner is not None:
        return True
    try:
        from tools import paseo_ph
        if paseo_ph.enabled():
            return True
    except Exception:
        pass
    try:
        return any(locks_dir.glob("*.paseo"))
    except OSError:
        return False


def _read_hub_records(
    now_dt: datetime,
    ttl_s: float,
    allowed: frozenset[str],
    hub_rows_fn: Callable[[], list[dict[str, Any]]] | None,
) -> tuple[bool, list[PresenceRecord], str]:
    verified = _iso_utc(now_dt)
    expires = _iso_utc(now_dt + timedelta(seconds=ttl_s))
    try:
        if hub_rows_fn is not None:
            raw_rows = list(hub_rows_fn())
        else:
            from lib import db, portfolio
            with db.get_conn() as conn:
                if isinstance(conn, db._SnapshotConnection):
                    return False, [], "hub_snapshot_stale"
                raw_rows = list(portfolio._live_by_sid(conn).values())
    except Exception as exc:  # noqa: BLE001
        return False, [], f"hub_error:{type(exc).__name__}"

    out: list[PresenceRecord] = []
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        role = str(r.get("role") or "").strip().lower()
        sid = str(r.get("sid") or r.get("session_id") or "").strip()
        if role not in allowed or not _BOX_RE.fullmatch(f"{role}-{sid}"):
            continue
        status = str(r.get("status") or "").strip().lower()
        row_exp = _parse_iso(r.get("expires_at"))
        expired = bool(r.get("stale")) or (row_exp is not None and row_exp <= now_dt)
        if expired:
            state, reason = "unknown", "expired"
        elif status in _CLOSED_STATUSES:
            state, reason = "closed", status
        elif status in _LIVE_STATUSES:
            state, reason = "live", ""
            act = str(r.get("activity") or "").strip().lower()
        else:
            state, reason = "unknown", f"status:{status or 'empty'}"
            act = ""
        if status in _CLOSED_STATUSES or expired:
            act = ""
        out.append(PresenceRecord(
            role=role,
            sid=sid,
            job=str(r.get("job") or ""),
            project=str(r.get("project") or ""),
            provider=str(r.get("provider") or "claude").strip().lower() or "claude",
            host=str(r.get("host") or _self_host()).strip().lower(),
            state=state,
            source="hub_live_sessions",
            verified_at=str(r.get("verified_at") or verified),
            expires_at=str(r.get("expires_at") or expires),
            reason=reason,
            activity=act,
        ))
    return True, out, ""


def _read_claim_value(path: Path) -> str:
    try:
        val = path.read_text(encoding="utf-8").strip()
        return val or "?"
    except (OSError, UnicodeError):
        return "?"


def _read_paseo_and_shadow_records(
    *,
    now_dt: datetime,
    ttl_s: float,
    locks_dir: Path,
    allowed: frozenset[str],
    here: str,
    paseo_runner: Callable[[], list[dict[str, Any]] | None] | None,
    shadow_rooms_fn: Callable[[], dict[str, dict[str, Any]]] | None,
    known_boxes: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[bool, list[PresenceRecord], str, list[dict[str, str]]]:
    if not _paseo_active_here(locks_dir, paseo_runner):
        return True, [], "paseo_disabled", []

    ok, res = _paseo_agent_ls(cache_key=f"{here}:{locks_dir}", ttl_s=ttl_s, runner=paseo_runner)
    verified = _iso_utc(now_dt)
    expires = _iso_utc(now_dt + timedelta(seconds=ttl_s))
    agents_by_id: dict[str, dict[str, Any]] = {}
    paseo_err = ""
    if ok and isinstance(res, list):
        for ag in res:
            aid = str(ag.get("id") or "").strip()
            if aid:
                agents_by_id[aid] = ag
    else:
        paseo_err = str(res)

    out: list[PresenceRecord] = []
    matched_agent_ids: set[str] = set()

    # 1. Local Paseo claims matched against agent labels (claim + labels MUST agree!)
    claim_files = sorted(locks_dir.glob("*.paseo")) if locks_dir.is_dir() else []
    for cf in claim_files:
        m = _CLAIM_FILE_RE.fullmatch(cf.name)
        if not m:
            continue
        role, sid = m.group(1), m.group(2)
        if role not in allowed:
            continue
        claim_val = _read_claim_value(cf)
        if not ok:
            out.append(PresenceRecord(
                role=role, sid=sid, job="", project="", provider="unknown", host=here,
                state="unknown", source="claim_only", verified_at=verified, expires_at=expires,
                reason=paseo_err or "paseo_unavailable",
            ))
            continue
        if claim_val == "?" or claim_val.startswith("label:"):
            out.append(PresenceRecord(
                role=role, sid=sid, job="", project="", provider="unknown", host=here,
                state="unknown", source="claim_only", verified_at=verified, expires_at=expires,
                reason="claim_unresolved",
            ))
            continue
        ag = agents_by_id.get(claim_val)
        if ag is None:
            out.append(PresenceRecord(
                role=role, sid=sid, job="", project="", provider="unknown", host=here,
                state="closed", source="paseo_local", verified_at=verified, expires_at=expires,
                reason="agent_missing",
            ))
            continue
        matched_agent_ids.add(claim_val)

        labels = ag.get("labels") if isinstance(ag.get("labels"), dict) else {}
        lbl_role = str(labels.get("org.role") or "").strip().lower()
        lbl_sid_primary = str(labels.get("org.sid") or "").strip()
        lbl_sid_alt = str(labels.get("org.session_id") or "").strip()
        if lbl_sid_primary and lbl_sid_alt and lbl_sid_primary != lbl_sid_alt:
            out.append(PresenceRecord(
                role=role, sid=sid,
                job=str(labels.get("org.job") or ""),
                project=str(labels.get("org.project") or ""),
                provider=_infer_provider(ag),
                host=here,
                state="unknown",
                source="paseo_local",
                verified_at=verified,
                expires_at=expires,
                reason="claim_label_mismatch",
            ))
            continue
        lbl_sid = lbl_sid_primary or lbl_sid_alt
        if lbl_role != role or lbl_sid != sid:
            out.append(PresenceRecord(
                role=role, sid=sid,
                job=str(labels.get("org.job") or ""),
                project=str(labels.get("org.project") or ""),
                provider=_infer_provider(ag),
                host=here,
                state="unknown",
                source="paseo_local",
                verified_at=verified,
                expires_at=expires,
                reason="claim_label_mismatch",
            ))
            continue

        archived = bool(ag.get("archivedAt"))
        st = str(ag.get("status") or "").strip().lower()
        if archived or st in _CLOSED_STATUSES:
            state, reason = "closed", "archived" if archived else st
        elif st in _LIVE_STATUSES:
            state, reason, act = "live", "", st
        elif st in _ASLEEP_STATUSES:
            state, reason, act = "asleep", "idle_unloaded", ""
        else:
            state, reason, act = "unknown", f"status:{st or 'empty'}", ""
        if archived or st in _CLOSED_STATUSES:
            act = ""
        out.append(PresenceRecord(
            role=role,
            sid=sid,
            job=str(labels.get("org.job") or ""),
            project=str(labels.get("org.project") or ""),
            provider=_infer_provider(ag),
            host=here,
            state=state,
            source="paseo_local",
            verified_at=verified,
            expires_at=expires,
            reason=reason,
            activity=act,
        ))

    # 2. Shadow tabs for remote rooms (labels alone never make a room live without shadow registry!)
    shadow_map: dict[str, dict[str, Any]] = {}
    try:
        if shadow_rooms_fn is not None:
            shadow_map = dict(shadow_rooms_fn() or {})
        else:
            from tools import paseo_ph
            shadow_map = dict(paseo_ph._shadow_rooms_by_ph() or {})
    except Exception:
        shadow_map = {}

    for ph_sid, entry in shadow_map.items():
        if not isinstance(entry, dict):
            continue
        r_host = str(entry.get("host") or here).strip().lower()
        room_id = str(entry.get("id") or "").strip()
        if not ok:
            out.append(PresenceRecord(
                role=roles.PH_ROLE, sid=str(ph_sid), job="", project=str(entry.get("label") or ""),
                provider="shadow", host=r_host, state="unknown", source="paseo_shadow",
                verified_at=verified, expires_at=expires, reason=paseo_err or "paseo_unavailable",
            ))
            continue
        matched_ag = None
        for ag in agents_by_id.values():
            labels = ag.get("labels") if isinstance(ag.get("labels"), dict) else {}
            if (
                (room_id and str(labels.get("org.shadow_room") or "") == room_id)
                or str(labels.get("org.ph_sid") or "") == str(ph_sid)
                or (
                    str(labels.get("org.sid") or labels.get("org.session_id") or "") == str(ph_sid)
                    and str(labels.get("org.role") or "") == roles.PH_ROLE
                )
            ):
                matched_ag = ag
                break
        act = ""
        if matched_ag is None:
            state, reason = "unknown", "shadow_tab_unobserved"
        else:
            maid = str(matched_ag.get("id") or "").strip()
            if maid:
                matched_agent_ids.add(maid)
            if matched_ag.get("archivedAt") or str(matched_ag.get("status") or "").lower() in _CLOSED_STATUSES:
                state, reason = "closed", "shadow_archived"
            elif str(matched_ag.get("status") or "").lower() in _LIVE_STATUSES:
                mst = str(matched_ag.get("status") or "").lower()
                state, reason, act = "live", "", mst
            elif str(matched_ag.get("status") or "").lower() in _ASLEEP_STATUSES:
                state, reason = "asleep", "shadow_idle_unloaded"
            else:
                state, reason = "unknown", f"status:{matched_ag.get('status') or 'empty'}"
        out.append(PresenceRecord(
            role=roles.PH_ROLE, sid=str(ph_sid), job="", project=str(entry.get("label") or ""),
            provider="shadow", host=r_host, state=state, source="paseo_shadow",
            verified_at=verified, expires_at=expires, reason=reason, activity=act,
        ))

    # 3. Unclaimed local `running` rooms (not archived, not shadow, no matching claim or hub record).
    # Kept separate from `records` so labels alone still cannot forge identity in `resolve()`.
    unclaimed_running: list[dict[str, str]] = []
    if ok:
        for aid, ag in agents_by_id.items():
            if aid in matched_agent_ids:
                continue
            if ag.get("archivedAt"):
                continue
            st = str(ag.get("status") or "").strip().lower()
            if st != "running":
                continue
            labels = ag.get("labels") if isinstance(ag.get("labels"), dict) else {}
            if labels.get("org.shadow_room") or labels.get("org.ph_sid"):
                continue
            lbl_role = str(labels.get("org.role") or "").strip().lower()
            lbl_sid = str(labels.get("org.sid") or labels.get("org.session_id") or "").strip()
            if lbl_role and lbl_sid and (lbl_role, lbl_sid) in known_boxes:
                continue
            unclaimed_running.append({
                "id": aid,
                "provider": _infer_provider(ag),
                "status": st,
            })

    return ok, out, paseo_err, unclaimed_running


def snapshot(
    *,
    now: datetime | None = None,
    ttl_s: float = DEFAULT_TTL_S,
    locks_dir: Path | None = None,
    host: str | None = None,
    hub_rows_fn: Callable[[], list[dict[str, Any]]] | None = None,
    paseo_runner: Callable[[], list[dict[str, Any]] | None] | None = None,
    shadow_rooms_fn: Callable[[], dict[str, dict[str, Any]]] | None = None,
    session_status_fn: Callable[[], dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Return a unified read-only presence snapshot across hub, local Paseo, and shadow tabs."""
    now_dt = now or _utc_now()
    ldir = Path(locks_dir or LOCKS_DIR)
    here = str(host or _self_host()).strip().lower()
    allowed = _allowed_roles()

    hub_ok, hub_recs, hub_err = _read_hub_records(now_dt, ttl_s, allowed, hub_rows_fn)
    known_boxes = frozenset((r.role, r.sid) for r in hub_recs if r.host == here and r.state == "live")
    paseo_ok, paseo_recs, paseo_err, unclaimed_running = _read_paseo_and_shadow_records(
        now_dt=now_dt,
        ttl_s=ttl_s,
        locks_dir=ldir,
        allowed=allowed,
        here=here,
        paseo_runner=paseo_runner,
        shadow_rooms_fn=shadow_rooms_fn,
        known_boxes=known_boxes,
    )
    ss_ok, sess_statuses, ss_err = _read_session_statuses(session_status_fn)

    records = [*hub_recs, *paseo_recs]
    return {
        "verified_at": _iso_utc(now_dt),
        "expires_at": _iso_utc(now_dt + timedelta(seconds=ttl_s)),
        "host": here,
        "locks_dir": str(ldir),
        "hub_ok": hub_ok,
        "hub_error": hub_err,
        "paseo_ok": paseo_ok,
        "paseo_error": paseo_err,
        "session_status_ok": ss_ok,
        "session_status_error": ss_err,
        "session_statuses": sess_statuses,
        "unclaimed_running": unclaimed_running,
        "unclaimed_running_count": len(unclaimed_running),
        "records": records,
    }


def resolve(
    box: str,
    *,
    host: str | None = None,
    snap: dict[str, Any] | None = None,
    now: datetime | None = None,
    ttl_s: float = DEFAULT_TTL_S,
    locks_dir: Path | None = None,
    hub_rows_fn: Callable[[], list[dict[str, Any]]] | None = None,
    paseo_runner: Callable[[], list[dict[str, Any]] | None] | None = None,
    shadow_rooms_fn: Callable[[], dict[str, dict[str, Any]]] | None = None,
    session_status_fn: Callable[[], dict[str, str]] | None = None,
) -> PresenceRecord:
    """Resolve one `<role>-<sid>` box to a PresenceRecord (live | asleep | closed | unknown)."""
    now_dt = now or _utc_now()
    m = _BOX_RE.fullmatch(str(box or "").strip())
    if not m:
        return PresenceRecord(
            role="unknown", sid=str(box or ""), job="", project="", provider="unknown",
            host=str(host or _self_host()), state="unknown", source="none",
            verified_at=_iso_utc(now_dt), expires_at=_iso_utc(now_dt + timedelta(seconds=ttl_s)),
            reason="invalid_box",
        )
    role, sid = m.group(1), m.group(2)
    s = snap if snap is not None else snapshot(
        now=now_dt, ttl_s=ttl_s, locks_dir=locks_dir, host=host,
        hub_rows_fn=hub_rows_fn, paseo_runner=paseo_runner, shadow_rooms_fn=shadow_rooms_fn,
        session_status_fn=session_status_fn,
    )
    matches = [r for r in (s.get("records") or []) if r.role == role and r.sid == sid]
    if host is not None:
        h_key = str(host).strip().lower()
        matches = [r for r in matches if r.host == h_key]

    if not matches:
        # Review #2: `closed` requires POSITIVE evidence; absence alone is always `unknown` (not_observed).
        sess_st = (s.get("session_statuses") or {}).get(f"{role}-{sid}", "")
        if sess_st in _CLOSED_SESSION_STATUSES:
            return PresenceRecord(
                role=role, sid=sid, job="", project="", provider="unknown",
                host=str(host or s.get("host") or _self_host()), state="closed", source="session_status",
                verified_at=str(s.get("verified_at") or _iso_utc(now_dt)),
                expires_at=s.get("expires_at"), reason=f"session_status:{sess_st}",
            )
        if role in roles.c_level_roles():
            ldir = Path(locks_dir or s.get("locks_dir") or LOCKS_DIR)
            active_sid = _active_pointer_sid(role, ldir)
            if active_sid and active_sid != sid:
                active_live = any(
                    r.role == role and r.sid == active_sid and r.state in ("live", "asleep")
                    for r in (s.get("records") or [])
                )
                if active_live:
                    return PresenceRecord(
                        role=role, sid=sid, job="", project="", provider="unknown",
                        host=str(host or s.get("host") or _self_host()), state="closed", source="active_pointer",
                        verified_at=str(s.get("verified_at") or _iso_utc(now_dt)),
                        expires_at=s.get("expires_at"), reason="superseded_by_active",
                    )
        errs = [
            e for e in (s.get("hub_error"), s.get("paseo_error"), s.get("session_status_error"))
            if e and e != "paseo_disabled"
        ]
        reason = ";".join(errs) if errs else "not_observed"
        return PresenceRecord(
            role=role, sid=sid, job="", project="", provider="unknown",
            host=str(host or s.get("host") or _self_host()), state="unknown", source="none",
            verified_at=str(s.get("verified_at") or _iso_utc(now_dt)),
            expires_at=s.get("expires_at"), reason=reason,
        )

    # Duplicate sid across two distinct hosts without explicit host pin -> fail-closed unknown!
    distinct_hosts = {r.host for r in matches if r.host}
    if host is None and len(distinct_hosts) > 1:
        return PresenceRecord(
            role=role, sid=sid, job=matches[0].job, project=matches[0].project,
            provider=matches[0].provider, host=",".join(sorted(distinct_hosts)),
            state="unknown", source=matches[0].source,
            verified_at=str(s.get("verified_at") or _iso_utc(now_dt)),
            expires_at=s.get("expires_at"), reason="duplicate_sid_multi_host",
        )

    # Precedence:
    # 1. claim_label_mismatch -> unknown (fail-closed!)
    # 2. live -> live (reopened room beats any old closing c_level_sessions row)
    # 3. asleep -> closed if c_level_sessions has a closing status, else asleep
    # 4. unknown -> unknown
    # 5. closed
    for r in matches:
        if r.reason == "claim_label_mismatch":
            return r
    for r in matches:
        if r.state == "live":
            return r
    sess_st = (s.get("session_statuses") or {}).get(f"{role}-{sid}", "")
    for r in matches:
        if r.state == "asleep":
            if sess_st in _CLOSED_SESSION_STATUSES:
                return PresenceRecord(
                    role=r.role, sid=r.sid, job=r.job, project=r.project,
                    provider=r.provider, host=r.host, state="closed", source="session_status",
                    verified_at=r.verified_at, expires_at=r.expires_at,
                    reason=f"session_status:{sess_st}",
                )
            return r
    for r in matches:
        if r.state == "unknown":
            return r
    return matches[0]
