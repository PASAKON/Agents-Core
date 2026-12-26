---
description: Universal 3-App session takeover across Claude, AGY, and Codex (full session or sub-task slice)
argument-hint: "[role / project / session / sub-task instruction]"
---
Run the Universal 3-App Takeover Engine (`tools/takeover.py`) now to inspect the latest matching session across **Claude**, **Antigravity (AGY)**, and **Codex** on `mac`, `contabo`, and `winbox`:

!`R=/Users/gob/MoonieXHQ/Agents/Core; [ -d "$R" ] || R=/opt/MoonieXHQ/Agents/Core; "$R/.venv/bin/python" "$R/tools/takeover.py" auto "$ARGUMENTS" --turns 15`

Follow these rules immediately:
1. Read any org skill (`SKILL.md`) and handoff note listed in the brief above before making changes.
2. Respect **Takeover Scope**: if `SUBTASK SLICE`, execute only the requested sub-task without disturbing unrelated work in the source session; if `FULL SESSION CONTINUATION`, pick up seamlessly from the latest state.
3. If the CEO gave an actionable instruction in `$ARGUMENTS`, start executing it **immediately**. Otherwise, present a concise Thai summary (source app + host chosen, latest completed step, and the immediate next step) and proceed. Never leave a question (`?`) in chat — use `tools/ask_run.py` per `ALL_Protocol_RunInbox`.
