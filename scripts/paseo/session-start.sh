#!/usr/bin/env bash
# SessionStart hook of a Project Head under Paseo: a short pointer to its role,
# brief and state file (the role doc is too long for hook context).
cat >/dev/null
exec python3 - <<'PY'
import json, os
from pathlib import Path
root = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
sid = os.environ.get("CXO_SESSION_ID", "")
text = (f"You are a Project Head #{sid} of lane {os.environ.get('ORG_PH_LANE', '')} for project "
        f"{os.environ.get('ORG_PH_PROJECT', '')}; you report to "
        f"{os.environ.get('ORG_PH_LANE', '')}-{os.environ.get('ORG_PH_OWNER', '')}. Before anything else, "
        f"read roles/project_head.md in full; it is your role and binds you. Your brief is "
        f"state/ph-briefs/project_head-{sid}.md. Your state file is state/handoff/project_head-{sid}.md: "
        "if it exists, read it and check it against git status and the task ledger before you act.")
print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
PY
