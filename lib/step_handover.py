"""ORG-283133 S5 PR 2: durable step hand-over, evidence gate, verified ownership,
and atomic host admission.

State lives in the hub (Postgres, see `schemas/org283133_s5_steps.sql` — NOT run live
without a CEO card). This module is storage-injected so tests run in `box.sh` on SQLite
with zero live DB, zero network, and zero paid APIs.

Rules enforced here:
  - Nothing opens a downstream step by itself.
    Worker reports -> C-level (or owning PH) accepts with evidence -> ONLY THEN downstream opens.
  - Accepting twice opens each downstream step strictly ONCE (UNIQUE transition ledger).
  - `"exit 0"` alone (or empty / `"ok"` / `"done"`) is NOT evidence.
  - `project_manager` records and flags; it NEVER dispatches, accepts, or returns.
  - Ownership passed as an argument is verified against the caller (`_caller()` / `card_owner`)
    or a verified Run Inbox card; an argument alone never grants ownership.
  - Letter subject and body NEVER set owner, `ceo_order`, or `sponsor_lane`.
  - Forwarding via `intermediary` grants NO extra authority.
  - Capacity check + reservation happen inside ONE atomic lock/transaction; no fit = queued.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib import roles

RELEASE_STATES = frozenset({"open", "pending_accept", "accepted", "returned", "released"})
_TRIVIAL_EVIDENCE_RE = re.compile(
    r"^\s*(?:exit(?:\s+code)?\s*[:=]?\s*0|ok|okay|done|pass(?:ed)?|success(?:ful)?|rc\s*[:=]?\s*0|lgtm)\s*\.?\s*$",
    re.IGNORECASE,
)


class HandoverRefused(ValueError):
    """Policy or validation refusal in step hand-over or admission."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_completion_evidence(evidence: Any) -> str:
    """Validate that `evidence` is real proof (NOT empty and NOT bare 'exit 0').

    Returns a canonical JSON string suitable for storing in `tasks.completion_evidence`.
    """
    if evidence is None:
        raise HandoverRefused("completion_evidence is required before accepting a step")
    if isinstance(evidence, str):
        text = evidence.strip()
        if not text:
            raise HandoverRefused("completion_evidence is empty")
        if _TRIVIAL_EVIDENCE_RE.match(text):
            raise HandoverRefused(f"completion_evidence {text!r} alone is not proof (exit 0 is not evidence)")
        if len(text) < 6:
            raise HandoverRefused(f"completion_evidence {text!r} is too short to be concrete proof")
        return json.dumps({"summary": text}, ensure_ascii=False)
    if isinstance(evidence, dict):
        # Reject dicts that only carry exit_code=0 / ok=True / status=done with no concrete proof key.
        proof_keys = ("sha", "pr", "pr_url", "artifact", "file", "path", "md5", "sha256", "drive_id", "tests", "proof", "summary")
        has_proof = False
        for k in proof_keys:
            v = evidence.get(k)
            if v is None:
                continue
            s = str(v).strip()
            if s and not _TRIVIAL_EVIDENCE_RE.match(s) and len(s) >= 4:
                has_proof = True
                break
        if not has_proof:
            raise HandoverRefused(
                "completion_evidence dict carries no concrete proof (e.g. sha, pr, artifact, md5, tests, summary); exit 0 alone is refused"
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
    ceo_order: str | None = None,
    intermediary: str | None = None,
    ph_sid: str | None = None,
) -> dict[str, Any]:
    """Verify an explicit owner argument against `_caller()` / `card_owner` / verified card.

    Rules (Review 1 point 5 of #1327):
      - An argument alone NEVER makes someone an owner.
      - Never reads letter subject or body (only structured verified arguments).
      - Forwarding via `intermediary` grants zero extra authority.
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

    v_caller = (
        (verified_caller_role or "").strip().lower(),
        (verified_caller_sid or "").strip(),
    )
    v_card = (
        (verified_card_owner_role or "").strip().lower(),
        (verified_card_owner_sid or "").strip(),
    )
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


def _assert_can_decide(step: dict[str, Any], actor_role: str, actor_sid: str) -> None:
    role = (actor_role or "").strip().lower()
    sid = (actor_sid or "").strip()
    if not role or not sid:
        raise HandoverRefused("actor_role and actor_sid are required")
    if role == roles.PM_ROLE:
        raise HandoverRefused("project_manager records and flags only; it never accepts, returns, or dispatches steps")
    if role in roles.c_level_roles():
        step_lane = (step.get("sponsor_lane") or step.get("owner_role") or "").strip().lower()
        if step_lane and step_lane != role and not roles.is_project_head(step.get("owner_role")):
            raise HandoverRefused(f"actor lane {role!r} cannot decide step owned by {step_lane!r}")
        if roles.is_project_head(step.get("owner_role")):
            sl = (step.get("sponsor_lane") or "").strip().lower()
            if sl and sl != role:
                raise HandoverRefused(f"actor lane {role!r} cannot decide PH step under sponsor_lane {sl!r}")
        return
    if roles.is_project_head(role):
        if (step.get("owner_role") or "").strip().lower() != roles.PH_ROLE or (step.get("owner_cto") or "").strip() != sid:
            raise HandoverRefused(f"project_head-{sid} cannot decide step owned by {step.get('owner_role')}-{step.get('owner_cto')}")
        return
    raise HandoverRefused(f"role {role!r} cannot accept or return steps")


class SqliteHubStore:
    """Durable SQLite mirror of the S5 PR 2 hub schema for box.sh tests and restart proofs."""

    def __init__(self, db_path: Path | str = ":memory:") -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id                  TEXT PRIMARY KEY,
                    title               TEXT NOT NULL,
                    owner_role          TEXT NOT NULL,
                    owner_cto           TEXT,
                    status              TEXT NOT NULL DEFAULT 'pending',
                    depends_on          TEXT NOT NULL DEFAULT '[]',
                    last_checkpoint     TEXT,
                    completion_evidence TEXT,
                    release_state       TEXT NOT NULL DEFAULT 'open',
                    accepted_at         TEXT,
                    accepted_by         TEXT,
                    returned_reason     TEXT,
                    ceo_order           TEXT,
                    intermediary        TEXT,
                    sponsor_lane        TEXT,
                    ph_sid              TEXT,
                    scope               TEXT,
                    updated_at          TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS step_transitions (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    step_id         TEXT NOT NULL,
                    transition_kind TEXT NOT NULL,
                    actor_role      TEXT NOT NULL,
                    actor_sid       TEXT,
                    target_step_id  TEXT NOT NULL DEFAULT '',
                    created_at      TEXT NOT NULL,
                    UNIQUE (step_id, transition_kind, target_step_id)
                );
                CREATE TABLE IF NOT EXISTS host_reservations (
                    task_id         TEXT PRIMARY KEY,
                    host            TEXT NOT NULL,
                    owner_role      TEXT NOT NULL,
                    owner_sid       TEXT,
                    overlap_reason  TEXT,
                    state           TEXT NOT NULL DEFAULT 'reserved',
                    reserved_at     TEXT NOT NULL,
                    released_at     TEXT
                );
                """
            )
            self._conn.commit()

    def add_step(
        self,
        step_id: str,
        *,
        title: str,
        owner_role: str,
        owner_cto: str | None = None,
        blocked_by: list[str] | None = None,
        status: str = "blocked",
        provenance: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        deps = list(blocked_by or [])
        eff_status = status if status != "blocked" else ("pending" if not deps else "blocked")
        prov = provenance or {}
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """INSERT INTO tasks
                   (id, title, owner_role, owner_cto, status, depends_on, release_state,
                    ceo_order, intermediary, sponsor_lane, ph_sid, scope, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)""",
                (
                    step_id, title, owner_role, owner_cto, eff_status, json.dumps(deps),
                    prov.get("ceo_order"), prov.get("intermediary"),
                    prov.get("sponsor_lane"), prov.get("ph_sid"), prov.get("scope"), now,
                ),
            )
            self._conn.commit()
        return self.get_step(step_id)  # type: ignore[return-value]

    def get_step(self, step_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (step_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_steps(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
            return [self._row_to_dict(r) for r in rows]

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["blocked_by"] = json.loads(d.get("depends_on") or "[]")
        d["checkpoint"] = d.get("last_checkpoint")
        return d

    def submit_step_report(
        self,
        step_id: str,
        *,
        checkpoint: str,
        evidence: Any,
        actor_role: str,
    ) -> dict[str, Any]:
        """Worker reports completion + evidence. NEVER opens downstream steps by itself."""
        role = (actor_role or "").strip().lower()
        if role == roles.PM_ROLE:
            raise HandoverRefused("project_manager cannot submit worker completion reports")
        ev_json = validate_completion_evidence(evidence)
        cp = (checkpoint or "").strip()
        if not cp:
            raise HandoverRefused("checkpoint is required when reporting a step")
        now = _now_iso()
        with self._lock:
            step = self.get_step(step_id)
            if not step:
                raise HandoverRefused(f"step not found: {step_id}")
            self._conn.execute(
                """UPDATE tasks
                   SET status = 'review', last_checkpoint = ?, completion_evidence = ?,
                       release_state = 'pending_accept', updated_at = ?
                   WHERE id = ?""",
                (cp, ev_json, now, step_id),
            )
            self._conn.commit()
        return self.get_step(step_id)  # type: ignore[return-value]

    def accept_step(
        self,
        step_id: str,
        *,
        actor_role: str,
        actor_sid: str,
        evidence: Any = None,
    ) -> dict[str, Any]:
        """Owner accepts a step with evidence and opens newly-unblocked steps strictly ONCE."""
        now = _now_iso()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (step_id,)).fetchone()
                if not row:
                    raise HandoverRefused(f"step not found: {step_id}")
                step = self._row_to_dict(row)
                _assert_can_decide(step, actor_role, actor_sid)

                if step["release_state"] == "accepted":
                    self._conn.commit()
                    return {"step_id": step_id, "already_accepted": True, "opened_steps": []}

                ev_raw = evidence if evidence is not None else step.get("completion_evidence")
                if ev_raw is None:
                    raise HandoverRefused("cannot accept step without completion_evidence")
                if isinstance(ev_raw, str):
                    try:
                        parsed = json.loads(ev_raw)
                    except ValueError:
                        parsed = ev_raw
                else:
                    parsed = ev_raw
                ev_json = validate_completion_evidence(parsed)

                actor_tag = f"{actor_role}-{actor_sid}"
                self._conn.execute(
                    """UPDATE tasks
                       SET status = 'done', release_state = 'accepted', completion_evidence = ?,
                           accepted_at = ?, accepted_by = ?, returned_reason = NULL, updated_at = ?
                       WHERE id = ?""",
                    (ev_json, now, actor_tag, now, step_id),
                )
                self._conn.execute(
                    """INSERT OR IGNORE INTO step_transitions
                       (step_id, transition_kind, actor_role, actor_sid, target_step_id, created_at)
                       VALUES (?, 'accept', ?, ?, '', ?)""",
                    (step_id, actor_role, actor_sid, now),
                )

                # Inspect every downstream step; open ONLY when ALL its blocked_by are accepted.
                opened: list[str] = []
                all_steps = [self._row_to_dict(r) for r in self._conn.execute("SELECT * FROM tasks").fetchall()]
                accepted_ids = {s["id"] for s in all_steps if s["release_state"] == "accepted"}
                for cand in all_steps:
                    deps = cand["blocked_by"]
                    if step_id not in deps:
                        continue
                    if not all(d in accepted_ids for d in deps):
                        continue
                    cur = self._conn.execute(
                        """INSERT OR IGNORE INTO step_transitions
                           (step_id, transition_kind, actor_role, actor_sid, target_step_id, created_at)
                           VALUES (?, 'open_downstream', ?, ?, ?, ?)""",
                        (step_id, actor_role, actor_sid, cand["id"], now),
                    )
                    if cur.rowcount == 1 and cand["status"] == "blocked":
                        self._conn.execute(
                            "UPDATE tasks SET status = 'pending', updated_at = ? WHERE id = ?",
                            (now, cand["id"]),
                        )
                        opened.append(cand["id"])
                self._conn.commit()
                return {"step_id": step_id, "already_accepted": False, "opened_steps": sorted(opened)}
            except Exception:
                self._conn.rollback()
                raise

    def return_step(
        self,
        step_id: str,
        *,
        actor_role: str,
        actor_sid: str,
        reason: str,
    ) -> dict[str, Any]:
        """Owner returns a step for rework; downstream steps stay blocked."""
        why = (reason or "").strip()
        if not why:
            raise HandoverRefused("reason is required when returning a step")
        now = _now_iso()
        with self._lock:
            step = self.get_step(step_id)
            if not step:
                raise HandoverRefused(f"step not found: {step_id}")
            _assert_can_decide(step, actor_role, actor_sid)
            self._conn.execute(
                """UPDATE tasks
                   SET status = 'in_progress', release_state = 'returned',
                       returned_reason = ?, updated_at = ?
                   WHERE id = ?""",
                (why, now, step_id),
            )
            self._conn.commit()
        return self.get_step(step_id)  # type: ignore[return-value]

    def resume_from_hub(self) -> dict[str, list[str]]:
        """Read hub state fresh (zero chat memory) and report exact next actions."""
        steps = self.list_steps()
        accepted_ids = {s["id"] for s in steps if s["release_state"] == "accepted"}
        ready_to_run: list[str] = []
        awaiting_accept: list[str] = []
        blocked: list[str] = []
        returned: list[str] = []
        for s in steps:
            rs = s["release_state"]
            if rs == "accepted":
                continue
            if rs == "pending_accept":
                awaiting_accept.append(s["id"])
            elif rs == "returned":
                returned.append(s["id"])
            elif all(d in accepted_ids for d in s["blocked_by"]):
                ready_to_run.append(s["id"])
            else:
                blocked.append(s["id"])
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
    ) -> dict[str, Any]:
        """Atomically check capacity and reserve a slot on `host`.

        Two concurrent callers racing for the last slot cannot both succeed.
        When full, returns `{"admitted": False, "queued": True, "reason": "host_full"}`.
        """
        if max_slots < 0:
            raise HandoverRefused("max_slots must be >= 0")
        hkey = (host or "").strip().lower()
        tid = (task_id or "").strip()
        if not hkey or not tid:
            raise HandoverRefused("host and task_id are required")
        now = _now_iso()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self._conn.execute(
                    "SELECT state, host FROM host_reservations WHERE task_id = ?",
                    (tid,),
                ).fetchone()
                if existing and existing["state"] == "reserved":
                    self._conn.commit()
                    return {"admitted": True, "already_reserved": True, "queued": False, "host": existing["host"], "task_id": tid}
                active_count = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM host_reservations WHERE host = ? AND state = 'reserved'",
                        (hkey,),
                    ).fetchone()[0]
                )
                if active_count >= max_slots:
                    self._conn.commit()
                    return {
                        "admitted": False,
                        "queued": True,
                        "reason": "host_full",
                        "host": hkey,
                        "active": active_count,
                        "max_slots": max_slots,
                        "task_id": tid,
                    }
                self._conn.execute(
                    """INSERT INTO host_reservations
                       (task_id, host, owner_role, owner_sid, overlap_reason, state, reserved_at)
                       VALUES (?, ?, ?, ?, ?, 'reserved', ?)
                       ON CONFLICT(task_id) DO UPDATE SET
                         host = excluded.host, state = 'reserved',
                         owner_role = excluded.owner_role, owner_sid = excluded.owner_sid,
                         overlap_reason = excluded.overlap_reason, reserved_at = excluded.reserved_at,
                         released_at = NULL""",
                    (tid, hkey, owner_role, owner_sid, overlap_reason, now),
                )
                self._conn.commit()
                return {
                    "admitted": True,
                    "already_reserved": False,
                    "queued": False,
                    "host": hkey,
                    "active": active_count + 1,
                    "max_slots": max_slots,
                    "task_id": tid,
                }
            except Exception:
                self._conn.rollback()
                raise

    def release_reservation(self, task_id: str) -> None:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE host_reservations SET state = 'released', released_at = ? WHERE task_id = ?",
                (now, task_id),
            )
            self._conn.commit()
