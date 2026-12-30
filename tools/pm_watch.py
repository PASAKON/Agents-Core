#!/usr/bin/env python3
"""Zero-model dynamic watcher & restart-resilient Shadow Tab manager for PM Worker (`project_manager`).

CEO rulings: Q-20261226-1700-e065 + QG-20261226-1651-f189 (49ca, bad6, b0c1, f53a, 4b95).
Design spec: SomPong/docs/coo/project-manager-design-2026-12-26.md (§2.2, §5).

Subcommands:
    python -m tools.pm_watch tick [--db <sqlite>] [--dry-run] [--json]
    python -m tools.pm_watch ensure-tab [--dry-run] [--json]
    python -m tools.pm_watch status [--db <sqlite>] [--json]

Zero LLM tokens unless `now >= next_wake_at` with active/urgent work, or a new order/event arrives.
Idle 8h heartbeat writes `pm_watch_state.last_heartbeat_at` with 0 nudges and 0 unnecessary LLM turns.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.pm_registry import (
    INACTIVE_STATES,
    LANES,
    MAX_NUDGES,
    MAX_TITLE_CHARS,
    PMRegistry,
    PostgresPMRegistry,
    _iso,
    _to_utc,
    open_registry,
    utc_now,
)

CADENCE_URGENT_MIN = 30
CADENCE_STEADY_MIN = 90
CADENCE_WAITING_MIN = 240
CADENCE_IDLE_MIN = 480
REVIEW_EVERY_S = CADENCE_IDLE_MIN * 60
NUDGE_INTERVAL_MIN = 240  # 4h between reminders per task (>= CADENCE_URGENT_MIN)

from lib import session_names

PM_ROLE = "project_manager"
PM_WORK_NAME = "Project Monitor"
LEGACY_PM_TITLE = "🌐 PM (📋: Project Manager)"
PM_MODEL = "gemini-helium"
PM_EFFORT = "medium"
PM_PROVIDER = "antigravity"
IDLE_HEARTBEAT_NOTE = "PM 8h check: normal, no pending tasks"

_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{3,80}$")
_BOOT_PROMPT = (
    "You are project_manager (PM Worker, Shadow Tab under COS). "
    "Read roles/project_manager.md first. Manage tasks strictly via tools/pm_pipe.py. "
    "Never edit repos, open PRs, merge, deploy, spend, message customers, or raise CEO /run cards."
)


def _pm_sid(seed: str = "contabo-cos-pm-worker") -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]


def pm_title(sid: str | None = None, *, host: str | None = "contabo",
             work_name: str = PM_WORK_NAME) -> str:
    return session_names.worker_name(PM_ROLE, sid or _pm_sid(), "coo", work_name, host=host)


PM_TITLE = pm_title()


def _default_locks_dir() -> Path:
    return ROOT / "state" / "locks"


def _shorten_title(words: str) -> str:
    clean = " ".join(str(words or "").split())
    if not clean:
        return "Untitled order"
    return clean if len(clean) <= MAX_TITLE_CHARS else clean[: MAX_TITLE_CHARS - 3].rstrip() + "..."


def _is_pm_actor(actor: str | None) -> bool:
    """True when an event or update was written by PM itself (`project_manager` or `pm_watch`)."""
    clean = str(actor or "").strip().lower()
    return (
        clean == PM_ROLE
        or clean.startswith(f"{PM_ROLE}-")
        or clean.startswith(f"{PM_ROLE}/")
        or clean == "pm_watch"
        or clean.startswith("pm_watch-")
    )


def _non_pm_changed_task_ids(
    reg: PMRegistry | PostgresPMRegistry,
    last_wake_at: datetime | str | None,
) -> set[str]:
    """Return `pm_id`s with any `pm_events` row after `last_wake_at` not authored by PM/pm_watch."""
    wake_dt = _to_utc(last_wake_at)
    if wake_dt is None:
        return set()
    changed: set[str] = set()
    if isinstance(reg, PMRegistry):
        wake_iso = _iso(wake_dt)
        rows = reg._conn.execute(
            "SELECT pm_id, actor, created_at FROM pm_events WHERE created_at > ?",
            (wake_iso,),
        ).fetchall()
        for r in rows:
            ev_dt = _to_utc(r["created_at"])
            if ev_dt is not None and ev_dt > wake_dt and not _is_pm_actor(r["actor"]):
                changed.add(str(r["pm_id"]))
        return changed
    with reg._conn_factory() as conn:
        cur = conn.execute(
            "SELECT pm_id, actor, created_at FROM pm_events WHERE created_at > %s",
            (wake_dt,),
        )
        for r in cur.fetchall():
            d = _row_dict(r, getattr(cur, "description", None))
            ev_dt = _to_utc(d.get("created_at"))
            if ev_dt is not None and ev_dt > wake_dt and not _is_pm_actor(d.get("actor")):
                changed.add(str(d["pm_id"]))
    return changed


def compute_cadence_min(
    tasks: Sequence[Mapping[str, Any]],
    *,
    last_wake_at: datetime | str | None = None,
    has_new_event: bool = False,
    changed_task_ids: set[str] | frozenset[str] | None = None,
    now: datetime | str | None = None,
) -> tuple[int, str]:
    """Compute (cadence_min, reason) per §5 of the PM design spec.

    - 30 min (urgent): new event, open P0, due <= 6h/overdue, or non-PM state change since last_wake_at.
    - 90 min (steady): active in_progress / not_started / blocked / stale_escalated tasks.
    - 240 min (waiting): only waiting_ceo open tasks.
    - 480 min (idle_heartbeat): zero open tasks.
    """
    ref_now = _to_utc(now) or utc_now()
    last_wake_dt = _to_utc(last_wake_at)
    open_tasks = [t for t in tasks if str(t.get("state") or "") not in INACTIVE_STATES]

    if has_new_event:
        return (CADENCE_URGENT_MIN, "new_event")

    for t in open_tasks:
        if str(t.get("priority_rank") or "") == "P0":
            return (CADENCE_URGENT_MIN, "p0_open")
        due_dt = _to_utc(t.get("due_at"))
        if due_dt is not None and (due_dt - ref_now).total_seconds() <= 6 * 3600:
            return (CADENCE_URGENT_MIN, "due_within_6h")

    if changed_task_ids is not None:
        if any(str(t.get("pm_id") or "") in changed_task_ids for t in open_tasks):
            return (CADENCE_URGENT_MIN, "state_changed")
    elif last_wake_dt is not None:
        for t in open_tasks:
            actor = str(t.get("last_actor") or t.get("updated_by") or "")
            if actor and _is_pm_actor(actor):
                continue
            upd_dt = _to_utc(t.get("updated_at")) or _to_utc(t.get("created_at"))
            if upd_dt is not None and upd_dt > last_wake_dt:
                return (CADENCE_URGENT_MIN, "state_changed")

    if not open_tasks:
        return (CADENCE_IDLE_MIN, "no_open_tasks")

    if all(str(t.get("state") or "") == "waiting_ceo" for t in open_tasks):
        return (CADENCE_WAITING_MIN, "waiting_only")

    return (CADENCE_STEADY_MIN, "steady_active")


def default_metrics_path(reg: PMRegistry | PostgresPMRegistry) -> Path:
    db_path = getattr(reg, "_db_path", None)
    if db_path:
        return Path(db_path).with_suffix(".watch.json")
    if isinstance(reg, PMRegistry):
        try:
            rows = reg._conn.execute("PRAGMA database_list").fetchall()
            if rows and rows[0][2]:
                return Path(str(rows[0][2])).with_suffix(".watch.json")
        except Exception:
            pass
    return ROOT / "state" / "pm-watch-metrics.json"


def _empty_metrics() -> dict[str, Any]:
    return {
        "last_digest": None,
        "ticks_total": 0,
        "skipped_0llm": 0,
        "wakes_llm": {},
        "nudge_wakes": {},
    }


def read_watch_metrics(path: Path) -> dict[str, Any]:
    out = _empty_metrics()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if not isinstance(raw, dict):
        return out
    out["last_digest"] = raw.get("last_digest") if isinstance(raw.get("last_digest"), str) else None
    out["ticks_total"] = int(raw.get("ticks_total") or 0)
    out["skipped_0llm"] = int(raw.get("skipped_0llm") or 0)
    wakes = raw.get("wakes_llm")
    out["wakes_llm"] = {str(k): int(v) for k, v in wakes.items() if isinstance(v, (int, float))} if isinstance(wakes, dict) else {}
    nudge_wakes = raw.get("nudge_wakes")
    out["nudge_wakes"] = (
        {str(k): str(v) for k, v in nudge_wakes.items() if isinstance(k, str) and isinstance(v, str)}
        if isinstance(nudge_wakes, dict)
        else {}
    )
    return out


def write_watch_metrics(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(dict(data), fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def due_nudge_task_ids(
    tasks: Sequence[Mapping[str, Any]],
    *,
    now: datetime | str | None = None,
    nudge_wakes: Mapping[str, str] | None = None,
    interval_min: int = NUDGE_INTERVAL_MIN,
) -> list[str]:
    """Sorted `pm_id`s of active tasks due within 6h/overdue, with nudges left,
    whose `last_nudge_at` is empty or older than `interval_min` and that have not
    already woken PM for a nudge within the same interval."""
    ref_now = _to_utc(now) or utc_now()
    interval_s = max(CADENCE_URGENT_MIN, int(interval_min)) * 60
    wakes = nudge_wakes or {}
    due_ids: list[str] = []
    for t in tasks:
        state = str(t.get("state") or "")
        if state in INACTIVE_STATES or state in ("waiting_ceo", "stale_escalated"):
            continue
        if int(t.get("nudge_count") or 0) >= MAX_NUDGES:
            continue
        due_dt = _to_utc(t.get("due_at"))
        if due_dt is None or (due_dt - ref_now).total_seconds() > 6 * 3600:
            continue
        last_nudge_dt = _to_utc(t.get("last_nudge_at"))
        if last_nudge_dt is not None and (ref_now - last_nudge_dt).total_seconds() < interval_s:
            continue
        pm_id = str(t.get("pm_id") or "")
        last_wake_dt = _to_utc(wakes.get(pm_id)) if pm_id else None
        if last_wake_dt is not None and (ref_now - last_wake_dt).total_seconds() < interval_s:
            continue
        if pm_id:
            due_ids.append(pm_id)
    return sorted(set(due_ids))


def count_nudges_due(
    tasks: Sequence[Mapping[str, Any]],
    *,
    now: datetime | str | None = None,
    nudge_wakes: Mapping[str, str] | None = None,
    interval_min: int = NUDGE_INTERVAL_MIN,
) -> int:
    """Count open active tasks truly due for a nudge right now."""
    return len(due_nudge_task_ids(tasks, now=now, nudge_wakes=nudge_wakes, interval_min=interval_min))


def compute_watch_digest(
    tasks: Sequence[Mapping[str, Any]],
    *,
    nudges_due_ids: Sequence[str] = (),
) -> str:
    """Stable SHA-256 over open tasks (pm_id, state, pct, priority_rank, due_at) + sorted nudges_due_ids."""
    open_rows = sorted(
        (
            str(t.get("pm_id") or ""),
            str(t.get("state") or ""),
            int(t.get("pct") or 0),
            str(t.get("priority_rank") or ""),
            _iso(t.get("due_at")) or "",
        )
        for t in tasks
        if str(t.get("state") or "") not in INACTIVE_STATES
    )
    payload = {
        "open": open_rows,
        "nudges_due_ids": sorted({str(pid) for pid in nudges_due_ids if pid}),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def read_watch_state(
    reg: PMRegistry | PostgresPMRegistry,
    *,
    metrics_path: Path | None = None,
) -> dict[str, Any]:
    """Read singleton row `id = 1` from `pm_watch_state` plus tool_value metrics."""
    mpath = metrics_path if metrics_path is not None else default_metrics_path(reg)
    metrics = read_watch_metrics(mpath)
    default = {
        "id": 1,
        "last_wake_at": None,
        "next_wake_at": None,
        "cadence_min": 60,
        "last_heartbeat_at": None,
        "last_heartbeat_note": "",
        "updated_at": None,
        **metrics,
    }
    if isinstance(reg, PMRegistry):
        row = reg._conn.execute("SELECT * FROM pm_watch_state WHERE id = 1").fetchone()
        if row is None:
            return default
        d = dict(row)
        return {
            "id": 1,
            "last_wake_at": _iso(d.get("last_wake_at")),
            "next_wake_at": _iso(d.get("next_wake_at")),
            "cadence_min": int(d.get("cadence_min") or 60),
            "last_heartbeat_at": _iso(d.get("last_heartbeat_at")),
            "last_heartbeat_note": str(d.get("last_heartbeat_note") or ""),
            "updated_at": _iso(d.get("updated_at")),
            **metrics,
        }
    with reg._conn_factory() as conn:
        cur = conn.execute("SELECT * FROM pm_watch_state WHERE id = 1")
        row = cur.fetchone()
        if row is None:
            return default
        if isinstance(row, Mapping):
            d = dict(row)
        else:
            cols = [col[0] for col in cur.description]
            d = dict(zip(cols, row))
        return {
            "id": 1,
            "last_wake_at": _iso(d.get("last_wake_at")),
            "next_wake_at": _iso(d.get("next_wake_at")),
            "cadence_min": int(d.get("cadence_min") or 60),
            "last_heartbeat_at": _iso(d.get("last_heartbeat_at")),
            "last_heartbeat_note": str(d.get("last_heartbeat_note") or ""),
            "updated_at": _iso(d.get("updated_at")),
            **metrics,
        }


def write_watch_state(
    reg: PMRegistry | PostgresPMRegistry,
    *,
    cadence_min: int,
    last_wake_at: datetime | str | None = None,
    next_wake_at: datetime | str | None = None,
    last_heartbeat_at: datetime | str | None = None,
    last_heartbeat_note: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Upsert singleton row `id = 1` in `pm_watch_state`."""
    cur_state = read_watch_state(reg)
    now_dt = _to_utc(now) or utc_now()
    eff_last_wake = _to_utc(last_wake_at) if last_wake_at is not None else _to_utc(cur_state["last_wake_at"])
    eff_next_wake = _to_utc(next_wake_at) if next_wake_at is not None else _to_utc(cur_state["next_wake_at"])
    eff_hb_at = _to_utc(last_heartbeat_at) if last_heartbeat_at is not None else _to_utc(cur_state["last_heartbeat_at"])
    eff_hb_note = last_heartbeat_note if last_heartbeat_note is not None else cur_state["last_heartbeat_note"]
    eff_cadence = max(15, min(480, int(cadence_min)))

    if isinstance(reg, PMRegistry):
        reg._conn.execute(
            """
            INSERT INTO pm_watch_state (
                id, last_wake_at, next_wake_at, cadence_min,
                last_heartbeat_at, last_heartbeat_note, updated_at
            ) VALUES (1, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                last_wake_at = excluded.last_wake_at,
                next_wake_at = excluded.next_wake_at,
                cadence_min = excluded.cadence_min,
                last_heartbeat_at = excluded.last_heartbeat_at,
                last_heartbeat_note = excluded.last_heartbeat_note,
                updated_at = excluded.updated_at
            """,
            (
                _iso(eff_last_wake),
                _iso(eff_next_wake),
                eff_cadence,
                _iso(eff_hb_at),
                eff_hb_note,
                _iso(now_dt),
            ),
        )
        reg._conn.commit()
    else:
        with reg._conn_factory() as conn:
            conn.execute(
                """
                INSERT INTO pm_watch_state (
                    id, last_wake_at, next_wake_at, cadence_min,
                    last_heartbeat_at, last_heartbeat_note, updated_at
                ) VALUES (1, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(id) DO UPDATE SET
                    last_wake_at = EXCLUDED.last_wake_at,
                    next_wake_at = EXCLUDED.next_wake_at,
                    cadence_min = EXCLUDED.cadence_min,
                    last_heartbeat_at = EXCLUDED.last_heartbeat_at,
                    last_heartbeat_note = EXCLUDED.last_heartbeat_note,
                    updated_at = EXCLUDED.updated_at
                """,
                (eff_last_wake, eff_next_wake, eff_cadence, eff_hb_at, eff_hb_note, now_dt),
            )
            conn.commit()
    return read_watch_state(reg)


def _row_dict(row: Any, description: Any = None) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return dict(row)
    cols = [d[0] for d in (description or ())]
    return dict(zip(cols, row))


def sync_hub_orders(
    reg: PMRegistry | PostgresPMRegistry,
    *,
    conn: Any = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Auto-import untracked open hub `orders` into `pm_tasks` (idempotent by `source_ref = order_id`)."""
    now_dt = _to_utc(now) or utc_now()
    existing_refs = {str(t.get("source_ref") or "").strip() for t in reg.list_tasks() if t.get("source_ref")}

    def _read_orders(c: Any) -> list[dict[str, Any]]:
        cur = c.execute(
            "SELECT id, words, taken_by, project_id, due_at, closed_at FROM orders WHERE closed_at IS NULL"
        )
        rows = cur.fetchall()
        return [_row_dict(r, getattr(cur, "description", None)) for r in rows]

    order_rows: list[dict[str, Any]] = []
    try:
        if conn is not None:
            order_rows = _read_orders(conn)
        elif isinstance(reg, PMRegistry):
            order_rows = _read_orders(reg._conn)
        else:
            with reg._conn_factory() as hub_conn:
                order_rows = _read_orders(hub_conn)
    except Exception as exc:
        msg = str(exc).lower()
        if type(exc).__name__ in ("UndefinedTable", "OperationalError", "ProgrammingError") or "no such table" in msg:
            return {"imported": 0, "skipped": 0, "source_missing": True, "pm_ids": []}
        raise

    imported_ids: list[str] = []
    skipped = 0
    for row in order_rows:
        oid = str(row.get("id") or "").strip()
        if not oid or oid in existing_refs:
            skipped += 1
            continue
        taken_by = str(row.get("taken_by") or "").strip()
        lane_cand = taken_by.split("-", 1)[0].lower() if taken_by else ""
        lane = lane_cand if lane_cand in LANES else "coo"
        owner = taken_by if taken_by else lane
        words = str(row.get("words") or "").strip() or oid
        created = reg.add_task(
            lane=lane,
            owner_session=owner,
            title=_shorten_title(words),
            tags=["unclassified"],
            due_at=row.get("due_at"),
            order_example=words[:240],
            source_ref=oid,
            actor="pm_watch",
            now=now_dt,
        )
        existing_refs.add(oid)
        if created.get("pm_id"):
            imported_ids.append(str(created["pm_id"]))
    return {"imported": len(imported_ids), "skipped": skipped, "source_missing": False, "pm_ids": imported_ids}


def _default_paseo_run(*args: str, timeout: float = 30):
    from tools import paseo_ph

    return paseo_ph._run(*args, timeout=timeout)


def _default_cos_state() -> dict[str, Any]:
    from tools import paseo_cos

    return paseo_cos.load()


_default_coo_state = _default_cos_state


def _parse_paseo_json(text: str) -> Any:
    m = re.search(r"^[\[{]", text or "", re.MULTILINE)
    if not m:
        return None
    try:
        return json.JSONDecoder().raw_decode(text[m.start():])[0]
    except ValueError:
        return None


def _write_pm_claim(
    locks_dir: Path,
    *,
    sid: str,
    agent_id: str,
    workspace_id: str,
) -> Path:
    """Write plain agent UUID to `<role>-<sid>.paseo` (matching `paseo_ph.agent_id`), JSON metadata
    to `<role>-<sid>.meta.json`, and ensure `state/inbox/<role>-<sid>` exists."""
    locks_dir.mkdir(parents=True, exist_ok=True)
    inbox_dir = locks_dir.parent / "inbox" / f"{PM_ROLE}-{sid}"
    inbox_dir.mkdir(parents=True, exist_ok=True)

    claim_path = locks_dir / f"{PM_ROLE}-{sid}.paseo"
    if claim_path.is_file() and not claim_path.is_symlink():
        try:
            os.chmod(claim_path, 0o644)
        except OSError:
            pass
    tmp_claim = claim_path.with_suffix(".paseo.tmp")
    fd_c = os.open(tmp_claim, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd_c, "w", encoding="utf-8") as fh:
        fh.write(f"{agent_id}\n")
    os.chmod(tmp_claim, 0o644)
    os.replace(tmp_claim, claim_path)

    meta_path = locks_dir / f"{PM_ROLE}-{sid}.meta.json"
    tmp_meta = meta_path.with_suffix(".tmp")
    fd_m = os.open(tmp_meta, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd_m, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "role": PM_ROLE,
                "session_id": sid,
                "agent_id": agent_id,
                "workspace_id": workspace_id,
                "owner_role": "coo",
                "title": pm_title(sid),
                "work_name": PM_WORK_NAME,
                "model": PM_MODEL,
                "effort": PM_EFFORT,
                "provider": PM_PROVIDER,
                "shadow_worker": True,
            },
            fh,
            ensure_ascii=False,
            indent=2,
        )
    os.replace(tmp_meta, meta_path)
    return claim_path


def _find_cos_workspace(rows: list[dict[str, Any]], coo_state: Mapping[str, Any]) -> str:
    coo_aid = str(
        coo_state.get("agent")
        or coo_state.get("agent_id")
        or coo_state.get("live_agent_id")
        or ""
    ).strip()
    if coo_aid:
        ws = next(
            (str(a.get("workspaceId") or "") for a in rows if isinstance(a, dict) and a.get("id") == coo_aid and not a.get("archivedAt")),
            "",
        )
        if ws:
            return ws
    # Fallback: locate active agent carrying org.role=coo label or COS display prefix.
    for a in rows:
        if not isinstance(a, dict) or a.get("archivedAt"):
            continue
        labels = a.get("labels") if isinstance(a.get("labels"), dict) else {}
        if labels.get("org.role") == "coo" and a.get("workspaceId"):
            return str(a["workspaceId"])
    return ""


_find_coo_workspace = _find_cos_workspace


def _find_live_pm_agent(rows: list[dict[str, Any]], coo_ws_id: str) -> dict[str, Any] | None:
    for a in rows:
        if not isinstance(a, dict) or a.get("archivedAt"):
            continue
        if str(a.get("workspaceId") or "") != coo_ws_id:
            continue
        labels = a.get("labels") if isinstance(a.get("labels"), dict) else {}
        if labels.get("org.role") == PM_ROLE or str(a.get("title") or "") in (PM_TITLE, LEGACY_PM_TITLE):
            return a
    return None


def ensure_pm_shadow_tab(
    *,
    paseo_run: Callable[..., Any] | None = None,
    coo_state_loader: Callable[[], dict[str, Any]] | None = None,
    locks_dir: Path | None = None,
    cwd: Path | None = None,
    sid: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Ensure permanent `project_manager` Shadow Tab lives inside COS's Contabo workspace.

    Never creates a standalone Paseo front-page workspace. Re-spawns cleanly after restarts.
    """
    runner = paseo_run or _default_paseo_run
    load_coo = coo_state_loader or _default_coo_state
    eff_locks = locks_dir or _default_locks_dir()
    eff_cwd = cwd or ROOT
    eff_sid = sid or _pm_sid()

    ls_res = runner("agent", "ls", "--json")
    rows = _parse_paseo_json(ls_res.stdout) if ls_res is not None and ls_res.returncode == 0 else None
    if not isinstance(rows, list):
        return {"action": "error", "error": "cannot list Contabo Paseo agents", "session_id": eff_sid}

    coo_state = load_coo() or {}
    coo_ws_id = _find_coo_workspace(rows, coo_state)
    if not coo_ws_id:
        return {"action": "error", "error": "cannot locate live COS (coo) Paseo workspaceId", "session_id": eff_sid}

    title = pm_title(eff_sid)
    existing = _find_live_pm_agent(rows, coo_ws_id)
    if existing is not None:
        aid = str(existing.get("id") or "")
        if not dry_run and aid:
            _write_pm_claim(eff_locks, sid=eff_sid, agent_id=aid, workspace_id=coo_ws_id)
        return {
            "action": "alive",
            "session_id": eff_sid,
            "agent_id": aid,
            "workspace_id": coo_ws_id,
            "title": str(existing.get("title") or title),
            "model": PM_MODEL,
        }

    if dry_run:
        return {
            "action": "would_respawn",
            "session_id": eff_sid,
            "workspace_id": coo_ws_id,
            "title": title,
            "model": PM_MODEL,
        }

    run_res = runner(
        "run", "--no-wait", "--json",
        "--workspace", coo_ws_id,
        "--cwd", str(eff_cwd),
        "--provider", PM_PROVIDER,
        "--model", PM_MODEL,
        "--mode", "default",
        "--thinking", PM_EFFORT,
        "--title", title,
        "--env", f"ORG_PASEO_PH={eff_sid}",
        "--env", f"CXO_ROLE={PM_ROLE}",
        "--env", "CXO_SESSION=1",
        "--env", f"CXO_SESSION_ID={eff_sid}",
        "--env", "ORG_PH_ROLES=1",
        "--env", "ORG_PH_LANE=coo",
        "--label", f"org.role={PM_ROLE}",
        "--label", "org.owner_role=coo",
        "--label", "org.shadow_worker=1",
        "--label", f"org.sid={eff_sid}",
        "--label", f"org.session_id={eff_sid}",
        "--", _BOOT_PROMPT,
        timeout=60,
    )
    out = _parse_paseo_json(run_res.stdout) if run_res is not None and run_res.returncode == 0 else None
    new_aid = str(out.get("agentId") or out.get("id") or "") if isinstance(out, dict) else ""
    if not _AGENT_ID_RE.fullmatch(new_aid):
        return {
            "action": "error",
            "error": "paseo run failed to spawn PM shadow tab",
            "session_id": eff_sid,
            "workspace_id": coo_ws_id,
        }

    _write_pm_claim(eff_locks, sid=eff_sid, agent_id=new_aid, workspace_id=coo_ws_id)
    return {
        "action": "respawned",
        "session_id": eff_sid,
        "agent_id": new_aid,
        "workspace_id": coo_ws_id,
        "title": title,
        "model": PM_MODEL,
    }


def _default_waker(tab_info: Mapping[str, Any], message: str) -> dict[str, Any]:
    aid = str(tab_info.get("agent_id") or "").strip()
    if not aid:
        return {"woke": False, "error": "missing agent_id"}
    # Without --no-wait the CLI returns only when the PM's whole turn ends, so a delivered wake timed out
    # at 30 s, was logged as wake_failed and was sent again 15 min later. Same flags as paseo_ph.wake().
    res = _default_paseo_run("agent", "send", "--no-wait", "--behavior", "queue", aid, "--", message, timeout=30)
    ok = res is not None and res.returncode == 0
    out = {"woke": ok, "agent_id": aid, "rc": getattr(res, "returncode", None)}
    if not ok:
        out["error"] = f"paseo agent send rc={out['rc']}" if res is not None else "paseo agent send timed out or did not start"
    return out


def run_tick(
    reg: PMRegistry | PostgresPMRegistry,
    *,
    hub_conn: Any = None,
    has_mailbox_letter: bool = False,
    ensure_tab: bool = True,
    paseo_run: Callable[..., Any] | None = None,
    coo_state_loader: Callable[[], dict[str, Any]] | None = None,
    locks_dir: Path | None = None,
    waker: Callable[[Mapping[str, Any], str], Any] | None = None,
    metrics_path: Path | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one zero-model watcher tick (wakes LLM only on change, due nudge, event, or 8h review)."""
    now_dt = _to_utc(now) or utc_now()
    mpath = metrics_path if metrics_path is not None else default_metrics_path(reg)
    if locks_dir is None and not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            from tools import ph_cortex_guard
            ph_cortex_guard.tick(dry_run=dry_run)
        except Exception:
            pass
        try:
            from tools import paseo_git_health
            paseo_git_health.tick(dry_run=dry_run)
        except Exception:
            pass
        try:
            from tools import claude_login_watch
            claude_login_watch.tick(dry_run=dry_run)
        except Exception:
            pass
        try:
            from tools import systemd_health
            systemd_health.tick(dry_run=dry_run)
        except Exception:
            pass
    sync_res = sync_hub_orders(reg, conn=hub_conn, now=now_dt) if not dry_run else {"imported": 0, "skipped": 0, "source_missing": False, "pm_ids": []}
    imported = int(sync_res.get("imported") or 0)
    tasks = reg.list_tasks()
    watch = read_watch_state(reg, metrics_path=mpath)
    metrics = {
        "last_digest": watch.get("last_digest"),
        "ticks_total": int(watch.get("ticks_total") or 0) + 1,
        "skipped_0llm": int(watch.get("skipped_0llm") or 0),
        "wakes_llm": dict(watch.get("wakes_llm") or {}),
        "nudge_wakes": dict(watch.get("nudge_wakes") or {}),
    }

    has_new_event = bool(has_mailbox_letter) or imported > 0
    due_nudge_ids = due_nudge_task_ids(tasks, now=now_dt, nudge_wakes=metrics["nudge_wakes"])
    nudges_due = len(due_nudge_ids)
    digest = compute_watch_digest(tasks, nudges_due_ids=due_nudge_ids)
    changed_ids = _non_pm_changed_task_ids(reg, watch.get("last_wake_at"))
    prev_digest = metrics.get("last_digest")
    last_wake_dt = _to_utc(watch.get("last_wake_at"))
    if prev_digest is None and last_wake_dt is not None:
        has_changed = bool(changed_ids)
    else:
        # PM's own re-tagging moves the digest too; only another actor's change may wake it,
        # or every review would wake the next tick.
        has_changed = (prev_digest is None) or (digest != prev_digest and bool(changed_ids))
    review_due = (last_wake_dt is None) or ((now_dt - last_wake_dt).total_seconds() >= REVIEW_EVERY_S)
    cadence_min, cadence_reason = compute_cadence_min(
        tasks,
        last_wake_at=watch.get("last_wake_at"),
        has_new_event=has_new_event,
        changed_task_ids=changed_ids,
        now=now_dt,
    )
    next_wake_dt = _to_utc(watch.get("next_wake_at"))

    # Mandatory 8h quiet heartbeat when truly idle (0 open tasks, 0 new events, 0 mailbox letters).
    if cadence_min == CADENCE_IDLE_MIN and not has_new_event:
        if next_wake_dt is not None and now_dt < next_wake_dt:
            metrics["skipped_0llm"] += 1
            if not dry_run:
                write_watch_metrics(mpath, metrics)
                write_watch_state(reg, cadence_min=cadence_min, next_wake_at=next_wake_dt, now=now_dt)
            return {
                "action": "skip_not_due",
                "cadence_min": cadence_min,
                "reason": cadence_reason,
                "next_wake_at": _iso(next_wake_dt),
                "imported": imported,
                "nudges_due": nudges_due,
                "nudges_sent": 0,
                "llm_woken": False,
                "counters": {k: metrics[k] for k in ("ticks_total", "skipped_0llm", "wakes_llm")},
            }
        new_next = now_dt + timedelta(minutes=CADENCE_IDLE_MIN)
        metrics["last_digest"] = digest
        metrics["skipped_0llm"] += 1
        if not dry_run:
            write_watch_metrics(mpath, metrics)
            write_watch_state(
                reg,
                cadence_min=CADENCE_IDLE_MIN,
                last_wake_at=now_dt,
                next_wake_at=new_next,
                last_heartbeat_at=now_dt,
                last_heartbeat_note=IDLE_HEARTBEAT_NOTE,
                now=now_dt,
            )
        return {
            "action": "idle_heartbeat",
            "cadence_min": CADENCE_IDLE_MIN,
            "reason": cadence_reason,
            "last_heartbeat_at": _iso(now_dt),
            "next_wake_at": _iso(new_next),
            "note": IDLE_HEARTBEAT_NOTE,
            "imported": 0,
            "nudges_due": 0,
            "nudges_sent": 0,
            "llm_woken": False,
            "counters": {k: metrics[k] for k in ("ticks_total", "skipped_0llm", "wakes_llm")},
        }

    # Active tasks present: wake PM model ONLY when something changed, a nudge is due,
    # a new event arrived, or the 8h full review interval has elapsed.
    # An unchanged p0_open does NOT wake the model.
    should_wake = has_new_event or (nudges_due > 0) or has_changed or review_due
    if not should_wake:
        eff_next = (
            last_wake_dt + timedelta(seconds=REVIEW_EVERY_S)
            if last_wake_dt is not None
            else now_dt + timedelta(minutes=cadence_min)
        )
        if prev_digest is None:
            metrics["last_digest"] = digest
        metrics["skipped_0llm"] += 1
        if not dry_run:
            write_watch_metrics(mpath, metrics)
            write_watch_state(reg, cadence_min=cadence_min, next_wake_at=eff_next, now=now_dt)
        return {
            "action": "skip_not_due",
            "cadence_min": cadence_min,
            "reason": "unchanged" if prev_digest == digest else cadence_reason,
            "digest": digest,
            "next_wake_at": _iso(eff_next),
            "imported": imported,
            "nudges_due": nudges_due,
            "nudges_sent": 0,
            "llm_woken": False,
            "counters": {k: metrics[k] for k in ("ticks_total", "skipped_0llm", "wakes_llm")},
        }

    if has_new_event:
        reason = "new_event"
    elif nudges_due > 0:
        reason = "nudges_due"
    elif has_changed and prev_digest is not None:
        reason = "digest_changed"
    elif review_due and prev_digest is not None:
        reason = "review_8h"
    else:
        reason = cadence_reason

    tab_res: dict[str, Any] = {"action": "skipped"}
    if ensure_tab:
        tab_res = ensure_pm_shadow_tab(
            paseo_run=paseo_run,
            coo_state_loader=coo_state_loader,
            locks_dir=locks_dir,
            dry_run=dry_run,
        )
        if not dry_run and (tab_res.get("action") == "error" or not tab_res.get("agent_id")):
            return {
                "action": "wake_failed",
                "cadence_min": cadence_min,
                "reason": f"ensure_tab_failed:{tab_res.get('error') or 'missing_agent_id'}",
                "next_wake_at": watch.get("next_wake_at"),
                "imported": imported,
                "nudges_due": nudges_due,
                "tab": tab_res,
                "wake": None,
                "nudges_sent": 0,
                "llm_woken": False,
                "counters": {k: metrics[k] for k in ("ticks_total", "skipped_0llm", "wakes_llm")},
            }

    new_next = now_dt + timedelta(seconds=REVIEW_EVERY_S)
    wake_msg = (
        f"[PM Watch] reason={reason} cadence={cadence_min}m "
        f"open_tasks={sum(1 for t in tasks if t['state'] not in INACTIVE_STATES)} "
        f"imported={imported} nudges_due={nudges_due}. "
        "Review pm_pipe.py list, update tags/priority, and send due nudges (max 2/task)."
    )
    wake_res = None
    if not dry_run:
        eff_waker = waker or _default_waker
        try:
            wake_res = eff_waker(tab_res, wake_msg)
        except Exception as exc:
            wake_res = {"woke": False, "error": f"{type(exc).__name__}: {exc}"}
        woke_ok = bool(wake_res.get("woke")) if isinstance(wake_res, Mapping) else bool(wake_res)
        if not woke_ok:
            return {
                "action": "wake_failed",
                "cadence_min": cadence_min,
                "reason": f"waker_failed:{wake_res.get('error') if isinstance(wake_res, Mapping) else 'false'}",
                "next_wake_at": watch.get("next_wake_at"),
                "imported": imported,
                "nudges_due": nudges_due,
                "tab": tab_res,
                "wake": wake_res,
                "nudges_sent": 0,
                "llm_woken": False,
                "counters": {k: metrics[k] for k in ("ticks_total", "skipped_0llm", "wakes_llm")},
            }
        now_iso = _iso(now_dt) or ""
        open_ids = {str(t.get("pm_id") or "") for t in tasks if str(t.get("state") or "") not in INACTIVE_STATES}
        nudge_wakes = {pid: ts for pid, ts in metrics["nudge_wakes"].items() if pid in open_ids}
        for pid in due_nudge_ids:
            nudge_wakes[pid] = now_iso
        metrics["nudge_wakes"] = nudge_wakes
        post_due_ids = due_nudge_task_ids(tasks, now=now_dt, nudge_wakes=nudge_wakes)
        metrics["last_digest"] = compute_watch_digest(tasks, nudges_due_ids=post_due_ids)
        metrics["wakes_llm"][reason] = int(metrics["wakes_llm"].get(reason) or 0) + 1
        write_watch_metrics(mpath, metrics)
        write_watch_state(
            reg,
            cadence_min=cadence_min,
            last_wake_at=now_dt,
            next_wake_at=new_next,
            now=now_dt,
        )
    return {
        "action": "would_wake_pm" if dry_run else "woke_pm",
        "cadence_min": cadence_min,
        "reason": reason,
        "digest": digest,
        "next_wake_at": _iso(new_next),
        "imported": imported,
        "nudges_due": nudges_due,
        "tab": tab_res,
        "wake": wake_res,
        "nudges_sent": 0,
        "llm_woken": not dry_run,
        "counters": {k: metrics[k] for k in ("ticks_total", "skipped_0llm", "wakes_llm")},
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Project Manager zero-model dynamic watcher")
    sub = p.add_subparsers(dest="command", required=True)

    pt = sub.add_parser("tick", help="run one watcher cycle (30m-8h dynamic cadence)")
    pt.add_argument("--db", default=None, help="optional SQLite db path")
    pt.add_argument("--dry-run", action="store_true", help="compute without writing or waking")
    pt.add_argument("--json", action="store_true", help="output JSON")

    pe = sub.add_parser("ensure-tab", help="ensure permanent PM Shadow Tab under COS")
    pe.add_argument("--dry-run", action="store_true", help="inspect only")
    pe.add_argument("--json", action="store_true", help="output JSON")

    ps = sub.add_parser("status", help="print pm_watch_state and open task summary")
    ps.add_argument("--db", default=None, help="optional SQLite db path")
    ps.add_argument("--json", action="store_true", help="output JSON")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "ensure-tab":
            res = ensure_pm_shadow_tab(dry_run=bool(args.dry_run))
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("action") != "error" else 1

        reg = open_registry(args.db)
        try:
            if args.command == "status":
                tasks = reg.list_tasks()
                state = read_watch_state(reg)
                out = {
                    "watch_state": state,
                    "open_count": sum(1 for t in tasks if t["state"] not in INACTIVE_STATES),
                    "total_count": len(tasks),
                }
                print(json.dumps(out, ensure_ascii=False))
                return 0
            if args.command == "tick":
                res = run_tick(reg, dry_run=bool(args.dry_run))
                print(json.dumps(res, ensure_ascii=False))
                return 0
        finally:
            if hasattr(reg, "close"):
                reg.close()
    except (ValueError, KeyError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
