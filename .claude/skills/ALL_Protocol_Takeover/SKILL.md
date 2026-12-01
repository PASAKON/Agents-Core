---
name: ALL_Protocol_Takeover
kind: protocol
owner: CTO
aka: [takeover]
description: "PROTOCOL — Universal 3-app session takeover between Claude, Antigravity (AGY), and Codex across Mac, Contabo, and Winbox. Trigger on /takeover, /ALL_Protocol_Takeover, 'รับช่วงต่อ', 'ทำงานต่อจาก', 'โควตาหมด', 'takeover CTO/CMO/COO', or pulling a sub-task slice from another app."
created_by: agent
author: {role: cto, date: "2026-12-01"}
audience: [cxo, worker]
---

# Universal 3-App Session Takeover (`Claude` <-> `AGY` <-> `Codex`)

When any app (`Claude App / Claude Code`, `Antigravity (AGY) App / CLI`, or `Codex App / CLI`) hits its usage quota or when the CEO moves a full role/project or a scoped sub-task into another app, run `tools/takeover.py` first so you always resume from the **true latest session** across all 3 apps and all 3 hosts (`mac`, `contabo`, `winbox`).

Slash command entry points installed across all 3 apps:
- **Claude App & Claude Code**: `/takeover <anything>` via `claude-home/commands/takeover.md`
- **AGY App & AGY CLI**: `/takeover <anything>` via `.agents/skills/takeover/SKILL.md`
- **Codex App & Codex CLI**: `/takeover <anything>` via `.agents/skills/takeover/SKILL.md` (`~/.codex/skills/takeover`)

## 1. Run `tools/takeover.py auto` Before Acting

```bash
R=/Users/gob/MoonieXHQ/Agents/Core; [ -d "$R" ] || R=/opt/MoonieXHQ/Agents/Core
"$R/.venv/bin/python" "$R/tools/takeover.py" auto "<freeform CEO prompt>" --turns 15
```

What `tools/takeover.py auto` does in one call:
1. **Detects your own app & session name (`detect_self_context`)**:
   - Identifies `claude`, `agy`, or `codex` plus your current session title (from AGY `conversation_summaries.db`, Codex `state_*.sqlite` / `session_index.jsonl`, or Claude `state/locks/` & `claude-code-sessions`).
   - If the CEO typed bare `/takeover` or `/takeover ทำต่อเลย`, infers the target role/project directly from your own session title (e.g. `CTO (Kavin)` -> `CTO`, `Black Liquidity` -> `BlackLiquidity`, `Jade Tally` -> `JadeTally`).
2. **Searches the other 2 apps across `mac`, `contabo`, and `winbox` in parallel**:
   - Compares `last_ts` across **both** other apps (for example, from `AGY` it checks both `Claude` and `Codex`) and selects whichever session was genuinely active most recently, while listing the runner-up in **Cross-App Activity Timeline**.
   - If the CEO explicitly named a source app (`จาก Codex`, `บน Claude`, `จาก AGY`), prioritizes that app while keeping the cross-app timeline visible.
3. **Extracts Full State or Scoped Sub-Task Slice**:
   - Reads the latest turns, tool calls, recently edited files, live `git status` & recent commits, `state/handoff/*.md` notes, AGY artifacts, Run Inbox cards, drained mailbox messages, and active org skills.
   - When the prompt specifies a sub-task (`เฉพาะ...`, `เอาแค่...`, `งานย่อย...`, or `--focus "<topic>"`), scans deeper into the transcript for matching turns and sets `Takeover Scope: SUBTASK SLICE` so you execute **only** that sub-task without disturbing unrelated work in the source session.

## 2. Inspect, Load Skills & Continue Immediately

1. Read every `SKILL.md` listed under **Active Org Skills to Read Before Acting**.
2. Check **Live Workspace Git State** and **Recently Touched Files** so you never overwrite uncommitted work in shared checkouts; create a sparse worktree when editing code.
3. Follow `ALL_Protocol_RunInbox` via `tools/ask_run.py` for any CEO question or command card (never leave `?` or `!` commands in chat):
   - In **AGY**: `takeover.py` binds `project_head-<short_id>` automatically (`💻 PH#<id> · <Project>`).
   - In **Codex**: pass `--role project_head --project <Project> --lane <lane> --session "project_head-codex-${CODEX_THREAD_ID}"`.
   - In **Claude**: pass `--project <Project> --lane <lane>`.
4. Legacy Claude-only callers (`tools/agy_takeover.py`) remain supported and expose `tools/agy_takeover.py auto` delegating to `tools/takeover.py`.

## Field notes

- 2026-12-01 [MISSING] §1 — Looking only at `~/.claude/projects` missed newer handoffs done in Codex (`~/.codex/sessions/**/rollout-*.jsonl` & `state_*.sqlite`) or AGY (`~/.gemini/antigravity/brain/*/transcript.jsonl` & `conversation_summaries.db`); `tools/takeover.py` scans all three apps across `mac`, `contabo`, and `winbox` and picks the newest `last_ts` · evidence: CTO handoff chain `Claude #f69c4825 -> AGY #0ac2294e -> Codex #31ea4b02 -> Claude #f69c4825 -> AGY #0ac2294e` · status: promoted
