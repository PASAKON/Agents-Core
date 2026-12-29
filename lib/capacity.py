"""Honest per-host running-work count, overlap checks, and fixed host guards (ORG-283133 S4).

Uses S1's `lib.presence.snapshot()` for all room states (never writes a second room resolver)
and `lib.proc.pid_alive()` for task worker PIDs on the LOCAL host only (never calls `os.kill`,
and never checks a remote host's PID against Contabo's process table).

Counting rules:
  - Worker-slot consumers: `task_workers` + running `ph_rooms` + running `shadow_tabs` + allow-listed `timer_jobs`.
  - Idle PH rooms (`activity == "idle"`) are reported in `ph_idle` and take NO slot.
  - Non-allow-listed timers (`config/hosts.yaml` `router.slot_timers`) are reported in `timer_other` and take NO slot.
  - Shadow tabs count on their REMOTE host (`record.host`), never on Contabo.
  - `clevel_rooms` and `pm_rooms` are reported for visibility and NEVER consume a worker slot.
  - `asleep_rooms` and `unknown_rooms` consume NO worker slot.
  - Any unreadable source OR any `unknown_rooms > 0` sets `complete=False`, `unknown=True`,
    `slots_used=None`, and reports `slots_min` (the lower bound) — never a certain 0.

Overlap & fixed host rules:
  - Repo-relative `touches` paths are scoped by `project` (same path in two different repos does not overlap).
  - Path overlap and global (non-host-scoped) lease overlap block on EVERY host (task waits).
  - Render limit (1 on `mac`, 1 on `contabo`), CGO pull window (`06:25-06:45 TH` on `contabo`),
    and host-scoped leases apply per host.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys
from typing import Any, Callable

import yaml

from lib import config, db, presence, proc, roles

BKK = timezone(timedelta(hours=7))
DEFAULT_HOSTS: tuple[str, ...] = ("contabo", "winbox", "mac")
CGO_PULL_START_MIN = 6 * 60 + 25   # 06:25 TH
CGO_PULL_END_MIN = 6 * 60 + 45     # 06:45 TH
RENDER_HOSTS = frozenset({"mac", "contabo"})
RENDER_KINDS = frozenset({"render", "edit"})
HEAVY_CPU_KINDS = frozenset({"render", "edit", "heavy_cpu", "breakdown", "encode"})
DEFAULT_SLOT_TIMERS: tuple[str, ...] = ("org-g2-queue", "org-cgo-daily")


def slot_timer_names() -> frozenset[str]:
    """Read allow-listed slot-consuming timer unit stems from `config/hosts.yaml`."""
    try:
        raw = yaml.safe_load(config.HOSTS_CONFIG.read_text(encoding="utf-8")) or {}
        items = (raw.get("router") or {}).get("slot_timers")
        if isinstance(items, list):
            return frozenset(_unit_stem(str(x)) for x in items if str(x or "").strip())
    except Exception:  # noqa: BLE001
        pass
    return frozenset(DEFAULT_SLOT_TIMERS)


def _unit_stem(name: str) -> str:
    s = str(name or "").strip().lower()
    for suf in (".service", ".timer"):
        if s.endswith(suf):
            return s[: -len(suf)]
    return s


def _read_tasks_raw(
    tasks_fn: Callable[[], list[dict[str, Any]]] | None,
) -> tuple[bool, list[dict[str, Any]], str]:
    try:
        if tasks_fn is not None:
            rows = tasks_fn()
        else:
            rows = db.list_tasks(status="in_progress", limit=500)
        return True, [r for r in (rows or []) if isinstance(r, dict)], ""
    except Exception as exc:  # noqa: BLE001
        return False, [], f"tasks_error:{type(exc).__name__}"


def _read_timers_default(host: str) -> tuple[bool, list[dict[str, Any]], str]:
    """Read running timer-triggered systemd services on the LOCAL Linux host only (read-only, bounded)."""
    if host != presence._self_host():
        return False, [], "remote_timers_unmeasured"
    if sys.platform != "linux":
        return False, [], "local_timers_unmeasured"
    try:
        t_res = subprocess.run(
            ["systemctl", "list-timers", "--all", "--no-legend", "--plain"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if t_res.returncode != 0:
            return False, [], f"timers_rc_{t_res.returncode}"
        timer_units: set[str] = set()
        for line in (t_res.stdout or "").splitlines():
            parts = line.split()
            for tok in parts:
                if tok.endswith(".timer"):
                    timer_units.add(tok[:-6] + ".service")
                    break
        if not timer_units:
            return True, [], ""
        s_res = subprocess.run(
            ["systemctl", "list-units", "--type=service", "--state=activating,active", "--no-legend", "--plain"],
            capture_output=True, text=True, timeout=3, check=False,
        )
        if s_res.returncode != 0:
            return False, [], f"timers_units_rc_{s_res.returncode}"
        running: list[dict[str, Any]] = []
        for line in (s_res.stdout or "").splitlines():
            parts = line.split()
            if parts and parts[0] in timer_units:
                running.append({"id": parts[0], "host": host, "kind": "timer"})
        return True, running, ""
    except (OSError, subprocess.SubprocessError) as exc:
        return False, [], f"timers_error:{type(exc).__name__}"


def _read_timers_for_host(
    host: str,
    here: str,
    timers_fn: Callable[[], list[dict[str, Any]] | None] | None,
) -> tuple[bool, list[dict[str, Any]], str]:
    if timers_fn is not None:
        try:
            raw = timers_fn()
        except Exception as exc:  # noqa: BLE001
            return False, [], f"timers_error:{type(exc).__name__}"
        if raw is None:
            return False, [], "timers_unreadable"
        return True, [r for r in raw if isinstance(r, dict) and str(r.get("host") or here).strip().lower() == host], ""
    if host == here and sys.platform == "linux":
        return _read_timers_default(host)
    return False, [], "remote_timers_unmeasured"


def _pid_alive_safe(raw_pid: Any) -> bool:
    if isinstance(raw_pid, bool) or raw_pid is None:
        return False
    try:
        pid = int(raw_pid)
    except (TypeError, ValueError):
        return False
    return pid > 0 and proc.pid_alive(pid)


def _record_priority(rec: presence.PresenceRecord) -> int:
    """Highest wins when deduping the same (role, sid) on one host."""
    if rec.state == "live":
        base = 4 if rec.source != "paseo_shadow" else 3
        return base + (1 if rec.activity == "running" else 0)
    if rec.state == "asleep":
        return 2
    if rec.state == "unknown":
        return 1
    return 0


def _is_int_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _dedupe_host_records(
    records: list[presence.PresenceRecord],
    target_hosts: list[str],
) -> dict[str, dict[tuple[str, str], presence.PresenceRecord]]:
    rooms_by_host: dict[str, dict[tuple[str, str], presence.PresenceRecord]] = {h: {} for h in target_hosts}
    for rec in records:
        h = str(rec.host or "").strip().lower()
        if h not in rooms_by_host:
            continue
        key = (rec.role, rec.sid)
        prev = rooms_by_host[h].get(key)
        if prev is None or _record_priority(rec) > _record_priority(prev):
            rooms_by_host[h][key] = rec
    return rooms_by_host


def _merge_remote_rooms(
    dst: dict[tuple[str, str], presence.PresenceRecord],
    host: str,
    raw_rooms: list[Any],
) -> None:
    for item in raw_rooms:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        sid = str(item.get("sid") or "").strip()
        state = str(item.get("state") or "unknown").strip()
        if not role or not sid:
            continue
        rec = presence.PresenceRecord(
            role=role,
            sid=sid,
            job=str(item.get("job") or ""),
            project=str(item.get("project") or ""),
            provider=str(item.get("provider") or ""),
            host=host,
            state=state,
            source=str(item.get("source") or "paseo_local"),
            verified_at=str(item.get("verified_at") or ""),
            expires_at=str(item.get("expires_at") or ""),
            activity=str(item.get("activity") or ""),
        )
        key = (rec.role, rec.sid)
        prev = dst.get(key)
        if prev is None or _record_priority(rec) > _record_priority(prev):
            dst[key] = rec


def _serialize_room(rec: presence.PresenceRecord) -> dict[str, str]:
    return {
        "role": rec.role,
        "sid": rec.sid,
        "state": rec.state,
        "activity": rec.activity,
        "source": rec.source,
    }


def count_running(
    hosts: list[str] | tuple[str, ...] | None = None,
    *,
    now: datetime | None = None,
    snap: dict[str, Any] | None = None,
    tasks_fn: Callable[[], list[dict[str, Any]]] | None = None,
    timers_fn: Callable[[], list[dict[str, Any]] | None] | None = None,
    pid_alive_fn: Callable[[Any], bool] | None = None,
    hub_rows_fn: Callable[[], list[dict[str, Any]]] | None = None,
    paseo_runner: Callable[[], list[dict[str, Any]] | None] | None = None,
    shadow_rooms_fn: Callable[[], dict[str, dict[str, Any]]] | None = None,
    session_status_fn: Callable[[], dict[str, str]] | None = None,
    remote_counts: dict[str, dict[str, Any]] | None = None,
    slot_timers: frozenset[str] | set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return honest per-host running-work counts keyed by host name."""
    target_hosts = [str(h).strip().lower() for h in (hosts or DEFAULT_HOSTS) if str(h).strip()]
    here = presence._self_host()
    alive_check = pid_alive_fn or _pid_alive_safe
    c_levels = frozenset(roles.c_level_roles())
    allowed_timers = frozenset(_unit_stem(x) for x in slot_timers) if slot_timers is not None else slot_timer_names()

    if snap is None:
        snap = presence.snapshot(
            now=now,
            hub_rows_fn=hub_rows_fn,
            paseo_runner=paseo_runner,
            shadow_rooms_fn=shadow_rooms_fn,
            session_status_fn=session_status_fn,
        )

    hub_ok = bool(snap.get("hub_ok", False))
    paseo_ok = bool(snap.get("paseo_ok", False))
    hub_err = str(snap.get("hub_error") or "")
    paseo_err = str(snap.get("paseo_error") or "")

    tasks_ok, task_rows, tasks_err = _read_tasks_raw(tasks_fn)

    # Group deduplicated room records by (host, role, sid) so dual hub+paseo entries count once.
    rooms_by_host = _dedupe_host_records(list(snap.get("records") or []), target_hosts)

    out: dict[str, dict[str, Any]] = {}
    for h in target_hosts:
        rc_host = (remote_counts or {}).get(h) if isinstance(remote_counts, dict) else None
        rc_sources = rc_host.get("sources") if isinstance(rc_host, dict) and isinstance(rc_host.get("sources"), dict) else {}
        errors: list[str] = []

        # Merge far side's local room records (deduped by (role, sid)) with caller's shadow tabs.
        if isinstance(rc_host, dict) and isinstance(rc_host.get("rooms"), list):
            _merge_remote_rooms(rooms_by_host[h], h, rc_host["rooms"])

        # Task workers: ONLY probe PIDs on the local host (never probe remote PIDs against Contabo!).
        tw_count: int | None = None
        h_tasks_ok = tasks_ok
        h_tasks_err = tasks_err
        if isinstance(rc_host, dict) and _is_int_count(rc_host.get("task_workers")):
            tw_count = int(rc_host["task_workers"])
            h_tasks_ok = True
            h_tasks_err = ""
        elif isinstance(rc_host, dict) and "task_workers" in rc_host and rc_host.get("task_workers") is None:
            tw_count = None
            h_tasks_ok = False
            h_tasks_err = str(rc_sources.get("tasks") or "remote_tasks_unmeasured")
        elif tasks_ok:
            h_rows = [
                t for t in task_rows
                if str(t.get("host") or "").strip().lower() == h
                and str(t.get("status") or "in_progress").strip().lower() == "in_progress"
            ]
            if h != here and any(t.get("pid") is not None for t in h_rows):
                tw_count = None
                h_tasks_ok = False
                h_tasks_err = "remote_pid_unmeasured"
            else:
                tw_count = sum(1 for t in h_rows if t.get("pid") is None or alive_check(t.get("pid")))

        h_hub_ok = hub_ok
        h_hub_err = hub_err
        if "hub_presence" in rc_sources and rc_sources["hub_presence"] != "ok":
            h_hub_ok = False
            h_hub_err = str(rc_sources["hub_presence"])
        h_paseo_ok = paseo_ok
        h_paseo_err = paseo_err
        if "paseo_presence" in rc_sources and rc_sources["paseo_presence"] != "ok":
            h_paseo_ok = False
            h_paseo_err = str(rc_sources["paseo_presence"])

        if not h_tasks_ok:
            errors.append(h_tasks_err or "tasks_unreadable")
        if not h_hub_ok:
            errors.append(h_hub_err or "hub_presence_unreadable")
        if not h_paseo_ok:
            errors.append(h_paseo_err or "paseo_presence_unreadable")

        # Timers: use far side's probe reading when supplied; never fake 0 for unmeasured remote timers.
        if isinstance(rc_host, dict) and _is_int_count(rc_host.get("timer_jobs")):
            t_ok = True
            tj_count: int | None = int(rc_host["timer_jobs"])
            t_other: int = int(rc_host["timer_other"]) if _is_int_count(rc_host.get("timer_other")) else 0
            t_err = ""
        elif isinstance(rc_host, dict) and "timer_jobs" in rc_host and rc_host.get("timer_jobs") is None:
            t_ok = False
            tj_count = None
            t_other = 0
            t_err = str(rc_sources.get("timers") or "remote_timers_unmeasured")
        else:
            t_ok, timer_rows, t_err = _read_timers_for_host(h, here, timers_fn)
            if t_ok:
                tj_count = sum(1 for t in timer_rows if _unit_stem(str(t.get("id") or "")) in allowed_timers)
                t_other = len(timer_rows) - tj_count
            else:
                tj_count = None
                t_other = 0
        if not t_ok:
            errors.append(t_err or "timers_unreadable")

        ph_running = 0
        ph_idle = 0
        sh_running = 0
        sh_idle = 0
        cl_n = 0
        pm_n = 0
        asleep_n = 0
        unknown_n = 0
        for rec in rooms_by_host[h].values():
            if rec.state == "asleep":
                asleep_n += 1
                continue
            if rec.state == "unknown":
                unknown_n += 1
                continue
            if rec.state != "live":
                continue
            if rec.source == "paseo_shadow":
                if rec.activity == "idle":
                    sh_idle += 1
                else:
                    sh_running += 1
            elif rec.role == roles.PH_ROLE:
                if rec.activity == "idle":
                    ph_idle += 1
                else:
                    ph_running += 1
            elif rec.role in c_levels:
                cl_n += 1
            elif rec.role == roles.PM_ROLE:
                pm_n += 1

        # Unclaimed running local Paseo rooms (ORG-283133 S4 review 3) never vanish as complete=True.
        unclaimed_n = 0
        if isinstance(rc_host, dict) and _is_int_count(rc_host.get("unclaimed_running_count")):
            unclaimed_n = max(0, int(rc_host["unclaimed_running_count"]))
        elif h == str(snap.get("host") or here).strip().lower() and _is_int_count(snap.get("unclaimed_running_count")):
            unclaimed_n = max(0, int(snap["unclaimed_running_count"]))
        unknown_n += unclaimed_n

        rooms_ok = h_hub_ok and h_paseo_ok
        known_slots = (tw_count or 0) + ph_running + sh_running + (tj_count or 0)
        complete = bool(h_tasks_ok and rooms_ok and t_ok and unknown_n == 0)
        slots_used: int | None = known_slots if complete else None
        note = f"at least {known_slots}, {unknown_n} unknown" if (unknown_n > 0 and not complete) else ""

        out[h] = {
            "host": h,
            "task_workers": tw_count,
            "ph_rooms": ph_running if rooms_ok else (ph_running if (h_hub_ok or h_paseo_ok) else None),
            "ph_idle": ph_idle if rooms_ok else (ph_idle if (h_hub_ok or h_paseo_ok) else None),
            "shadow_tabs": sh_running if h_paseo_ok else None,
            "shadow_idle": sh_idle if h_paseo_ok else None,
            "clevel_rooms": cl_n if rooms_ok else (cl_n if (h_hub_ok or h_paseo_ok) else None),
            "pm_rooms": pm_n if rooms_ok else (pm_n if (h_hub_ok or h_paseo_ok) else None),
            "asleep_rooms": asleep_n,
            "unknown_rooms": unknown_n,
            "unclaimed_running_count": unclaimed_n,
            "timer_jobs": tj_count,
            "timer_other": t_other if t_ok else None,
            "slots_min": known_slots,
            "slots_used": slots_used,
            "complete": complete,
            "unknown": not complete,
            "note": note,
            "sources": {
                "tasks": "ok" if h_tasks_ok else h_tasks_err,
                "hub_presence": "ok" if h_hub_ok else h_hub_err,
                "paseo_presence": "ok" if h_paseo_ok else h_paseo_err,
                "timers": "ok" if t_ok else t_err,
            },
            "errors": errors,
        }
    return out


def local_capacity(host: str | None = None, **kwargs: Any) -> dict[str, Any]:
    """Measure THIS host's own capacity and compact local room list for `node_dispatch` probe."""
    h = str(host or presence._self_host()).strip().lower()
    snap = kwargs.pop("snap", None)
    if snap is None:
        snap = presence.snapshot(
            now=kwargs.get("now"),
            hub_rows_fn=kwargs.get("hub_rows_fn"),
            paseo_runner=kwargs.get("paseo_runner"),
            shadow_rooms_fn=kwargs.get("shadow_rooms_fn"),
            session_status_fn=kwargs.get("session_status_fn"),
        )
    res = count_running((h,), snap=snap, **kwargs)[h]
    rooms_map = _dedupe_host_records(list(snap.get("records") or []), [h])[h]
    res["rooms"] = [_serialize_room(r) for r in rooms_map.values()]
    return res


def _live_cgo_pull_state(
    *,
    lock_status_fn: Callable[[str], dict[str, Any]] | None = None,
    unit_active_fn: Callable[[str], bool | None] | None = None,
) -> bool | None:
    """Return True if CGO pull is live right now, False if idle, None if unreadable."""
    lock_state: bool | None = None
    unit_state: bool | None = None
    try:
        fn = lock_status_fn
        if fn is None:
            from tools import home_lock
            fn = home_lock.queue_status
        q = fn("home:contabo:9282") or {}
        holder = (q.get("holder") or {}).get("owner") or ""
        purpose = (q.get("holder") or {}).get("purpose") or ""
        blob = f"{holder} {purpose}".lower()
        lock_state = ("cgo" in blob or "studio" in blob) if holder else False
    except Exception:
        lock_state = None
    if unit_active_fn is not None:
        try:
            unit_state = unit_active_fn("org-cgo-daily")
        except Exception:
            unit_state = None
    else:
        try:
            # Review 1 #3: org-cgo-daily is Type=oneshot — `is-active` returns 3 while
            # `activating`. Use `systemctl show -p ActiveState --value` instead.
            r = subprocess.run(
                ["systemctl", "show", "-p", "ActiveState", "--value", "org-cgo-daily.service"],
                capture_output=True, text=True, timeout=3,
            )
            state = (r.stdout or "").strip().lower() if r.returncode == 0 else ""
            if state in ("active", "activating", "reloading"):
                unit_state = True
            elif state in ("inactive", "failed", "deactivating"):
                unit_state = False
            else:
                unit_state = None
        except Exception:
            unit_state = None
    if lock_state is None and unit_state is None:
        return None
    return bool(lock_state or unit_state)


def is_cgo_pull_window(
    now: datetime | None = None,
    *,
    lock_status_fn: Callable[[str], dict[str, Any]] | None = None,
    unit_active_fn: Callable[[str], bool | None] | None = None,
) -> bool:
    """True when CGO daily pull is active.

    For live checks (`now is None`, or when live probe callbacks are provided), checks the
    live `home:contabo:9282` lock and `org-cgo-daily.service` state first; falls back to
    the fixed `06:25-06:45 TH` window when neither can be read.
    """
    if now is None or lock_status_fn is not None or unit_active_fn is not None:
        live = _live_cgo_pull_state(lock_status_fn=lock_status_fn, unit_active_fn=unit_active_fn)
        if live is not None:
            return live
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    bkk = ref.astimezone(BKK)
    minutes = bkk.hour * 60 + bkk.minute
    return CGO_PULL_START_MIN <= minutes < CGO_PULL_END_MIN


def _normalize_touches(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw_s = raw.strip()
        if not raw_s:
            return []
        try:
            parsed = json.loads(raw_s)
            items = parsed if isinstance(parsed, list) else [raw_s]
        except ValueError:
            items = raw_s.split(",")
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return []
    out: list[str] = []
    for item in items:
        s = str(item or "").strip().replace("\\", "/")
        while s.startswith("./"):
            s = s[2:]
        s = s.rstrip("/")
        if s and s not in out:
            out.append(s)
    return out


def _paths_overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _projects_can_overlap(p1: str, p2: str, a: str, b: str) -> bool:
    if a.startswith("/") or b.startswith("/"):
        return True
    if p1 and p2:
        return p1 == p2
    return True


def _normalize_leases(raw: Any) -> set[str]:
    if raw is None:
        return set()
    if isinstance(raw, str):
        raw_s = raw.strip()
        if not raw_s:
            return set()
        try:
            parsed = json.loads(raw_s)
            items = parsed if isinstance(parsed, list) else [raw_s]
        except ValueError:
            items = raw_s.split(",")
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return set()
    return {str(x).strip().lower() for x in items if str(x or "").strip()}


def _is_host_scoped_lease(lease: str, hosts: frozenset[str] = frozenset(DEFAULT_HOSTS)) -> bool:
    low = lease.lower()
    for h in hosts:
        if low == h or low.startswith(h + ":") or low.startswith(h + "_") or low.startswith(h + "-"):
            return True
    return False


def is_render_job(job: dict[str, Any]) -> bool:
    kind = str(job.get("kind") or job.get("job_type") or "").strip().lower()
    if kind in RENDER_KINDS:
        return True
    tags = _normalize_leases(job.get("tags")) | _normalize_leases(job.get("leases"))
    return "render" in tags


def is_heavy_cpu_job(job: dict[str, Any]) -> bool:
    if job.get("heavy_cpu") is True:
        return True
    kind = str(job.get("kind") or job.get("job_type") or "").strip().lower()
    if kind in HEAVY_CPU_KINDS:
        return True
    tags = _normalize_leases(job.get("tags")) | _normalize_leases(job.get("leases"))
    return "heavy_cpu" in tags


def global_overlap_reason(
    candidate: dict[str, Any],
    all_active_jobs: list[dict[str, Any]] | None,
    *,
    hosts: frozenset[str] = frozenset(DEFAULT_HOSTS),
) -> str | None:
    """Path overlap and non-host-scoped leases block across EVERY host (task must wait)."""
    active = all_active_jobs or []
    cand_id = str(candidate.get("id") or "").strip()
    cand_proj = str(candidate.get("project") or "").strip().casefold()
    cand_touches = _normalize_touches(candidate.get("touches"))
    cand_global_leases = {l for l in _normalize_leases(candidate.get("leases")) if not _is_host_scoped_lease(l, hosts)}
    for job in active:
        job_id = str(job.get("id") or "").strip()
        if cand_id and job_id and cand_id == job_id:
            continue
        jid = job_id or job.get("kind") or "active_job"
        job_proj = str(job.get("project") or "").strip().casefold()
        if cand_touches:
            for a in cand_touches:
                for b in _normalize_touches(job.get("touches")):
                    if _projects_can_overlap(cand_proj, job_proj, a, b) and _paths_overlap(a, b):
                        return f"touches overlap ({a} vs {b}) with {jid}"
        if cand_global_leases:
            job_leases = _normalize_leases(job.get("leases"))
            shared = sorted(cand_global_leases & job_leases)
            if shared:
                return f"lease overlap ({shared[0]}) with {jid}"
    return None


def overlap_reason(
    candidate: dict[str, Any],
    active_jobs: list[dict[str, Any]] | None,
    *,
    host: str,
    now: datetime | None = None,
) -> str | None:
    """Per-host overlap & fixed host guards (project-aware touches, host leases, render=1, CGO window)."""
    h = str(host or "").strip().lower()
    if h == "contabo" and is_heavy_cpu_job(candidate) and is_cgo_pull_window(now):
        return "CGO data pull window 06:25-06:45 TH (no heavy CPU on contabo)"

    active = active_jobs or []
    if h in RENDER_HOSTS and is_render_job(candidate):
        for job in active:
            if is_render_job(job):
                jid = job.get("id") or job.get("kind") or "render"
                return f"render limit 1 on {h} (active: {jid})"

    cand_id = str(candidate.get("id") or "").strip()
    cand_proj = str(candidate.get("project") or "").strip().casefold()
    cand_touches = _normalize_touches(candidate.get("touches"))
    cand_leases = _normalize_leases(candidate.get("leases"))
    for job in active:
        job_id = str(job.get("id") or "").strip()
        if cand_id and job_id and cand_id == job_id:
            continue
        jid = job_id or job.get("kind") or "active_job"
        job_proj = str(job.get("project") or "").strip().casefold()
        if cand_touches:
            for a in cand_touches:
                for b in _normalize_touches(job.get("touches")):
                    if _projects_can_overlap(cand_proj, job_proj, a, b) and _paths_overlap(a, b):
                        return f"touches overlap ({a} vs {b}) with {jid}"
        if cand_leases:
            shared = sorted(cand_leases & _normalize_leases(job.get("leases")))
            if shared:
                return f"lease overlap ({shared[0]}) with {jid}"
    return None


def format_compact(cap: dict[str, Any] | None) -> str:
    """One compact summary chunk for `tools/host_fill.py` text output."""
    if not isinstance(cap, dict):
        return "jobs=unknown(unreadable)"
    if cap.get("unknown"):
        note = cap.get("note")
        errs = ",".join(cap.get("errors") or [])
        if note and not errs:
            return f"jobs={note}"
        if note and errs:
            return f"jobs={note}({errs})"
        return f"jobs=unknown({errs or 'unreadable'})"
    return (
        f"jobs=slots:{cap['slots_used']}"
        f"(w={cap['task_workers']},ph={cap['ph_rooms']},idle={cap.get('ph_idle', 0)},"
        f"sh={cap['shadow_tabs']},t={cap['timer_jobs']},t_other={cap.get('timer_other', 0)},"
        f"cl={cap['clevel_rooms']},pm={cap['pm_rooms']},slp={cap['asleep_rooms']})"
    )
