---
name: takeover
description: >-
  Universal 3-App session takeover across Claude App/Code, Antigravity (AGY) App/CLI,
  and Codex App/CLI on Mac, Contabo, and Winbox. Trigger whenever the user types
  /takeover, $takeover, /prompts:takeover, or asks in Thai/English to resume or take over
  a role/project/session (e.g. CTO, CMO, COS, BlackLiquidity, Jade Tally, MYPASAKON)
  after quota exhaustion, or asks to pull a sub-task slice from another app's session.
---

# Universal 3-App Session Takeover (`/takeover` · `$takeover`)

Use `tools/takeover.py` to seamlessly continue work in **any** of the 3 apps (**Claude App / Claude Code**, **Antigravity (AGY) App / CLI**, or **Codex App / CLI**) when another app hits its usage/quota limit or when the CEO splits a sub-task into a new session.

### Trigger Syntax Per App
- **Claude App / Claude Code:** `/takeover <anything>` (via `claude-home/commands/takeover.md`) or natural language
- **Antigravity (AGY) App / CLI:** `/takeover <anything>` or natural language
- **Codex App / CLI:** `$takeover <anything>`, `/prompts:takeover <anything>`, or natural language (e.g. `takeover CTO หน่อย`)

## Step 1: Run `tools/takeover.py auto` Immediately

```bash
R=/Users/gob/MoonieXHQ/Agents/Core; [ -d "$R" ] || R=/opt/MoonieXHQ/Agents/Core
"$R/.venv/bin/python" "$R/tools/takeover.py" auto "<คำสั่งหรือชื่อเซสชันที่ CEO พิมพ์>" --turns 15
```

*(If the CEO typed bare `/takeover` in an already-named tab like `CTO (Kavin)` or `MYPASAKON`, run `"$R/.venv/bin/python" "$R/tools/takeover.py" auto` — it infers the target from your tab's title automatically, and safely refuses blind takeover if the tab is brand-new/untitled.)*

## Step 2: Check All 6 Built-In Safety Guards in the Brief

1. **`⚠️ UNREACHABLE HOSTS DURING SCAN`**: If `contabo` or `winbox` was offline/unreachable during the scan, tell the CEO in one line if the target normally lives on that host.
2. **`🛑 SPLIT-BRAIN WARNING`**: If another app claimed full takeover of the exact same session within the last 45 minutes (`state/takeover/active-claims.json`), do not run duplicate deploys or outbound messages.
3. **`🚨 Live Pending / Running Cards on /run` & `📬 Unread Letters in Source Mailbox`**:
   - In **AGY**, `takeover.py` automatically re-attaches detached watchers for live pending cards.
   - In **Codex / Claude**, poll pending cards explicitly via `ask_run.py wait <card_id> --json` or re-issue under your current session.
4. **`🔄 Secondary Recent Session Across Apps (Runner-Up)`**: Read the 3-turn Runner-Up preview whenever shown — it prevents a brief 1-line touch in one app from hiding deeper work done in another app.
5. **`⚠️ SHARED CHECKOUT SAFETY GUARD`**: Whenever `cwd` is a shared checkout with dirty files from other sessions (e.g. `/Users/gob/MoonieXHQ/Agents/Core`), **NEVER** run `git reset`, `git checkout .`, `git stash`, or `git commit -a` on the root checkout. Always create a dedicated sparse `git worktree` first.
6. **`🖼️ Referenced Media & Visual Assets` + `Active Org Skills`**: Read every listed `SKILL.md` and inspect referenced image/video files on disk before acting.

## Step 3: Raise Run Inbox Cards (`terminal.mooniex.com/run`) Correctly Per App

Never leave a question (`?`) or `!` command waiting in chat (`ALL_Protocol_RunInbox`):
- **Inside AGY (`agy`)**: Auto-bound to `project_head-<id>` (`💻 PH#<id> · <Project>`). Call `tools/ask_run.py ask|create --project <Project> --lane <cto|cmo|cos|coo|cfo|cgo> --what ... --does ... --impact ...`.
- **Inside Codex (`codex`)**: Call `tools/ask_run.py ask|create --role project_head --project <Project> --lane <lane> --session "project_head-codex-${CODEX_THREAD_ID}" --what ... --does ... --impact ...`.
- **Inside Claude (`claude`)**: Call `tools/ask_run.py ask|create --project <Project> --lane <lane> --what ... --does ... --impact ...`.

## Step 4: Confirm Readiness & Execute Immediately

- If **Takeover Scope** is `SUBTASK SLICE`, execute **only** that sub-task without modifying unrelated work in the source session.
- If the CEO included an actionable instruction after `takeover`, start executing immediately; otherwise report a concise 4–6 line Thai summary (selected source app/host, current state, any pending cards, and immediate next step).
