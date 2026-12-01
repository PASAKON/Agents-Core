---
description: Universal 3-App session takeover across Claude, AGY, and Codex (full session or sub-task slice)
argument-hint: "[role / project / session / sub-task instruction]"
---
Run the Universal 3-App Takeover Engine (`tools/takeover.py`) immediately to find and inspect the latest matching session across **Claude**, **Antigravity (AGY)**, and **Codex** on `mac`, `contabo`, and `winbox`:

```bash
R=/Users/gob/MoonieXHQ/Agents/Core; [ -d "$R" ] || R=/opt/MoonieXHQ/Agents/Core
"$R/.venv/bin/python" "$R/tools/takeover.py" auto "$ARGUMENTS" --turns 15
```

After running the command above:
1. Read every org skill (`SKILL.md`), handoff note, unread mailbox letter, and **Runner-Up Cross-App Context** shown in the brief.
2. Check **Live Pending / Running Cards on `/run`** and **SHARED CHECKOUT SAFETY GUARD** (if the checkout has dirty files from other sessions, always create a dedicated `git worktree` — never run `git reset`, `git stash`, or `git commit -a` in the shared root).
3. Respect **Takeover Scope**: if `SUBTASK SLICE`, touch only the requested sub-task; if `FULL SESSION CONTINUATION`, continue seamlessly from the latest state.
4. For Run Inbox cards in Codex, always bind `--role project_head --project <Project> --lane <lane> --session "project_head-codex-${CODEX_THREAD_ID}"` (`ALL_Protocol_RunInbox`). Never leave a question (`?`) in chat.
