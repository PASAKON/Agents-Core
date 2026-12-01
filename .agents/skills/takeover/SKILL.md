---
name: takeover
description: >-
  Universal 3-App session takeover across Claude App/Code, Antigravity (AGY) App/CLI,
  and Codex App/CLI on Mac, Contabo, and Winbox. Trigger whenever the user types
  /takeover (with or without freeform instructions), asks to resume or take over
  a role/project/session (e.g. CTO, CMO, COO, BlackLiquidity, Jade Tally, MYPASAKON)
  after quota exhaustion, or asks to pull a sub-task slice from another app's session.
---

# Universal 3-App Session Takeover (`/takeover`)

Use `tools/takeover.py` to seamlessly continue work in **any** of the 3 apps (**Claude App / Claude Code**, **Antigravity (AGY) App / CLI**, or **Codex App / CLI**) when another app hits its usage/quota limit or when the CEO splits a sub-task into a new session.

## How It Works Automatically

1. **Self-App & Session-Title Detection (`whoami`)**:
   - Detects whether YOU are currently running inside `claude`, `agy`, or `codex`, on `mac`, `contabo`, or `winbox`.
   - Reads YOUR current session's own title/name (for example `CTO (Kavin)`, `Black Liquidity`, `Jade Tally`, `MYPASAKON`, `COO (SomPong)`). If the CEO types bare `/takeover` or `/takeover ทำต่อเลย`, it automatically infers the target topic from your session's own name.
2. **Cross-App Latest-Activity Winner (`auto`)**:
   - Scans the **other 2 apps** (or a specific app if the CEO explicitly said e.g. `จาก Codex` / `บน Claude` / `จาก AGY`) across **`mac`**, **`contabo`**, and **`winbox`** in parallel.
   - Compares `last_ts` across **all matching apps** and automatically selects **whichever app was genuinely active most recently** (e.g. if you are in `AGY` and ask to `/takeover CTO`, it checks both `Claude` and `Codex` and picks whichever has the newest timestamp, while showing the runner-up in **Cross-App Activity Timeline**).
3. **Full Continuation vs Sub-Task Slice (`เฉพาะ...`)**:
   - If the CEO asks for a sub-task slice (e.g. `/takeover BlackLiquidity เฉพาะส่วน CTA motion` or `--focus "CTA motion"`), it extracts matching turns/files from deep in the source transcript AND marks the brief `SUBTASK SLICE` so you execute **only** that sub-task without closing or disturbing unrelated work in the source session.

## Step 1: Run `tools/takeover.py auto` Immediately

Pass whatever text the CEO wrote after `/takeover` (or run with no arguments if they typed bare `/takeover`):

```bash
R=/Users/gob/MoonieXHQ/Agents/Core; [ -d "$R" ] || R=/opt/MoonieXHQ/Agents/Core
"$R/.venv/bin/python" "$R/tools/takeover.py" auto "<คำสั่งหรือชื่อเซสชันที่ CEO พิมพ์>" --turns 15
```

Useful variants when needed:
```bash
# Bare /takeover (auto-infers topic from your current session's title):
"$R/.venv/bin/python" "$R/tools/takeover.py" auto

# Explicit sub-task slice filter:
"$R/.venv/bin/python" "$R/tools/takeover.py" auto "BlackLiquidity" --focus "screencast"

# Overview table of all recent sessions across Claude + AGY + Codex on all hosts:
"$R/.venv/bin/python" "$R/tools/takeover.py" scan --limit 10
```

## Step 2: Read Referenced Skills, Handoff Docs & Touched Files

From the `Universal Session Takeover Brief` printed by Step 1:
1. Read every skill listed under **Active Org Skills to Read Before Acting** (`Agents/Core/.claude/skills/<Name>/SKILL.md`).
2. Inspect any **Matching Handoff Notes (`state/handoff/`)**, **Source AGY Artifacts**, **Drained Mailbox Messages**, and **Live Workspace Git State** before editing files.
3. If **Takeover Scope** is `SUBTASK SLICE`, touch only the files/worktree belonging to that sub-task — never reset or overwrite unrelated uncommitted work in the parent session.

## Step 3: Raise Run Inbox Cards (`terminal.mooniex.com/run`) Correctly Per App

Never leave a question (`?`) or `!` command waiting in chat (`ALL_Protocol_RunInbox`):
- **Inside AGY (`agy`)**: `takeover.py auto` automatically binds `state/agy-sessions/project_head-<id>.json` (`💻 PH#<id> · <Project>`). Call `tools/ask_run.py ask|create --project <Project> --lane <cto|cmo|coo|cfo|cgo> --what ... --does ... --impact ...`.
- **Inside Codex (`codex`)**: Call `tools/ask_run.py ask|create --role project_head --project <Project> --lane <lane> --session "project_head-codex-${CODEX_THREAD_ID}" --what ... --does ... --impact ...` (per `mooniex-run-inbox`).
- **Inside Claude (`claude`)**: Call `tools/ask_run.py ask|create --project <Project> --lane <lane> --what ... --does ... --impact ...`.

## Step 4: Confirm Readiness & Execute Immediately

- If the CEO included a specific instruction after `/takeover` (e.g. `/takeover CTO ช่วยเช็คระบบ SomPong ต่อเลย`), start executing that task **immediately** after reading the brief — do not stop just to summarize unless they only asked for status.
- If the CEO only typed `/takeover` or `/takeover CTO หน่อย`, give a concise 4–6 line Thai summary of: (1) which app & host was latest and selected, (2) exact current state / last completed step, and (3) begin or state the immediate next action ready to execute.
