"""ORG-283133 S5 PR 2 (Review 1): durable step hand-over, checkable evidence gate,
verified ownership provenance, persisted wait queue, and atomic host admission.

ONE store (`HubStore`) written ONCE over `lib.db.get_conn()` (or an injected connection
factory for Postgres/SQLite tests). On Postgres, uses:
  - `pg_advisory_xact_lock(hashtext(...))` per host in `admit_atomic` (pattern: `lib/pm_registry.py`).
  - `SELECT ... FOR UPDATE` on the step row in `submit_step_report`, `accept_step`, `return_step`.
  - `target_step_id TEXT NOT NULL DEFAULT ''` so `UNIQUE` actually blocks duplicates in Postgres.

How `host_reservations` joins `lib/capacity.py` (Point 11):
  - `lib/capacity.py` counts live running workers (`in_progress` + live processes/rooms).
  - `host_reservations` (`state = 'reserved'`) holds slots ONLY for admitted spawns that
    have not yet left admission (or until released). `reap_dead_reservations()` frees any
    reservation whose task reached a terminal status OR whose recorded `pid` is confirmed
    dead via `lib.capacity._pid_alive_safe()` — unknown keeps the reservation. This keeps
    ONE unified definition of "still alive" instead of two conflicting counters.

State machine (Point 4 — strictly enforced):
  - `open` or `returned` -> `pending_accept` via `submit_step_report` (ALL `blocked_by` accepted!).
  - `pending_accept` -> `accepted` via `accept_step` (with checkable evidence).
  - `pending_accept` -> `returned` via `return_step` (clears evidence; old copy saved in ledger).
  - `accepted` is FINAL: late report refused, return refused (naming downstream opened steps),
    repeated accept is an idempotent no-op.

Decision authority (Points 5, 6, 12):
  - `project_manager` records and flags ONLY; never reports, accepts, returns, or dispatches.
  - A `project_head` step with NO `sponsor_lane` fails closed (refused for every C-level).
  - Another session of the SAME C-level lane IS accepted after a restart (documented & tested).
  - `sponsor_lane` in `verify_delegation_owner()` must match the verified owner's lane or the
    verified card's sponsor lane — never forged by an argument alone.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from lib import capacity, db, roles

RELEASE_STATES = frozenset({"open", "pending_accept", "accepted", "returned", "released"})
TERMINAL_TASK_STATUSES = frozenset({"done", "merged", "closed", "cancelled", "failed"})

# Checkable proof patterns (Point 7 — NO word-list guessing!).
_HEX_SHA_RE = re.compile(r"\b[0-9a-f]{7,40}\b", re.IGNORECASE)
_FULL_HEX_RE = re.compile(r"\b(?:[0-9a-f]{32}|[0-9a-f]{64})\b", re.IGNORECASE)
_PR_REF_RE = re.compile(r"(?:\bPR\s*#\d+\b|/pull/\d+\b|(?<!\w)#\d+\b)", re.IGNORECASE)
_TEST_COUNT_RE = re.compile(r"\b([1-9]\d*)\s*(?:passed|tests?\s+pass(?:ed)?)\b", re.IGNORECASE)
_DRIVE_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{12,120}\Z")
_PLACEHOLDER_VALS = frozenset({"", "null", "none", "n/a", "na", "nil", "todo", "tbd", "ok", "done", "exit 0"})


class HandoverRefused(ValueError):
    """Policy or validation refusal in step hand-over or admission."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_pg_conn(conn: Any) -> bool:
    mod = type(conn).__module__ or ""
    raw = getattr(conn, "_raw", None) or getattr(conn, "_conn", None)
    raw_mod = type(raw).__module__ if raw is not None else ""
    return "db_pg" in mod or "psycopg" in mod or "psycopg" in raw_mod


def _is_sha_token(tok: str) -> bool:
    """True for a 7-40 hex git SHA; all-digit tokens count ONLY at 40 chars (Review 2 #6)."""
    if not _HEX_SHA_RE.fullmatch(tok):
        return False
    if tok.isdigit():
        return len(tok) == 40
    return any(ch.isdigit() for ch in tok)


def _has_checkable_text_proof(text: str) -> bool:
    s = (text or "").strip()
    if not s or s.lower() in _PLACEHOLDER_VALS:
        return False
    for m in _HEX_SHA_RE.finditer(s):
        if _is_sha_token(m.group(0)):
            return True
    if _PR_REF_RE.search(s):
        return True
    if _TEST_COUNT_RE.search(s):
        return True
    return False


def _is_real_path(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    s = val.strip()
    if not s or s.lower() in _PLACEHOLDER_VALS:
        return False
    try:
        return Path(s).exists()
    except OSError:
        return False


def validate_completion_evidence(evidence: Any) -> str:
    """Validate that `evidence` holds at least ONE checkable artifact (Point 7).

    Accepted checkable proof:
      - git SHA (7-40 hex with at least one digit), or md5/sha256 (32/64 hex)
      - PR number or URL (e.g. `PR #1328`, `/pull/1328`, `#1328`)
      - Drive ID (12-120 alnum/`_-` under `drive_id`)
      - file path that actually exists on disk
      - test count strictly > 0 (e.g. `6 passed`)
    Free text may accompany checkable proof, never replace it.
    """
    if evidence is None:
        raise HandoverRefused("completion_evidence is required before accepting a step")
    if isinstance(evidence, str):
        text = evidence.strip()
        if not text:
            raise HandoverRefused("completion_evidence is empty")
        if _has_checkable_text_proof(text) or _is_real_path(text):
            return json.dumps({"summary": text}, ensure_ascii=False)
        raise HandoverRefused(
            f"completion_evidence {text!r} has no checkable proof "
            "(need a git SHA, PR number/link, md5/sha256, Drive id, existing path, or >0 passed test count)"
        )
    if isinstance(evidence, dict):
        ok = False
        # Hex hashes / SHA (all-digit tokens count ONLY at 40 chars).
        for k in ("sha", "commit", "head_sha"):
            v = evidence.get(k)
            if isinstance(v, str) and v.strip().lower() not in _PLACEHOLDER_VALS:
                if _is_sha_token(v.strip()):
                    ok = True
        for k in ("md5", "sha256"):
            v = evidence.get(k)
            if isinstance(v, str) and _FULL_HEX_RE.fullmatch(v.strip()):
                ok = True
        # PR number / URL
        for k in ("pr", "pr_url"):
            v = evidence.get(k)
            if v is not None and _PR_REF_RE.search(str(v).strip()):
                ok = True
        # Drive id
        drive_id = evidence.get("drive_id")
        if isinstance(drive_id, str):
            ds = drive_id.strip()
            if ds.lower() not in _PLACEHOLDER_VALS and _DRIVE_ID_RE.fullmatch(ds):
                ok = True
        # Existing path on disk
        for k in ("file", "path", "artifact"):
            if _is_real_path(evidence.get(k)):
                ok = True
        # Test count > 0
        tests_v = evidence.get("tests")
        if isinstance(tests_v, int) and tests_v > 0:
            ok = True
        elif isinstance(tests_v, str) and _TEST_COUNT_RE.search(tests_v.strip()):
            ok = True
        # Generic proof/summary string containing a checkable reference
        for k in ("proof", "summary"):
            v = evidence.get(k)
            if isinstance(v, str) and (_has_checkable_text_proof(v) or _is_real_path(v)):
                ok = True
        if not ok:
            raise HandoverRefused(
                "completion_evidence dict has no checkable proof "
                "(need a git SHA, PR number/link, md5/sha256, Drive id, existing path, or >0 passed test count)"
            )
        return json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    raise HandoverRefused(f"unsupported completion_evidence type: {type(evidence).__name__}")


def verify_delegation_owner(
    *,
    owner_role: str | None,
    owner_sid: str | None,
    sponsor_lane: str | None,
    scope: str | None,
    verified_caller_role: str | None = None,
    verified_caller_sid: str | None = None,
    verified_card_owner_role: str | None = None,
    verified_card_owner_sid: str | None = None,
    verified_card_sponsor_lane: str | None = None,
    ceo_order: str | None = None,
    intermediary: str | None = None,
    ph_sid: str | None = None,
) -> dict[str, Any]:
    """Verify explicit owner AND `sponsor_lane` against verified caller / card owner (Point 6).

    - An argument alone never makes someone an owner.
    - `sponsor_lane` must equal the verified owner's lane OR come from `verified_card_sponsor_lane`.
    - Letter subject and body never set owner, `ceo_order`, or `sponsor_lane`.
    - Forwarding via `intermediary` grants zero authority.
    """
    o_role = (owner_role or "").strip().lower()
    o_sid = (owner_sid or "").strip()
    s_lane = (sponsor_lane or "").strip().lower()
    s_scope = (scope or "").strip()

    if not o_role or not o_sid:
        raise HandoverRefused("explicit owner_role and owner_sid are required")
    if o_role not in roles.c_level_roles():
        raise HandoverRefused(f"owner_role must be a C-level role (got {o_role!r})")
    if s_lane not in roles.c_level_roles():
        raise HandoverRefused(f"sponsor_lane must be a C-level role (got {s_lane!r})")
    bad_scope = roles.ph_project_refusal(s_scope)
    if bad_scope:
        raise HandoverRefused(f"invalid scope: {bad_scope}")

    v_caller = ((verified_caller_role or "").strip().lower(), (verified_caller_sid or "").strip())
    v_card = ((verified_card_owner_role or "").strip().lower(), (verified_card_owner_sid or "").strip())
    has_caller = bool(v_caller[0] and v_caller[1])
    has_card = bool(v_card[0] and v_card[1])
    if not has_caller and not has_card:
        raise HandoverRefused(
            "cannot verify owner: neither verified caller (_caller) nor verified card_owner was supplied"
        )
    if (o_role, o_sid) not in (v_caller, v_card):
        raise HandoverRefused(
            f"claimed owner {o_role}-{o_sid} does not match verified caller or card owner"
        )

    card_sponsor = (verified_card_sponsor_lane or "").strip().lower()
    if s_lane != o_role and s_lane != card_sponsor:
        raise HandoverRefused(
            f"sponsor_lane {s_lane!r} does not match verified owner lane {o_role!r} or verified card sponsor_lane"
        )

    return {
        "ceo_order": (ceo_order or "").strip() or None,
        "intermediary": (intermediary or "").strip() or None,
        "sponsor_lane": s_lane,
        "ph_sid": (ph_sid or "").strip() or None,
        "scope": s_scope,
        "owner_role": o_role,
        "owner_sid": o_sid,
        "intermediary_grants_authority": False,
    }


def _known_reporter_role(role_name: str) -> bool:
    """True for known worker or project_head roles from policies/agents.yaml (never PM/unknown)."""
    key = (role_name or "").strip().lower()
    if not key or key == roles.PM_ROLE:
        return False
    try:
        from lib import config
        entry = config.role(key)
    except (ValueError, OSError):
        return False
    rtype = str(entry.get("type") or "").strip().lower()
    if rtype:
        return rtype == "worker" or roles.is_project_head(key)
    return entry.get("level") == "w" or roles.is_project_head(key)


def _assert_can_decide(step: dict[str, Any], actor_role: str, actor_sid: str) -> None:
    """Fail-closed decision check (Points 5 & 12).

    Note (Point 12): another session of the SAME C-level lane IS accepted so a restarted
    C-level session can finish accepting work from its lane.
    """
    role = (actor_role or "").strip().lower()
    sid = (actor_sid or "").strip()
    if not role or not sid:
        raise HandoverRefused("actor_role and actor_sid are required")
    if role == roles.PM_ROLE:
        raise HandoverRefused("project_manager records and flags only; it never accepts, returns, or dispatches steps")

    step_owner_role = (step.get("owner_role") or "").strip().lower()
    step_owner_cto = (step.get("owner_cto") or "").strip()
    step_sponsor = (step.get("sponsor_lane") or "").strip().lower()

    if roles.is_project_head(step_owner_role):
        # Point 5: PH step with NO sponsor_lane MUST fail closed for every C-level!
        if role in roles.c_level_roles():
            if not step_sponsor:
                raise HandoverRefused(
                    f"PH step {step.get('id')!r} has no sponsor_lane; refusing fail-closed"
                )
            if step_sponsor != role:
                raise HandoverRefused(
                    f"actor lane {role!r} cannot decide PH step under sponsor_lane {step_sponsor!r}"
                )
            return
        if roles.is_project_head(role):
            if step_owner_cto != sid:
                raise HandoverRefused(
                    f"project_head-{sid} cannot decide step owned by project_head-{step_owner_cto}"
                )
            return
        raise HandoverRefused(f"role {role!r} cannot accept or return PH steps")

    if role in roles.c_level_roles():
        # A real hub worker row carries owner_role=<c_level>, or role=<worker> with sponsor_lane=<c_level>.
        effective_lane = step_sponsor or (step_owner_role if step_owner_role in roles.c_level_roles() else "")
        if not effective_lane:
            raise HandoverRefused(
                f"step {step.get('id')!r} has no owning lane/sponsor_lane; refusing fail-closed"
            )
        if effective_lane != role:
            raise HandoverRefused(f"actor lane {role!r} cannot decide step owned by {effective_lane!r}")
        return

    raise HandoverRefused(f"role {role!r} cannot accept or return steps")


class HubStore:
    """Unified step hand-over & atomic admission store over Postgres OR SQLite.

    Default `conn_factory` uses `lib.db.get_conn()` (real hub). Pass a custom
    factory (such as `SqliteHubStore` for `box.sh` or a `psycopg`/test PG factory
    for CI `ORG_TEST_DB_URL`) to run the exact same SQL on both engines.
    """

    def __init__(self, conn_factory: Callable[[], Any] | None = None, *, lock: threading.RLock | None = None) -> None:
        self._conn_factory = conn_factory or db.get_conn
        self._lock = lock or threading.RLock()

    @contextmanager
    def _tx(self, *, advisory_key: str | None = None):
        with self._lock:
            with self._conn_factory() as conn:
                is_pg = _is_pg_conn(conn)
                if is_pg:
                    if advisory_key:
                        conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (advisory_key,))
                else:
                    conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn, is_pg
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        d = dict(row)
        d["blocked_by"] = json.loads(d.get("depends_on") or "[]")
        d["checkpoint"] = d.get("last_checkpoint")
        return d

    def _select_step(self, conn: Any, step_id: str, *, for_update: bool, is_pg: bool) -> dict[str, Any] | None:
        sql = "SELECT * FROM tasks WHERE id = ?" + (" FOR UPDATE" if (for_update and is_pg) else "")
        row = conn.execute(sql, (step_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def _deps_all_accepted(self, conn: Any, deps: list[str]) -> list[str]:
        """Return list of unmet dependency IDs (not yet `release_state == 'accepted'`)."""
        unmet: list[str] = []
        for dep_id in deps:
            row = conn.execute("SELECT status, release_state FROM tasks WHERE id = ?", (dep_id,)).fetchone()
            if not row:
                unmet.append(f"{dep_id}:missing")
            else:
                rs = row["release_state"]
                if rs != "accepted":
                    unmet.append(f"{dep_id}:release={rs}")
        return unmet

    def _downstream_opened(self, conn: Any, step_id: str) -> list[str]:
        rows = conn.execute("SELECT id, status, depends_on FROM tasks").fetchall()
        opened: list[str] = []
        for r in rows:
            deps = json.loads(r["depends_on"] or "[]")
            if step_id in deps and r["status"] != "blocked":
                opened.append(r["id"])
        return sorted(opened)

    def add_step(
        self,
        step_id: str,
        *,
        title: str,
        owner_role: str,
        owner_cto: str | None = None,
        worker_role: str | None = None,
        project: str = "mooniex-agents",
        description: str | None = None,
        blocked_by: list[str] | None = None,
        status: str = "blocked",
        provenance: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        deps = list(blocked_by or [])
        eff_status = status if status != "blocked" else ("pending" if not deps else "blocked")
        eff_desc = title if description is None else description
        prov = provenance or {}
        now = _now_iso()
        role_col = worker_role or owner_role
        with self._tx() as (conn, _is_pg):
            conn.execute(
                """INSERT INTO tasks
                   (id, project, role, title, description, owner_role, owner_cto, status, depends_on, release_state,
                    ceo_order, intermediary, sponsor_lane, ph_sid, scope, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?)""",
                (
                    step_id, project, role_col, title, eff_desc, owner_role, owner_cto, eff_status,
                    json.dumps(deps),
                    prov.get("ceo_order"), prov.get("intermediary"),
                    prov.get("sponsor_lane"), prov.get("ph_sid"), prov.get("scope"),
                    now, now,
                ),
            )
            return self._select_step(conn, step_id, for_update=False, is_pg=_is_pg)  # type: ignore[return-value]

    def get_step(self, step_id: str) -> dict[str, Any] | None:
        with self._conn_factory() as conn:
            return self._select_step(conn, step_id, for_update=False, is_pg=False)

    def submit_step_report(
        self,
        step_id: str,
        *,
        checkpoint: str,
        evidence: Any,
        actor_role: str,
        actor_sid: str = "",
    ) -> dict[str, Any]:
        """Worker reports completion + checkable evidence. NEVER opens downstream steps."""
        role = (actor_role or "").strip().lower()
        sid = (actor_sid or "").strip()
        if role == roles.PM_ROLE:
            raise HandoverRefused("project_manager cannot submit worker completion reports")
        if not _known_reporter_role(role):
            raise HandoverRefused(f"unknown or disallowed reporter role: {actor_role!r}")
        if not sid:
            raise HandoverRefused("actor_sid is required when reporting a step")
        ev_json = validate_completion_evidence(evidence)
        cp = (checkpoint or "").strip()
        if not cp:
            raise HandoverRefused("checkpoint is required when reporting a step")
        now = _now_iso()
        with self._tx() as (conn, is_pg):
            step = self._select_step(conn, step_id, for_update=True, is_pg=is_pg)
            if not step:
                raise HandoverRefused(f"step not found: {step_id}")
            rs = step["release_state"]
            if rs == "accepted":
                raise HandoverRefused(f"step {step_id!r} is already accepted (accepted is final)")
            if rs not in ("open", "returned"):
                raise HandoverRefused(f"step {step_id!r} cannot be reported from release_state={rs!r}")
            # Enforce dependency order (Point 4).
            unmet = self._deps_all_accepted(conn, step["blocked_by"])
            if unmet:
                raise HandoverRefused(f"step {step_id!r} is blocked by unaccepted dependencies: {', '.join(unmet)}")
            # Match assigned worker role/session where the row records one (Point 5).
            row_sid = (step.get("session_id") or "").strip()
            if row_sid and row_sid != sid:
                raise HandoverRefused(f"reporter session {sid!r} does not match step session_id {row_sid!r}")
            conn.execute(
                """UPDATE tasks
                   SET status = 'review', last_checkpoint = ?, completion_evidence = ?,
                       release_state = 'pending_accept', updated_at = ?
                   WHERE id = ?""",
                (cp, ev_json, now, step_id),
            )
            conn.execute(
                """INSERT INTO step_transitions
                   (step_id, transition_kind, actor_role, actor_sid, target_step_id, evidence_json, created_at)
                   VALUES (?, 'report', ?, ?, '', ?, ?)""",
                (step_id, role, sid, ev_json, now),
            )
            return self._select_step(conn, step_id, for_update=False, is_pg=is_pg)  # type: ignore[return-value]

    def accept_step(
        self,
        step_id: str,
        *,
        actor_role: str,
        actor_sid: str,
        evidence: Any = None,
    ) -> dict[str, Any]:
        """Owner accepts a `pending_accept` step with checkable evidence; opens downstream ONCE.

        Uses one global advisory lock (`s5_accept`) on Postgres so two concurrent accepts
        of upstream steps A and B cannot both miss the other and leave C blocked forever.
        """
        now = _now_iso()
        with self._tx(advisory_key="s5_accept") as (conn, is_pg):
            step = self._select_step(conn, step_id, for_update=True, is_pg=is_pg)
            if not step:
                raise HandoverRefused(f"step not found: {step_id}")
            _assert_can_decide(step, actor_role, actor_sid)

            rs = step["release_state"]
            if rs == "accepted":
                return {"step_id": step_id, "already_accepted": True, "opened_steps": []}
            if rs != "pending_accept":
                raise HandoverRefused(
                    f"step {step_id!r} cannot be accepted from release_state={rs!r} (must be reported first)"
                )
            unmet = self._deps_all_accepted(conn, step["blocked_by"])
            if unmet:
                raise HandoverRefused(f"step {step_id!r} is blocked by unaccepted dependencies: {', '.join(unmet)}")

            ev_raw = evidence if evidence is not None else step.get("completion_evidence")
            if ev_raw is None:
                raise HandoverRefused("cannot accept step without completion_evidence")
            parsed = json.loads(ev_raw) if isinstance(ev_raw, str) and ev_raw.strip().startswith("{") else ev_raw
            ev_json = validate_completion_evidence(parsed)

            actor_tag = f"{actor_role}-{actor_sid}"
            conn.execute(
                """UPDATE tasks
                   SET status = 'done', release_state = 'accepted', completion_evidence = ?,
                       accepted_at = ?, accepted_by = ?, returned_reason = NULL, updated_at = ?
                   WHERE id = ?""",
                (ev_json, now, actor_tag, now, step_id),
            )
            conn.execute(
                """INSERT INTO step_transitions
                   (step_id, transition_kind, actor_role, actor_sid, target_step_id, evidence_json, created_at)
                   VALUES (?, 'accept', ?, ?, '', ?, ?)
                   ON CONFLICT (step_id, transition_kind, target_step_id)
                     WHERE transition_kind IN ('accept', 'open_downstream') DO NOTHING""",
                (step_id, actor_role, actor_sid, ev_json, now),
            )

            opened: list[str] = []
            rows = conn.execute("SELECT id, status, depends_on, release_state FROM tasks WHERE release_state IS NOT NULL").fetchall()
            accepted_ids = {r["id"] for r in rows if r["release_state"] == "accepted"}
            for cand in rows:
                deps = json.loads(cand["depends_on"] or "[]")
                if step_id not in deps:
                    continue
                if not all(d in accepted_ids for d in deps):
                    continue
                cur = conn.execute(
                    """INSERT INTO step_transitions
                       (step_id, transition_kind, actor_role, actor_sid, target_step_id, evidence_json, created_at)
                       VALUES (?, 'open_downstream', ?, ?, ?, NULL, ?)
                       ON CONFLICT (step_id, transition_kind, target_step_id)
                         WHERE transition_kind IN ('accept', 'open_downstream') DO NOTHING""",
                    (step_id, actor_role, actor_sid, cand["id"], now),
                )
                if cur.rowcount == 1 and cand["status"] == "blocked":
                    conn.execute(
                        "UPDATE tasks SET status = 'pending', updated_at = ? WHERE id = ?",
                        (now, cand["id"]),
                    )
                    opened.append(cand["id"])
            return {"step_id": step_id, "already_accepted": False, "opened_steps": sorted(opened)}

    def return_step(
        self,
        step_id: str,
        *,
        actor_role: str,
        actor_sid: str,
        reason: str,
    ) -> dict[str, Any]:
        """Owner returns a `pending_accept` step; clears evidence (old copy kept in ledger)."""
        why = (reason or "").strip()
        if not why:
            raise HandoverRefused("reason is required when returning a step")
        now = _now_iso()
        with self._tx() as (conn, is_pg):
            step = self._select_step(conn, step_id, for_update=True, is_pg=is_pg)
            if not step:
                raise HandoverRefused(f"step not found: {step_id}")
            _assert_can_decide(step, actor_role, actor_sid)
            rs = step["release_state"]
            if rs == "accepted":
                downstream = self._downstream_opened(conn, step_id)
                raise HandoverRefused(
                    f"step {step_id!r} is already accepted and cannot be returned "
                    f"(downstream already open: {', '.join(downstream) or 'none'})"
                )
            if rs != "pending_accept":
                raise HandoverRefused(
                    f"step {step_id!r} cannot be returned from release_state={rs!r} (must be pending_accept)"
                )
            old_ev = step.get("completion_evidence")
            conn.execute(
                """INSERT INTO step_transitions
                   (step_id, transition_kind, actor_role, actor_sid, target_step_id, evidence_json, created_at)
                   VALUES (?, 'return', ?, ?, '', ?, ?)""",
                (step_id, actor_role, actor_sid, old_ev, now),
            )
            conn.execute(
                """UPDATE tasks
                   SET status = 'in_progress', release_state = 'returned',
                       completion_evidence = NULL, returned_reason = ?, updated_at = ?
                   WHERE id = ?""",
                (why, now, step_id),
            )
            return self._select_step(conn, step_id, for_update=False, is_pg=is_pg)  # type: ignore[return-value]

    def resume_from_hub(
        self,
        *,
        scope: str | None = None,
        ceo_order: str | None = None,
        sponsor_lane: str | None = None,
        ids: list[str] | None = None,
    ) -> dict[str, list[str]]:
        """Read ONLY hand-over rows (filtered by scope/order/lane/ids) — never all 2,400 tasks."""
        clauses = ["release_state IS NOT NULL"]
        params: list[Any] = []
        if scope:
            clauses.append("scope = ?")
            params.append(scope)
        if ceo_order:
            clauses.append("ceo_order = ?")
            params.append(ceo_order)
        if sponsor_lane:
            clauses.append("sponsor_lane = ?")
            params.append(sponsor_lane)
        if ids:
            ph = ",".join("?" for _ in ids)
            clauses.append(f"id IN ({ph})")
            params.extend(ids)
        sql = "SELECT id, depends_on, release_state FROM tasks WHERE " + " AND ".join(clauses) + " ORDER BY id"
        with self._conn_factory() as conn:
            rows = conn.execute(sql, params).fetchall()
            # Review 2 #4: look up parent dependencies WITHOUT the filter so a filtered
            # view (e.g. ids=['c']) still sees an accepted parent outside the filter.
            all_deps: set[str] = set()
            row_deps: list[tuple[Any, list[str]]] = []
            for r in rows:
                deps = json.loads(r["depends_on"] or "[]")
                row_deps.append((r, deps))
                all_deps.update(deps)
            accepted_ids = {r["id"] for r in rows if r["release_state"] == "accepted"}
            missing_deps = [d for d in sorted(all_deps) if d not in accepted_ids]
            if missing_deps:
                ph = ",".join("?" for _ in missing_deps)
                for dr in conn.execute(
                    f"SELECT id, release_state FROM tasks WHERE id IN ({ph})",
                    missing_deps,
                ).fetchall():
                    if dr["release_state"] == "accepted":
                        accepted_ids.add(dr["id"])
        ready_to_run: list[str] = []
        awaiting_accept: list[str] = []
        blocked: list[str] = []
        returned: list[str] = []
        for r, deps in row_deps:
            rs = r["release_state"]
            if rs == "accepted":
                continue
            if rs == "pending_accept":
                awaiting_accept.append(r["id"])
            elif rs == "returned":
                returned.append(r["id"])
            elif all(d in accepted_ids for d in deps):
                ready_to_run.append(r["id"])
            else:
                blocked.append(r["id"])
        return {
            "ready_to_run": sorted(ready_to_run),
            "awaiting_accept": sorted(awaiting_accept),
            "returned": sorted(returned),
            "blocked": sorted(blocked),
        }

    def admit_atomic(
        self,
        *,
        host: str,
        task_id: str,
        max_slots: int,
        owner_role: str,
        owner_sid: str | None = None,
        overlap_reason: str | None = None,
        pid: int | None = None,
    ) -> dict[str, Any]:
        """Atomically check capacity and reserve a slot (or persist `state='queued'`).

        On Postgres: `pg_advisory_xact_lock(hashtext('s5_admit:<host>'))` serializes two
        separate connections racing for the last slot.
        On SQLite: `BEGIN IMMEDIATE`.
        """
        if max_slots < 0:
            raise HandoverRefused("max_slots must be >= 0")
        hkey = (host or "").strip().lower()
        tid = (task_id or "").strip()
        if not hkey or not tid:
            raise HandoverRefused("host and task_id are required")
        now = _now_iso()
        # One global advisory key (`s5_admit`) so the same task requested on two hosts
        # at the same time cannot be admitted twice.
        with self._tx(advisory_key="s5_admit") as (conn, _is_pg):
            existing = conn.execute(
                "SELECT state, host FROM host_reservations WHERE task_id = ?",
                (tid,),
            ).fetchone()
            if existing and existing["state"] == "reserved":
                if existing["host"] != hkey:
                    return {
                        "admitted": False,
                        "already_reserved": True,
                        "queued": False,
                        "reason": "already_reserved_on_other_host",
                        "host": existing["host"],
                        "task_id": tid,
                    }
                return {"admitted": True, "already_reserved": True, "queued": False, "host": existing["host"], "task_id": tid}
            active_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM host_reservations WHERE host = ? AND state = 'reserved'",
                    (hkey,),
                ).fetchone()[0]
            )
            if active_count >= max_slots:
                # Review 2 #5: preserve original `reserved_at` while already queued (FIFO!).
                conn.execute(
                    """INSERT INTO host_reservations
                       (task_id, host, owner_role, owner_sid, overlap_reason, pid, state, reserved_at, released_at)
                       VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, NULL)
                       ON CONFLICT (task_id) DO UPDATE SET
                         host = excluded.host, state = 'queued', owner_role = excluded.owner_role,
                         owner_sid = excluded.owner_sid, overlap_reason = excluded.overlap_reason,
                         reserved_at = CASE WHEN host_reservations.state = 'queued'
                                            THEN host_reservations.reserved_at
                                            ELSE excluded.reserved_at END,
                         released_at = NULL""",
                    (tid, hkey, owner_role, owner_sid, overlap_reason, pid, now),
                )
                return {
                    "admitted": False,
                    "queued": True,
                    "reason": "host_full",
                    "host": hkey,
                    "active": active_count,
                    "max_slots": max_slots,
                    "task_id": tid,
                }
            conn.execute(
                """INSERT INTO host_reservations
                   (task_id, host, owner_role, owner_sid, overlap_reason, pid, state, reserved_at, released_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'reserved', ?, NULL)
                   ON CONFLICT (task_id) DO UPDATE SET
                     host = excluded.host, state = 'reserved', owner_role = excluded.owner_role,
                     owner_sid = excluded.owner_sid, overlap_reason = excluded.overlap_reason,
                     pid = excluded.pid, reserved_at = excluded.reserved_at, released_at = NULL""",
                (tid, hkey, owner_role, owner_sid, overlap_reason, pid, now),
            )
            return {
                "admitted": True,
                "already_reserved": False,
                "queued": False,
                "host": hkey,
                "active": active_count + 1,
                "max_slots": max_slots,
                "task_id": tid,
            }

    def list_queued(self, host: str | None = None) -> list[dict[str, Any]]:
        """Return persisted queued tasks waiting for a slot (survives restarts, Point 10)."""
        with self._conn_factory() as conn:
            if host:
                rows = conn.execute(
                    "SELECT * FROM host_reservations WHERE host = ? AND state = 'queued' ORDER BY reserved_at",
                    (host.strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM host_reservations WHERE state = 'queued' ORDER BY reserved_at"
                ).fetchall()
            return [dict(r) for r in rows]

    def reap_dead_reservations(
        self,
        *,
        host: str | None = None,
        this_host: str | None = None,
        task_status_fn: Callable[[str], str | None] | None = None,
        pid_alive_fn: Callable[[int], bool] | None = None,
    ) -> list[str]:
        """Release reservations whose task ended OR whose LOCAL worker pid is confirmed dead.

        Review 2 #1: checks PID liveness ONLY when the reservation's host equals this host
        (for every other host, uses task status alone; unknown keeps the reservation).
        """
        alive_fn = pid_alive_fn or capacity._pid_alive_safe
        if this_host is not None:
            local_host = this_host.strip().lower()
        else:
            try:
                from lib import config
                local_host = str(config.self_host()).strip().lower()
            except Exception:
                local_host = ""  # unknown local host -> never probe PIDs blindly
        now = _now_iso()
        freed: list[str] = []
        with self._tx(advisory_key="s5_admit") as (conn, _is_pg):
            if host:
                rows = conn.execute(
                    "SELECT task_id, host, pid FROM host_reservations WHERE host = ? AND state = 'reserved'",
                    (host.strip().lower(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT task_id, host, pid FROM host_reservations WHERE state = 'reserved'"
                ).fetchall()
            for r in rows:
                tid = r["task_id"]
                row_host = (r["host"] or "").strip().lower()
                dead = False
                if task_status_fn is not None:
                    st = task_status_fn(tid)
                    if st and st.strip().lower() in TERMINAL_TASK_STATUSES:
                        dead = True
                else:
                    trow = conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()
                    if trow and (trow["status"] or "").strip().lower() in TERMINAL_TASK_STATUSES:
                        dead = True
                # Only probe PID when this row belongs to THIS host!
                if not dead and r["pid"] is not None and local_host and row_host == local_host:
                    try:
                        if int(r["pid"]) > 0 and alive_fn(int(r["pid"])) is False:
                            dead = True
                    except Exception:
                        dead = False  # unknown = keep!
                if dead:
                    conn.execute(
                        "UPDATE host_reservations SET state = 'released', released_at = ? WHERE task_id = ?",
                        (now, tid),
                    )
                    freed.append(tid)
        return freed

    def release_reservation(self, task_id: str) -> None:
        now = _now_iso()
        with self._tx() as (conn, _is_pg):
            conn.execute(
                "UPDATE host_reservations SET state = 'released', released_at = ? WHERE task_id = ?",
                (now, task_id),
            )


class SqliteHubStore(HubStore):
    """Thin SQLite wrapper over the exact same `HubStore` SQL for `box.sh` tests."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        lock = threading.RLock()

        @contextmanager
        def _factory():
            yield self._conn

        super().__init__(conn_factory=_factory, lock=lock)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id                  TEXT PRIMARY KEY,
                project             TEXT,
                role                TEXT,
                title               TEXT NOT NULL,
                description         TEXT NOT NULL,
                owner_role          TEXT NOT NULL,
                owner_cto           TEXT,
                session_id          TEXT,
                status              TEXT NOT NULL DEFAULT 'pending',
                depends_on          TEXT NOT NULL DEFAULT '[]',
                last_checkpoint     TEXT,
                completion_evidence TEXT,
                release_state       TEXT,
                accepted_at         TEXT,
                accepted_by         TEXT,
                returned_reason     TEXT,
                ceo_order           TEXT,
                intermediary        TEXT,
                sponsor_lane        TEXT,
                ph_sid              TEXT,
                scope               TEXT,
                created_at          TEXT,
                updated_at          TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS step_transitions (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                step_id         TEXT NOT NULL,
                transition_kind TEXT NOT NULL,
                actor_role      TEXT NOT NULL,
                actor_sid       TEXT,
                target_step_id  TEXT NOT NULL DEFAULT '',
                evidence_json   TEXT,
                created_at      TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_step_transitions_once
                ON step_transitions (step_id, transition_kind, target_step_id)
                WHERE transition_kind IN ('accept', 'open_downstream');
            CREATE TABLE IF NOT EXISTS host_reservations (
                task_id         TEXT PRIMARY KEY,
                host            TEXT NOT NULL,
                owner_role      TEXT NOT NULL,
                owner_sid       TEXT,
                overlap_reason  TEXT,
                pid             INTEGER,
                state           TEXT NOT NULL DEFAULT 'reserved',
                reserved_at     TEXT NOT NULL,
                released_at     TEXT
            );
            """
        )
        self._conn.commit()
