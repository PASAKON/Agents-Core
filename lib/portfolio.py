"""Org restructure P3-B: the portfolio data layer (docs/plans/org-restructure-p3-plan.md).

Every write to the registry tables (projects, milestones, ceo_gos, resource_locks) goes
through this module, and every write that belongs to a project also appends one
`project_events` row signed with `actor` (the caller's identity, e.g.
`project_head-7cf528f0`). Who may write is decided one layer up (tools/portfolio.py);
this layer only checks that the input is well formed and that the transition is legal.

Postgres only, like the tables: with ORG_DB_URL unset every call raises PortfolioError
(run through `bash scripts/hub/org-python.sh`).

Some writes do not append an event, because `project_events.kind` has no value for them
and a new kind is a schema change (P3-A): `lock_take` / `lock_release` (the lock row is
its own record: holder, since, until), a `go_add` / `go_use` for a GO that names no
project (`project_id` is NOT NULL on events), and `edit_project` (it returns the old and
the new value of every field it changed, so the caller's output is the only trace).
An unlinked order's take/close is recorded on the order itself; project events
require an existing project. Linking it and subsequent linked writes append events.

`monitor_rows` / `monitor_payload` are the P3-E v1 contract. The fixture
docs/plans/fixtures/portfolio-monitor-v1.json and tests/test_portfolio.py pin the shape.
"""
from __future__ import annotations

import contextlib
import json
import math
import re
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable

from lib import db

STAGES = ("idea", "brainstorm", "ready", "active", "review", "closed", "parked", "cancelled")
TIERS = ("critical", "normal", "low")
TERMINAL = ("closed", "cancelled")
BLOCKERS = ("ceo", "clevel", "external", "resource")
MONITOR_STAGES = ("active", "review", "parked")

BKK = timezone(timedelta(hours=7))          # Asia/Bangkok, no DST
WORKING_S = 5 * 60                           # a heartbeat this fresh is "working"
IDLE_S = 24 * 3600                           # a heartbeat this fresh is "idle", else "stalled"
MAX_ROWS = 20
MAX_ROWS_V3 = 40                             # v3 only: v1 and v2 keep MAX_ROWS (docs/design/portfolio-monitor-v3.md)
MAX_UNLINKED_PH = 20
MAX_BODY = 128 * 1024
GENERATING_MAX_AGE_S = IDLE_S                # a task row untouched this long is not "generating"
LIVE_PH_S = 15 * 60                          # a live_sessions row seen this recently is a live session

ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
# A project's name is PascalCase like its folder (HQ filing rule): a capital first, then letters and
# digits only, so no space and no hyphen. Checked when a Project Head opens a NEW row (open_project
# pascal_name=True); rows that exist keep the name they have.
PASCAL_RE = re.compile(r"[A-Z][A-Za-z0-9]*")
LANE_RE = re.compile(r"[a-z]{2,12}")
RESOURCE_RE = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,100}")
GO_SOURCE_RE = re.compile(r"(run:Q-|run:RUN-|chat:)\S.*")
MAX_TITLE = 400
MAX_TEXT = 2000

# v3 wire shapes (docs/design/portfolio-monitor-v3.md): the Console validator checks the same patterns.
PH_SID_RE = re.compile(r"[a-z0-9]{4,16}")
PH_HOST_RE = re.compile(r"[a-z0-9-]{1,32}")
APP_ID_RE = re.compile(r"session_[A-Za-z0-9]{1,100}")      # the same pattern as tools/live_sessions._BRIDGE_ID_RE
LEAD_RE = re.compile(r"(?:[a-z_]{2,20}-)?([a-z0-9]{4,16})")     # owner_session: "cmo-ef04792e", "cto-fresh"
PH_STATES = ("running", "waiting", "idle", "parked", "offline", "unknown")
IN_FLIGHT_STATUSES = ("pending", "in_progress", "review")  # a task row the PH delegated that is not finished
MAX_PH_NAME = 80
# project_events.kind has no value of its own for a PH link, and a new kind is a schema change (the CHECK in
# lib/db_pg.py and docs/design/projecttrack-p1-ddl.sql). Nothing reads heartbeat_rollup, so the `ph` verb
# borrows it, with body {"op": "ph_link", ...}. Swap this one line when a dedicated kind lands.
PH_LINK_EVENT_KIND = "heartbeat_rollup"
CARD_TIMEOUT_S = 4                           # one Run Inbox list call; past it the PH simply has no pending card


class PortfolioError(ValueError):
    """Bad input, an unknown project, or a transition the registry does not allow."""


class LockHeld(PortfolioError):
    """lock_take: another live holder has the resource."""


def _utc(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise PortfolioError("now must be timezone-aware")
    return now.astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_utc(value) -> datetime | None:
    """A DB timestamp (timestamptz -> aware datetime; task rows keep ISO text) as aware UTC."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _text(value, what: str, *, limit: int = MAX_TEXT) -> str:
    s = (value or "").strip() if isinstance(value, str) else ""
    if not s:
        raise PortfolioError(f"{what} is required")
    if len(s) > limit:
        raise PortfolioError(f"{what} is longer than {limit} characters")
    return s


def _actor(actor: str) -> str:
    return _text(actor, "actor", limit=120)


def pascal_refusal(name) -> str | None:
    """Why `name` is not a PascalCase project name (a capital first, then letters and digits: no
    space, no hyphen, no underscore), or None when it is."""
    if isinstance(name, str) and PASCAL_RE.fullmatch(name):
        return None
    return (f"project name {name!r} is not PascalCase (a capital first, then letters and digits "
            "only: no spaces, no hyphens)")


@contextlib.contextmanager
def _tx(conn=None):
    """The caller's connection (it commits), else one hub connection that commits on exit."""
    if conn is not None:
        yield conn
        return
    if not db.pg_url():
        raise PortfolioError("the portfolio lives in the hub: ORG_DB_URL is unset "
                             "(run through scripts/hub/org-python.sh)")
    with db.get_conn() as c:
        yield c


def _project(conn, project_id: str, *, lock: bool = False):
    """The project row, or PortfolioError. `lock` takes the row lock first, so two
    writers to one project (a milestone number, a blocker) take turns."""
    if not ID_RE.fullmatch(project_id or ""):
        raise PortfolioError(f"bad project id {project_id!r} (lowercase letters, digits, '-')")
    row = conn.execute("SELECT * FROM projects WHERE id = ?" + (" FOR UPDATE" if lock else ""),
                       (project_id,)).fetchone()
    if row is None:
        raise PortfolioError(f"no such project: {project_id}")
    return row


def _event(conn, project_id: str, kind: str, actor: str, body: dict, now: datetime) -> None:
    conn.execute("INSERT INTO project_events (project_id, at, kind, actor, body)"
                 " VALUES (?, ?, ?, ?, ?::jsonb)",
                 (project_id, now, kind, actor, json.dumps(body, ensure_ascii=False)))


def _bare_session(session: str | None) -> str | None:
    s = (session or "").strip()
    return s[len("project_head-"):] if s.startswith("project_head-") else (s or None)


def pct(done: int, total: int) -> int:
    """round(100 * done / total), halves up (the Console side rounds in SQL/JS, not
    Python's banker's rounding); 0 when there is nothing to do."""
    return (200 * done + total) // (2 * total) if total else 0


# ---------------------------------------------------------------------------
# writes
# ---------------------------------------------------------------------------

def open_project(project_id: str, name: str, lane: str, *, actor: str, stage: str = "idea",
                 owner_session: str | None = None, ph_session: str | None = None,
                 host: str | None = None, repos: list[str] | None = None,
                 goal: str | None = None, done_criteria: str | None = None,
                 budget_usd: float | None = None, relay_accounts: list[str] | None = None,
                 hq_row: str | None = None, now: datetime | None = None, conn=None,
                 kind="finite", due_at=None, due_set_by=None, cadence_h=None,
                 pascal_name: bool = False) -> dict:
    """Register a project. The brief's `open(id, name, lane, ...)`. `pascal_name`: refuse a name
    that is not PascalCase (tools/spawn_ph passes it for a new Project Head's row; the CLI and the
    older rows keep free-text names)."""
    now, actor = _utc(now), _actor(actor)
    _schedule(kind, due_at, due_set_by, cadence_h)
    if not ID_RE.fullmatch(project_id or ""):
        raise PortfolioError(f"bad project id {project_id!r} (lowercase letters, digits, '-')")
    name = _text(name, "name", limit=120)
    if pascal_name:
        why = pascal_refusal(name)
        if why:
            raise PortfolioError(why)
    if not LANE_RE.fullmatch(lane or ""):
        raise PortfolioError(f"bad lane {lane!r}")
    if stage not in STAGES or stage in TERMINAL:
        raise PortfolioError(f"a project opens at one of {[s for s in STAGES if s not in TERMINAL]}")
    if budget_usd is not None and budget_usd < 0:
        raise PortfolioError("budget_usd must be >= 0")
    for what, lst in (("repos", repos), ("relay_accounts", relay_accounts)):
        if lst is not None and not all(isinstance(x, str) and x.strip() for x in lst):
            raise PortfolioError(f"{what} must be a list of non-empty strings")
    with _tx(conn) as c:
        got = c.execute(
            "INSERT INTO projects (id, name, lane, owner_session, ph_session, host, repos, stage,"
            " goal, done_criteria, budget_usd, relay_accounts, hq_row, opened_at, ready_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?::jsonb, ?, ?, ?, ?, ?::jsonb, ?, ?, ?)"
            " ON CONFLICT (id) DO NOTHING RETURNING id",
            (project_id, name, lane, owner_session, _bare_session(ph_session), host,
             json.dumps(list(repos or [])), stage, goal, done_criteria, budget_usd,
             json.dumps(list(relay_accounts or [])), hq_row, now,
             now if stage == "ready" else None)).fetchone()
        if got is None:
            raise PortfolioError(f"project {project_id} already exists")
        c.execute("UPDATE projects SET kind = ?, due_at = ?, due_set_by = ?, cadence_h = ? WHERE id = ?",
                  (kind, due_at, due_set_by, cadence_h, project_id))
        _event(c, project_id, "opened", actor, {"name": name, "lane": lane, "stage": stage}, now)
        return dict(_project(c, project_id))


def set_stage(project_id: str, stage: str, *, actor: str, reason: str | None = None,
              now: datetime | None = None, conn=None) -> dict:
    """Move a project to another stage. `closed` goes through close(), which needs an outcome."""
    now, actor = _utc(now), _actor(actor)
    if stage not in STAGES:
        raise PortfolioError(f"unknown stage {stage!r}; one of {list(STAGES)}")
    if stage == "closed":
        raise PortfolioError("use close(): a closed project needs an outcome and a learning")
    with _tx(conn) as c:
        row = _project(c, project_id, lock=True)
        if row["stage"] in TERMINAL:
            raise PortfolioError(f"{project_id} is {row['stage']}; that is final")
        if row["stage"] == stage:
            raise PortfolioError(f"{project_id} is already {stage}")
        c.execute("UPDATE projects SET stage = ?,"
                  " ready_at = CASE WHEN ? = 'ready' AND ready_at IS NULL THEN ? ELSE ready_at END,"
                  " closed_at = CASE WHEN ? = 'cancelled' THEN ? ELSE closed_at END"
                  " WHERE id = ?", (stage, stage, now, stage, now, project_id))
        body = {"from": row["stage"], "to": stage}
        if reason:
            body["reason"] = _text(reason, "reason")
        _event(c, project_id, "stage", actor, body, now)
        return dict(_project(c, project_id))


def set_tier(project_id, tier, *, actor, why, go=None, now=None, conn=None):
    now, actor = _utc(now), _actor(actor)
    if tier not in TIERS:
        raise PortfolioError(f"unknown tier {tier!r}")
    why = _text(why, "why")
    with _tx(conn) as c:
        row = _project(c, project_id, lock=True)
        c.execute("UPDATE projects SET tier = ? WHERE id = ?", (tier, project_id))
        _event(c, project_id, "tier", actor,
               {"from": row["tier"], "to": tier, "why": why, "go": go}, now)
        return dict(_project(c, project_id))


def tier_for(task) -> str:
    """Header, PH owner, repository (highest tier), then normal; fail open on DB errors."""
    try:
        header = re.split(r"\r?\n\s*\r?\n", task.get("description") or "", maxsplit=1)[0]
        for line in header.splitlines():
            match = re.fullmatch(r"\s*tier:\s*(critical|normal|low)\s*", line)
            if match:
                return match[1]
        with _tx() as c:
            rows = [dict(r) for r in c.execute("SELECT tier, ph_session, repos FROM projects").fetchall()]
        owner = _bare_session(task.get("owner_cto"))
        owned = [r["tier"] for r in rows if owner and _bare_session(r["ph_session"]) == owner]
        if owned:
            return min((t for t in owned if t in TIERS), key=TIERS.index, default="normal")
        matched = []
        for row in rows:
            repos = row["repos"]
            if isinstance(repos, str):
                repos = json.loads(repos)
            if task.get("project") in (repos or []) and row["tier"] in TIERS:
                matched.append(row["tier"])
        return min(matched, key=TIERS.index, default="normal")
    except Exception:
        return "normal"


def park(project_id: str, *, actor: str, reason: str | None = None,
         now: datetime | None = None, conn=None) -> dict:
    return set_stage(project_id, "parked", actor=actor, reason=reason, now=now, conn=conn)


EDITABLE = ("name", "goal", "repos", "done_criteria", "host", "kind", "cadence_h")
_EDIT_FLAG = {"cadence_h": "--cadence"}         # every other field's flag is "--" + its name with dashes


def edit_fields(*, name: str | None = None, goal: str | None = None, repos: list[str] | None = None,
                done_criteria: str | None = None, host: str | None = None,
                kind: str | None = None, cadence_h: int | None = None) -> dict:
    """The fields of an edit that were given (not None), checked and cleaned; PortfolioError when
    none was given or a value is bad. Needs no hub, so a caller can refuse before it connects.
    Whether a loop ends up with a cadence depends on the row, so edit_project checks that."""
    given = {k: v for k, v in (("name", name), ("goal", goal), ("repos", repos),
                               ("done_criteria", done_criteria), ("host", host),
                               ("kind", kind), ("cadence_h", cadence_h)) if v is not None}
    if not given:
        flags = ", ".join(_EDIT_FLAG.get(f, "--" + f.replace("_", "-")) for f in EDITABLE)
        raise PortfolioError(f"nothing to edit: give at least one of {flags}")
    if "kind" in given or "cadence_h" in given:
        _schedule(kind or "finite", None, None, cadence_h)      # `or "finite"`: _schedule wants a kind
    for field, value in given.items():
        if field in ("kind", "cadence_h"):
            continue
        if field == "repos":
            if not isinstance(value, list) or not value or not all(isinstance(x, str) and x.strip() for x in value):
                raise PortfolioError("repos must be a list of one or more non-empty strings")
            given[field] = [x.strip() for x in value]
        else:
            given[field] = _text(value, field, limit=120 if field in ("name", "host") else MAX_TEXT)
    return given


def ph_sid(session) -> str:
    """The bare Project Head session id (a `project_head-` prefix is dropped), or PortfolioError. The
    error never quotes `session`: a Remote Control id pasted here by mistake must not be echoed back."""
    sid = _bare_session(session) if isinstance(session, str) else None
    if not sid or not PH_SID_RE.fullmatch(sid):
        raise PortfolioError("bad Project Head session id: 4 to 16 lowercase letters or digits, e.g. e3050822")
    return sid


def link_ph(project_id: str, session: str, *, actor: str, now: datetime | None = None, conn=None) -> dict:
    """Make `session` the Project Head of a project (projects.ph_session): how a lane's C-level binds a PH
    that was opened after the project row, or hands the project to a new PH. Who may call it is decided by
    tools/portfolio.py (a C-level of the lane, the COS, the CEO; never a PH). Writes one event, kind
    PH_LINK_EVENT_KIND, body {"op": "ph_link", "from": <old or null>, "to": <new>}.
    Returns {project, ph_session, from}."""
    now, actor, sid = _utc(now), _actor(actor), ph_sid(session)
    with _tx(conn) as c:
        row = _project(c, project_id, lock=True)
        if row["stage"] in TERMINAL:
            raise PortfolioError(f"{project_id} is {row['stage']}; that is final")
        old = _bare_session(row["ph_session"])
        if old == sid:
            raise PortfolioError(f"{project_id} already has that Project Head")
        c.execute("UPDATE projects SET ph_session = ? WHERE id = ?", (sid, project_id))
        _event(c, project_id, PH_LINK_EVENT_KIND, actor, {"op": "ph_link", "from": old, "to": sid}, now)
        return {"project": project_id, "ph_session": sid, "from": old}


def edit_project(project_id: str, *, actor: str, name: str | None = None, goal: str | None = None,
                 repos: list[str] | None = None, done_criteria: str | None = None,
                 host: str | None = None, kind: str | None = None, cadence_h: int | None = None,
                 conn=None) -> dict:
    """Change the descriptive fields of a project: only the ones given (not None), and at least
    one. A value equal to the current one is left alone. Returns {project, changed: {field:
    {from, to}}}; no event row is written (project_events.kind has no value for it).

    `kind` (finite|loop) and `cadence_h` (positive hours) are the schedule: a loop must end up with
    a cadence, the given one or the row's own, else PortfolioError; switching to finite leaves
    cadence_h as it is."""
    _actor(actor)
    new = edit_fields(name=name, goal=goal, repos=repos, done_criteria=done_criteria, host=host,
                      kind=kind, cadence_h=cadence_h)
    with _tx(conn) as c:
        row = _project(c, project_id, lock=True)
        if ("kind" in new or "cadence_h" in new) and new.get("kind", row["kind"]) == "loop" \
                and new.get("cadence_h", row["cadence_h"]) is None:
            raise PortfolioError("a loop needs a cadence: give --cadence HOURS with --kind loop")
        changed = {f: {"from": row[f], "to": v} for f, v in new.items() if row[f] != v}
        if changed:
            sets = ", ".join(f"{f} = ?" + ("::jsonb" if f == "repos" else "") for f in changed)
            c.execute(f"UPDATE projects SET {sets} WHERE id = ?",
                      (*[json.dumps(v["to"]) if f == "repos" else v["to"] for f, v in changed.items()], project_id))
        return {"project": project_id, "changed": changed}


def milestone_add(project_id: str, title: str, *, actor: str, n: int | None = None,
                  now: datetime | None = None, conn=None, due_at=None, order_id=None) -> int:
    """Append a milestone (number = highest + 1 unless `n` is given). Returns its number."""
    now, actor = _utc(now), _actor(actor)
    title = _text(title, "title", limit=MAX_TITLE)
    if n is not None and n < 1:
        raise PortfolioError("milestone number must be >= 1")
    with _tx(conn) as c:
        _project(c, project_id, lock=True)
        if due_at is not None:
            due_at = _utc(due_at)
        if order_id is not None and _order(c, order_id)["project_id"] != project_id:
            raise PortfolioError("milestone order must belong to this project")
        if n is None:
            n = c.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM milestones WHERE project_id = ?",
                          (project_id,)).fetchone()[0]
        elif c.execute("SELECT 1 FROM milestones WHERE project_id = ? AND n = ?",
                       (project_id, n)).fetchone():
            raise PortfolioError(f"{project_id} already has milestone {n}")
        c.execute("INSERT INTO milestones (project_id, n, title, due_at, order_id) VALUES (?, ?, ?, ?, ?)",
                  (project_id, n, title, due_at, order_id))
        _event(c, project_id, "milestone", actor, {"op": "add", "n": n, "title": title}, now)
        return n


def milestone_done(project_id: str, n: int, evidence: str, *, actor: str,
                   now: datetime | None = None, conn=None) -> dict:
    """Mark a milestone done. Evidence (sha, Drive id, URL or path) is required; the table
    CHECK refuses a done row without it too."""
    now, actor = _utc(now), _actor(actor)
    evidence = _text(evidence, "evidence", limit=MAX_TITLE)
    with _tx(conn) as c:
        _project(c, project_id, lock=True)
        got = c.execute("UPDATE milestones SET done_at = ?, evidence = ?"
                        " WHERE project_id = ? AND n = ? AND done_at IS NULL RETURNING title",
                        (now, evidence, project_id, n)).fetchone()
        if got is None:
            exists = c.execute("SELECT done_at FROM milestones WHERE project_id = ? AND n = ?",
                               (project_id, n)).fetchone()
            raise PortfolioError(f"{project_id} milestone {n} is already done" if exists
                                 else f"{project_id} has no milestone {n}")
        _event(c, project_id, "milestone", actor,
               {"op": "done", "n": n, "title": got["title"], "evidence": evidence}, now)
        return {"project": project_id, "n": n, "title": got["title"], "evidence": evidence}


def block(project_id: str, on: str, what: str, *, actor: str,
          now: datetime | None = None, conn=None, ref=None, until=None) -> dict:
    """Record what the project waits for and on whom. The wait clock keeps its start while
    the blocker stays on the same party."""
    now, actor = _utc(now), _actor(actor)
    if on not in BLOCKERS:
        raise PortfolioError(f"blocker 'on' must be one of {list(BLOCKERS)}")
    what = _text(what, "what")
    with _tx(conn) as c:
        row = _project(c, project_id, lock=True)
        since = row["blocker_since"] if row["blocker_on"] == on and row["blocker_since"] else now
        c.execute("UPDATE projects SET blocker_on = ?, blocker_what = ?, blocker_since = ?,"
                  " blocker_ref = ?, blocker_until = ? WHERE id = ?",
                  (on, what, since, ref, _utc(until) if until else None, project_id))
        _event(c, project_id, "blocker", actor,
               {"on": on, "what": what, "ref": ref, "until": iso(_utc(until)) if until else None}, now)
        return {"project": project_id, "on": on, "since": iso(_as_utc(since))}


def unblock(project_id: str, *, actor: str, note: str | None = None,
            now: datetime | None = None, conn=None) -> dict:
    now, actor = _utc(now), _actor(actor)
    with _tx(conn) as c:
        row = _project(c, project_id, lock=True)
        if row["blocker_on"] is None:
            raise PortfolioError(f"{project_id} has no blocker")
        c.execute("UPDATE projects SET blocker_on = NULL, blocker_what = NULL, blocker_since = NULL,"
                  " blocker_ref = NULL, blocker_until = NULL"
                  " WHERE id = ?", (project_id,))
        body = {"was_on": row["blocker_on"], "since": iso(_as_utc(row["blocker_since"]))
                if row["blocker_since"] else None}
        if note:
            body["note"] = _text(note, "note")
        _event(c, project_id, "unblocked", actor, body, now)
        return {"project": project_id, "was_on": row["blocker_on"]}


def decided(project_id: str, text: str, *, actor: str, now: datetime | None = None, conn=None) -> dict:
    """A decision taken for the CEO (what, in one line). Event only: no column holds it."""
    now, actor = _utc(now), _actor(actor)
    text = _text(text, "text")
    with _tx(conn) as c:
        _project(c, project_id)
        _event(c, project_id, "decided_for_ceo", actor, {"text": text}, now)
        return {"project": project_id, "text": text}


def close(project_id: str, outcome: str, learning: str, *, actor: str,
          now: datetime | None = None, conn=None) -> dict:
    """Close a project. A blocker no longer applies, so it is cleared."""
    now, actor = _utc(now), _actor(actor)
    outcome, learning = _text(outcome, "outcome"), _text(learning, "learning")
    with _tx(conn) as c:
        row = _project(c, project_id, lock=True)
        if row["stage"] in TERMINAL:
            raise PortfolioError(f"{project_id} is already {row['stage']}")
        c.execute("UPDATE projects SET stage = 'closed', closed_at = ?, outcome = ?,"
                  " blocker_on = NULL, blocker_what = NULL, blocker_since = NULL WHERE id = ?",
                  (now, outcome, project_id))
        _event(c, project_id, "closed", actor,
               {"from": row["stage"], "outcome": outcome, "learning": learning}, now)
        return dict(_project(c, project_id))


def go_add(words: str, source: str, action: str, *, actor: str, go_id: str | None = None,
           project_id: str | None = None, max_usd: float | None = None,
           given_at: datetime | None = None, expires_at: datetime | None = None,
           verify: Callable[[str], None] | None = None,
           now: datetime | None = None, conn=None) -> dict:
    """Record a CEO GO (his words verbatim, where he said it, what it allows, the cap).

    The table CHECK validates `source` as `run:Q-...`, `run:RUN-...` or `chat:<session>` and
    nothing more. `verify(source)` is the hook for the Run Inbox lookup the P3 plan asks of
    this layer: it raises to refuse. Not wired by default (no network here)."""
    now, actor = _utc(now), _actor(actor)
    words, action = _text(words, "words"), _text(action, "action")
    if not GO_SOURCE_RE.fullmatch(source or ""):
        raise PortfolioError("source must be run:Q-<id>, run:RUN-<id> or chat:<session>")
    if max_usd is not None and max_usd < 0:
        raise PortfolioError("max_usd must be >= 0")
    given_at = _utc(given_at) if given_at else now
    if expires_at is not None and _utc(expires_at) <= given_at:
        raise PortfolioError("expires_at must be after given_at")
    if verify is not None:
        verify(source)
    go_id = go_id or f"GO-{now.astimezone(BKK):%Y%m%d}-{secrets.token_hex(2)}"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,60}", go_id):
        raise PortfolioError(f"bad GO id {go_id!r}")
    with _tx(conn) as c:
        if project_id is not None:
            _project(c, project_id)
        got = c.execute(
            "INSERT INTO ceo_gos (id, words, source, project_id, action, max_usd, given_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO NOTHING RETURNING id",
            (go_id, words, source, project_id, action, max_usd, given_at,
             _utc(expires_at) if expires_at else None)).fetchone()
        if got is None:
            raise PortfolioError(f"GO {go_id} already exists")
        if project_id is not None:
            _event(c, project_id, "ceo_go", actor, {"op": "add", "go": go_id, "action": action,
                                                    "max_usd": max_usd, "source": source}, now)
        return {"go": go_id, "project": project_id, "action": action, "max_usd": max_usd}


def go_use(go_id: str, *, actor: str, used_by: str | None = None,
           now: datetime | None = None, conn=None) -> dict:
    """Spend a GO: one use, while it has not expired."""
    now, actor = _utc(now), _actor(actor)
    with _tx(conn) as c:
        got = c.execute("UPDATE ceo_gos SET used_by = ?, used_at = ? WHERE id = ? AND used_at IS NULL"
                        " AND (expires_at IS NULL OR expires_at > ?)"
                        " RETURNING project_id, action, max_usd",
                        (used_by or actor, now, go_id, now)).fetchone()
        if got is None:
            row = c.execute("SELECT used_at, expires_at FROM ceo_gos WHERE id = ?", (go_id,)).fetchone()
            raise PortfolioError(f"no such GO: {go_id}" if row is None else
                                 f"GO {go_id} is already used" if row["used_at"] else f"GO {go_id} has expired")
        if got["project_id"] is not None:
            _event(c, got["project_id"], "ceo_go", actor,
                   {"op": "use", "go": go_id, "action": got["action"]}, now)
        return {"go": go_id, "project": got["project_id"], "action": got["action"],
                "max_usd": float(got["max_usd"]) if got["max_usd"] is not None else None}


def lock_take(resource: str, until: datetime, *, holder: str, project_id: str | None = None,
              now: datetime | None = None, conn=None) -> dict:
    """Take a resource until `until`. Fails (LockHeld) when another holder has it and its
    until is still ahead; the same holder extends; a lock past its until is free."""
    now, holder = _utc(now), _actor(holder)
    until = _utc(until)
    if not RESOURCE_RE.fullmatch(resource or ""):
        raise PortfolioError(f"bad resource name {resource!r}")
    if until <= now:
        raise PortfolioError("until must be in the future")
    with _tx(conn) as c:
        if project_id is not None:
            _project(c, project_id)
        got = c.execute(
            "INSERT INTO resource_locks (resource, holder_session, project_id, since, until_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (resource) DO UPDATE SET"
            " holder_session = EXCLUDED.holder_session, project_id = EXCLUDED.project_id,"
            " since = CASE WHEN resource_locks.holder_session = EXCLUDED.holder_session"
            "              AND resource_locks.until_at > ? THEN resource_locks.since ELSE EXCLUDED.since END,"
            " until_at = EXCLUDED.until_at"
            " WHERE resource_locks.holder_session = EXCLUDED.holder_session OR resource_locks.until_at <= ?"
            " RETURNING resource", (resource, holder, project_id, now, until, now, now)).fetchone()
        if got is None:
            cur = c.execute("SELECT holder_session, until_at FROM resource_locks WHERE resource = ?",
                            (resource,)).fetchone()
            raise LockHeld(f"{resource} is held by {cur['holder_session']} until {iso(_as_utc(cur['until_at']))}")
        return {"resource": resource, "holder": holder, "project": project_id, "until": iso(until)}


def lock_release(resource: str, *, holder: str, force: bool = False, conn=None) -> bool:
    """Release a lock. Only its holder may, unless `force` (the COS or the CEO). False when the
    resource was not locked."""
    holder = _actor(holder)
    with _tx(conn) as c:
        cur = c.execute("SELECT holder_session FROM resource_locks WHERE resource = ? FOR UPDATE",
                        (resource,)).fetchone()
        if cur is None:
            return False
        if cur["holder_session"] != holder and not force:
            raise PortfolioError(f"{resource} is held by {cur['holder_session']}, not {holder}")
        c.execute("DELETE FROM resource_locks WHERE resource = ?", (resource,))
        return True


# ---------------------------------------------------------------------------
# STATUS.md import (P3-G helper)
# ---------------------------------------------------------------------------

def _cells(line: str) -> list[str]:
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", body)]


_EMPHASIS_RE = re.compile(r"([*_]{1,3})(.+?)\1(.*)", re.S)
_STATE_WORD_RE = re.compile(r"(done|landed)(?![a-z])(.*)", re.I | re.S)
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])\.?")
_ZONE = r"(?:th|ict|bkk|utc|gmt|cest|cet|z|[+-]\d{2}:?\d{2})(?![a-z])"
_CLOCK = rf"\d{{1,2}}[:.]\d{{2}}(?::\d{{2}})?(?:\s*[ap]m)?(?:\s*{_ZONE})?"
_STAMP = (rf"(?:\d{{4}}-\d{{2}}-\d{{2}}(?:[t ]\d{{1,2}}:\d{{2}}(?::\d{{2}})?(?:\s*{_ZONE})?)?"
          rf"|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?|\d{{1,2}}\s+{_MONTH}(?:\s+\d{{4}})?"
          rf"|{_MONTH}\s+\d{{1,2}}(?:,?\s+\d{{4}})?|{_CLOCK})")
_AFTER_DONE_RE = re.compile(rf"(?:[\s,;:.()@~–—-]*(?:(?:at|on)\s+)?{_STAMP})*[\s.;,)]*", re.I)


def _plain_state(state: str) -> str:
    """A State cell without the Markdown emphasis around it: `**done** 10:04 TH`, `*done*`,
    `__done__`. Only a balanced pair is removed, so `**done` and `done*` stay as they are."""
    s = state.strip()
    for _ in range(3):
        m = _EMPHASIS_RE.fullmatch(s)
        if m is None:
            break
        s = (m.group(2) + m.group(3)).strip()
    return s


def state_is_done(state: str) -> bool:
    """Does a State cell say the milestone is finished? The word is `landed` or `done`, in any
    case and with or without emphasis. After `landed` a note may follow (`landed; install waits
    on the CEO`), as it always could. After `done` only a time or a date may follow (`done 10:04
    TH`, `done 2026-10-14`, `done 14 Oct`), so `done?`, `done, but ...` and `done in a branch`
    are not done; `not done`, `undone` and `planned` do not start with the word. Whether the
    row also has evidence is the caller's rule."""
    m = _STATE_WORD_RE.fullmatch(_plain_state(state))
    if m is None:
        return False
    if m.group(1).casefold() == "landed":
        return not m.group(2).lstrip().startswith("?")
    return _AFTER_DONE_RE.fullmatch(m.group(2)) is not None


def parse_status_milestones(text: str) -> list[dict]:
    """The milestone table(s) of a PH STATUS.md: a header row with Milestone, State and
    Evidence columns. A row counts as done when its State says so (state_is_done) and its
    Evidence is not empty. Returns [{code, title, state, evidence, state_done, done}] in file
    order; `state_done` is the State alone, so a row with `state_done and not done` is one
    that says done and shows no evidence."""
    rows: list[dict] = []
    cols: dict[str, int] | None = None
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            cols = None
            continue
        cells = _cells(line)
        low = [c.casefold() for c in cells]
        if cols is None:
            if "milestone" in low and "evidence" in low and "state" in low:
                cols = {"code": 0, "title": low.index("milestone"), "state": low.index("state"),
                        "evidence": low.index("evidence")}
            continue
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if len(cells) <= max(cols.values()) or not cells[cols["title"]]:
            continue
        code, title = cells[cols["code"]], cells[cols["title"]]
        state, evidence = cells[cols["state"]], cells[cols["evidence"]]
        evidence = "" if evidence in ("-", "—", "–") else evidence
        full = f"{code} {title}".strip() if code and code != "#" else title
        state_done = state_is_done(state)
        rows.append({"code": code, "title": full if len(full) <= MAX_TITLE else full[:MAX_TITLE - 1] + "…",
                     "state": state, "evidence": evidence[:MAX_TITLE],
                     "state_done": state_done, "done": state_done and bool(evidence)})
    return rows


def import_milestones(project_id: str, rows: list[dict], *, actor: str, source: str,
                      now: datetime | None = None, conn=None) -> dict:
    """Write parsed STATUS.md rows as the project's milestones, once: refused when the project
    already has any. Done rows are marked done at `now` (the file has no date)."""
    now, actor = _utc(now), _actor(actor)
    if not rows:
        raise PortfolioError("no milestone rows to import")
    with _tx(conn) as c:
        _project(c, project_id, lock=True)
        have = c.execute("SELECT count(*) FROM milestones WHERE project_id = ?", (project_id,)).fetchone()[0]
        if have:
            raise PortfolioError(f"{project_id} already has {have} milestones; the import runs once "
                                 "(--reimport marks the ones the file now shows as done)")
        for n, r in enumerate(rows, 1):
            c.execute("INSERT INTO milestones (project_id, n, title, done_at, evidence) VALUES (?, ?, ?, ?, ?)",
                      (project_id, n, r["title"], now if r["done"] else None, r["evidence"] if r["done"] else None))
        done = sum(1 for r in rows if r["done"])
        _event(c, project_id, "milestone", actor,
               {"op": "import", "source": source, "total": len(rows), "done": done}, now)
        return {"project": project_id, "total": len(rows), "done": done}


def reimport_milestones(project_id: str, rows: list[dict], *, actor: str, source: str,
                        dry_run: bool = False, now: datetime | None = None, conn=None) -> dict:
    """Catch a project that was imported earlier up with its STATUS.md. A milestone that is open
    in the hub and done in the file (with evidence) is marked done at `now` with the file's
    evidence. Nothing else changes: a done milestone is never reopened or given other evidence,
    no row is added (so no duplicate), and a file row whose title is not in the hub exactly once
    (and in the file exactly once) is reported under `unmatched`, not guessed. Milestones are
    matched by title because that is what import_milestones stored. `dry_run` writes nothing.
    Returns {project, total, done_in_file, marked: [{n, title, evidence}], already_done,
    unmatched: [title], dry_run}. One `milestone` event (op reimport) when anything was marked."""
    now, actor = _utc(now), _actor(actor)
    if not rows:
        raise PortfolioError("no milestone rows to import")
    in_file: dict[str, int] = {}
    for r in rows:
        in_file[r["title"]] = in_file.get(r["title"], 0) + 1
    with _tx(conn) as c:
        _project(c, project_id, lock=True)
        have: dict[str, list] = {}
        for m in c.execute("SELECT n, title, done_at FROM milestones WHERE project_id = ? ORDER BY n",
                           (project_id,)).fetchall():
            have.setdefault(m["title"], []).append(m)
        if not have:
            raise PortfolioError(f"{project_id} has no milestones; use the import (without --reimport)")
        marked: list[dict] = []
        already, unmatched = 0, []
        for r in rows:
            if not r["done"]:
                continue
            hit = have.get(r["title"], [])
            if len(hit) != 1 or in_file[r["title"]] != 1:
                unmatched.append(r["title"])
            elif hit[0]["done_at"] is not None:
                already += 1
            elif dry_run or c.execute("UPDATE milestones SET done_at = ?, evidence = ?"
                                      " WHERE project_id = ? AND n = ? AND done_at IS NULL RETURNING n",
                                      (now, r["evidence"], project_id, hit[0]["n"])).fetchone():
                marked.append({"n": hit[0]["n"], "title": r["title"], "evidence": r["evidence"]})
        if marked and not dry_run:
            _event(c, project_id, "milestone", actor,
                   {"op": "reimport", "source": source, "marked": [m["n"] for m in marked]}, now)
        return {"project": project_id, "total": len(rows), "done_in_file": sum(1 for r in rows if r["done"]),
                "marked": marked, "already_done": already, "unmatched": unmatched, "dry_run": dry_run}


# ---------------------------------------------------------------------------
# reads
# ---------------------------------------------------------------------------

def _jsonable(v):
    if isinstance(v, datetime):
        return iso(v)
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def get_project(project_id: str, *, conn=None) -> dict:
    with _tx(conn) as c:
        return dict(_project(c, project_id))


def go_project(go_id: str, *, conn=None) -> str | None:
    """The project a GO names (None for a GO without one); PortfolioError for an unknown GO."""
    with _tx(conn) as c:
        row = c.execute("SELECT project_id FROM ceo_gos WHERE id = ?", (go_id,)).fetchone()
        if row is None:
            raise PortfolioError(f"no such GO: {go_id}")
        return row["project_id"]


def _shown_due(project_due, open_dues):
    """The date a finite project shows: the earlier of its own due and its latest open
    milestone's due, or whichever of the two exists. An import can leave the project date later
    than the plan it now has; the plan's last date is the one to look at."""
    return min((d for d in (project_due, max(open_dues, default=None)) if d), default=None)


def show(project_id: str | None = None, *, now: datetime | None = None, conn=None) -> dict:
    """One project in full (row, milestones, last events, locks, GOs), or every project in brief."""
    now = _utc(now)
    with _tx(conn) as c:
        if project_id is None:
            tot = {r["project_id"]: (r["done"], r["total"]) for r in c.execute(
                "SELECT project_id, count(done_at) AS done, count(*) AS total FROM milestones"
                " GROUP BY project_id").fetchall()}
            out = []
            for r in c.execute("SELECT id, name, lane, stage, tier, blocker_on, blocker_since, last_active"
                               " FROM projects ORDER BY lane, id").fetchall():
                d, t = tot.get(r["id"], (0, 0))
                out.append(_jsonable({**dict(r), "pct": pct(d, t), "milestones": {"done": d, "total": t}}))
            return {"projects": out}
        proj = dict(_project(c, project_id))
        ms = [dict(r) for r in c.execute("SELECT n, title, done_at, evidence, due_at, order_id FROM milestones"
                                         " WHERE project_id = ? ORDER BY n", (project_id,)).fetchall()]
        proj["due_at"] = _shown_due(_as_utc(proj["due_at"]),
                                    [_as_utc(m["due_at"]) for m in ms if not m["done_at"] and m["due_at"]])
        last = _as_utc(proj["last_beat_at"])
        proj["next_beat_due"] = last + timedelta(hours=proj["cadence_h"]) if last and proj["cadence_h"] else None
        ev = [dict(r) for r in c.execute("SELECT at, kind, actor, body FROM project_events"
                                         " WHERE project_id = ? ORDER BY at DESC, id DESC LIMIT 20",
                                         (project_id,)).fetchall()]
        locks = [dict(r) for r in c.execute("SELECT resource, holder_session, since, until_at FROM"
                                            " resource_locks WHERE project_id = ? ORDER BY resource",
                                            (project_id,)).fetchall()]
        gos = [dict(r) for r in c.execute("SELECT id, action, max_usd, given_at, expires_at, used_by, used_at"
                                          " FROM ceo_gos WHERE project_id = ? ORDER BY given_at",
                                          (project_id,)).fetchall()]
        done = sum(1 for m in ms if m["done_at"])
        return _jsonable({"project": proj, "pct": pct(done, len(ms)),
                          "milestones": ms, "events": ev, "locks": locks, "gos": gos})


def _midnight_bkk(now: datetime) -> datetime:
    local = now.astimezone(BKK)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def _active_seconds(stamps: list[datetime]) -> int:
    """Seconds of activity in a sorted timestamp list: the gaps of at most WORKING_S between
    neighbours. A stamp with no neighbour inside that window adds nothing."""
    gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
    return int(sum(g for g in gaps if g <= WORKING_S))


def _chain_start(stamps: list[datetime]) -> datetime | None:
    """Where the run of stamps ending at the newest one began (gaps of at most WORKING_S)."""
    if not stamps:
        return None
    start = stamps[-1]
    for a in reversed(stamps[:-1]):
        if start - a > timedelta(seconds=WORKING_S):
            break
        start = a
    return start


def _monitor_all(now: datetime, conn=None) -> list[dict]:
    """Every monitored project as a P3-E row, in monitor order, before the row cap. The rules
    are in monitor_rows."""
    midnight = _midnight_bkk(now)
    with _tx(conn) as c:
        projects = c.execute(
            "SELECT id, name, lane, stage, tier, ph_session, blocker_on, blocker_since, last_active, opened_at"
            " FROM projects WHERE stage IN ('active', 'review', 'parked')").fetchall()
        ms = {r["project_id"]: (r["done"], r["total"]) for r in c.execute(
            "SELECT project_id, count(done_at) AS done, count(*) AS total FROM milestones"
            " GROUP BY project_id").fetchall()}
        beats: dict[str, list[datetime]] = {}
        for r in c.execute("SELECT project_id, at FROM session_heartbeats"
                           " WHERE project_id IS NOT NULL").fetchall():
            beats.setdefault(r["project_id"], []).append(_as_utc(r["at"]))
        today: dict[str, list[datetime]] = {}
        for r in c.execute("SELECT project_id, at FROM project_events WHERE at >= ? AND at <= ?",
                           (midnight, now)).fetchall():
            today.setdefault(r["project_id"], []).append(_as_utc(r["at"]))
        last_event = {r["project_id"]: _as_utc(r["at"]) for r in c.execute(
            "SELECT project_id, max(at) AS at FROM project_events GROUP BY project_id").fetchall()}
        parked_at = {r["project_id"]: _as_utc(r["at"]) for r in c.execute(
            "SELECT DISTINCT ON (project_id) project_id, at FROM project_events"
            " WHERE kind = 'stage' AND body->>'to' = 'parked' ORDER BY project_id, at DESC").fetchall()}
        running = c.execute(
            "SELECT project, owner_role, owner_cto, COALESCE(spawned_at, updated_at, created_at) AS since,"
            " updated_at FROM tasks WHERE status = 'in_progress'").fetchall()
    fresh = now - timedelta(seconds=GENERATING_MAX_AGE_S)
    tasks = [(r["project"], r["owner_role"], r["owner_cto"], _as_utc(r["since"]))
             for r in running if (_as_utc(r["updated_at"]) or fresh) >= fresh]

    rows = []
    for p in projects:
        pid = p["id"]
        done, total = ms.get(pid, (0, 0))
        hb = [t for t in beats.get(pid, []) if t <= now]
        hb_last = max(hb) if hb else None
        stamps = sorted([t for t in hb if t >= midnight] + today.get(pid, []))
        seen = [t for t in (_as_utc(p["last_active"]), hb_last, last_event.get(pid)) if t and t <= now]
        last_active = max(seen) if seen else (_as_utc(p["opened_at"]) or now)
        on = p["blocker_on"]
        since_blocker = _as_utc(p["blocker_since"]) or last_active
        starts = [s or last_active for (proj, role, owner, s) in tasks
                  if proj == pid or (role == "project_head" and p["ph_session"] and owner == p["ph_session"])]
        if p["stage"] == "parked":
            state, since = "parked", parked_at.get(pid) or last_active
        elif on == "ceo":
            state, since = "waiting_ceo", since_blocker
        elif on:
            state, since = "waiting", since_blocker
        elif starts:
            state, since = "generating", min(starts)
        elif hb_last and (now - hb_last).total_seconds() <= WORKING_S:
            state, since = "working", _chain_start(stamps) or hb_last
        elif hb_last and (now - hb_last).total_seconds() <= IDLE_S:
            state, since = "idle", hb_last
        else:
            state, since = "stalled", hb_last or last_active
        rows.append({
            "id": pid, "name": p["name"], "lane": p["lane"],
            "pct": pct(done, total), "milestones": {"done": done, "total": total},
            "state": state, "state_since": iso(min(since, now)), "last_active": iso(last_active),
            "active_today_s": _active_seconds(stamps),
            "blocker": {"on": on, "since": iso(since_blocker)} if on else None,
            "parked": p["stage"] == "parked",
            "_sort": last_active,
        })
    rows.sort(key=lambda r: (r["parked"], -r["_sort"].timestamp(), r["id"]))
    for r in rows:
        del r["_sort"]
    return rows


def monitor_rows(now: datetime | None = None, *, conn=None) -> list[dict]:
    """The P3-E v1 `projects` list: projects in stage active, review or parked, at most MAX_ROWS.

    State, first match wins: parked (stage) > waiting_ceo (blocker on ceo) > waiting (any other
    blocker) > generating (a worker task of the project is in_progress and was touched in the last
    24 h) > working (a session heartbeat within 5 min) > idle (within 24 h) > stalled.

    "A worker task of the project": status in_progress, and either owner_role project_head with
    owner_cto equal to the project's ph_session, or tasks.project equal to the project id.

    state_since: parked, the stage event that parked it; waiting, the blocker's since; generating,
    the oldest running task's start; working, where the current run of activity (gaps of at most
    5 min) began; idle and stalled, the project's last heartbeat (its last sign of life).
    last_active: the newest of projects.last_active, a session heartbeat and a project event.
    active_today_s: from 00:00 Asia/Bangkok, the gaps of at most 5 min between a project's
    heartbeats and events. The blocker's text is never read here, only who it waits on and since
    when. Order: non-parked by last_active desc, then parked."""
    return _monitor_all(_utc(now), conn)[:MAX_ROWS]


def _pm_block(now: datetime, *, conn=None) -> dict:
    """Optional Project Manager (`pm_tasks`) block for monitor_payload (Q-20261226-1700-e065).

    Returns disabled empty payload cleanly if `pm_tasks` DDL has not been applied yet,
    using a SAVEPOINT on PostgreSQL so callers' open transactions are never aborted.
    """
    empty = {
        "enabled": False,
        "summary": {"active": 0, "not_started": 0, "waiting_ceo": 0, "blocked": 0, "done_7d": 0},
        "tasks": [],
    }
    def _is_pg(c) -> bool:
        mod = type(c).__module__
        return "psycopg" in mod or "db_pg" in mod

    try:
        with _tx(conn) as c:
            use_sp = conn is not None and _is_pg(c)
            if use_sp:
                c.execute("SAVEPOINT pm_tasks_probe")
            try:
                rows = c.execute(
                    "SELECT pm_id, lane, owner_session, title, state, tags, priority_rank, "
                    "priority_score, due_at, order_example, done_example, source_ref, pct, "
                    "nudge_count, last_progress_at, updated_at "
                    "FROM pm_tasks ORDER BY priority_score DESC, due_at ASC, created_at ASC"
                ).fetchall()
                if use_sp:
                    c.execute("RELEASE SAVEPOINT pm_tasks_probe")
            except Exception as exc:
                if use_sp:
                    try:
                        c.execute("ROLLBACK TO SAVEPOINT pm_tasks_probe")
                        c.execute("RELEASE SAVEPOINT pm_tasks_probe")
                    except Exception:
                        pass
                msg = str(exc).lower()
                if (
                    type(exc).__name__ in ("UndefinedTable", "OperationalError", "ProgrammingError")
                    or "no such table" in msg
                    or "pm_tasks" in msg
                ):
                    return empty
                raise
    except Exception as exc:
        msg = str(exc).lower()
        if (
            type(exc).__name__ in ("UndefinedTable", "OperationalError", "ProgrammingError")
            or "no such table" in msg
            or "pm_tasks" in msg
        ):
            return empty
        raise

    cutoff = now - timedelta(days=7)
    tasks_out = []
    summary = {"active": 0, "not_started": 0, "waiting_ceo": 0, "blocked": 0, "done_7d": 0}
    for raw in rows:
        r = dict(raw) if isinstance(raw, dict) or hasattr(raw, "keys") else {}
        if not r:
            continue
        state = str(r.get("state") or "")
        upd = _as_utc(r.get("updated_at"))
        if state == "in_progress":
            summary["active"] += 1
        elif state == "not_started":
            summary["not_started"] += 1
        elif state == "waiting_ceo":
            summary["waiting_ceo"] += 1
        elif state in ("blocked", "stale_escalated"):
            summary["blocked"] += 1
        elif state == "done" and upd is not None and upd >= cutoff:
            summary["done_7d"] += 1
        tags_raw = r.get("tags")
        if isinstance(tags_raw, str):
            try:
                parsed = json.loads(tags_raw)
                tags = [str(t) for t in parsed] if isinstance(parsed, list) else []
            except ValueError:
                tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
        elif isinstance(tags_raw, (list, tuple)):
            tags = [str(t) for t in tags_raw]
        else:
            tags = []
        tasks_out.append({
            "pm_id": str(r["pm_id"]),
            "lane": str(r["lane"]),
            "owner_session": str(r["owner_session"]),
            "title": _cut(str(r["title"] or ""), 60),
            "state": state,
            "tags": tags,
            "priority_rank": str(r.get("priority_rank") or "P3"),
            "priority_score": int(r.get("priority_score") or 0),
            "due_at": _stamp(r.get("due_at")),
            "order_example": _cut(str(r.get("order_example") or ""), 120),
            "done_example": _cut(str(r.get("done_example") or ""), 140),
            "source_ref": str(r.get("source_ref") or ""),
            "pct": int(r.get("pct") or 0),
            "nudge_count": int(r.get("nudge_count") or 0),
            "updated_at": _stamp(upd),
        })
    return {"enabled": True, "summary": summary, "tasks": tasks_out[:40]}


HOST_STALE_S = 600                           # host reading older than 10 min is marked stale
HOST_FUTURE_SKEW_S = 300                     # future-dated host reading beyond 5 min is marked stale
HOST_TOP3_WINDOW_S = 24 * 3600               # job_resource_samples lookback window for per-host top3
HOST_STRIP_ORDER = ("contabo", "winbox", "mac")
HOST_OFFLINE_STATUSES = ("offline", "unreachable", "left", "dead")


def _finite_nonneg(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num >= 0.0 else None


def _is_pg_conn(c) -> bool:
    mod = type(c).__module__
    return "psycopg" in mod or "db_pg" in mod


def _host_missing_table_error(exc: Exception) -> bool:
    """True ONLY when the error means a table/relation does not exist (never permission/connection)."""
    if type(exc).__name__ == "UndefinedTable":
        return True
    if getattr(exc, "sqlstate", None) == "42P01":
        return True
    msg = str(exc).lower()
    if "no such table:" in msg:
        return True
    return "relation " in msg and "does not exist" in msg


def _safe_host_query(conn, savepoint: str, sql: str, params=()) -> list[dict]:
    try:
        with _tx(conn) as c:
            use_sp = conn is not None and _is_pg_conn(c)
            if use_sp:
                c.execute(f"SAVEPOINT {savepoint}")
            try:
                rows = c.execute(sql, params).fetchall()
                if use_sp:
                    c.execute(f"RELEASE SAVEPOINT {savepoint}")
            except Exception as exc:
                if use_sp:
                    try:
                        c.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                        c.execute(f"RELEASE SAVEPOINT {savepoint}")
                    except Exception:
                        pass
                if _host_missing_table_error(exc):
                    return []
                raise
    except Exception as exc:
        if _host_missing_table_error(exc):
            return []
        raise
    out: list[dict] = []
    for raw in rows:
        if isinstance(raw, dict) or hasattr(raw, "keys"):
            out.append(dict(raw))
    return out


def _host_highest_fill_pct(row: dict, load_per_core: float | None,
                           free_ram_gb: float | None, free_disk_gb: float | None) -> float | None:
    """Highest used % using tools.host_fill.sensors(); None unless RAM, CPU and disk are ALL known."""
    from tools import host_fill

    cfg = row.get("config_json")
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg)
        except ValueError:
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}

    def _opt(key: str) -> float | None:
        return _finite_nonneg(row.get(key)) if row.get(key) is not None else _finite_nonneg(cfg.get(key))

    facts = {
        "ram_free_gb": free_ram_gb,
        "ram_total_gb": _opt("ram_total_gb"),
        "free_gb": free_disk_gb,
        "disk_total_gb": _opt("disk_total_gb"),
        "cpu_pct": _opt("cpu_pct"),
        "load_per_core": load_per_core,
    }
    values = host_fill.sensors(facts)
    if set(values) != {"ram", "cpu", "disk"}:
        return None
    return min(999.0, round(max(values.values()), 1))


def _host_strip_block(now: datetime, *, conn=None) -> dict:
    """Hub-only host strip + per-host top 3 projects (Phase 3 host allocator).

    Reads only `hosts` and `job_resource_samples` already stored in the hub.
    Never triggers a mesh probe, never calls an AI model, never reads customer data.
    Hosts with status `left` are excluded. Readings older than HOST_STALE_S (600 s)
    or future-skewed beyond HOST_FUTURE_SKEW_S are marked `stale: True`.
    `highest_fill_pct` is `None` unless RAM, CPU and disk used % are all known.
    """
    host_rows = _safe_host_query(conn, "host_strip_hosts_probe", "SELECT * FROM hosts ORDER BY host")
    by_host: dict[str, dict] = {}
    for r in host_rows:
        status = str(r.get("status") or "").strip().lower()
        if status == "left":
            continue
        name = _wire_host(str(r.get("host") or "").strip().lower())
        if name is not None:
            by_host[name] = r

    since = now - timedelta(seconds=HOST_TOP3_WINDOW_S)
    sample_rows = _safe_host_query(
        conn,
        "host_strip_samples_probe",
        "SELECT host, project, MAX(peak_ram_gb) AS ram_gb "
        "FROM job_resource_samples "
        "WHERE peak_ram_gb IS NOT NULL AND TRIM(project) <> '' AND sampled_at >= ? "
        "GROUP BY host, project",
        (since.isoformat(timespec="seconds"),),
    )
    top_buckets: dict[str, list[dict]] = {}
    for r in sample_rows:
        hname = _wire_host(str(r.get("host") or "").strip().lower())
        ram = _finite_nonneg(r.get("ram_gb"))
        pname = _v4_text(str(r.get("project") or "").strip(), 40).strip()
        if hname is None or ram is None or not pname:
            continue
        top_buckets.setdefault(hname, []).append({"project_name": pname, "ram_gb": round(ram, 2)})

    ordered = list(HOST_STRIP_ORDER) + sorted(n for n in by_host if n not in HOST_STRIP_ORDER)
    hosts_out: list[dict] = []
    for name in ordered[:5]:
        r = by_host.get(name)
        top3 = sorted(
            top_buckets.get(name, []),
            key=lambda item: (-item["ram_gb"], item["project_name"]),
        )[:3]
        if r is None:
            hosts_out.append({
                "name": name,
                "online": False,
                "stale": True,
                "age_s": None,
                "load_per_core": None,
                "free_ram_gb": None,
                "free_disk_gb": None,
                "highest_fill_pct": None,
                "top3": top3,
            })
            continue
        probed = _as_utc(r.get("probed_at"))
        if probed is None:
            age_s, stale = None, True
        else:
            delta = (now - probed).total_seconds()
            if delta < -HOST_FUTURE_SKEW_S:
                age_s, stale = None, True
            else:
                age_s = max(0, int(delta))
                stale = delta > HOST_STALE_S
        status = str(r.get("status") or "").strip().lower()
        online = (status not in HOST_OFFLINE_STATUSES) if status else (probed is not None)
        lpc = _finite_nonneg(r.get("load_per_core"))
        ram_free = _finite_nonneg(r.get("ram_free_gb"))
        disk_free = _finite_nonneg(r.get("free_gb") if r.get("free_gb") is not None else r.get("disk_free_gb"))
        highest = _host_highest_fill_pct(r, lpc, ram_free, disk_free)
        hosts_out.append({
            "name": name,
            "online": bool(online),
            "stale": bool(stale),
            "age_s": age_s,
            "load_per_core": round(lpc, 2) if lpc is not None else None,
            "free_ram_gb": round(ram_free, 1) if ram_free is not None else None,
            "free_disk_gb": round(disk_free, 1) if disk_free is not None else None,
            "highest_fill_pct": highest,
            "top3": top3,
        })
    return {"stale_after_s": HOST_STALE_S, "hosts": hosts_out}


def monitor_payload(
    now: datetime | None = None,
    *,
    conn=None,
    version=1,
    attention_cap=10,
    include_pm: bool = False,
    include_hosts: bool = False,
) -> dict:
    """The whole P3-E v1 response body. `counts` are before the row cap.

    Pass `include_pm=True` to attach the backward-compatible `"pm"` block from `pm_tasks`
    (Q-20261226-1700-e065); pass `include_hosts=True` to attach `"host_strip"` from hub
    `hosts` + `job_resource_samples` (no live probe, no AI call). Both default to `False`
    so v1-v4 exact-key wire contracts stay unchanged.
    """
    now = _utc(now)
    if version in (2, 3, 4):
        payload = _monitor_v2(now, conn=conn, attention_cap=attention_cap, version=version)
        if include_pm:
            payload["pm"] = _pm_block(now, conn=conn)
        if include_hosts:
            payload["host_strip"] = _host_strip_block(now, conn=conn)
        return payload
    if version != 1:
        raise PortfolioError("monitor version must be 1, 2 or 3, or 4")
    rows = _monitor_all(now, conn)
    counts = {"in_progress": sum(1 for r in rows if not r["parked"]),
              "parked": sum(1 for r in rows if r["parked"])}
    payload = {"v": 1, "generated_at": iso(now), "counts": counts, "projects": rows[:MAX_ROWS]}
    if include_pm:
        payload["pm"] = _pm_block(now, conn=conn)
    if include_hosts:
        payload["host_strip"] = _host_strip_block(now, conn=conn)
    return payload


def _schedule(kind, due_at, due_set_by, cadence_h):
    if kind not in ("finite", "loop"):
        raise PortfolioError("kind must be finite or loop")
    if due_set_by not in (None, "ceo", "clevel", "ph"):
        raise PortfolioError("due_set_by must be ceo, clevel or ph")
    if due_at is not None:
        _utc(due_at)
    if cadence_h is not None and (type(cadence_h) is not int or cadence_h <= 0):
        raise PortfolioError("cadence must be a positive number of hours")


def task_project_id(task):
    """Explicit first-block registry id, then PH session; never prevent task creation."""
    try:
        header = re.split(r"\r?\n\s*\r?\n", task.get("description") or "", maxsplit=1)[0]
        match = re.search(r"(?m)^\s*project:\s*([a-z0-9][a-z0-9-]{0,62})\s*$", header)
        if match:
            return match[1]
        owner = _bare_session(task.get("owner_cto"))
        if owner:
            with _tx() as c:
                row = c.execute("SELECT id FROM projects WHERE ph_session = ? ORDER BY id LIMIT 1",
                                (owner,)).fetchone()
                return row["id"] if row else None
    except Exception:
        pass
    return None


def set_plan(project_id, *, next_step, next_owner, actor, now=None, conn=None):
    now, actor = _utc(now), _actor(actor)
    step, owner = _text(next_step, "next step"), _text(next_owner, "next owner", limit=120)
    with _tx(conn) as c:
        _project(c, project_id, lock=True)
        c.execute("UPDATE projects SET next_step = ?, next_owner = ? WHERE id = ?", (step, owner, project_id))
        _event(c, project_id, "plan", actor, {"next": step, "owner": owner}, now)
        return dict(_project(c, project_id))


def replan(project_id, n, new_due, *, actor, actor_role, why, now=None, conn=None):
    from lib.config import is_c_level
    now, actor, new_due = _utc(now), _actor(actor), _utc(new_due)
    why = _text(why, "why")
    if n < 0:
        raise PortfolioError("milestone number must be >= 0")
    with _tx(conn) as c:
        project = dict(_project(c, project_id, lock=True))
        target = project if n == 0 else c.execute(
            "SELECT * FROM milestones WHERE project_id = ? AND n = ?", (project_id, n)).fetchone()
        if target is None:
            raise PortfolioError(f"no milestone {n}")
        old = _as_utc(target["due_at"])
        if actor_role == "project_head":
            if project["due_set_by"] == "ceo":
                raise PermissionError("a Project Head cannot move a CEO-set date")
            # No date yet: setting the first one is not a move, so the 2-day limit has nothing to measure.
            if old is not None and abs(new_due - old) > timedelta(days=2):
                raise PermissionError("a Project Head may move a date by at most 2 days")
        elif actor_role != "ceo" and not is_c_level(actor_role):
            raise PermissionError("only a Project Head or C-level may replan")
        # "moved from" is the project's own first CEO date; a milestone move never writes it.
        if n == 0 and project["due_set_by"] == "ceo" and old and old != new_due:
            c.execute("UPDATE projects SET due_first_at = COALESCE(due_first_at, ?) WHERE id = ?",
                      (old, project_id))
        if n == 0:
            # The first project date records who set it, unless the row already says.
            set_by = {"ceo": "ceo", "project_head": "ph"}.get(actor_role, "clevel") if old is None else None
            c.execute("UPDATE projects SET due_at = ?, due_set_by = COALESCE(due_set_by, ?) WHERE id = ?",
                      (new_due, set_by, project_id))
        else:
            c.execute("UPDATE milestones SET due_at = ? WHERE project_id = ? AND n = ?",
                      (new_due, project_id, n))
        body = {"n": n, "from": iso(old) if old else None, "to": iso(new_due), "why": why}
        _event(c, project_id, "replan", actor, body, now)
        if actor_role != "project_head":
            _event(c, project_id, "decided_for_ceo", actor, {"text": why}, now)
        return body


def beat(project_id, evidence, *, actor, now=None, conn=None):
    now, actor = _utc(now), _actor(actor)
    evidence = _text(evidence, "evidence")
    with _tx(conn) as c:
        row = _project(c, project_id, lock=True)
        if row["kind"] != "loop":
            raise PortfolioError("beat requires a loop project")
        c.execute("UPDATE projects SET beat_n = beat_n + 1, last_beat_at = ? WHERE id = ?", (now, project_id))
        _event(c, project_id, "beat", actor, {"evidence": evidence}, now)
        result = dict(_project(c, project_id))
        result["next_beat_due"] = now + timedelta(hours=row["cadence_h"]) if row["cadence_h"] else None
        return _jsonable(result)


def _order(c, order_id, *, lock=False):
    row = c.execute("SELECT * FROM orders WHERE id = ?" + (" FOR UPDATE" if lock else ""), (order_id,)).fetchone()
    if row is None:
        raise PortfolioError(f"no such order: {order_id}")
    return dict(row)


def ceo_order_hub_id(n: int) -> str:
    """The hub order id for row n of the relay's SQLite ceo_orders ledger: a link with no DDL."""
    return f"CO-{int(n)}"


def order_take(words, channel, *, actor, project_id=None, due_at=None, due_set_by=None, now=None, conn=None,
               order_id=None):
    now, actor = _utc(now), _actor(actor)
    words, channel = _text(words, "words"), _text(channel, "channel", limit=120)
    if not re.fullmatch(r"(?:sompong:\d+|coo:[0-9]{1,6}|chat:[a-z_]+-[A-Za-z0-9-]+)", channel):
        raise PortfolioError("channel must be sompong:<n>, coo:<n> or chat:<role>-<session>")
    _schedule("finite", due_at, due_set_by, None)
    with _tx(conn) as c:
        if project_id:
            _project(c, project_id, lock=True)
        if order_id:
            oid = order_id
        else:
            prefix = "O-" + now.astimezone(BKK).strftime("%Y%m%d-%H%M-")
            oid = None
            for _ in range(20):
                cand = prefix + secrets.token_hex(2)
                if c.execute("SELECT 1 FROM orders WHERE id = ?", (cand,)).fetchone() is None:
                    oid = cand
                    break
            if oid is None:
                raise PortfolioError("could not allocate unique order id after 20 tries")
        c.execute("INSERT INTO orders (id, words, channel, taken_by, taken_at, project_id, due_at, due_set_by)"
                  " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (oid, words, channel, actor, now, project_id, due_at, due_set_by))
        if project_id:
            _event(c, project_id, "order", actor, {"op": "take", "id": oid}, now)
    return oid


def order_link(order_id, project_id, *, actor, due_at=None, now=None, conn=None):
    now, actor = _utc(now), _actor(actor)
    with _tx(conn) as c:
        _project(c, project_id, lock=True)
        order = _order(c, order_id, lock=True)
        if order["closed_at"]:
            raise PortfolioError("cannot link a closed order")
        if order["project_id"] and order["project_id"] != project_id:
            raise PortfolioError("order is already linked to another project")
        c.execute("UPDATE orders SET project_id = ?, due_at = COALESCE(?, due_at) WHERE id = ?",
                  (project_id, _utc(due_at) if due_at else None, order_id))
        _event(c, project_id, "order", actor, {"op": "link", "id": order_id}, now)
        return _order(c, order_id)


def order_close(order_id, outcome, *, actor, now=None, conn=None):
    now, actor, outcome = _utc(now), _actor(actor), _text(outcome, "outcome")
    with _tx(conn) as c:
        order = _order(c, order_id, lock=True)
        if order["closed_at"]:
            raise PortfolioError("order is already closed")
        c.execute("UPDATE orders SET closed_at = ?, outcome = ? WHERE id = ?", (now, outcome, order_id))
        if order["project_id"]:
            _event(c, order["project_id"], "order", actor, {"op": "close", "id": order_id, "outcome": outcome}, now)
        return _order(c, order_id)


def _order_progress(order, c, now):
    if not order.get("project_id"):
        return ("done" if order.get("closed_at") else "taken"), None
    project = dict(_project(c, order["project_id"]))
    linked = [dict(r) for r in c.execute("SELECT * FROM milestones WHERE order_id = ?", (order["id"],)).fetchall()]
    ms = linked or [dict(r) for r in c.execute("SELECT * FROM milestones WHERE project_id = ?", (project["id"],)).fetchall()]
    done = sum(bool(m["done_at"] and m["evidence"]) for m in ms)
    progress = pct(done, len(ms))
    if order.get("closed_at") or (linked and done == len(linked)):
        return "done", progress
    if project["blocker_on"]:
        return "blocked", progress
    active = c.execute("SELECT 1 FROM tasks WHERE project_id = ? AND status = 'in_progress' LIMIT 1",
                       (project["id"],)).fetchone()
    heartbeat = c.execute("SELECT max(at) AS at FROM session_heartbeats WHERE project_id = ?", (project["id"],)).fetchone()
    last = _as_utc(heartbeat["at"]) if heartbeat else None
    working = active or (last and timedelta(0) <= now - last <= timedelta(seconds=WORKING_S))
    return ("working" if working else "queued"), progress


def order_state(order, *, now=None, conn=None):
    with _tx(conn) as c:
        return _order_progress(order, c, _utc(now))[0]


def order_pct(order, *, now=None, conn=None):
    with _tx(conn) as c:
        return _order_progress(order, c, _utc(now))[1]


def _cut(value, limit):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(value))[:limit] if value is not None else None


def _stamp(value):
    stamp = _as_utc(value)
    return iso(stamp) if stamp else None


def _v2_rows(now, c):
    """The v2 project rows, the raw projects and milestones, and `deadlines`: project id ->
    (date, milestone) for the date a late project is late from. A loop's is its next beat. A finite
    project's is the earliest of its own due and every open milestone's due that is already past;
    `milestone` is that milestone's (n, title) when one is the earliest, else None. Kept out of the
    row: the Console validator refuses a row key it does not know."""
    rows = _monitor_all(now, c)
    projects = {r["id"]: dict(r) for r in c.execute("SELECT * FROM projects").fetchall()}
    milestones = [dict(r) for r in c.execute("SELECT * FROM milestones").fetchall()]
    deadlines = {}
    for row in rows:
        p = projects[row["id"]]
        open_ms = sorted((_as_utc(m["due_at"]), m["n"], m["title"]) for m in milestones
                         if m["project_id"] == p["id"] and not m["done_at"] and m["due_at"])
        due = _as_utc(p["due_at"])
        loop = p["kind"] == "loop"
        last = _as_utc(p["last_beat_at"])
        next_due = last + timedelta(hours=p["cadence_h"]) if last and p["cadence_h"] else None
        overdue = next(((d, (n, title)) for d, n, title in open_ms if d < now), None)
        if loop:
            deadline, milestone = next_due, None
        elif overdue and (due is None or overdue[0] < due):
            deadline, milestone = overdue
        else:
            deadline, milestone = due, None
        deadlines[p["id"]] = (deadline, milestone)
        shown = _shown_due(due, [d for d, _, _ in open_ms])
        row.update(tier=p["tier"], kind=p["kind"], due_at=None if loop else _stamp(shown),
                   due_moved_from=_stamp(p["due_first_at"]),
                   late_s=min(10**9, max(0, int((now - deadline).total_seconds()))) if deadline and now > deadline else None,
                   next=_cut(p["next_step"], 60), owner=_cut(p["next_owner"], 40),
                   beat={"n": min(10**9, max(0, p["beat_n"])), "last_at": _stamp(last), "next_due": _stamp(next_due)} if loop else None)
        row["name"] = _cut(row["name"], 120)
        if row["blocker"]:
            row["blocker"].update(what=_cut(p["blocker_what"], 80), ref=_cut(p["blocker_ref"], 40))
    return rows, projects, milestones, deadlines


def _app_id(raw):
    """A Remote Control id that is safe to put in a link, else None. Never printed or logged."""
    return raw if isinstance(raw, str) and APP_ID_RE.fullmatch(raw) else None


def _wire_host(raw):
    return raw if isinstance(raw, str) and PH_HOST_RE.fullmatch(raw) else None


def _live_by_sid(c) -> dict[str, dict]:
    """sid -> the live_sessions row to report for it. Read through tools/live_sessions' own reader, so
    "stale" is its rule: a host whose latest live_hosts publish is older than DEFAULT_TTL_S (or that
    never published) marks every row of that host stale. When two rows carry one sid the fresh host's
    row wins, then the most recently seen."""
    from tools import live_sessions
    best: dict[str, dict] = {}
    for r in live_sessions._snapshot_from_hub(c, live_sessions.DEFAULT_TTL_S)["rows"]:
        sid = r.get("sid")
        if sid and (sid not in best or (r["stale"], r["age"]) < (best[sid]["stale"], best[sid]["age"])):
            best[sid] = r
    return best


def _in_flight_owners(c) -> set[str]:
    """Bare session ids that own a task still in flight: the same `tasks.owner_cto` grouping
    state/patrol/ph_patrol.py tasks_by_owner reads, counting IN_FLIGHT_STATUSES."""
    marks = ", ".join("?" * len(IN_FLIGHT_STATUSES))
    rows = c.execute(f"SELECT DISTINCT owner_cto FROM tasks WHERE owner_cto IS NOT NULL"
                     f" AND status IN ({marks})", IN_FLIGHT_STATUSES).fetchall()
    return {s.lower() for s in (_bare_session(r["owner_cto"]) for r in rows) if s}


def _pending_requesters() -> set[str]:
    """Bare session ids with a pending Run Inbox card or question, from the same client `ask_run.py
    list` uses. A call that fails, times out or answers something odd adds nothing: this must never
    break the payload, and it logs nothing (an error text could carry the hub address)."""
    out: set[str] = set()
    try:
        from tools import ask_run
        paths = ((ask_run.ASKS_PATH, "asks"), (ask_run.QUESTIONS_PATH, "questions"))
    except Exception:
        return out
    for path, key in paths:
        try:
            resp = ask_run._call("GET", path, query={"status": "pending", "limit": "200"}, timeout=CARD_TIMEOUT_S)
            items = resp.get(key) if isinstance(resp, dict) else resp
            for item in items if isinstance(items, list) else []:
                who = item.get("requester") if isinstance(item, dict) else None
                session = _bare_session(who.get("session")) if isinstance(who, dict) and isinstance(who.get("session"), str) else None
                if session and item.get("status") == "pending":
                    out.add(session.lower())
        except Exception:
            continue
    return out


def _ph_state(project, row, busy, pending) -> str:
    """The ph.state of docs/design/portfolio-monitor-v3.md. `row` is the PH's live row or None; `busy` is
    _in_flight_owners; `pending` is a callable that asks the Run Inbox (only called when it can decide)."""
    if project["stage"] == "parked":
        return "parked"
    if row is None or row["stale"]:
        return "offline"
    if row["status"] == "running":
        return "running"
    if row["status"] != "idle":
        return "unknown"
    sid = row["sid"]
    return "waiting" if sid in busy or sid in pending() else "idle"


def _ph_name_lane(name) -> tuple[str | None, str]:
    """(project name, lane) from a PH session name `<emoji> <Position>#<id3> (<LANE>) - <Project>`;
    (None, "other") for a name that is not one. The lane is a C-level role from lib/roles.py, else "other"."""
    from lib import roles, session_names
    m = session_names.match_ph_name(session_names.split_name(name or "")[2])
    if not m:
        return None, "other"
    lane = (m.group("lane") or "").lower()
    proj = _cut((m.group("proj") or m.groupdict().get("text") or "").strip(), MAX_PH_NAME)
    return proj.strip() or None, lane if lane in roles.c_level_roles() else "other"


def _v3_extend(rows, projects, c) -> list[dict]:
    """Add ph, lead and last_event_at to each v2 row in place (looked up by the stored project id, so
    call it before the ids are cut for the wire). Returns the payload's `unlinked_ph`: live Project
    Heads that none of `rows` names, so a PH whose project is outside the monitor (stage idea or
    closed) still shows on the page."""
    live = _live_by_sid(c)
    busy = _in_flight_owners(c)
    last_event = {r["project_id"]: _stamp(r["at"]) for r in c.execute(
        "SELECT project_id, max(at) AS at FROM project_events GROUP BY project_id").fetchall()}
    asked: list[set[str]] = []

    def pending():
        if not asked:
            asked.append(_pending_requesters())
        return asked[0]

    named = set()
    for row in rows:
        p = projects[row["id"]]
        sid = _bare_session(p["ph_session"])
        row["ph"] = row["lead"] = None
        if sid and PH_SID_RE.fullmatch(sid):
            named.add(sid)
            r = live.get(sid)
            row["ph"] = {"sid": sid, "host": _wire_host(r["host"] if r else p["host"]),
                         "live": bool(r) and not r["stale"], "app": _app_id(r.get("bridge_id")) if r else None,
                         "state": _ph_state(p, r, busy, pending)}
        m = LEAD_RE.fullmatch((p["owner_session"] or "").strip())
        if m:
            r = live.get(m.group(1))
            row["lead"] = {"role": p["lane"] if LANE_RE.fullmatch(p["lane"] or "") else "other", "sid": m.group(1),
                           "app": _app_id(r.get("bridge_id")) if r else None}
        row["last_event_at"] = last_event.get(p["id"])
    unlinked = []
    for sid, r in sorted(live.items(), key=lambda kv: (kv[1]["host"], kv[0])):
        if r["role"] == "project_head" and not r["stale"] and sid not in named and PH_SID_RE.fullmatch(sid):
            name, lane = _ph_name_lane(r["name"])
            unlinked.append({"sid": sid, "host": _wire_host(r["host"]), "name": name, "lane": lane,
                             "app": _app_id(r.get("bridge_id"))})
    return unlinked[:MAX_UNLINKED_PH]


def v3_counts(payload) -> dict:
    """ph_live, ph_app and unlinked of a v3 payload, counts only: the Project Heads that are live (a
    project's PH, or an unlinked one, counted once), how many of them have an app id, and the unlinked."""
    heads = {r["ph"]["sid"]: r["ph"] for r in payload["projects"] if r["ph"] and r["ph"]["live"]}
    for u in payload["unlinked_ph"]:
        heads.setdefault(u["sid"], u)
    return {"ph_live": len(heads), "ph_app": sum(1 for h in heads.values() if h["app"]),
            "unlinked": len(payload["unlinked_ph"])}


_WORK_STATES = {"in_progress": "running", "pending": "queued", "blocked_host": "waiting_host",
                "blocked": "blocked", "stalled": "stalled", "review": "review"}


def _v4_text(value, limit):
    text = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", str(value or ""))
    return APP_ID_RE.sub("", text)[:limit]


def _v4_parked(live):
    from lib import config
    host = _wire_host(config.self_host())
    rows = []
    for path in sorted((config.ROOT / "state" / "locks").glob("project_head-*.project.parked")):
        sid = path.name[len("project_head-"):-len(".project.parked")]
        if not PH_SID_RE.fullmatch(sid) or sid in live:
            continue
        try:  # never through a planted link, never blocked by a FIFO (CTO gate 2b)
            from lib import safe_file
            project = safe_file.read_text(path, 256).strip().lower()  # the display name (HQCare -> hqcare)
        except (OSError, UnicodeError):
            continue
        rows.append({"sid": sid, "project": project if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", project) else None,
                     "host": host})
    return rows[:20]


def _v4_hosts(c):
    try:
        from lib import config
        from tools import host_fill, live_sessions
        readings = host_fill.collect()
    except Exception:
        return []
    live = live_sessions._snapshot_from_hub(c, live_sessions.DEFAULT_TTL_S)["rows"]
    waiting = {r["host"]: r["n"] for r in c.execute(
        "SELECT host, count(*) AS n FROM tasks WHERE status = 'blocked_host' GROUP BY host").fetchall()}

    def number(value):
        return float(value) if isinstance(value, (int, float, Decimal)) and math.isfinite(value) and value >= 0 else None

    rows = []
    for reading in sorted(readings, key=lambda r: r.get("name") or ""):
        name = _wire_host(reading.get("name"))
        if name is None:
            continue
        fill = number(reading.get("fill_pct"))
        basis = reading.get("fill_basis", reading.get("highest"))
        # node_dispatch._fill_facts reports load per core as cpu_pct on Unix.
        # Preserve an explicit basis if a newer collector supplies one.
        if "fill_basis" not in reading and basis == "cpu":
            if config.hosts().get(name, {}).get("os") in ("linux", "darwin"):
                basis = "load"
        rows.append({"name": name, "online": bool(reading.get("online")),
                     "fill_pct": min(999, int(fill + .5)) if fill is not None else None,
                     "fill_basis": basis if basis in ("ram", "cpu", "disk", "load") else None,
                     "ram_free_gb": number(reading.get("ram_free_gb")),
                     "disk_free_gb": number(reading.get("disk_free_gb")),
                     "waiting_host": waiting.get(name, 0),
                     "sessions": sum(r["host"] == name and not r["stale"] for r in live)})
    return rows[:5]


def _v4_extend(rows, projects, c, now):
    tasks = [dict(r) for r in c.execute(
        "SELECT id, owner_cto, title, status, host, created_at, updated_at FROM tasks "
        "WHERE status IN ('in_progress', 'pending', 'blocked_host', 'blocked', 'stalled', 'review')").fetchall()]
    recent = [t for t in tasks if (_as_utc(t["updated_at"]) or datetime.min.replace(tzinfo=timezone.utc))
              >= now - timedelta(days=7)]
    recent.sort(key=lambda t: (_as_utc(t["created_at"]) or datetime.min.replace(tzinfo=timezone.utc), t["id"]), reverse=True)

    def worker(t):
        return {"title": _v4_text(t["title"], 60), "state": _WORK_STATES[t["status"]], "host": _wire_host(t["host"])}

    for row in rows:
        p = projects[row["id"]]
        sid = row["ph"]["sid"] if row["ph"] else None
        owners = {sid, "project_head-" + sid} if sid else set()
        row.update(opened_at=_stamp(p["opened_at"]),
                   stage=p["stage"] if p["stage"] in ("active", "parked", "ready", "closed") else "other",
                   workers=[worker(t) for t in recent if t["owner_cto"] in owners][:8],
                   review_n=sum(t["status"] == "review" and t["owner_cto"] in owners for t in tasks))
    ph_owners = {_bare_session(p["ph_session"]) for p in projects.values() if p["ph_session"]}
    work = []
    for t in recent:
        owner = t["owner_cto"] or ""
        if (t["status"] == "review" or not re.fullmatch(r"(?:cto|cmo|coo|cfo|cgo|cawo)-.+", owner)
                or owner in ph_owners or owner.split("-", 1)[-1] in ph_owners):
            continue
        work.append(dict(lane=owner.split("-", 1)[0], **worker(t), created_at=_stamp(t["created_at"])))
    return {"clevel_work": work[:20], "hosts": _v4_hosts(c), "parked_ph": _v4_parked(_live_by_sid(c))}


def _v4_limit(payload):
    def fits():
        return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= MAX_BODY
    for row in sorted(payload["projects"], key=lambda r: (r["opened_at"] or "", r["id"])):
        if fits():
            return
        row["workers"] = []
    if not fits():
        payload["clevel_work"] = []
    if not fits():
        raise PortfolioError("monitor v4 payload exceeds 128 KB")


def _v4_public(value, key=None):
    """Keep app identifiers confined to app fields, including inherited text."""
    if isinstance(value, dict):
        return {k: _v4_public(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_v4_public(v) for v in value]
    if isinstance(value, str) and key != "app":
        return _v4_text(value, len(value))
    return value


def _monitor_v2(now, *, conn=None, attention_cap=10, version=2):
    # attention_cap: the wire contract's 10; tools/portfolio_watch.py asks for every item.
    # version 3 is v2 plus per-row ph, lead, last_event_at and a top-level unlinked_ph (_v3_extend).
    with _tx(conn) as c:
        rows, projects, milestones, deadlines = _v2_rows(now, c)
        attention = []
        counts = {"in_progress": sum(not r["parked"] for r in rows), "parked": sum(r["parked"] for r in rows),
                  "late": 0, "waiting_ceo": 0, "no_plan": 0}
        decisions = {}
        for ev in c.execute("SELECT project_id, actor, body FROM project_events WHERE kind = 'decided_for_ceo'"
                            " ORDER BY at, id").fetchall():
            body = ev["body"] if isinstance(ev["body"], dict) else json.loads(ev["body"])
            decisions[ev["project_id"]] = _cut(ev["actor"] + ": " + body.get("text", ""), 80)
        for row in rows:
            p = projects[row["id"]]
            flags = []
            if not row["parked"] and row["late_s"] is not None:
                deadline, milestone = deadlines[row["id"]]
                text = "เลยกำหนด" + (f": M{milestone[0]} {_cut(milestone[1], 40)}" if milestone else "")
                flags.append(("late", _stamp(deadline), text))
            if not row["parked"] and row["state"] == "waiting_ceo":
                flags.append(("waiting_ceo", row["blocker"]["since"], "รอคุณตอบ"))
            if p["stage"] == "active" and not any(m["project_id"] == p["id"] and not m["done_at"] and m["due_at"] for m in milestones):
                flags.append(("no_plan", _stamp(p["opened_at"]) or iso(now), "ไม่มีแผน"))
            for kind, since, text in flags:
                counts[kind] += 1
                attention.append({"kind": kind, "project_id": row["id"], "order_id": None,
                                  "text": text, "since": since, "decided": decisions.get(row["id"])})
        orders = []
        for order in c.execute("SELECT * FROM orders ORDER BY taken_at DESC, id").fetchall():
            order = dict(order)
            closed = _as_utc(order["closed_at"])
            if closed and closed < now - timedelta(days=3):
                continue
            state, progress = _order_progress(order, c, now)
            orders.append({"id": order["id"], "words": _cut(order["words"], 120), "project_id": order["project_id"],
                           "state": state, "pct": progress, "due_at": _stamp(order["due_at"]),
                           "taken_at": _stamp(order["taken_at"]), "closed_at": _stamp(closed)})
            if version == 4:
                by = (order["taken_by"] or "").split("-", 1)[0]
                project = projects.get(order["project_id"], {})
                project_closed = _as_utc(project.get("closed_at"))
                taken = _as_utc(order["taken_at"])
                orders[-1].update(by=(by if LANE_RE.fullmatch(by) else "other") if order["taken_by"] else None,
                                  project_closed=bool(project.get("stage") == "closed" and project_closed
                                                      and taken and project_closed >= taken))
            if not closed and not order["project_id"] and now - _as_utc(order["taken_at"]) > timedelta(minutes=30):
                attention.append({"kind": "unlinked_order", "project_id": None, "order_id": order["id"],
                                  "text": "ยังไม่ผูกโปรเจค", "since": _stamp(order["taken_at"]), "decided": None})
        priority = {"late": 0, "waiting_ceo": 1, "no_plan": 2, "unlinked_order": 3}
        attention.sort(key=lambda r: (priority[r["kind"]], r["since"], r["project_id"] or r["order_id"]))
        shown = rows[:MAX_ROWS_V3 if version in (3, 4) else 20]
        unlinked = _v3_extend(shown, projects, c) if version in (3, 4) else None
        extra = _v4_extend(shown, projects, c, now) if version == 4 else None
        # Legacy registry ids permit 63 characters; the v2 wire contract permits 40.
        # Apply wire limits after all lookups, preserving v1 and the stored identifiers.
        for row in rows:
            row["id"] = _cut(row["id"], 40)
        for row in attention + orders:
            row["project_id"] = _cut(row["project_id"], 40)
        payload = {"v": version, "generated_at": iso(now), "counts": counts, "attention": attention[:attention_cap],
                   "projects": shown, "orders": orders[:20]}
        if unlinked is not None:
            payload["unlinked_ph"] = unlinked
        if extra is not None:
            payload.update(extra)
            payload = _v4_public(payload)
            _v4_limit(payload)
        return payload


def report(now=None, *, conn=None):
    with _tx(conn) as c:
        rows = _v2_rows(_utc(now), c)[0]
    rows = [r for r in rows if not r["parked"]]
    return sorted(rows, key=lambda r: (r["late_s"] is None, -(r["late_s"] or 0), r["lane"], r["id"]))


def render_report(rows):
    lines = ["สาย · โปรเจค · ชนิด · %/รอบ · วันส่ง · สถานะ · ติดอะไร · ขั้นต่อไป"]
    for r in rows:
        progress = f"รอบที่ {r['beat']['n']}" if r["beat"] else f"{r['pct']}%"
        due = r["beat"]["next_due"] if r["beat"] else r["due_at"]
        lines.append(" · ".join(str(x or "—") for x in (r["lane"], r["name"], r["kind"], progress, due,
                     r["state"], (r["blocker"] or {}).get("what"), r["next"])))
    return "\n".join(lines)


def idea_with_live_ph(now=None, *, conn=None) -> list[dict]:
    """Projects still at stage 'idea' whose Project Head is running: the monitor selects only
    active, review and parked, so such a project shows nowhere else. Live = a live_sessions row
    seen in the last LIVE_PH_S whose sid is the ph_session (with or without its `project_head-`
    prefix) or whose name carries it (names read `PH#45728c34 (CTO) - Project`; 6+ characters, so
    a short ph_session cannot match every name). Returns [] and never raises when the hub or
    live_sessions cannot be read. Pass the caller's connection last: a failed read aborts a
    PostgreSQL transaction."""
    try:
        since = _utc(now) - timedelta(seconds=LIVE_PH_S)
        with _tx(conn) as c:
            ideas = [dict(r) for r in c.execute(
                "SELECT id, name, lane, owner_session, ph_session FROM projects"
                " WHERE stage = 'idea' AND ph_session IS NOT NULL ORDER BY id").fetchall()]
            if not ideas:
                return []
            seen = [(str(r["sid"] or "").lower(), str(r["name"] or "").lower(), r["role"]) for r in c.execute(
                "SELECT sid, name, role FROM live_sessions WHERE seen_at >= ?", (since,)).fetchall()]
    except Exception:
        return []
    out = []
    for p in ideas:
        ph = p["ph_session"].strip().lower()
        token = ph[len("project_head-"):] if ph.startswith("project_head-") else ph
        # A PH on another host (winbox, the Mac) is listed with only the first 3 hex of its id as sid.
        if token and any(sid in (token, ph) or (len(token) >= 6 and token in name)
                         or (role == "project_head" and len(sid) == 3 and token.startswith(sid))
                         for sid, name, role in seen):
            out.append({"project_id": p["id"], "name": p["name"], "lane": p["lane"],
                        "owner_session": p["owner_session"], "ph_session": p["ph_session"].strip()})
    return out


def eta_stats(*, conn=None):
    """Median signed slip in seconds, from the first due to the latest replan per target."""
    from statistics import median
    with _tx(conn) as c:
        projects = {r["id"]: dict(r) for r in c.execute("SELECT id, lane FROM projects").fetchall()}
        sizes = {r["project_id"]: r["total"] for r in c.execute(
            "SELECT project_id, count(*) AS total FROM milestones GROUP BY project_id").fetchall()}
        changes = {}
        for r in c.execute("SELECT project_id, body FROM project_events WHERE kind = 'replan' ORDER BY at, id").fetchall():
            body = r["body"] if isinstance(r["body"], dict) else json.loads(r["body"])
            key = (r["project_id"], body["n"])
            first = changes.get(key, (_as_utc(body["from"]), None))[0]
            changes[key] = (first, _as_utc(body["to"]))
    lanes, buckets = {}, {}
    for (pid, _), (first, last) in changes.items():
        if first is None or last is None:
            continue
        slip = (last - first).total_seconds()
        lanes.setdefault(projects[pid]["lane"], []).append(slip)
        size = sizes.get(pid, 0)
        buckets.setdefault("S" if size <= 3 else "M" if size <= 6 else "L", []).append(slip)
    return {"unit": "seconds", "by_lane": {k: median(v) for k, v in lanes.items()},
            "by_size": {k: median(v) for k, v in buckets.items()}}
