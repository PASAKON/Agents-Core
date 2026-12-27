"""cos-gate-check.py (alias coo-gate-check.py) <SomPong repo> <learning|live>: exit 0 only when the family gate works for this user.

Run by cos.sh as the user `sompong`, with the session's own environment, before every start of claude."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def problem(repo: Path, phase: str) -> str | None:
    if os.environ.get("SOMPONG_COO_SESSION") != "1" or os.geteuid() == 0:
        return "not the COS's own user and environment"
    settings = [repo / ".claude/settings.json", repo / ".claude/settings.local.json", Path.home() / ".claude/settings.json"]
    for path in settings:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        if data.get("disableAllHooks"):
            return f"{path} switches all hooks off"
        if path == settings[0]:
            for event, word in (("UserPromptSubmit", "prompt"), ("PreToolUse", "pretool")):
                groups = (data.get("hooks") or {}).get(event) or []
                if not any(f"family_gate.py\" {word}" in h.get("command", "")
                           for g in groups if g.get("matcher", "") in ("", "*") for h in g.get("hooks", [])):
                    return f"{path} has no family gate on {event}"
    if phase == "live" and "SOMPONG_DELIVERY" not in (repo / "channel/server.py").read_text(encoding="utf-8"):
        return "this SomPong version would take messages that never reach a Paseo chat (it does not know SOMPONG_DELIVERY)"
    sys.path.insert(0, str(repo))
    from channel.inbox_client import InboxClient
    from hooks import family_gate
    client = InboxClient()
    if not client.json("GET", "/v1/turn?session_id=start-check&prompt_id=start-check", timeout=8).get("ok"):
        return "the inbox does not answer the gate"
    call = {"session_id": "start-check", "prompt_id": "start-check", "tool_name": "Bash", "tool_input": {"command": "id"}}
    answer = family_gate.run_pretool(call, client) or {}
    if (answer.get("hookSpecificOutput") or {}).get("permissionDecision") not in ("ask", "deny"):
        return "the gate lets an unknown turn run commands"
    return None


if __name__ == "__main__":
    try:
        why = problem(Path(sys.argv[1]), sys.argv[2])
    except Exception as e:  # noqa: BLE001 -- anything unexpected is a gate that is not confirmed
        why = f"{type(e).__name__}: {e}"
    if why:
        sys.exit(f"coo-gate-check: {why}")
