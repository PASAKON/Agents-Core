"""Open a fresh Paseo chat for an existing Project Head, keeping its sid and workspace.

    bash scripts/hub/org-python.sh -m tools.ph_fresh <sid> --prompt-file <path>

Replaces the old chat safely:
- Paseo only (refuses without a confirmed UUID claim for project_head-<sid>).
- Refuses when the chat is busy, has a pending permission request, has no workspace
  id (a PH must stay a tab inside its C-level's workspace, never a new top-level
  room), or has no STATUS file newer than the chat's last activity.
- Restores the claim to the old agent id and leaves the old chat unarchived if
  launching the new chat fails or cannot be confirmed.
- Always appends the command-safety rules to the opening prompt.
- Archives the old chat only after the new chat is confirmed and claimed.
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.roles import PH_ROLE  # noqa: E402
from tools import paseo_names, paseo_ph, spawn_ph  # noqa: E402

SID_RE = re.compile(r"[0-9a-f]{8}")
IDLE_STATUSES = frozenset({"idle", "closed", "error", "stopped"})
STATUS_MAX_AGE_S = 15 * 60
_TS_KEYS = (
    "UpdatedAt", "updatedAt",
    "LastActivityAt", "lastActivityAt",
    "LastMessageAt", "lastMessageAt",
    "LastActiveAt", "lastActiveAt",
)
_WS_KEYS = ("workspaceId", "WorkspaceId")
_PERM_KEYS = ("pendingPermissions", "PendingPermissions")

COMMAND_RULES = (
    "\n\n## Command rules (always attached by ph_fresh)\n"
    "- Read config/agy-settings-contabo.json once before running commands.\n"
    "- Run ONE plain command per call: no &&, no ;, no newlines, no $, ( ), ||, or 2>/dev/null; "
    "use single quotes; pipe only to | head or | tail.\n"
    "- Do NOT run git sparse-checkout or git checkout. Ask CTO (one blocker letter) for new worktrees.\n"
    "- Read and edit files with your file tools, not the shell. Write only in worktrees/ and docs/plans/.\n"
    "- If a command is outside the allow-list, stop and send one blocker letter to your owner; "
    "do not work around it.\n"
)


class Refused(Exception):
    """No new chat was started and the old chat was left untouched."""


def _parse_ts(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) / 1000.0 if value > 1e12 else float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _last_activity(info: dict, row: dict | None) -> float | None:
    best: float | None = None
    for src in (info, row or {}):
        for key in _TS_KEYS:
            ts = _parse_ts(src.get(key))
            if ts is not None and (best is None or ts > best):
                best = ts
    return best


def _workspace_id(info: dict, row: dict | None) -> str | None:
    for src in (info, row or {}):
        for key in _WS_KEYS:
            val = src.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _pending_permissions(aid: str, info: dict) -> str | None:
    for key in _PERM_KEYS:
        val = info.get(key)
        if isinstance(val, list) and val:
            return f"{len(val)} pending permission(s) on agent"
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return f"{int(val)} pending permission(s) on agent"
    r = paseo_ph._run("permit", "ls", "--json")
    if r is None or r.returncode != 0:
        return "unknown pending permissions (permit ls failed)"
    rows = paseo_ph._json(r.stdout)
    if not isinstance(rows, list):
        return "unknown pending permissions (permit ls returned invalid data)"
    for item in rows:
        if not isinstance(item, dict):
            continue
        target = str(item.get("agentId") or item.get("agent") or "")
        if target and (target == aid or aid.startswith(target)):
            return f"pending permission request {item.get('id') or item.get('requestId') or '?'}"
    return None


def _resolve_status_file(project: str, sid: str, explicit: Path | None, root: Path) -> Path | None:
    if explicit is not None:
        return explicit if explicit.is_file() else None
    candidates = (
        root / "docs" / "plans" / f"{project.casefold()}-STATUS.md",
        root / "docs" / "plans" / f"{project}-STATUS.md",
        root / "state" / "handoff" / f"{PH_ROLE}-{sid}.md",
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def _read_owner(sid: str, locks_dir: Path) -> tuple[str, str]:
    from lib.roles import current_lane_clevel, parse_spawned_by
    path = locks_dir / f"{PH_ROLE}-{sid}.spawned_by"
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise Refused(f"cannot read owner record {path.name}") from e
    parsed = parse_spawned_by(raw)
    if parsed is None:
        raise Refused(f"invalid owner record in {path.name}: {raw!r}")
    lane, old_sid = parsed
    current_sid = current_lane_clevel(lane, locks_dir)
    return lane, current_sid or old_sid


def _engine(project: str, info: dict) -> tuple[str, str | None, str | None, str]:
    provider = str(info.get("Provider") or info.get("provider") or "").strip().lower()
    model = str(info.get("Model") or info.get("model") or "").strip() or None
    thinking = str(info.get("Thinking") or info.get("thinking") or "").strip() or None
    mode = str(info.get("Mode") or info.get("mode") or "").strip()
    if not provider:
        agy = paseo_ph.agy_engine(project)
        if agy:
            provider, model, thinking = "antigravity", agy[0], agy[1]
        else:
            provider = "claude"
            model, thinking = spawn_ph._ph_engine()
    if not model:
        if provider == "antigravity":
            agy = paseo_ph.agy_engine(project)
            if agy:
                model, thinking = agy[0], thinking or agy[1]
        else:
            m, e = spawn_ph._ph_engine()
            model, thinking = m, thinking or e
    if not mode:
        mode = "default" if provider == "antigravity" else "auto"
    return provider, model, thinking, mode


def attach_rules(prompt: str) -> str:
    text = prompt.rstrip()
    if "config/agy-settings-contabo.json" in text and "## Command rules" in text:
        return text
    return text + COMMAND_RULES


def fresh(
    sid: str,
    prompt_file: Path,
    *,
    status_file: Path | None = None,
    locks_dir: Path | None = None,
    root: Path = ROOT,
    allow_error_stop: bool = False,
) -> dict:
    if not SID_RE.fullmatch(sid):
        raise Refused(f"invalid session id {sid!r} (expected 8 lowercase hex chars)")
    if not prompt_file.is_file():
        raise Refused(f"prompt file not found: {prompt_file}")
    prompt_body = prompt_file.read_text(encoding="utf-8").strip()
    if not prompt_body:
        raise Refused(f"prompt file is empty: {prompt_file}")

    locks = Path(locks_dir or paseo_ph.LOCKS_DIR)
    claim_file = paseo_ph.claim_path(sid, locks, PH_ROLE)
    old = paseo_ph.read_claim(sid, locks, PH_ROLE)
    if old is None:
        raise Refused(f"no Paseo claim for {PH_ROLE}-{sid}")
    if not paseo_ph._ID_RE.fullmatch(old):
        raise Refused(f"claim for {PH_ROLE}-{sid} is not a confirmed agent id: {old!r}")

    proj_file = locks / f"{PH_ROLE}-{sid}.project"
    try:
        project = proj_file.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise Refused(f"cannot read project lock {proj_file.name}") from e
    if not project:
        raise Refused(f"empty project lock {proj_file.name}")
    lane, owner = _read_owner(sid, locks)

    r_info = paseo_ph._run("agent", "inspect", old, "--json")
    info = paseo_ph._json(r_info.stdout) if r_info is not None and r_info.returncode == 0 else None
    if not isinstance(info, dict):
        raise Refused(f"cannot inspect Paseo agent {old}")
    if info.get("Archived") is True or info.get("archived") is True:
        raise Refused(f"old agent {old} is already archived")

    status = str(info.get("Status") or info.get("status") or "").strip().lower()
    if status == "permission":
        raise Refused(f"old agent {old} has a pending permission request")
    if status not in IDLE_STATUSES and not allow_error_stop:
        raise Refused(f"old agent {old} is not idle (status={status or '?'})")

    perm = _pending_permissions(old, info)
    if perm:
        raise Refused(f"old agent {old} has {perm}")

    chats = paseo_names._rows("agent") or []
    row = next((c for c in chats if c.get("id") == old), None)
    workspace = _workspace_id(info, row)
    if not workspace:
        raise Refused(
            f"cannot determine workspace for agent {old}; refusing to open a new top-level room"
        )

    resolved_status = _resolve_status_file(project, sid, status_file, root)
    if resolved_status is None:
        raise Refused(f"no STATUS file found for {project} ({PH_ROLE}-{sid})")
    try:
        st = resolved_status.stat()
    except OSError as e:
        raise Refused(f"cannot stat STATUS file {resolved_status}") from e
    if st.st_size == 0:
        raise Refused(f"STATUS file is empty: {resolved_status}")

    last_active = _last_activity(info, row)
    if last_active is not None and st.st_mtime < last_active - STATUS_MAX_AGE_S:
        raise Refused(
            f"STATUS file {resolved_status} is older than {STATUS_MAX_AGE_S // 60}m before "
            f"the chat's last activity (mtime={int(st.st_mtime)} < min={int(last_active - STATUS_MAX_AGE_S)})"
        )

    provider, model, thinking, mode = _engine(project, info)
    env = {
        "ORG_PASEO_PH": sid,
        "CXO_ROLE": PH_ROLE,
        "CXO_SESSION": "1",
        "CXO_SESSION_ID": sid,
        "ORG_PH_ROLES": "1",
        "ORG_PH_LANE": lane,
        "ORG_PH_PROJECT": project,
        "ORG_PH_OWNER": owner,
    }
    full_prompt = attach_rules(prompt_body)
    title = paseo_names.project_head(sid, lane, project)

    paseo_ph._run("agent", "stop", old)
    try:
        new = paseo_ph.launch(
            sid,
            env=env,
            model=model,
            effort=thinking,
            provider=provider,
            mode=mode,
            title=title,
            prompt=full_prompt,
            locks_dir=locks,
            role=PH_ROLE,
            workspace=workspace,
            exclude_ids={old},
        )
    except Exception as e:
        found = paseo_ph._find_by_label(sid)
        if found is None:
            paseo_ph._write_claim(claim_file, old)
            raise Refused(
                f"failed to open fresh chat and cannot list agents with org.sid={sid} "
                f"(old chat {old} kept, claim restored): {e}"
            ) from e
        others = [aid for aid in found if aid != old]
        if len(others) == 1:
            new = others[0]
            paseo_ph._write_claim(claim_file, new)
            paseo_names.give(new, title)
        elif len(others) > 1:
            paseo_ph._write_claim(claim_file, old)
            raise Refused(
                f"multiple agents found with org.sid={sid}: {', '.join(others)} "
                f"(old chat {old} kept, claim restored, nothing archived)"
            ) from e
        else:
            paseo_ph._write_claim(claim_file, old)
            raise Refused(f"failed to open fresh chat (old chat {old} kept, claim restored): {e}") from e

    if not new or new == old or paseo_ph.read_claim(sid, locks, PH_ROLE) != new:
        paseo_ph._write_claim(claim_file, old)
        raise Refused(f"fresh chat did not replace old agent cleanly (old chat {old} kept, claim restored)")

    paseo_names.close(old)
    return {
        "sid": sid,
        "project": project,
        "workspace": workspace,
        "old_agent": old,
        "new_agent": new,
        "status_file": str(resolved_status),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.ph_fresh")
    ap.add_argument("sid", help="8-hex Project Head session id")
    ap.add_argument("--prompt-file", required=True, type=Path, help="file containing the opening prompt")
    ap.add_argument("--status-file", type=Path, help="explicit STATUS file to verify freshness against")
    ap.add_argument(
        "--allow-error-stop",
        action="store_true",
        help="stop and rotate a crashed agent even if Paseo status has not yet transitioned to idle",
    )
    args = ap.parse_args(argv)
    try:
        out = fresh(
            args.sid,
            args.prompt_file,
            status_file=args.status_file,
            allow_error_stop=bool(args.allow_error_stop),
        )
    except Refused as e:
        print(f"ph_fresh: refused: {e}", file=sys.stderr)
        return 1
    print(f"ph_fresh: {out['sid']} ({out['project']}) workspace={out['workspace']} "
          f"{out['old_agent']} -> {out['new_agent']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
