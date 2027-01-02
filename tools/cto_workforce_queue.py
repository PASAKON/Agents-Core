#!/usr/bin/env python3
"""D013 CTO Parallel Workforce Pilot — Priority Queue, DAG Scheduler & Stale Watchdog.

Spec: docs/plans/cto-216-d013-parallel-workforce-pilot.md
CEO Approval: Q-20270102-1407-7d8f (5/5, 0 USD, 14-day CTO-only pilot, >=30 verified tasks).

Hard guarantees:
- Zero network calls, zero paid API calls, zero automatic merging.
- <60s kill-switch via /etc/org-flags/d013-cto-pilot-enabled (non-symlink regular file).
- All queue/events writes use dir_fd + O_NOFOLLOW (0o750 dir, 0o640 files, atomic replace for JSON).
- Sensitive CTO-only paths refused unless cto_sensitive_draft_approved=True (forcing
  can_worker_merge=False and requires_ceo_runcard=True).
- Brief PII/secret gate scans briefs before enqueue/dispatch (reuses D010 scanner when importable
  plus built-in fallback patterns) and never echoes raw matched values.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import stat
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Collection

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_FLAG_FILE = Path("/etc/org-flags/d013-cto-pilot-enabled")
DEFAULT_QUEUE_FILE = ROOT / "state" / "patrol" / "cto_workforce_queue.json"
DEFAULT_EVENTS_FILE = ROOT / "state" / "patrol" / "cto_worker_events.jsonl"
DEFAULT_BRIEF_ROOTS: tuple[Path, ...] = (ROOT / "state" / "ph-briefs",)

SENSITIVE_CTO_ONLY_PREFIXES: tuple[str, ...] = (
    "tools/agy_permit.py",
    "roles/",
    "policies/agents.yaml",
    "AGENTS.md",
    "CLAUDE.md",
    "config/org-pipes.yaml",
    "scripts/hub/migrations/",
    "tools/cmo_daily_grant.py",
)

PRIORITY_ORDER: dict[str, int] = {
    "P0_CEO_LIVE": 0,
    "P1_BROKEN_PIPE": 1,
    "P2_APPROVED_BUILD": 2,
    "P3_CAPA_TECH_DEBT": 3,
}
URGENT_PRIORITIES: frozenset[str] = frozenset({"P0_CEO_LIVE", "P1_BROKEN_PIPE"})

VALID_STATES: frozenset[str] = frozenset({
    "queued",
    "ready",
    "dispatched",
    "ack_started",
    "pr_open",
    "ci_green",
    "in_review",
    "merged_live",
    "blocked_escalated",
    "cancelled",
})
ACTIVE_STATES: frozenset[str] = frozenset({
    "dispatched",
    "ack_started",
    "pr_open",
    "ci_green",
    "in_review",
})

PILOT_WINDOW_DAYS = 14
TARGET_VERIFIED_TASKS = 30
HOST_FILL_LIMIT_PCT = 90.0

_SAFE_ORG_TOKENS_RE = re.compile(
    r"\b(?:Q|QG|RUN|O)-\d{8}-\d{4}-[0-9a-fA-F]{4}\b"
    r"|\bPM-\d{8}-\d{3,4}\b"
    r"|\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?\b"
    r"|\b[0-9a-f]{40}\b"
)
_DIGIT_SEP_RE = re.compile(r"(?<=\d)[ \-]+(?=\d)")

_FALLBACK_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pem_header", re.compile(r"-{3,}\s*BEGIN\s+[A-Z0-9 ]+?\s*-{3,}", re.IGNORECASE)),
    ("bearer_token", re.compile(r"\bBearer\s+\S+", re.IGNORECASE)),
    ("auth_header", re.compile(r"\bAuthorization\s*[:=]\s*\S+", re.IGNORECASE)),
    ("cookie_header", re.compile(r"\bCookie\s*[:=]\s*\S+", re.IGNORECASE)),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_-]{8,}")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{12,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{16,}")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("handle", re.compile(r"(?<![A-Za-z0-9._%+-])@[A-Za-z0-9_.]{3,}")),
)
_FALLBACK_LONG_DIGITS_RE = re.compile(r"(?<!\d)\d{10,}(?!\d)")


def _now_utc_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def is_pilot_enabled(flag_file: Path = DEFAULT_FLAG_FILE) -> bool:
    """Return True only when ``flag_file`` is a non-symlink regular file containing ``true`` or ``1``."""
    try:
        st = os.lstat(flag_file)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(flag_file), flags)
    except OSError:
        return False
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return False
        raw = os.read(fd, 64).decode("utf-8", errors="replace").strip().lower()
    finally:
        os.close(fd)
    return raw in ("true", "1")


def _open_dir_safe(directory: Path, *, create: bool) -> int:
    if directory.is_symlink():
        raise ValueError("path_denied: symlink directory refused")
    if create:
        directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(directory, 0o750)
        except OSError:
            pass
    if directory.is_symlink():
        raise ValueError("path_denied: symlink directory refused")
    dir_fd = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(dir_fd)
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError("path_denied: not a directory")
    except Exception:
        os.close(dir_fd)
        raise
    return dir_fd


def _read_json_nofollow(path: Path) -> dict[str, Any]:
    if not path.exists() and not path.is_symlink():
        return {"schema_version": "1.0", "items": []}
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("path_denied: symlink queue file refused")
    dir_fd = _open_dir_safe(path.parent, create=False)
    try:
        fd = os.open(path.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("path_denied: queue path is not a regular file")
            with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as fh:
                raw = json.load(fh)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        raise ValueError("invalid queue JSON structure")
    return raw


def _atomic_write_json_0640(path: Path, data: dict[str, Any]) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("path_denied: symlink queue file refused")
    encoded = (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    dir_fd = _open_dir_safe(path.parent, create=True)
    tmp_name = f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        fd = os.open(
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o640,
            dir_fd=dir_fd,
        )
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("path_denied: temp file is not regular")
            os.fchmod(fd, 0o640)
            os.write(fd, encoded)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_name, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except Exception:
        try:
            os.unlink(tmp_name, dir_fd=dir_fd)
        except OSError:
            pass
        raise
    finally:
        os.close(dir_fd)


def _append_event_0640(events_file: Path, record: dict[str, Any]) -> None:
    if events_file.is_symlink() or events_file.parent.is_symlink():
        raise ValueError("path_denied: symlink events file refused")
    line = (json.dumps(record, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    dir_fd = _open_dir_safe(events_file.parent, create=True)
    try:
        fd = os.open(
            events_file.name,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
            0o640,
            dir_fd=dir_fd,
        )
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("path_denied: events path is not regular")
            os.fchmod(fd, 0o640)
            os.write(fd, line)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _read_events_nofollow(events_file: Path) -> list[dict[str, Any]]:
    if not events_file.exists() and not events_file.is_symlink():
        return []
    if events_file.is_symlink() or events_file.parent.is_symlink():
        raise ValueError("path_denied: symlink events file refused")
    dir_fd = _open_dir_safe(events_file.parent, create=False)
    try:
        fd = os.open(events_file.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("path_denied: events path is not regular")
            with os.fdopen(fd, "r", encoding="utf-8", closefd=False) as fh:
                lines = fh.read().splitlines()
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)
    out: list[dict[str, Any]] = []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def normalize_repo_path(raw: str) -> str:
    """Normalize a repo-relative path or directory prefix; rejects traversal."""
    s = str(raw or "").replace("\\", "/").strip()
    if not s:
        raise ValueError("empty touch path")
    is_dir = s.endswith("/")
    s = s.lstrip("./")
    while s.startswith("/"):
        s = s[1:]
    parts = [p for p in s.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"invalid touch path: {raw!r}")
    norm = "/".join(parts)
    return (norm + "/") if is_dir else norm


def paths_collide(a: str, b: str) -> bool:
    """True if two normalized repo-relative paths are equal or one prefixes the other."""
    na = normalize_repo_path(a).rstrip("/")
    nb = normalize_repo_path(b).rstrip("/")
    return na == nb or nb.startswith(na + "/") or na.startswith(nb + "/")


def touches_sensitive_cto_only(touches: Collection[str]) -> list[str]:
    """Return any touch paths falling under ``SENSITIVE_CTO_ONLY_PREFIXES``."""
    hits: list[str] = []
    for raw in touches:
        norm = normalize_repo_path(raw)
        clean = norm.rstrip("/")
        for pref in SENSITIVE_CTO_ONLY_PREFIXES:
            if pref.endswith("/"):
                pdir = pref.rstrip("/")
                if clean == pdir or clean.startswith(pdir + "/"):
                    hits.append(norm)
                    break
            else:
                if clean == pref or clean.startswith(pref + "/"):
                    hits.append(norm)
                    break
    return sorted(set(hits))


def _strip_safe_brief_tokens(text: str) -> str:
    return _SAFE_ORG_TOKENS_RE.sub("<SAFE_TOKEN>", text)


def scan_brief_text(text: str) -> list[str]:
    """Return sorted PII/secret rule names (never matched values). Safe org IDs/SHAs ignored."""
    if not text:
        return []
    scrubbed = _strip_safe_brief_tokens(text)
    hits: set[str] = set()
    try:
        from lib import d010_runcard_projection as d010  # noqa: PLC0415

        for tag in d010.scan_pii_or_secret(scrubbed):
            if tag == "sha1_hex40":
                continue
            hits.add(tag)
    except ImportError:
        pass
    for name, pat in _FALLBACK_PII_PATTERNS:
        if pat.search(scrubbed):
            hits.add(name)
    collapsed = _DIGIT_SEP_RE.sub("", scrubbed)
    if _FALLBACK_LONG_DIGITS_RE.search(collapsed):
        hits.add("long_digits")
    return sorted(hits)


def read_and_validate_brief(
    brief_path: str | Path,
    *,
    allowed_brief_roots: tuple[Path, ...] = DEFAULT_BRIEF_ROOTS,
) -> Path:
    """Resolve ``brief_path`` safely (no symlinks, inside allowed roots) and scan for PII/secrets."""
    raw = Path(brief_path)
    if not str(brief_path).strip():
        raise ValueError("path_denied: empty brief_path")
    if raw.is_symlink():
        raise ValueError("path_denied: symlink brief refused")
    resolved = raw.resolve()
    if not any(resolved.is_relative_to(root.resolve()) for root in allowed_brief_roots):
        raise ValueError("path_denied: brief outside allowed_brief_roots")
    dir_fd = _open_dir_safe(resolved.parent, create=False)
    try:
        fd = os.open(resolved.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("path_denied: brief is not a regular file")
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace", closefd=False) as fh:
                content = fh.read()
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)
    hits = scan_brief_text(content)
    if hits:
        raise ValueError("brief_pii_or_secret: " + ",".join(hits))
    return resolved


def _item_active_collisions(item: dict[str, Any], other_items: list[dict[str, Any]]) -> list[str]:
    proj = item["project_id"]
    my_touches = item.get("touches") or []
    clashes: list[str] = []
    for other in other_items:
        if other["project_id"] != proj:
            continue
        for t1 in my_touches:
            for t2 in other.get("touches") or []:
                if paths_collide(t1, t2):
                    clashes.append(other["queue_id"])
                    break
            if other["queue_id"] in clashes:
                break
    return sorted(set(clashes))


def _record_event(
    events_file: Path,
    event_name: str,
    item: dict[str, Any],
    *,
    ts: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "event": event_name,
        "ts_utc": ts,
        "queue_id": item["queue_id"],
        "order_id": item["order_id"],
        "project_id": item["project_id"],
        "task_id": item["task_id"],
        "priority_class": item["priority_class"],
        "state": item["state"],
        "assigned_worker": item.get("assigned_worker"),
        "retry_count": int(item.get("retry_count") or 0),
    }
    if extra:
        ev.update(extra)
    _append_event_0640(events_file, ev)
    return ev


def enqueue_item(
    *,
    queue_file: Path = DEFAULT_QUEUE_FILE,
    events_file: Path = DEFAULT_EVENTS_FILE,
    queue_id: str | None = None,
    order_id: str,
    project_id: str,
    task_id: str,
    priority_class: str,
    touches: list[str],
    depends_on: list[str] | None = None,
    runner_capability: str = "contabo_ph",
    est_minutes: int = 30,
    brief_path: str | None = None,
    assigned_worker: str | None = None,
    cto_sensitive_draft_approved: bool = False,
    allowed_brief_roots: tuple[Path, ...] = DEFAULT_BRIEF_ROOTS,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if priority_class not in PRIORITY_ORDER:
        raise ValueError(f"invalid priority_class: {priority_class!r}")
    norm_touches = [normalize_repo_path(t) for t in touches]
    if not norm_touches:
        raise ValueError("touches must be non-empty")

    sensitive_hits = touches_sensitive_cto_only(norm_touches)
    if sensitive_hits and not cto_sensitive_draft_approved:
        raise ValueError("sensitive_cto_only: " + ",".join(sensitive_hits))

    resolved_brief: str | None = None
    if brief_path is not None and str(brief_path).strip():
        resolved_brief = str(read_and_validate_brief(brief_path, allowed_brief_roots=allowed_brief_roots))

    ts = now_utc or _now_utc_iso()
    data = _read_json_nofollow(queue_file)
    qid = queue_id or f"QITEM-{uuid.uuid4().hex[:8]}"
    if any(it.get("queue_id") == qid for it in data["items"]):
        raise ValueError(f"duplicate queue_id: {qid}")

    item: dict[str, Any] = {
        "queue_id": qid,
        "order_id": str(order_id).strip(),
        "project_id": str(project_id).strip(),
        "task_id": str(task_id).strip(),
        "priority_class": priority_class,
        "depends_on": [str(d).strip() for d in (depends_on or []) if str(d).strip()],
        "touches": norm_touches,
        "runner_capability": str(runner_capability).strip() or "contabo_ph",
        "est_minutes": int(est_minutes),
        "brief_path": resolved_brief,
        "assigned_worker": assigned_worker,
        "state": "queued",
        "retry_count": 0,
        "cto_sensitive_draft_approved": bool(cto_sensitive_draft_approved),
        "can_worker_merge": False if sensitive_hits else False,
        "requires_ceo_runcard": bool(sensitive_hits),
        "created_at_utc": ts,
        "updated_at_utc": ts,
        "dispatched_at_utc": None,
        "merged_at_utc": None,
        "first_pass_ci_ok": None,
    }
    data["items"].append(item)
    _atomic_write_json_0640(queue_file, data)
    _record_event(events_file, "ENQUEUED", item, ts=ts)
    return item


def transition_item(
    queue_id: str,
    new_state: str,
    *,
    queue_file: Path = DEFAULT_QUEUE_FILE,
    events_file: Path = DEFAULT_EVENTS_FILE,
    assigned_worker: str | None = None,
    first_pass_ci_ok: bool | None = None,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if new_state not in VALID_STATES:
        raise ValueError(f"invalid state: {new_state!r}")
    ts = now_utc or _now_utc_iso()
    data = _read_json_nofollow(queue_file)
    target = next((it for it in data["items"] if it.get("queue_id") == queue_id), None)
    if target is None:
        raise ValueError(f"unknown queue_id: {queue_id!r}")
    prev_state = target["state"]
    target["state"] = new_state
    target["updated_at_utc"] = ts
    if assigned_worker is not None:
        target["assigned_worker"] = assigned_worker
    if first_pass_ci_ok is not None:
        target["first_pass_ci_ok"] = bool(first_pass_ci_ok)
    if new_state == "dispatched" and not target.get("dispatched_at_utc"):
        target["dispatched_at_utc"] = ts
    if new_state == "merged_live":
        target["merged_at_utc"] = ts
    _atomic_write_json_0640(queue_file, data)
    _record_event(events_file, new_state.upper(), target, ts=ts, extra={"prev_state": prev_state})
    return target


def next_ready_items(
    *,
    queue_file: Path = DEFAULT_QUEUE_FILE,
    events_file: Path = DEFAULT_EVENTS_FILE,
    flag_file: Path = DEFAULT_FLAG_FILE,
    ignore_flag: bool = False,
    max_pool_workers: int = 4,
    max_wip_per_project: int = 2,
    reserved_urgent_slots: int = 1,
    host_fill_pct: float = 0.0,
    allowed_brief_roots: tuple[Path, ...] = DEFAULT_BRIEF_ROOTS,
    mark_dispatched: bool = False,
    now_utc: str | None = None,
) -> dict[str, Any]:
    if not ignore_flag and not is_pilot_enabled(flag_file):
        return {"ok": True, "enabled": False, "mode": "pilot_disabled", "selected": [], "skipped": []}
    if float(host_fill_pct) >= HOST_FILL_LIMIT_PCT:
        return {
            "ok": True,
            "enabled": True,
            "selected": [],
            "skipped": [],
            "blocked_reason": "host_fill_limit_90",
        }

    data = _read_json_nofollow(queue_file)
    items: list[dict[str, Any]] = data["items"]
    by_id = {it["queue_id"]: it for it in items}
    active_items = [it for it in items if it.get("state") in ACTIVE_STATES]
    active_total = len(active_items)
    non_urgent_active = sum(1 for it in active_items if it.get("priority_class") not in URGENT_PRIORITIES)
    non_urgent_cap = max(0, int(max_pool_workers) - int(reserved_urgent_slots))

    active_by_project: dict[str, int] = {}
    project_dispatch_count: dict[str, int] = {}
    for it in items:
        pid = it["project_id"]
        if it.get("state") in ACTIVE_STATES:
            active_by_project[pid] = active_by_project.get(pid, 0) + 1
        if it.get("dispatched_at_utc") or it.get("state") in ACTIVE_STATES or it.get("state") == "merged_live":
            project_dispatch_count[pid] = project_dispatch_count.get(pid, 0) + 1

    remaining = [it for it in items if it.get("state") in ("queued", "ready")]
    selected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    in_flight = list(active_items)
    ts = now_utc or _now_utc_iso()

    while remaining and active_total < int(max_pool_workers):
        remaining.sort(
            key=lambda it: (
                PRIORITY_ORDER.get(it["priority_class"], 99),
                active_by_project.get(it["project_id"], 0),
                project_dispatch_count.get(it["project_id"], 0),
                str(it.get("created_at_utc") or ""),
                str(it.get("queue_id") or ""),
            )
        )
        picked_idx: int | None = None
        for idx, cand in enumerate(remaining):
            qid = cand["queue_id"]
            proj = cand["project_id"]
            prio = cand["priority_class"]
            if prio not in URGENT_PRIORITIES and non_urgent_active >= non_urgent_cap:
                continue
            if active_by_project.get(proj, 0) >= int(max_wip_per_project):
                continue
            sens = touches_sensitive_cto_only(cand.get("touches") or [])
            if sens and not cand.get("cto_sensitive_draft_approved"):
                skipped.append({"queue_id": qid, "reason": "sensitive_cto_only"})
                continue
            deps = cand.get("depends_on") or []
            if any((d not in by_id or by_id[d].get("state") != "merged_live") for d in deps):
                skipped.append({"queue_id": qid, "reason": "waiting_dependencies"})
                continue
            clashes = _item_active_collisions(cand, in_flight)
            if clashes:
                skipped.append({"queue_id": qid, "reason": "path_collision", "conflicts_with": clashes})
                continue
            bp = cand.get("brief_path")
            if bp:
                try:
                    read_and_validate_brief(bp, allowed_brief_roots=allowed_brief_roots)
                except ValueError as exc:
                    skipped.append({"queue_id": qid, "reason": str(exc)})
                    continue
            picked_idx = idx
            break

        if picked_idx is None:
            break
        chosen = remaining.pop(picked_idx)
        in_flight.append(chosen)
        active_total += 1
        proj = chosen["project_id"]
        active_by_project[proj] = active_by_project.get(proj, 0) + 1
        project_dispatch_count[proj] = project_dispatch_count.get(proj, 0) + 1
        if chosen["priority_class"] not in URGENT_PRIORITIES:
            non_urgent_active += 1
        if mark_dispatched:
            chosen["state"] = "dispatched"
            chosen["updated_at_utc"] = ts
            chosen["dispatched_at_utc"] = ts
            _record_event(events_file, "DISPATCHED", chosen, ts=ts)
        selected.append(dict(chosen))

    if mark_dispatched and selected:
        _atomic_write_json_0640(queue_file, data)

    # Deduplicate skipped entries keeping first reason per queue_id.
    seen_skip: set[str] = set()
    uniq_skipped: list[dict[str, Any]] = []
    sel_ids = {s["queue_id"] for s in selected}
    for entry in skipped:
        qid = entry["queue_id"]
        if qid in sel_ids or qid in seen_skip:
            continue
        seen_skip.add(qid)
        uniq_skipped.append(entry)

    return {
        "ok": True,
        "enabled": True,
        "selected": selected,
        "skipped": uniq_skipped,
        "blocked_reason": None,
        "active_after": active_total,
    }


def check_stale_workers(
    *,
    queue_file: Path = DEFAULT_QUEUE_FILE,
    events_file: Path = DEFAULT_EVENTS_FILE,
    flag_file: Path = DEFAULT_FLAG_FILE,
    ignore_flag: bool = False,
    now_utc: str | None = None,
    no_start_minutes: float = 12.0,
    hung_turn_minutes: float = 35.0,
    max_retries: int = 1,
) -> dict[str, Any]:
    if not ignore_flag and not is_pilot_enabled(flag_file):
        return {"ok": True, "enabled": False, "mode": "pilot_disabled", "actions": []}
    ts = now_utc or _now_utc_iso()
    now_dt = parse_utc(ts)
    if now_dt is None:
        raise ValueError(f"invalid now_utc: {now_utc!r}")

    data = _read_json_nofollow(queue_file)
    actions: list[dict[str, Any]] = []
    changed = False

    for item in data["items"]:
        state = item.get("state")
        stale_kind: str | None = None
        elapsed_min: float | None = None
        if state == "dispatched":
            ref_dt = parse_utc(item.get("dispatched_at_utc") or item.get("updated_at_utc"))
            if ref_dt is not None:
                elapsed_min = (now_dt - ref_dt).total_seconds() / 60.0
                if elapsed_min > float(no_start_minutes):
                    stale_kind = "stale_no_start"
        elif state in ("ack_started", "in_review"):
            ref_dt = parse_utc(item.get("updated_at_utc"))
            if ref_dt is not None:
                elapsed_min = (now_dt - ref_dt).total_seconds() / 60.0
                if elapsed_min > float(hung_turn_minutes):
                    stale_kind = "stale_hung_turn"
        if stale_kind is None:
            continue

        retries = int(item.get("retry_count") or 0)
        if retries < int(max_retries):
            item["retry_count"] = retries + 1
            item["updated_at_utc"] = ts
            action = "reroute_once"
            _record_event(
                events_file,
                "STALE_REROUTE_RECOMMENDED",
                item,
                ts=ts,
                extra={"stale_kind": stale_kind, "elapsed_minutes": round(elapsed_min or 0.0, 2)},
            )
        else:
            item["state"] = "blocked_escalated"
            item["updated_at_utc"] = ts
            action = "halt_and_escalate_cto"
            _record_event(
                events_file,
                "STALE_HALTED_ESCALATE_CTO",
                item,
                ts=ts,
                extra={"stale_kind": stale_kind, "elapsed_minutes": round(elapsed_min or 0.0, 2)},
            )
        changed = True
        actions.append({
            "queue_id": item["queue_id"],
            "stale_kind": stale_kind,
            "elapsed_minutes": round(elapsed_min or 0.0, 2),
            "action": action,
            "retry_count": item["retry_count"],
            "state": item["state"],
        })

    if changed:
        _atomic_write_json_0640(queue_file, data)
    return {"ok": True, "enabled": True, "checked_at_utc": ts, "actions": actions}


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * (pct / 100.0)
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo), 2)


def compute_pilot_metrics(
    *,
    queue_file: Path = DEFAULT_QUEUE_FILE,
    events_file: Path = DEFAULT_EVENTS_FILE,
) -> dict[str, Any]:
    data = _read_json_nofollow(queue_file)
    events = _read_events_nofollow(events_file)
    items: list[dict[str, Any]] = data["items"]

    merged = [it for it in items if it.get("state") == "merged_live"]
    ci_measured = [it for it in merged if isinstance(it.get("first_pass_ci_ok"), bool)]
    ci_ok = sum(1 for it in ci_measured if it["first_pass_ci_ok"] is True)
    wall_mins: list[float] = []
    for it in merged:
        d_dt = parse_utc(it.get("dispatched_at_utc"))
        m_dt = parse_utc(it.get("merged_at_utc"))
        if d_dt is not None and m_dt is not None and m_dt >= d_dt:
            wall_mins.append((m_dt - d_dt).total_seconds() / 60.0)

    stale_reroutes = sum(1 for ev in events if ev.get("event") == "STALE_REROUTE_RECOMMENDED")

    def _group(key_name: str) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for it in items:
            k = str(it.get(key_name) or "unassigned")
            row = out.setdefault(k, {"total": 0, "active": 0, "merged_live": 0, "blocked_escalated": 0})
            row["total"] += 1
            st = it.get("state")
            if st in ACTIVE_STATES:
                row["active"] += 1
            elif st == "merged_live":
                row["merged_live"] += 1
            elif st == "blocked_escalated":
                row["blocked_escalated"] += 1
        return dict(sorted(out.items()))

    return {
        "pilot_window_days": PILOT_WINDOW_DAYS,
        "target_verified_tasks": TARGET_VERIFIED_TASKS,
        "merged_live_count": len(merged),
        "target_met": len(merged) >= TARGET_VERIFIED_TASKS,
        "first_pass_ci_rate": round(ci_ok / len(ci_measured), 4) if ci_measured else None,
        "median_wall_minutes": _percentile(wall_mins, 50.0),
        "p90_wall_minutes": _percentile(wall_mins, 90.0),
        "active_wip_count": sum(1 for it in items if it.get("state") in ACTIVE_STATES),
        "blocked_escalated_count": sum(1 for it in items if it.get("state") == "blocked_escalated"),
        "stale_reroute_count": stale_reroutes,
        "by_priority": _group("priority_class"),
        "by_project": _group("project_id"),
        "by_worker": _group("assigned_worker"),
    }


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.cto_workforce_queue", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def _add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--queue-file", type=Path, default=DEFAULT_QUEUE_FILE)
        p.add_argument("--events-file", type=Path, default=DEFAULT_EVENTS_FILE)
        p.add_argument("--flag-file", type=Path, default=DEFAULT_FLAG_FILE)
        p.add_argument("--ignore-flag", action="store_true")
        p.add_argument("--json", action="store_true")

    p_enq = sub.add_parser("enqueue")
    _add_common(p_enq)
    p_enq.add_argument("--queue-id", default=None)
    p_enq.add_argument("--order-id", required=True)
    p_enq.add_argument("--project-id", required=True)
    p_enq.add_argument("--task-id", required=True)
    p_enq.add_argument("--priority", required=True, choices=sorted(PRIORITY_ORDER.keys()))
    p_enq.add_argument("--touch", dest="touches", action="append", required=True)
    p_enq.add_argument("--depends-on", action="append", default=[])
    p_enq.add_argument("--runner-capability", default="contabo_ph")
    p_enq.add_argument("--est-minutes", type=int, default=30)
    p_enq.add_argument("--brief-path", default=None)
    p_enq.add_argument("--assigned-worker", default=None)
    p_enq.add_argument("--cto-sensitive-draft-approved", action="store_true")

    p_tr = sub.add_parser("transition")
    _add_common(p_tr)
    p_tr.add_argument("--queue-id", required=True)
    p_tr.add_argument("--state", required=True, choices=sorted(VALID_STATES))
    p_tr.add_argument("--assigned-worker", default=None)
    p_tr.add_argument("--first-pass-ci-ok", choices=("true", "false"), default=None)
    p_tr.add_argument("--now-utc", default=None)

    p_nr = sub.add_parser("next-ready")
    _add_common(p_nr)
    p_nr.add_argument("--max-pool-workers", type=int, default=4)
    p_nr.add_argument("--max-wip-per-project", type=int, default=2)
    p_nr.add_argument("--reserved-urgent-slots", type=int, default=1)
    p_nr.add_argument("--host-fill-pct", type=float, default=0.0)
    p_nr.add_argument("--dispatch", action="store_true")
    p_nr.add_argument("--now-utc", default=None)

    p_sc = sub.add_parser("stale-check")
    _add_common(p_sc)
    p_sc.add_argument("--now-utc", default=None)
    p_sc.add_argument("--no-start-minutes", type=float, default=12.0)
    p_sc.add_argument("--hung-turn-minutes", type=float, default=35.0)
    p_sc.add_argument("--max-retries", type=int, default=1)

    p_m = sub.add_parser("metrics")
    _add_common(p_m)

    p_st = sub.add_parser("status")
    _add_common(p_st)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "enqueue":
            item = enqueue_item(
                queue_file=args.queue_file,
                events_file=args.events_file,
                queue_id=args.queue_id,
                order_id=args.order_id,
                project_id=args.project_id,
                task_id=args.task_id,
                priority_class=args.priority,
                touches=args.touches,
                depends_on=args.depends_on,
                runner_capability=args.runner_capability,
                est_minutes=args.est_minutes,
                brief_path=args.brief_path,
                assigned_worker=args.assigned_worker,
                cto_sensitive_draft_approved=args.cto_sensitive_draft_approved,
            )
            _emit({"ok": True, "item": item}, args.json)
        elif args.cmd == "transition":
            fp_ci = None if args.first_pass_ci_ok is None else (args.first_pass_ci_ok == "true")
            item = transition_item(
                args.queue_id,
                args.state,
                queue_file=args.queue_file,
                events_file=args.events_file,
                assigned_worker=args.assigned_worker,
                first_pass_ci_ok=fp_ci,
                now_utc=args.now_utc,
            )
            _emit({"ok": True, "item": item}, args.json)
        elif args.cmd == "next-ready":
            res = next_ready_items(
                queue_file=args.queue_file,
                events_file=args.events_file,
                flag_file=args.flag_file,
                ignore_flag=args.ignore_flag,
                max_pool_workers=args.max_pool_workers,
                max_wip_per_project=args.max_wip_per_project,
                reserved_urgent_slots=args.reserved_urgent_slots,
                host_fill_pct=args.host_fill_pct,
                mark_dispatched=args.dispatch,
                now_utc=args.now_utc,
            )
            _emit(res, args.json)
        elif args.cmd == "stale-check":
            res = check_stale_workers(
                queue_file=args.queue_file,
                events_file=args.events_file,
                flag_file=args.flag_file,
                ignore_flag=args.ignore_flag,
                now_utc=args.now_utc,
                no_start_minutes=args.no_start_minutes,
                hung_turn_minutes=args.hung_turn_minutes,
                max_retries=args.max_retries,
            )
            _emit(res, args.json)
        elif args.cmd == "metrics":
            _emit(compute_pilot_metrics(queue_file=args.queue_file, events_file=args.events_file), args.json)
        elif args.cmd == "status":
            data = _read_json_nofollow(args.queue_file)
            _emit(
                {
                    "ok": True,
                    "enabled": is_pilot_enabled(args.flag_file),
                    "total_items": len(data["items"]),
                    "items": data["items"],
                },
                args.json,
            )
    except ValueError as exc:
        _emit({"ok": False, "error": str(exc)}, args.json)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
