#!/usr/bin/env python3
"""Zero-model AGY Cortex trajectory auto-healer & proactive `ph_fresh` rotator (#142).

Prevents and auto-recovers Project Head Shadow Tabs from Antigravity Cortex trajectory
corruption (`agent executor error: expected tool step at index N, got CORTEX_STEP_TYPE_ERROR_MESSAGE`)
and multi-thousand-step context bloat:

1. **Immediate Crash Auto-Heal (`reason = "cortex_step_error"`):**
   Detects `CORTEX_STEP_TYPE_ERROR_MESSAGE` / `expected tool step at index` in Paseo agent
   inspect output OR in the AGY conversation's `transcript.jsonl` tail, snapshots worktree
   status into `docs/plans/<project>-STATUS.md`, spawns a fresh Shadow Tab via `ph_fresh`
   (`allow_error_stop=True`), archives the corrupted chat, and alerts the owning C-level.

2. **Proactive Between-Wave Rotation (`reason = "proactive_step_threshold"`):**
   When an idle/stopped PH chat (`0` pending permissions) reaches `step_index >= 2800`
   (before bloating past `3,000+` / `6,000+` steps), rotates it cleanly between waves so
   the next wave starts with a fresh 0-step chat and lower cache-read token burn.
   Never interrupts a healthy `running` PH mid-turn.

CLI:
    bash scripts/hub/org-python.sh -m tools.ph_cortex_guard scan [--json]
    bash scripts/hub/org-python.sh -m tools.ph_cortex_guard heal [--dry-run] [--threshold 2800] [--json]
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.roles import PH_ROLE  # noqa: E402
from tools import paseo_ph, ph_fresh  # noqa: E402

PROACTIVE_STEP_THRESHOLD = 2800
MAX_TIMELINE_BYTES = 12 * 1024 * 1024
DEFAULT_EPHEMERAL_MAX_IDLE_S = 24 * 3600.0
STANDING_PH_SIDS = frozenset({"19240a71", "42d94121", "9981093b", "30807fdd", "7d219706"})
STANDING_PH_PROJECTS = frozenset({
    "ctodesk",
    "ctotools",
    "blackliquidity",
    "mypasakon",
    "expertadvisor",
    "cookierun",
    "projectmanager",
    "project_manager",
})
TAIL_READ_BYTES = 65536
SID_FILE_RE = re.compile(rf"^{re.escape(PH_ROLE)}-([0-9a-f]{{8}})\.paseo$")
REMOTE_FILE_RE = re.compile(rf"^{re.escape(PH_ROLE)}-([0-9a-f]{{8}})\.remote$")
CORTEX_ERROR_RE = re.compile(
    r"(?:expected tool step at index \d+,\s*got CORTEX_STEP_TYPE_ERROR_MESSAGE"
    r"|CORTEX_STEP_TYPE_ERROR_MESSAGE)",
    re.IGNORECASE,
)


def _default_brain_dir() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "brain"


def _read_tail_text(path: Path, max_bytes: int = TAIL_READ_BYTES) -> str:
    if not path.is_file():
        return ""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


def _scan_transcript(conv_id: str, brain_dir: Path) -> tuple[int, bool, str]:
    """Return `(max_step_index, has_cortex_error, error_snippet)` from transcript tail."""
    if not conv_id:
        return 0, False, ""
    tpath = brain_dir / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    tail = _read_tail_text(tpath)
    if not tail:
        return 0, False, ""
    max_step = 0
    snippet = ""
    for line in tail.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        step = event.get("step_index")
        if isinstance(step, int):
            max_step = max(max_step, step)
        kind = str(event.get("type", "")).upper()
        if kind not in {"ERROR", "ERROR_MESSAGE", "CORTEX_STEP_TYPE_ERROR_MESSAGE"}:
            continue
        match = CORTEX_ERROR_RE.search(line)
        if match:
            snippet = match.group(0)[:160]
    return max_step, bool(snippet), snippet


def _transcript_max_bytes(conv_id: str, brain_dir: Path) -> int:
    """Return largest transcript file size across transcript.jsonl and transcript_full.jsonl."""
    if not conv_id:
        return 0
    logs_dir = brain_dir / conv_id / ".system_generated" / "logs"
    best = 0
    for fname in ("transcript.jsonl", "transcript_full.jsonl"):
        p = logs_dir / fname
        try:
            if p.is_file():
                best = max(best, p.stat().st_size)
        except OSError:
            continue
    return best


def _default_inspect(agent_id: str) -> dict[str, Any] | None:
    res = paseo_ph._run("agent", "inspect", agent_id, "--json")
    if res is None or res.returncode != 0:
        return None
    parsed = paseo_ph._json(res.stdout)
    return parsed if isinstance(parsed, dict) else None


def _extract_paseo_error(info: dict[str, Any]) -> str:
    for key in ("lastError", "LastError", "error", "Error", "errorMessage", "ErrorMessage"):
        val = info.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            msg = str(val.get("message") or val.get("detail") or "")
            if msg.strip():
                return msg.strip()
    return ""


def inspect_ph(
    sid: str,
    *,
    locks_dir: Path | None = None,
    brain_dir: Path | None = None,
    threshold: int = PROACTIVE_STEP_THRESHOLD,
    max_timeline_bytes: int = MAX_TIMELINE_BYTES,
    inspect_fn: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Inspect one PH's Paseo agent + AGY transcript health (`0` LLM tokens)."""
    locks = Path(locks_dir) if locks_dir is not None else paseo_ph.LOCKS_DIR
    bdir = Path(brain_dir) if brain_dir is not None else _default_brain_dir()
    inspector = inspect_fn or _default_inspect

    agent_id = paseo_ph.read_claim(sid, locks, PH_ROLE) or ""
    proj_file = locks / f"{PH_ROLE}-{sid}.project"
    project = proj_file.read_text(encoding="utf-8").strip() if proj_file.is_file() else ""
    conv_id = ""
    conv_file = locks / f"{PH_ROLE}-{sid}.agy_conv"
    if conv_file.is_file():
        try:
            rec = json.loads(conv_file.read_text(encoding="utf-8"))
            if isinstance(rec, dict):
                conv_id = str(rec.get("conversation_id") or "").strip()
        except Exception:
            conv_id = ""

    out: dict[str, Any] = {
        "sid": sid,
        "project": project,
        "agent_id": agent_id,
        "conversation_id": conv_id,
        "status": "unknown",
        "archived": False,
        "max_step_index": 0,
        "has_cortex_error": False,
        "error_snippet": "",
        "action_needed": "none",
        "reason": "",
    }
    if not agent_id or not paseo_ph._ID_RE.fullmatch(agent_id):
        out["reason"] = "no_confirmed_claim"
        return out

    info = inspector(agent_id)
    if not isinstance(info, dict):
        out["reason"] = "inspect_unavailable"
        return out

    archived = bool(info.get("Archived") is True or info.get("archived") is True)
    status = str(info.get("Status") or info.get("status") or "").strip().lower()
    out["archived"] = archived
    out["status"] = status
    if archived:
        out["reason"] = "already_archived"
        return out

    paseo_err = _extract_paseo_error(info)
    max_step, tx_err, tx_snip = _scan_transcript(conv_id, bdir)
    tx_bytes = _transcript_max_bytes(conv_id, bdir)
    has_err = bool(CORTEX_ERROR_RE.search(paseo_err)) or tx_err
    out["max_step_index"] = max_step
    out["timeline_bytes"] = tx_bytes
    out["has_cortex_error"] = has_err
    out["error_snippet"] = (paseo_err or tx_snip)[:180]

    if status == "permission":
        out["reason"] = "pending_permission"
        return out

    if has_err:
        out["action_needed"] = "auto_heal"
        out["reason"] = "cortex_step_error"
        return out

    over_steps = max_step >= int(threshold)
    over_bytes = int(max_timeline_bytes) > 0 and tx_bytes >= int(max_timeline_bytes)
    if over_steps or over_bytes:
        if status in ph_fresh.IDLE_STATUSES:
            out["action_needed"] = "proactive_rotate"
            out["reason"] = (
                f"proactive_step_threshold({max_step}>={int(threshold)})"
                if over_steps
                else f"proactive_timeline_bytes({tx_bytes}>={int(max_timeline_bytes)})"
            )
        else:
            out["reason"] = f"above_threshold_but_busy({status},steps={max_step},bytes={tx_bytes})"
        return out

    out["reason"] = "healthy"
    return out


def discover_ph_sids(locks_dir: Path | None = None) -> list[str]:
    locks = Path(locks_dir) if locks_dir is not None else paseo_ph.LOCKS_DIR
    if not locks.is_dir():
        return []
    sids: list[str] = []
    for p in sorted(locks.iterdir()):
        m = SID_FILE_RE.match(p.name)
        if m:
            sids.append(m.group(1))
    return sids


def _worktree_snapshot_lines(root: Path) -> list[str]:
    wt_root = root / "worktrees"
    if not wt_root.is_dir():
        return []
    lines: list[str] = []
    for d in sorted(wt_root.iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)[:8]:
        if not d.is_dir():
            continue
        try:
            proc = subprocess.run(
                ["git", "-C", str(d), "status", "-sb"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                first = proc.stdout.strip().splitlines()
                dirty = len(first) - 1
                lines.append(f"- `worktrees/{d.name}`: `{first[0]}` (`{dirty}` uncommitted path(s))")
        except Exception:
            continue
    return lines


def _prepare_status_and_prompt(
    item: dict[str, Any],
    *,
    root: Path,
) -> tuple[Path, Path]:
    sid = str(item["sid"])
    project = str(item.get("project") or f"ph-{sid}").strip()
    plans_dir = root / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    status_path = plans_dir / f"{project.casefold()}-STATUS.md"

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    wt_lines = _worktree_snapshot_lines(root)
    wt_block = "\n".join(wt_lines) if wt_lines else "- (no active worktrees detected)"
    section = (
        f"\n## Auto `ph_fresh` Snapshot ({now_iso} · `{item['action_needed']}`)\n"
        f"- PH: `{PH_ROLE}-{sid}` (`{project}`) · old Paseo agent: `{item.get('agent_id')}`\n"
        f"- Reason: `{item.get('reason')}` · max_step_index: `{item.get('max_step_index')}`\n"
        f"- Error snippet: `{item.get('error_snippet') or 'none'}`\n"
        f"- Recent worktrees on disk:\n{wt_block}\n"
    )
    if status_path.is_file():
        prev = status_path.read_text(encoding="utf-8", errors="replace")
        status_path.write_text(prev.rstrip() + "\n" + section, encoding="utf-8")
    else:
        status_path.write_text(f"# {project} (`{PH_ROLE}-{sid}`) — STATUS\n" + section, encoding="utf-8")

    briefs_dir = root / "state" / "ph-briefs"
    briefs_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = briefs_dir / f"auto-ph-fresh-{sid}.md"
    prompt_body = (
        f"You are Project Head `{project}` (`{PH_ROLE}-{sid}`), freshly rotated via `ph_cortex_guard` "
        f"(`{item['action_needed']}`: `{item.get('reason')}`).\n\n"
        f"1. Read `roles/project_head.md` and `docs/plans/{status_path.name}` first.\n"
        "2. Check your mailbox (`bash scripts/hub/org-python.sh -m tools.letters list`) and latest brief "
        "in `state/ph-briefs/` for any in-flight assignment; all files in your `worktrees/` directory "
        "were preserved intact on disk.\n"
        "3. If an in-flight wave is open, finish and report its PR to your owning C-level; "
        "if no open assignment remains, stay idle cleanly (`0` extra turns).\n"
    )
    prompt_path.write_text(prompt_body, encoding="utf-8")
    return status_path, prompt_path


def _default_notify_owner(sid: str, locks_dir: Path, outcome: dict[str, Any]) -> None:
    try:
        lane, _owner_sid = ph_fresh._read_owner(sid, locks_dir)
        from lib import mailbox
        from tools import agent_transport

        target_sid = agent_transport._active_session_id(lane, locks_dir)
        if not target_sid:
            return
        is_crash = outcome.get("action_needed") == "auto_heal"
        body = (
            f"{'blocker' if is_crash else 'report'} · [ph_cortex_guard #142] "
            f"{outcome.get('action_needed')} rotated {PH_ROLE}-{sid} ({outcome.get('project')}): "
            f"{outcome.get('old_agent')} -> {outcome.get('new_agent')} "
            f"(reason={outcome.get('reason')}, steps={outcome.get('max_step_index')})."
        )
        mailbox.send(
            lane,
            target_sid,
            body,
            from_role="system",
            from_session_id="ph-cortex-guard",
            subject=f"ph_cortex_guard rotated {PH_ROLE}-{sid}",
            kind="blocker" if is_crash else "report",
            prio="urgent" if is_crash else "normal",
        )
    except Exception:
        pass


def auto_heal_or_rotate_all(
    *,
    locks_dir: Path | None = None,
    brain_dir: Path | None = None,
    root: Path = ROOT,
    threshold: int = PROACTIVE_STEP_THRESHOLD,
    max_timeline_bytes: int = MAX_TIMELINE_BYTES,
    dry_run: bool = False,
    inspect_fn: Callable[[str], dict[str, Any] | None] | None = None,
    fresh_fn: Callable[..., dict[str, Any]] | None = None,
    notify_fn: Callable[[str, Path, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Scan all local Paseo PHs and auto-heal Cortex crashes or proactively rotate idle >=threshold rooms."""
    locks = Path(locks_dir) if locks_dir is not None else paseo_ph.LOCKS_DIR
    bdir = Path(brain_dir) if brain_dir is not None else _default_brain_dir()
    runner = fresh_fn or ph_fresh.fresh
    notifier = notify_fn or _default_notify_owner

    scanned: list[dict[str, Any]] = []
    rotated: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for sid in discover_ph_sids(locks):
        item = inspect_ph(
            sid,
            locks_dir=locks,
            brain_dir=bdir,
            threshold=threshold,
            max_timeline_bytes=max_timeline_bytes,
            inspect_fn=inspect_fn,
        )
        scanned.append(item)
        if item["action_needed"] == "none":
            continue
        if dry_run:
            rotated.append({**item, "dry_run": True})
            continue
        try:
            status_path, prompt_path = _prepare_status_and_prompt(item, root=root)
            res = runner(
                sid,
                prompt_path,
                status_file=status_path,
                locks_dir=locks,
                root=root,
                allow_error_stop=(item["action_needed"] == "auto_heal"),
            )
            merged = {**item, **res}
            rotated.append(merged)
            notifier(sid, locks, merged)
        except Exception as exc:
            errors.append({"sid": sid, "action_needed": item["action_needed"], "error": str(exc)})

    return {
        "scanned_count": len(scanned),
        "rotated_count": len(rotated),
        "error_count": len(errors),
        "scanned": scanned,
        "rotated": rotated,
        "errors": errors,
    }


def _norm_project_name(name: str) -> str:
    return re.sub(r"[\s_-]+", "", str(name or "").strip().lower())


_STANDING_PROJECTS_NORM = frozenset(_norm_project_name(p) for p in STANDING_PH_PROJECTS)


def _parse_any_ts(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        if val <= 0:
            return None
        return val / 1000.0 if val > 1e12 else val
    s = str(value).strip()
    if not s:
        return None
    if s.isdigit():
        return _parse_any_ts(int(s))
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _last_activity_ts(
    sid: str,
    locks: Path,
    brain_dir: Path,
    info: dict[str, Any] | None,
) -> float | None:
    candidates: list[float] = []
    for ext in (".paseo", ".remote", ".agy_conv", ".host", ".uuid"):
        p = locks / f"{PH_ROLE}-{sid}{ext}"
        try:
            if p.is_file():
                candidates.append(p.stat().st_mtime)
        except OSError:
            continue
    conv_file = locks / f"{PH_ROLE}-{sid}.agy_conv"
    if conv_file.is_file():
        try:
            rec = json.loads(conv_file.read_text(encoding="utf-8"))
            conv_id = str(rec.get("conversation_id") or "").strip() if isinstance(rec, dict) else ""
            if conv_id:
                tpath = brain_dir / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
                if tpath.is_file():
                    candidates.append(tpath.stat().st_mtime)
        except (OSError, ValueError):
            pass
    if isinstance(info, dict):
        for key in (
            "lastActivityAt",
            "LastActivityAt",
            "updatedAt",
            "UpdatedAt",
            "lastMessageAt",
            "LastMessageAt",
        ):
            ts = _parse_any_ts(info.get(key))
            if ts is not None:
                candidates.append(ts)
    return max(candidates) if candidates else None


def sweep_idle_ephemeral_phs(
    *,
    max_idle_s: float = DEFAULT_EPHEMERAL_MAX_IDLE_S,
    locks_dir: Path | None = None,
    brain_dir: Path | None = None,
    dry_run: bool = False,
    inspect_fn: Callable[[str], dict[str, Any] | None] | None = None,
    closer_fn: Callable[[str], dict[str, Any]] | None = None,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Auto-close non-standing ephemeral Shadow Tabs idle > max_idle_s (default 24h) and prune orphan .remote locks."""
    locks = Path(locks_dir) if locks_dir is not None else paseo_ph.LOCKS_DIR
    if not locks.is_dir():
        return []
    bdir = Path(brain_dir) if brain_dir is not None else _default_brain_dir()
    inspector = inspect_fn or _default_inspect
    closer = closer_fn or paseo_ph.close_shadow_ph
    now = float(now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp())

    sids: set[str] = set()
    for p in locks.iterdir():
        m = SID_FILE_RE.match(p.name) or REMOTE_FILE_RE.match(p.name)
        if m:
            sids.add(m.group(1))

    actions: list[dict[str, Any]] = []
    for sid in sorted(sids):
        if sid in STANDING_PH_SIDS:
            continue
        proj_file = locks / f"{PH_ROLE}-{sid}.project"
        project = proj_file.read_text(encoding="utf-8").strip() if proj_file.is_file() else ""
        if project and _norm_project_name(project) in _STANDING_PROJECTS_NORM:
            continue

        paseo_file = locks / f"{PH_ROLE}-{sid}.paseo"
        remote_file = locks / f"{PH_ROLE}-{sid}.remote"
        host_file = locks / f"{PH_ROLE}-{sid}.host"
        uuid_file = locks / f"{PH_ROLE}-{sid}.uuid"

        # Case 1: orphan .remote lock with no .paseo and no .uuid lockfile
        if remote_file.is_file() and not paseo_file.is_file() and not uuid_file.is_file():
            try:
                idle_s = max(0.0, now - remote_file.stat().st_mtime)
            except OSError:
                continue
            if idle_s > max_idle_s:
                if not dry_run:
                    remote_file.unlink(missing_ok=True)
                    host_file.unlink(missing_ok=True)
                actions.append({
                    "action": "cleaned_orphan_remote",
                    "sid": sid,
                    "project": project,
                    "idle_hours": round(idle_s / 3600.0, 2),
                    "dry_run": bool(dry_run),
                })
            continue

        # Case 2: active/parked ephemeral PH lock -> inspect status & last activity
        agent_id = paseo_ph.read_claim(sid, locks, PH_ROLE) or ""
        info = inspector(agent_id) if (agent_id and paseo_ph._ID_RE.fullmatch(agent_id)) else None
        status = str((info or {}).get("Status") or (info or {}).get("status") or "").strip().lower()
        if status in ("running", "permission"):
            continue
        last_ts = _last_activity_ts(sid, locks, bdir, info)
        if last_ts is None:
            continue
        idle_s = max(0.0, now - last_ts)
        if idle_s <= max_idle_s:
            continue

        idle_h = round(idle_s / 3600.0, 2)
        if dry_run:
            actions.append({
                "action": "would_close_idle_ephemeral",
                "sid": sid,
                "project": project,
                "idle_hours": idle_h,
                "dry_run": True,
            })
            continue

        try:
            res = closer(sid)
        except Exception as exc:  # noqa: BLE001 -- keep loop resilient
            actions.append({
                "action": "close_failed",
                "sid": sid,
                "project": project,
                "idle_hours": idle_h,
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        if isinstance(res, dict) and res.get("closed") is True:
            remote_file.unlink(missing_ok=True)
            host_file.unlink(missing_ok=True)
            paseo_file.unlink(missing_ok=True)
            actions.append({
                "action": "closed_idle_ephemeral",
                "sid": sid,
                "project": project,
                "idle_hours": idle_h,
                "result": res,
            })
        else:
            actions.append({
                "action": "close_unverified",
                "sid": sid,
                "project": project,
                "idle_hours": idle_h,
                "result": res,
            })
    return actions


def tick(
    *,
    locks_dir: Path | None = None,
    brain_dir: Path | None = None,
    root: Path = ROOT,
    threshold: int = PROACTIVE_STEP_THRESHOLD,
    max_timeline_bytes: int = MAX_TIMELINE_BYTES,
    max_idle_s: float = DEFAULT_EPHEMERAL_MAX_IDLE_S,
    dry_run: bool = False,
    inspect_fn: Callable[[str], dict[str, Any] | None] | None = None,
    fresh_fn: Callable[..., dict[str, Any]] | None = None,
    closer_fn: Callable[[str], dict[str, Any]] | None = None,
    notify_fn: Callable[[str, Path, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Combined zero-model guard tick: Cortex auto-heal/rotate + >24h ephemeral Shadow Tab TTL sweep."""
    heal_res = auto_heal_or_rotate_all(
        locks_dir=locks_dir,
        brain_dir=brain_dir,
        root=root,
        threshold=threshold,
        max_timeline_bytes=max_timeline_bytes,
        dry_run=dry_run,
        inspect_fn=inspect_fn,
        fresh_fn=fresh_fn,
        notify_fn=notify_fn,
    )
    swept: list[dict[str, Any]] = []
    sweep_error = ""
    try:
        swept = sweep_idle_ephemeral_phs(
            max_idle_s=max_idle_s,
            locks_dir=locks_dir,
            brain_dir=brain_dir,
            dry_run=dry_run,
            inspect_fn=inspect_fn,
            closer_fn=closer_fn,
        )
    except Exception as exc:  # noqa: BLE001 -- never crash pm_watch
        sweep_error = f"{type(exc).__name__}: {exc}"
    return {**heal_res, "swept": swept, "sweep_error": sweep_error}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.ph_cortex_guard")
    sub = ap.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("scan", help="read-only scan of PH Paseo rooms and AGY step counts")
    ps.add_argument("--threshold", type=int, default=PROACTIVE_STEP_THRESHOLD)
    ps.add_argument("--json", action="store_true")

    ph = sub.add_parser("heal", help="auto-heal Cortex crashes and proactively rotate idle bloated PHs")
    ph.add_argument("--threshold", type=int, default=PROACTIVE_STEP_THRESHOLD)
    ph.add_argument("--dry-run", action="store_true")
    ph.add_argument("--json", action="store_true")

    sw = sub.add_parser("sweep", help="auto-close non-standing ephemeral Shadow Tabs idle > max-idle-hours")
    sw.add_argument("--max-idle-hours", type=float, default=24.0)
    sw.add_argument("--dry-run", action="store_true")
    sw.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if args.cmd == "sweep":
        actions = sweep_idle_ephemeral_phs(
            max_idle_s=float(args.max_idle_hours) * 3600.0,
            dry_run=bool(args.dry_run),
        )
        if args.json:
            print(json.dumps({"swept": actions}, ensure_ascii=False, indent=2))
        else:
            for row in actions:
                print(f"{row['action']} {PH_ROLE}-{row['sid']} ({row.get('project') or '?'}) idle={row.get('idle_hours')}h")
        return 0
    if args.cmd == "scan":
        res = auto_heal_or_rotate_all(threshold=args.threshold, dry_run=True)
    else:
        res = auto_heal_or_rotate_all(threshold=args.threshold, dry_run=bool(args.dry_run))

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for row in res["scanned"]:
            print(
                f"{PH_ROLE}-{row['sid']} ({row['project'] or '?'}) status={row['status']} "
                f"steps={row['max_step_index']} action={row['action_needed']} reason={row['reason']}"
            )
        if res["rotated"]:
            print(f"rotated: {len(res['rotated'])} (dry_run={args.cmd == 'scan' or getattr(args, 'dry_run', False)})")
    return 0 if res["error_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
