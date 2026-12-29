"""Host router (PLAN-auto-dispatch H2, Org Mesh W2.6, host-fill rule 2026-10-30).

    pick_host(task) -> HostPick

WHICH runner a task uses is tools/route.py's job. This module answers WHERE. It is
called from tools/delegate.py's host-resolution block only when the router switch is
on (config/hosts.yaml `router.enabled`, or env ORG_HOST_ROUTER, which wins).

A host is a candidate only if ALL of these hold (each rejection gets exactly one
reason, the first check that failed, and the reasons go to delegate_log):

  1. a probe no older than 60 s is in the `hosts` table (tools/node_dispatch.py
     `probe` writes it) and `status` is not offline / pending_identity / leaving / left
  2. `provides` contains every name in the task's `needs: a, b` description line
  3. `running < max_workers`
  4. the project has `paths.<host>` in config/projects.yaml
  5. the host-fill rules of config/hosts.yaml `router:` (CEO 2026-10-30): the
     project is not in `never_on` for the host (ExpertAdvisor never on winbox), the
     host keeps its `min_free_ram_gb` (winbox 4 GB), a Project Head does not start
     on winbox while the PC lease is held, and the host's fill (max of RAM, CPU and
     disk used %) is under `fill_limit_pct` (80). Only a row that carries fill
     sensors is judged on fill; a missing sensor makes winbox and the Mac not
     eligible, Contabo keeps the old rule while the readings it has are under the limit.
  6. at least one runner the role can use is installed on the host
     (`hosts.runners`, from the probe)

CPU exception (CEO, Q-20261030-0315-9f03): work pinned to Contabo may start at
80 % or more when CPU is the highest reading, RAM and disk are under the limit and
at least `cpu_exception.min_free_ram_gb` is free; one such job at a time, org-wide.

Survivors rank: Contabo first while it passes, then the lowest fill (no reading
ranks last), then the fewest running workers, then most `ram_free_gb`, then name. A
task that names its host (`task["host"]`) is judged on that host alone: it is never
moved, but the same checks apply. No survivor -> HostPick.host is None and `line` is
`no_host: ...`; the caller leaves the task pending and queues it for the host
(tools/host_queue.py). There is no fallback host: a stale or missing probe means
"unknown", and unknown is never "fine".

`hosts_rows` (tests, mesh_check) are hub rows or `tools.host_fill.probe` rows. With
none, the hub table is read and Contabo is probed live; winbox and the Mac are
probed live (10 s, in parallel) only when Contabo does not take the task.

`needs` has no column; it is read from a description line, the same way
route.check_override reads `override:`. Both read it from the description's HEADER
only (see `header` below): a `needs:` pasted further down is text, not a directive
(W2.7 review F11, W2.11).
"""
from __future__ import annotations

import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
import yaml
from dataclasses import dataclass, field
from datetime import datetime, timezone

from lib import capacity, config, db, footprints

ENV_FLAG = "ORG_HOST_ROUTER"
PROBE_MAX_AGE_S = 60
# A probe stamped slightly in the future is a clock difference between boxes,
# not a fresher probe. Beyond this it is treated as unreadable, never as fresh.
PROBE_FUTURE_SKEW_S = 10
_NOT_ONLINE = ("offline", "pending_identity", "leaving", "left")   # leaving: W4.2b, `leave --live` has begun

_NEEDS_RE = re.compile(r"^[ \t]*needs:[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)

# A directive line (`needs:` here, `override:` in tools/route.py) counts only in
# the description's HEADER: the leading lines up to the first blank line, at most
# this many. Text pasted into a description (a web page, a letter, a quoted worker
# report) must not be able to pin a task to a host or satisfy the IRON §59 gate
# (W2.7 review F11). A directive after the header is ignored, never an error.
MAX_HEADER_LINES = 5



# The repo a Project Head session lives in on every host (its PH dir is the org checkout).
PH_ORG_PROJECT = "mooniex-agents"

def header(description: str | None) -> str:
    """The header block of `description` as text; "" for None or an empty one.

    Blank means empty after str.strip(), so a line of spaces, tabs, \\r or a
    Unicode space ends the header too. Lines are split on \\n only, the same
    boundary `^` has in a MULTILINE regex. The one definition of "header" that
    parse_needs, tools.route.check_override and add_needs_line share.
    """
    out: list[str] = []
    for line in (description or "").split("\n"):
        if not line.strip() or len(out) >= MAX_HEADER_LINES:
            break
        out.append(line)
    return "\n".join(out)


def add_header_line(description: str | None, line: str) -> str:
    """`description` with `line` added at the end of its header block.

    No existing header line moves, so a directive already on line 1 stays on
    line 1. Trailing whitespace of the description is dropped. Raises
    ValueError when the header already holds MAX_HEADER_LINES lines: there is
    no place left where the line would count, and adding it below the header
    would be a silent no-op.
    """
    text = (description or "").rstrip()
    lines = text.split("\n") if text else []
    at = 0
    while at < len(lines) and lines[at].strip():
        at += 1
    if at >= MAX_HEADER_LINES:
        raise ValueError(
            f"the description's first block already has {MAX_HEADER_LINES} lines "
            f"(no blank line before line {MAX_HEADER_LINES + 1}): a directive "
            f"counts only in that block, so there is no room for `{line}`. "
            "Put a blank line after the opening lines, or write the line into "
            "the block yourself."
        )
    lines.insert(at, line)
    return "\n".join(lines)


def enabled() -> bool:
    """ORG_HOST_ROUTER is 1/true/on. Default off (same switch shape as
    lib.mesh.enabled)."""
    value = os.environ.get(ENV_FLAG)
    return (value.strip().lower() in ("1", "true", "on") if value is not None
            else bool(settings().get("enabled", False)))


def settings() -> dict:
    return yaml.safe_load(config.HOSTS_CONFIG.read_text(encoding="utf-8")).get("router", {})


def move_excluded() -> set[str]:
    """Hosts a spillover or relocation may not move a task onto (`router.move_exclude`,
    CEO 2026-11-10 Q-20261110-1300-f6ba). Never raises: an unreadable config excludes nothing."""
    try:
        return {str(h).strip().lower() for h in (settings().get("move_exclude") or []) if h}
    except Exception:  # noqa: BLE001
        return set()


def task_kind(task: dict) -> str | None:
    """Placement `kind` for `task`: from the task itself, else its project row in config/projects.yaml."""
    raw = str(task.get("kind") or "").strip().lower()
    if raw:
        return raw
    project = task.get("project")
    if project:
        try:
            proj = (config.projects() or {}).get(project) or {}
            pk = str(proj.get("kind") or "").strip().lower()
            if pk:
                return pk
        except Exception:  # noqa: BLE001
            pass
    return None


def place_hosts(kind: str | None, policy: dict) -> list[str] | None:
    """Allowed host order for `kind` from `router.place`, or None when unconstrained."""
    if not kind:
        return None
    table = policy.get("place") or {}
    if kind not in table:
        return None
    hosts = [str(h).strip().lower() for h in (table.get(kind) or []) if str(h).strip()]
    return hosts or None


@dataclass
class HostPick:
    host: str | None            # None = no host fits; the task stays pending
    line: str                   # the one delegate_log line for this decision
    rejected: dict[str, str] = field(default_factory=dict)


def parse_needs(description: str | None) -> list[str]:
    """Names from every `needs: a, b` line in the HEADER of a task description
    (`header`; a `needs:` line further down is ignored). Lowercased,
    de-duplicated, in order. No such line (or an empty one) = no constraint."""
    out: list[str] = []
    for m in _NEEDS_RE.finditer(header(description)):
        for name in m.group(1).split(","):
            name = name.strip().lower()
            if name and name not in out:
                out.append(name)
    return out


def add_needs_line(description: str, needs: str | None) -> str:
    """`description` plus a `needs: a, b` line, for create_task(needs=...).

    `needs` is a JSON array string or comma-separated names, the two shapes
    create_task already takes for `touches`. Empty leaves the text unchanged.
    The line goes at the end of the header block (`add_header_line`), where
    parse_needs reads it; ValueError if that block is already full.
    """
    raw = (needs or "").strip()
    if not raw:
        return description
    try:
        names = json.loads(raw)
        if not isinstance(names, list):
            names = [raw]
    except ValueError:
        names = raw.split(",")
    line = ", ".join(n for n in (str(x).strip() for x in names) if n)
    if not line:
        return description
    return add_header_line(description, f"needs: {line}")


def manual_line(host: str, source: str) -> str:
    return f"manual: {host} · {source}"


def is_box_bound(task: dict) -> bool:
    """Return True when `task` is strictly bound to its pinned host and must not
    auto-spillover to another host without explicit relocation."""
    if task.get("box_bound") is True or task.get("allow_spillover") is False:
        return True
    desc = str(task.get("description") or "")
    hdr = header(desc).lower()
    if "override: box-bound" in hdr or "override: box_bound" in hdr:
        return True
    project = str(task.get("project") or "").strip().lower()
    if project == "comfy-runpod-worker":
        return True
    role = str(task.get("role") or "").strip().lower()
    if role == "project_head":
        return True
    if role == "browser_operator" and ("127.0.0.1:" in desc or "localhost:" in desc):
        return True
    return False


def _is_spillover_reason(why: str | None) -> bool:
    """Return True when a host rejection reason is a capacity/fill/availability
    constraint that should trigger spillover to another eligible host."""
    if not why:
        return False
    return (
        why.startswith("full ")
        or why.startswith("fill ")
        or why.startswith("free RAM ")
        or why.startswith("RAM after peak ")
        or why.startswith("disk after peak ")
        or why.startswith("missing facts ")
        or why.startswith("CPU exception slot")
        or why.startswith("status ")
        or why.startswith("no probe")
        or why == "PC lease held or unknown"
    )



def _json_list(raw) -> list[str] | None:
    """A JSON-array column as a list; None when absent or not a list."""
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, list):
        return None
    return [str(x).strip().lower() for x in raw]


def _probe_problem(row: dict | None, now: datetime) -> str | None:
    """Why this host's probe cannot be trusted, or None when it is fresh."""
    stale = f"no probe ≤{PROBE_MAX_AGE_S} s"
    raw = (row or {}).get("probed_at")
    if not raw:
        return stale
    try:
        stamp = datetime.fromisoformat(str(raw).strip())
    except ValueError:
        return f"{stale} (probed_at unreadable)"
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    age = (now - stamp).total_seconds()
    if age < -PROBE_FUTURE_SKEW_S:
        return f"{stale} (probed_at in the future)"
    if age > PROBE_MAX_AGE_S:
        return f"{stale} (last one {int(age)} s old)"
    return None


def _decode_touches(raw) -> list:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    return raw if isinstance(raw, list) else []


def role_runners(task: dict) -> list[str]:
    """Runners the task's role may use, in route's order.

    Mirrors tools.delegate._route_runner: a hand-pinned runner, model_hint
    'claude' or ORG_ROUTER=off skip the router, so the runner is then that pin
    (or claude); a role with no router class stays on claude. Otherwise the
    runner of every `ok` plan from route.plan. route.py is read, never changed.
    """
    pinned = (task.get("runner") or "").strip().lower()
    if pinned:
        return [pinned]
    if ((task.get("model_hint") or "").strip().lower() == "claude"
            or os.environ.get("ORG_ROUTER", "").strip().lower() == "off"):
        return ["claude"]
    # Lazy: tools.route imports tools.delegate, which imports this module.
    from tools import route
    brief = task.get("description")
    cfg = route.load_plans()
    cls = route.class_for(task["role"], brief, cfg)
    if not cls:
        return ["claude"]
    plans = route.plan(cls, touches=_decode_touches(task.get("touches")),
                       brief=brief, host=None, cfg=cfg)
    out: list[str] = []
    for p in plans:
        if p.verdict == "ok" and p.choice.runner not in out:
            out.append(p.choice.runner)
    return out


def _num(v, fmt: str) -> str:
    return "?" if v is None else format(v, fmt)


def _exception_slot(task_id: str, reserve: bool, ttl: int) -> bool:
    """One shared DB slot; active jobs retain it beyond the pending-start TTL."""
    from datetime import timedelta
    key = "host-router:contabo-cpu"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    expires = (datetime.now(timezone.utc) + timedelta(seconds=ttl)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        conn.execute(
            "DELETE FROM locks WHERE key=? AND NOT EXISTS "
            "(SELECT 1 FROM tasks WHERE tasks.id=locks.owner AND "
            "(tasks.status IN ('in_progress','queued_remote','rate_limited','stalled') "
            "OR (tasks.status='pending' AND locks.expires_at>?)))", (key, now))
        if not reserve:
            return conn.execute("SELECT owner FROM locks WHERE key=?", (key,)).fetchone() is None
        row = conn.execute(
            "INSERT INTO locks (key,owner,expires_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO NOTHING RETURNING owner", (key, task_id, expires)).fetchone()
        if row is not None:
            return True
        # A mesh handoff rechecks the same task on the target host. It is
        # still one job, so its reservation must survive that second check.
        existing = conn.execute("SELECT owner FROM locks WHERE key=?", (key,)).fetchone()
        return existing is not None and existing["owner"] == task_id


def release_exception(task_id: str) -> None:
    task = db.get_task(task_id)
    if not task or task.get("status") not in ("in_progress", "queued_remote", "rate_limited", "stalled"):
        db.release_lock("host-router:contabo-cpu", task_id)




# --- host-fill rules (CEO 2026-10-30), added on top of the hub-row checks ---

_FILL_KEYS = ("ram_total_gb", "disk_total_gb", "cpu_pct")
_JOIN_BLOCKED = ("pending_identity", "leaving", "left")


def _hub_shape(r: dict, registry: dict, now: datetime) -> dict:
    """A `tools.host_fill.probe` row as a hub row; a hub row passes through.

    The probe was taken just now, so the row is fresh by definition. What the
    probe does not carry (provides, cap, runners) comes from config/hosts.yaml."""
    if "host" in r or "name" not in r:
        return r
    name, cfg, facts = r["name"], registry.get(r["name"]) or {}, r.get("facts") or {}
    cpu = facts.get("cpu_pct")
    row = {"host": name, "status": "online" if r.get("online") else "offline",
           "probed_at": now.isoformat(), "facts": facts,
           "provides": facts.get("provides", cfg.get("provides")),
           "max_workers": r.get("max_workers", cfg.get("max_workers")),
           "running": r.get("running"), "ram_free_gb": facts.get("ram_free_gb"),
           "load_per_core": facts.get("load_per_core", None if cpu is None else cpu / 100),
           "runners": facts.get("runners", cfg.get("runners"))}
    if not r.get("online"):
        row["unanswered"] = True
    return row


def _fill_facts(row: dict) -> dict:
    return {**row, **(row.get("facts") or {})}


def _used_pct(facts: dict, free_key: str, total_key: str) -> float | None:
    try:
        return 100 * (1 - float(facts[free_key]) / float(facts[total_key]))
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


def _cap_reason(name: str, row: dict, task: dict, policy: dict,
                pin: str | None) -> tuple[str | None, bool]:
    """(why not, CPU exception used) for the host-fill rules; (None, False) passes."""
    from tools import host_fill
    facts = _fill_facts(row)
    project = str(task.get("project") or "")
    if name in (policy.get("never_on") or {}).get(project.casefold(), []):
        return f"{project} never runs on {name}", False
    floor = (policy.get("min_free_ram_gb") or {}).get(name)
    capable = any(facts.get(k) is not None for k in _FILL_KEYS)
    if floor is not None:
        free = facts.get("ram_free_gb")
        if free is None:
            return f"free RAM unknown (floor {floor} GB)", False
        if free < floor:
            return f"free RAM {free:.1f} GB under the {floor} GB floor", False
    if capable and name == "winbox" and (
        facts.get("ceo_hold") is True
        or (task.get("role") == "project_head" and facts.get("ceo_hold", True))
    ):
        return "PC lease held or unknown", False
    if not capable:
        return None, False        # hub-only row: no fill sensors, the old checks decide
    pct, highest, missing = host_fill.fill(facts, rounded=False)
    limit = policy.get("fill_limit_pct", 80)
    # One limit for every sensor (CEO 2026-11-04: 90%); `disk_limit_pct` may set disk apart.
    limits = {"ram": limit, "cpu": limit, "disk": policy.get("disk_limit_pct", limit)}
    over = {k: v for k, v in host_fill.sensors(facts).items() if v >= limits[k]}
    if over:
        worst = max(over, key=lambda k: over[k] - limits[k])
        ram = _used_pct(facts, "ram_free_gb", "ram_total_gb")
        disk = _used_pct(facts, "free_gb", "disk_total_gb")
        exception = (
            pin == name == "contabo" and set(over) == {"cpu"} and bool(task.get("id"))
            and ram is not None and ram < limits["ram"] and disk is not None and disk < limits["disk"]
            and facts["ram_free_gb"] >= (policy.get("cpu_exception") or {}).get("min_free_ram_gb", 1.6))
        # A named Project Head may open on a host whose disk alone is over the limit (CEO, `ph_disk_exception`).
        # One PH per project, so the project list is also the cap on how many can be open.
        ph = (policy.get("ph_disk_exception") or {}).get(name) or {}
        if (task.get("role") == "project_head" and pin == name and set(over) == {"disk"}
                and project.casefold() in {str(p).casefold() for p in ph.get("projects") or []}
                and ph.get("min_free_gb") is not None and facts["free_gb"] >= ph["min_free_gb"]):
            return None, False
        return (None, True) if exception else (
            f"fill {over[worst]:.1f}% ({worst}) at or above {limits[worst]}%", False)
    if missing and (pct is None or name != policy.get("first_host", "contabo")):
        return f"fill incomplete (no {', '.join(missing)} reading)", False
    return None, False


def _live_rows(names: list[str], timeout) -> dict[str, dict]:
    """`tools.host_fill.probe` of each host, in parallel and bounded by `timeout`."""
    from tools import host_fill
    if not names:
        return {}

    def one(name):
        try:
            return host_fill.probe(name, timeout=timeout)
        except Exception:  # noqa: BLE001 -- a host that cannot be probed is a host that did not answer
            return {"name": name, "online": False}

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        return dict(zip(names, pool.map(one, names)))


def _merge_live(rows: list[dict], live: dict[str, dict], registry: dict, now: datetime) -> list[dict]:
    """Hub rows with the live probes laid over them. The hub keeps what a probe
    cannot know: the join state (leaving / left / pending_identity) and `provides`."""
    by = {r["host"]: r for r in rows if "host" in r}
    for name, probe in live.items():
        row = _hub_shape(probe, registry, now)
        hub = by.get(name)
        if hub and not row.get("unanswered"):
            if hub.get("provides") is not None:
                row["provides"] = hub["provides"]
            if (hub.get("status") or "").strip().lower() in _JOIN_BLOCKED:
                row["status"] = hub["status"]
        by[name] = row
    return list(by.values())


PEAK_RAM_FLOOR_GB = 1.0
PEAK_DISK_FLOOR_PCT = 10.0
PEAK_CONTABO_LOAD_MAX = 0.70
PEAK_WARN_PCT = 85.0
PEAK_YOUNG_JOB_S = 600.0
CONTABO_ONLY_KINDS = frozenset({"clevel", "care", "deploy", "merge"})


def fit_mode(policy: dict | None = None) -> str:
    """Return 'peak' when router.fit is set to peak, else 'percent' (default)."""
    raw = str((policy if policy is not None else settings()).get("fit") or "percent").strip().lower()
    return "peak" if raw == "peak" else "percent"


def _finite_nonneg(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if (math.isfinite(num) and num >= 0.0) else None


def _job_age_seconds(job: dict, now: datetime) -> float | None:
    for key in ("spawned_at", "started_at", "created_at"):
        raw = job.get(key)
        if not raw:
            continue
        try:
            stamp = datetime.fromisoformat(str(raw).strip())
        except ValueError:
            continue
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = (now - stamp).total_seconds()
        if math.isfinite(age):
            return max(0.0, age)
    return None


def _running_jobs_by_host() -> dict[str, list[dict]] | None:
    """Read in-progress hub tasks once per pick, grouped by host. Returns None on failure."""
    try:
        tasks = db.list_tasks(status="in_progress", limit=500)
    except Exception:  # noqa: BLE001 -- caller falls back to running * default peak
        return None
    by_host: dict[str, list[dict]] = {}
    for t in tasks:
        host = str(t.get("host") or "").strip().lower()
        if not host:
            continue
        by_host.setdefault(host, []).append({
            "id": t.get("id"),
            "kind": task_kind(t),
            "project": t.get("project"),
            "touches": _decode_touches(t.get("touches")),
            "leases": t.get("leases") or [],
            "status": t.get("status"),
            "spawned_at": t.get("spawned_at") or t.get("updated_at") or t.get("created_at"),
        })
    return by_host


def _running_ram_headroom(facts: dict, name: str, *, running: int | None = None,
                          now: datetime | None = None) -> tuple[float, str]:
    """RAM GB that already-running jobs may still claim above their current use (never < 0).

    When a job's current RAM is unknown, reserve its full peak while under 10 min old
    and half its peak after that. When running_jobs is unavailable (hub read failed),
    reserve running * default peak with basis 'count' (never 0 while running > 0).
    """
    explicit = _finite_nonneg(facts.get("running_ram_headroom_gb"))
    if explicit is not None:
        return explicit, "explicit"

    ref_now = now or datetime.now(timezone.utc)
    default_peak = footprints.peak("default", name)["peak_ram_gb"]
    running_n = 0
    if isinstance(running, int) and not isinstance(running, bool) and running > 0:
        running_n = running

    jobs = facts.get("running_jobs")
    if isinstance(jobs, list):
        total = 0.0
        seen = 0
        for job in jobs:
            if not isinstance(job, dict):
                continue
            seen += 1
            job_peak = _finite_nonneg(job.get("peak_ram_gb"))
            if job_peak is None:
                job_peak = footprints.peak(job.get("kind"), name)["peak_ram_gb"]
            job_now = _finite_nonneg(job.get("ram_now_gb"))
            if job_now is None:
                job_now = _finite_nonneg(job.get("ram_gb"))
            if job_now is not None:
                total += max(0.0, job_peak - job_now)
            else:
                age_s = _job_age_seconds(job, ref_now)
                if age_s is None or age_s < PEAK_YOUNG_JOB_S:
                    total += job_peak
                else:
                    total += 0.5 * job_peak
        if running_n > seen:
            extra = (running_n - seen) * default_peak
            return total + extra, ("count" if seen == 0 else "jobs+count")
        if seen == 0:
            return 0.0, "none"
        return total, "jobs"

    if running_n > 0:
        return running_n * default_peak, "count"
    return 0.0, "none"


def evaluate_peak(name: str, row: dict | None, task: dict, policy: dict,
                  pin: str | None = None, *, now: datetime | None = None,
                  running_jobs: list[dict] | None = None) -> dict:
    """Evaluate every peak-fit check for one host; never mutates state."""
    from tools import host_fill
    facts = _fill_facts(row) if row else {}
    if running_jobs is not None and "running_jobs" not in facts and "running_ram_headroom_gb" not in facts:
        facts = {**facts, "running_jobs": running_jobs}
    kind = task_kind(task)
    project = str(task.get("project") or "")
    fp = footprints.peak(kind, name)
    load_per_core = _finite_nonneg(facts.get("load_per_core"))
    ram_free = _finite_nonneg(facts.get("ram_free_gb"))
    ram_total = _finite_nonneg(facts.get("ram_total_gb"))
    disk_free = _finite_nonneg(facts.get("disk_free_gb"))
    if disk_free is None:
        disk_free = _finite_nonneg(facts.get("free_gb"))
    disk_total = _finite_nonneg(facts.get("disk_total_gb"))
    sens = host_fill.sensors(facts)
    headroom_gb, headroom_basis = _running_ram_headroom(
        facts, name, running=(row or {}).get("running"), now=now
    )

    out = {
        "host": name,
        "kind": kind,
        "fits": False,
        "warn": False,
        "reason": None,
        "ram_free_gb": ram_free,
        "ram_total_gb": ram_total,
        "ram_headroom_gb": round(headroom_gb, 3),
        "ram_headroom_basis": headroom_basis,
        "new_peak_ram_gb": fp["peak_ram_gb"],
        "ram_after_gb": None,
        "ram_min_gb": PEAK_RAM_FLOOR_GB,
        "ram_ok": False,
        "disk_free_gb": disk_free,
        "disk_total_gb": disk_total,
        "new_peak_disk_gb": fp["peak_disk_gb"],
        "disk_after_gb": None,
        "disk_floor_gb": None,
        "disk_ok": False,
        "new_peak_cpu_cores": fp["peak_cpu_cores"],
        "peak_basis": fp["basis"],
        "load_per_core": load_per_core,
        "sensors_pct": {k: round(v, 1) for k, v in sens.items()},
        "cap_ok": False,
        "cpu_exception": False,
        "ph_disk_exception": False,
        "ceo_hold_ok": True,
    }

    if not row or row.get("unanswered"):
        out["reason"] = "status offline (no answer to the live probe)"
        return out
    if now is not None:
        stale = _probe_problem(row, now)
        if stale:
            out["reason"] = stale
            return out
    status = (row.get("status") or "").strip().lower()
    if status in _NOT_ONLINE:
        out["reason"] = f"status {status}"
        return out

    if name in (policy.get("never_on") or {}).get(project.casefold(), []):
        out["reason"] = f"{project} never runs on {name}"
        return out

    if name == "winbox" and (
        facts.get("ceo_hold") is True
        or (task.get("role") == "project_head" and facts.get("ceo_hold", True))
    ):
        out["ceo_hold_ok"] = False
        out["reason"] = "PC lease held or unknown"
        return out

    missing: list[str] = []
    if ram_free is None or ram_total is None or ram_total <= 0 or ram_free > ram_total:
        missing.append("ram")
    if disk_free is None or disk_total is None or disk_total <= 0 or disk_free > disk_total:
        missing.append("disk")
    if "cpu" not in sens:
        missing.append("cpu")
    if missing:
        out["reason"] = f"missing facts ({', '.join(missing)})"
        return out

    ram_after = ram_free - headroom_gb - fp["peak_ram_gb"]
    disk_after = disk_free - fp["peak_disk_gb"]
    disk_floor = disk_total * (PEAK_DISK_FLOOR_PCT / 100.0)
    out.update(
        ram_after_gb=round(ram_after, 3),
        ram_ok=ram_after >= PEAK_RAM_FLOOR_GB,
        disk_after_gb=round(disk_after, 3),
        disk_floor_gb=round(disk_floor, 3),
        disk_ok=disk_after >= disk_floor,
    )

    limit = policy.get("fill_limit_pct", 90)
    limits = {"ram": limit, "cpu": limit, "disk": policy.get("disk_limit_pct", limit)}
    over = {k: v for k, v in sens.items() if v >= limits[k]}

    ph = (policy.get("ph_disk_exception") or {}).get(name) or {}
    ph_disk_allowed = (
        task.get("role") == "project_head"
        and pin == name
        and project.casefold() in {str(p).casefold() for p in ph.get("projects") or []}
        and ph.get("min_free_gb") is not None
        and disk_free >= float(ph["min_free_gb"])
    )
    cpu_exc_floor = float((policy.get("cpu_exception") or {}).get("min_free_ram_gb", 1.6))
    cpu_exc_eligible = name == "contabo" and (
        kind in CONTABO_ONLY_KINDS or (pin == "contabo" and bool(task.get("id")))
    )

    cap_ok = True
    cap_reason = None
    if over:
        worst = max(over, key=lambda k: over[k] - limits[k])
        ram_pct = sens.get("ram")
        disk_pct = sens.get("disk")
        if (
            set(over) == {"cpu"}
            and cpu_exc_eligible
            and ram_pct is not None and ram_pct < limits["ram"]
            and disk_pct is not None and disk_pct < limits["disk"]
            and ram_free >= cpu_exc_floor
        ):
            out["cpu_exception"] = True
        elif set(over) == {"disk"} and ph_disk_allowed:
            out["ph_disk_exception"] = True
        else:
            cap_ok = False
            cap_reason = f"fill {over[worst]:.1f}% ({worst}) at or above {limits[worst]}%"
    out["cap_ok"] = cap_ok

    if not out["disk_ok"] and ph_disk_allowed and cap_ok and out["ram_ok"]:
        out["ph_disk_exception"] = True

    post_ram_used_pct = 100.0 * (1.0 - ram_after / ram_total)
    post_disk_used_pct = 100.0 * (1.0 - disk_after / disk_total)
    out["warn"] = bool(
        any(v >= PEAK_WARN_PCT for v in sens.values())
        or post_ram_used_pct >= PEAK_WARN_PCT
        or post_disk_used_pct >= PEAK_WARN_PCT
        or (load_per_core is not None and load_per_core >= PEAK_WARN_PCT / 100.0)
    )

    if not cap_ok:
        out["reason"] = cap_reason
        return out
    if not out["ram_ok"]:
        out["reason"] = (
            f"RAM after peak {ram_after:.2f} GB under {PEAK_RAM_FLOOR_GB:.1f} GB floor "
            f"(free {ram_free:.2f} - headroom {headroom_gb:.2f} - peak {fp['peak_ram_gb']:.2f})"
        )
        return out
    if not out["disk_ok"] and not out["ph_disk_exception"]:
        out["reason"] = (
            f"disk after peak {disk_after:.2f} GB under {PEAK_DISK_FLOOR_PCT:.0f}% floor "
            f"{disk_floor:.2f} GB (free {disk_free:.2f} - peak {fp['peak_disk_gb']:.2f})"
        )
        return out

    out["fits"] = True
    return out


def pick_host(task: dict, *, hosts_rows: list[dict] | None = None,
              now: datetime | None = None, reserve_exception: bool = False,
              exclude_hosts: set[str] | list[str] | None = None,
              fit: str | None = None,
              counts_by_host: dict[str, dict] | None = None) -> HostPick:
    """Choose a host for `task` (a tasks row), or say why none fits.

    `hosts_rows` and `now` exist for tests and mesh_check; without rows the hub
    table is read and the hosts are probed live (module docstring).
    `fit` selects 'percent' (default) or 'peak' without editing config/hosts.yaml.
    When `pin` is `first_host` (e.g. `contabo`) or `task.get("allow_spillover")`
    is True and `not is_box_bound(task)`, a full/overloaded `pin` automatically
    spills over to the remaining configured hosts (`mac`, `winbox`).
    Never raises on bad data: an unreadable table or router error is a
    rejection of every host, with the error as the reason.
    """
    now = now or datetime.now(timezone.utc)
    excluded = {str(h).strip().lower() for h in (exclude_hosts or ()) if h}
    pin = (task.get("host") or "").strip().lower() or None
    if pin in excluded:
        pin = None
    try:
        policy, registry = settings(), config.hosts()
        mode = fit_mode(policy) if fit is None else ("peak" if str(fit).strip().lower() == "peak" else "percent")
        rows = db.list_hosts() if hosts_rows is None else list(hosts_rows)
        configured = set(registry)
        # A Project Head runs in the org checkout (verb_spawn_ph), not in its project's repo:
        # a new portfolio project needs no config/projects.yaml row (CEO 4 Nov, CMO LituyaTrailer).
        known_project = task.get("role") == "project_head" or task.get("project") in config.projects()
        all_scope = [
            h for h in sorted(configured | {r.get("host") or r.get("name") for r in rows})
            if h and h not in excluded
        ]
        kind = task_kind(task)
        allowed = place_hosts(kind, policy)
        if allowed is not None:
            if pin and pin not in allowed:
                why = f"kind {kind} runs only on {', '.join(allowed)}"
                return HostPick(None, f"no_host: {pin}({why})", {pin: why})
            scope = [pin] if pin else [h for h in allowed if h in all_scope]
            if not scope:
                why = f"kind {kind} runs only on {', '.join(allowed)} (none available)"
                return HostPick(None, f"no_host: {why}", {})
        else:
            scope = [pin] if pin else all_scope
    except Exception as e:  # noqa: BLE001 -- see docstring
        return HostPick(None, f"no_host: router error: {type(e).__name__}: {e}")
    first = policy.get("first_host", "contabo")
    can_spillover = bool(
        pin
        and (allowed is None or len(allowed) > 1)
        and not is_box_bound(task)
        and (
            pin == first
            or bool(task.get("allow_spillover"))
            or "override: spillover" in header(str(task.get("description") or "")).lower()
        )
    )
    running_jobs_map = _running_jobs_by_host()
    all_active_jobs = [j for js in (running_jobs_map or {}).values() for j in js]
    if all_active_jobs:
        gov = capacity.global_overlap_reason({**task, "kind": kind}, all_active_jobs, hosts=frozenset(configured))
        if gov:
            return HostPick(None, f"no_host: {gov}", {h: gov for h in scope})
    caller_provided_counts = counts_by_host is not None
    ctx = dict(task=task, policy=policy, registry=registry, known_project=known_project,
               now=now, pin=pin, reserve=reserve_exception, place_order=allowed, fit=mode,
               running_jobs_by_host=running_jobs_map, counts_by_host=counts_by_host)
    if hosts_rows is not None:
        shaped = [_hub_shape(r, registry, now) for r in rows]
        pick = _decide(shaped, scope, **ctx)
        if pick.host or not can_spillover or not _is_spillover_reason(pick.rejected.get(pin)):
            return pick
        no_move = move_excluded()
        other_rows = [r for r in shaped if r.get("host") != pin and r.get("host") not in excluded
                      and r.get("host") not in no_move]
        if not other_rows:
            return pick
        spill_scope = [h for h in (allowed if allowed is not None else all_scope)
                       if h == pin or (h in all_scope and h not in no_move)]
        spill = _decide(shaped, spill_scope, **ctx)
        return spill if spill.host or len(other_rows) > 0 else pick
    timeout = policy.get("probe_timeout_s", 10)
    probeable = [n for n in scope if n in configured]
    live: dict[str, dict] = {}
    probed: list[str] = []
    pick = None

    def _stage_counts(names: list[str]) -> dict[str, dict]:
        rc: dict[str, dict] = {}
        for h_name, h_row in live.items():
            facts = h_row.get("facts") if isinstance(h_row, dict) else None
            lc = facts.get("local_capacity") if isinstance(facts, dict) else None
            if isinstance(lc, dict):
                rc[h_name] = lc
        try:
            return capacity.count_running(names, now=now, remote_counts=rc or None)
        except Exception as exc:  # noqa: BLE001 -- fallback to legacy running count with explicit note
            return {
                h: {"slots_used": None, "unknown": True, "errors": [f"capacity_error:{type(exc).__name__}"]}
                for h in names
            }

    for stage in ([n for n in probeable if n == first], [n for n in probeable if n != first]):
        if not stage:
            continue
        live.update(_live_rows(stage, timeout))
        probed += stage
        stage_names = [n for n in scope if n in probed or n not in configured]
        if not caller_provided_counts:
            ctx["counts_by_host"] = _stage_counts(stage_names)
        pick = _decide(_merge_live(rows, live, registry, now), stage_names, **ctx)
        if pick.host:
            return pick
    if not caller_provided_counts and ctx["counts_by_host"] is None:
        ctx["counts_by_host"] = _stage_counts(scope)
    pick = pick or _decide(_merge_live(rows, live, registry, now), scope, **ctx)
    if not pick.host and can_spillover and _is_spillover_reason(pick.rejected.get(pin)):
        no_move = move_excluded()
        spill_scope = [n for n in (allowed if allowed is not None else all_scope)
                       if n == pin or (n in all_scope and n not in no_move)]
        extra_stage = [n for n in spill_scope if n in configured and n not in probed]
        if extra_stage:
            live.update(_live_rows(extra_stage, timeout))
            probed += extra_stage
        if not caller_provided_counts:
            ctx["counts_by_host"] = _stage_counts(spill_scope)
        pick = _decide(_merge_live(rows, live, registry, now), spill_scope, **ctx)
    return pick


def _decide(rows: list[dict], names: list[str], *, task: dict, policy: dict, registry: dict,
            known_project: bool, now: datetime, pin: str | None, reserve: bool,
            place_order: list[str] | None = None, fit: str = "percent",
            running_jobs_by_host: dict[str, list[dict]] | None = None,
            counts_by_host: dict[str, dict] | None = None) -> HostPick:
    from tools import host_fill
    needs, project = parse_needs(task.get("description")), task.get("project")
    path_project = PH_ORG_PROJECT if task.get("role") == "project_head" else project
    kind = task_kind(task)
    by_name = {r["host"]: r for r in rows if "host" in r}
    configured = set(registry)
    rejected: dict[str, str] = {}
    alive: list[dict] = []
    cpu_exception: set[str] = set()
    peak_evals: dict[str, dict] = {}
    fills: list[str] = []
    cap_fallbacks: list[str] = []
    for name in names:
        row = by_name.get(name)
        cap_info = (counts_by_host or {}).get(name) or ((row or {}).get("capacity") if isinstance(row, dict) else None)
        why = ("not in config/hosts.yaml" if name not in configured
               else _reject_reason(name, row, needs, path_project, known_project, now))
        if not why and name in configured and isinstance(cap_info, dict):
            cap_max = (row or {}).get("max_workers")
            if cap_info.get("unknown") is True:
                slots_min = cap_info.get("slots_min")
                if slots_min is not None and cap_max is not None and slots_min >= cap_max:
                    why = f"full, at least {slots_min}/{cap_max} (capacity)"
            else:
                slots = cap_info.get("slots_used")
                if slots is not None and cap_max is not None and slots >= cap_max:
                    why = f"full {slots}/{cap_max} (capacity)"
        if not why and name in configured:
            active_jobs = (
                (running_jobs_by_host or {}).get(name)
                or ((row or {}).get("active_jobs") if isinstance(row, dict) else None)
                or (cap_info.get("active_jobs") if isinstance(cap_info, dict) else None)
                or []
            )
            ov = capacity.overlap_reason({**task, "kind": kind}, active_jobs, host=name, now=now)
            if ov:
                why = ov
        if not why and name in configured:
            if fit == "peak":
                rjobs = running_jobs_by_host.get(name) if running_jobs_by_host is not None else None
                ev = evaluate_peak(name, row, task, policy, pin, now=now, running_jobs=rjobs)
                peak_evals[name] = ev
                why = ev["reason"]
                if ev["cpu_exception"]:
                    cpu_exception.add(name)
            else:
                why, used = _cap_reason(name, row, task, policy, pin)
                if used:
                    cpu_exception.add(name)
        facts = _fill_facts(row) if row else {}
        if row and any(facts.get(k) is not None for k in _FILL_KEYS):
            pct, highest, _ = host_fill.fill(facts, rounded=False)
            if pct is not None:
                warn_tag = " warn" if (peak_evals.get(name) or {}).get("warn") else ""
                fills.append(f"{name} {pct:.1f}% ({highest}){warn_tag}")
        if why:
            rejected[name] = why
        else:
            if row and not row.get("unanswered") and isinstance(cap_info, dict) and cap_info.get("unknown") is True:
                cap_fallbacks.append(name)
            alive.append(row)

    survivors: list[dict] = []
    if alive:
        try:
            usable, runners_err = role_runners(task), None
        except Exception as e:  # noqa: BLE001
            usable, runners_err = [], f"route error: {type(e).__name__}: {e}"
        for row in alive:
            has = _json_list(row.get("runners")) or []
            if set(has) & set(usable):
                survivors.append(row)
            else:
                rejected[row["host"]] = runners_err or (
                    f"no usable runner (role: {','.join(usable) or 'none ok'}"
                    f" · host: {','.join(has) or 'none'})")

    survivor_names = {r["host"] for r in survivors}
    cap_fallbacks = [h for h in cap_fallbacks if h in survivor_names]
    rej = " ".join(f"{h}({rejected[h]})" for h in names if h in rejected)
    seen = f" · fill: {' · '.join(fills)}" if fills else ""
    fb_note = (
        f" · capacity unreadable (fallback to running: {','.join(cap_fallbacks)})"
        if cap_fallbacks else ""
    )
    if not survivors:
        return HostPick(None, f"no_host: {rej or 'no hosts configured'}{seen}{fb_note}", rejected)

    first = policy.get("first_host", "contabo")

    def rank(r):
        if fit == "peak":
            ev = peak_evals[r["host"]]
            lpc = ev["load_per_core"]
            # Contabo first while its load_per_core is under 0.70 and it fits;
            # otherwise most RAM room after peak, then fewest running jobs.
            preferred = 0 if (r["host"] == first and lpc is not None and lpc < PEAK_CONTABO_LOAD_MAX) else 1
            ram_after = ev["ram_after_gb"] if ev["ram_after_gb"] is not None else -1.0
            disk_after = ev["disk_after_gb"] if ev["disk_after_gb"] is not None else -1.0
            return (preferred, -ram_after, r["running"], -disk_after, r["host"])
        # Placement table order wins when `kind` is set; otherwise Contabo first while
        # it passes, then lowest fill, fewest running workers, most free RAM, then name.
        pct = host_fill.fill(_fill_facts(r), rounded=False)[0]
        ram = r.get("ram_free_gb")
        pos = place_order.index(r["host"]) if place_order and r["host"] in place_order else (r["host"] != first)
        return (pos, float("inf") if pct is None else pct,
                r["running"], -(ram if ram is not None else -1.0), r["host"])

    best = min(survivors, key=rank)
    skip_slot = fit == "peak" and best["host"] == "contabo" and kind in CONTABO_ONLY_KINDS
    if best["host"] in cpu_exception and not skip_slot:
        try:
            free = _exception_slot(task.get("id"), reserve,
                                   (policy.get("cpu_exception") or {}).get("slot_ttl_s", 600))
            busy = "CPU exception slot busy"
        except Exception as e:  # noqa: BLE001 -- no hub, no proof the slot is free
            free, busy = False, f"CPU exception slot unreadable ({type(e).__name__})"
        if not free:
            rejected[best["host"]] = busy
            rej = " ".join(f"{h}({rejected[h]})" for h in names if h in rejected)
            return HostPick(None, f"no_host: {rej}{seen}", rejected)
    cap = best["max_workers"]
    warn_suffix = " · warn" if (fit == "peak" and peak_evals.get(best["host"], {}).get("warn")) else ""
    line = (f"host: {best['host']} · load {_num(best.get('load_per_core'), '.2f')}/core"
            f" · ram {_num(best.get('ram_free_gb'), '.1f')} GB"
            f" · running {best['running']}/{cap}"
            f" · rejected: {rej or 'none'}{seen}"
            + (" · CPU exception" if best["host"] in cpu_exception else "")
            + fb_note
            + warn_suffix)
    return HostPick(best["host"], line, rejected)


def _reject_reason(name: str, row: dict | None, needs: list[str],
                   project: str | None, known_project: bool,
                   now: datetime) -> str | None:
    """First of checks 1-4 (module docstring) that `name` fails, or None.
    Checks 5-6 (fill rules, runners) run only for hosts that got this far."""
    if row and row.get("unanswered"):
        return "status offline (no answer to the live probe)"
    why = _probe_problem(row, now)
    if why:
        return why
    status = (row.get("status") or "").strip().lower()
    if status in _NOT_ONLINE:
        return f"status {status}"
    provides = _json_list(row.get("provides")) or []
    lacking = [n for n in needs if n not in provides]
    if lacking:
        return f"provides lacks {', '.join(lacking)}"
    running, cap = row.get("running"), row.get("max_workers")
    if running is None or cap is None:
        return "running/max_workers unknown"
    if running >= cap:
        return f"full {running}/{cap}"
    if not known_project:
        return f"unknown project {project}"
    try:
        config.project_path_for_host(project, name)
    except ValueError:
        return f"no paths.{name} for {project}"
    return None
