#!/usr/bin/env python3
"""The pointer an org session under Paseo starts with: its role, brief and state file.

Claude gets it from the SessionStart hook (session-start.sh runs this file). AGY has no such hook,
so acp-default-mode.py adds text(agy=True) to the system prompt of each AGY session.
"""
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import agy_permit  # noqa: E402
try:
    from lib import lessons  # noqa: E402
except Exception:  # noqa: BLE001 — missing lessons module must never stop room startup
    lessons = None
try:
    from lib import org_identity  # noqa: E402
except Exception:  # noqa: BLE001 — missing identity module must never stop room startup
    org_identity = None


def _safe_lessons(role: str) -> str:
    if lessons is None:
        return ""
    try:
        return lessons.safe_lessons_prompt(role)
    except Exception:  # noqa: BLE001
        return ""


def _safe_identity_card(role: str, sid: str) -> str:
    if org_identity is None:
        return ""
    try:
        return org_identity.format_identity_card(role, sid)
    except Exception:  # noqa: BLE001
        return ""

SID = re.compile(r"[0-9a-f]{8}")
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


NO_BUTTON = (" The CEO never gets an Allow button from this room: each command is checked by rule and either runs or is "
             "refused with a sentence that says what to do instead. Never ask him to allow a command. Write plain "
             "commands. Any script, test, build or render still runs without a question in the closed box (no network): "
             "bash scripts/paseo/box.sh <<'BOX' then your lines then BOX. Something really important that has no "
             "allowed way goes on one Run card.")


def text(env=os.environ, agy=False) -> str:
    return _text(env, agy) + (NO_BUTTON if agy and agy_permit.switched_on(env) else "")


def _text(env, agy) -> str:
    sid, lane = env.get("CXO_SESSION_ID", ""), env.get("ORG_PH_LANE", "")
    if env.get("ORG_PASEO_CLEVEL"):
        role = env.get("CXO_ROLE", "")
        out = (f"You are {role.upper()} #{sid}, the one {role.upper()} session of this org. Before anything "
               f"else, read roles/{role}.md in full; it is your role and binds you. Your state file is "
               f"state/handoff/{role}-{sid}.md: if it exists, read it and check it against the task ledger "
               "before you act, and keep it current, because a restart or a switch of AI may cut the chat.")
        if agy:
            out += (" You have no org MCP tools here. Where your role says send_to_cxo, run from "
                    f"{ROOT}: bash scripts/hub/org-python.sh -m tools.send_to_cxo --kind report --prio normal "
                    "--subject \"<subject>\" <target> \"<message>\". To read your mailbox: "
                    "bash scripts/hub/org-python.sh -m tools.letters list. "
                    "For CEO cards/questions: bash scripts/hub/org-python.sh tools/ask_run.py ask|create ...")
        card = _safe_identity_card(role, sid)
        if card:
            out += "\n\n" + card
        block = _safe_lessons(role)
        if block:
            out += "\n\n" + block
        return out
    out = (f"You are a Project Head #{sid} of lane {lane} for project {env.get('ORG_PH_PROJECT', '')}; "
           f"you report to {lane}-{env.get('ORG_PH_OWNER', '')}. Before anything else, "
           f"read roles/project_head.md in full; it is your role and binds you. Your brief is "
           f"state/ph-briefs/project_head-{sid}.md. Your state file is state/handoff/project_head-{sid}.md: "
           "if it exists, read it and check it against git status and the task ledger before you act.")
    if agy:
        out += (" You have no org MCP tools here. Where your role says send_to_cxo, run this from "
                f"{ROOT}: bash scripts/hub/org-python.sh -m tools.send_to_cxo --kind report --prio normal "
                f"--subject \"<subject>\" {lane} \"<message>\". To read your mailbox, run: "
                "bash scripts/hub/org-python.sh -m tools.letters list")
    block = _safe_lessons("project_head")
    if block:
        out += "\n\n" + block
    return out


def record_uuid(event: dict, env=os.environ, locks: Path = ROOT / "state" / "locks") -> None:
    """Keep this Claude conversation's id where cxo-claude.sh keeps it for a tmux session, so the
    close step can copy it to the hub (tools/session_status.py). Paseo picks the id, and a switch
    back to Claude starts a new conversation: the latest one wins."""
    sid, uuid = env.get("CXO_SESSION_ID", ""), str(event.get("session_id") or "").lower()
    clevel = env.get("ORG_PASEO_CLEVEL")
    role = env.get("CXO_ROLE", "") if clevel else "project_head"
    if (clevel or env.get("ORG_PASEO_PH")) != sid or not re.fullmatch("[a-z_]+", role) or not SID.fullmatch(sid) or not UUID.fullmatch(uuid):
        return
    path = locks / f"{role}-{sid}.uuid"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(uuid + "\n", encoding="ascii")
    os.replace(tmp, path)


def main() -> int:
    try:
        event = json.load(sys.stdin)
        record_uuid(event if isinstance(event, dict) else {})
    except (OSError, ValueError) as e:  # the role pointer matters more than the id
        print(f"ph_pointer: conversation id not recorded: {type(e).__name__}", file=sys.stderr)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text()}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
