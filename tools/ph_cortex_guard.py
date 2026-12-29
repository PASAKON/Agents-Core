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
TAIL_READ_BYTES = 65536
SID_FILE_RE = re.compile(rf"^{re.escape(PH_ROLE)}-([0-9a-f]{{8}})\.paseo$")
STEP_INDEX_RE = re.compile(r'"step_index"\s*:\s*(\d+)')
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
    steps = [int(m.group(1)) for m in STEP_INDEX_RE.finditer(tail)]
    max_step = max(steps) if steps else 0
    m_err = CORTEX_ERROR_RE.search(tail)
    return max_step, bool(m_err), (m_err.group(0)[:160] if m_err else "")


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
    raw_dump = json.dumps(info, ensure_ascii=False)
    m = CORTEX_ERROR_RE.search(raw_dump)
    return m.group(0) if m else ""


def inspect_ph(
    sid: str,
    *,
    locks_dir: Path | None = None,
    brain_dir: Path | None = None,
    threshold: int = PROACTIVE_STEP_THRESHOLD,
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
    has_err = bool(CORTEX_ERROR_RE.search(paseo_err)) or tx_err
    out["max_step_index"] = max_step
    out["has_cortex_error"] = has_err
    out["error_snippet"] = (paseo_err or tx_snip)[:180]

    if status == "permission":
        out["reason"] = "pending_permission"
        return out

    if has_err:
        out["action_needed"] = "auto_heal"
        out["reason"] = "cortex_step_error"
        return out

    if max_step >= int(threshold):
        if status in ph_fresh.IDLE_STATUSES:
            out["action_needed"] = "proactive_rotate"
            out["reason"] = f"proactive_step_threshold({max_step}>={int(threshold)})"
        else:
            out["reason"] = f"above_threshold_but_busy({status},steps={max_step})"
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

    args = ap.parse_args(argv)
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
