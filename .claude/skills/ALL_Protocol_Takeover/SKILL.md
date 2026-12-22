---
name: ALL_Protocol_Takeover
kind: protocol
owner: CTO
aka: [takeover]
description: "PROTOCOL — Universal 3-app session takeover between Claude, Antigravity (AGY), and Codex across Mac, Contabo, and Winbox. Trigger on /takeover, $takeover, /ALL_Protocol_Takeover, 'รับช่วงต่อ', 'ทำงานต่อจาก', 'โควตาหมด', 'takeover CTO/CMO/COO', or pulling a sub-task slice from another app."
created_by: agent
author: {role: cto, date: "2026-12-01"}
audience: [cxo, worker]
---

# Universal 3-App Session Takeover (`Claude` <-> `AGY` <-> `Codex`)

When any app (`Claude App / Claude Code`, `Antigravity (AGY) App / CLI`, or `Codex App / CLI`) hits its usage quota or when the CEO moves a full role/project or a scoped sub-task into another app, run `tools/takeover.py` first so you always resume from the **true latest substantive session** across all 3 apps and all 3 hosts (`mac`, `contabo`, `winbox`).

Entry points installed across all 3 apps:
- **Claude App & Claude Code**: `/takeover <anything>` via `claude-home/commands/takeover.md`
- **AGY App & AGY CLI**: `/takeover <anything>` via `.agents/skills/takeover/SKILL.md`
- **Codex App & Codex CLI**: `$takeover <anything>`, `/prompts:takeover <anything>` (`codex-home/prompts/takeover.md`), or plain Thai/English via `.agents/skills/takeover/SKILL.md`

## 1. Run `tools/takeover.py auto` Before Acting

```bash
R=/Users/gob/MoonieXHQ/Agents/Core; [ -d "$R" ] || R=/opt/MoonieXHQ/Agents/Core
"$R/.venv/bin/python" "$R/tools/takeover.py" auto "<freeform CEO prompt>" --turns 15
```

What `tools/takeover.py auto` does in one call:
1. **Detects self app & session name (`detect_self_context`)**:
   - Identifies `claude`, `agy`, or `codex` plus current session title (from AGY `conversation_summaries.db` / `chapter_titles`, Codex `session_index.jsonl` / `state_*.sqlite`, or Claude `state/locks/` & `claude-code-sessions`).
   - Infers target topic from your own session title when prompt has no topic, and **refuses blind takeover (`ambiguous_empty_target`)** if the tab is brand-new/untitled and no target was named.
2. **Substantive Latest-Winner Ranking + Cross-App Runner-Up Safety Net**:
   - Ranks sessions using **substantive user/assistant turn timestamps** (ignoring `/takeover` probe noise and background file touches) with 1x automatic SSH retry and explicit **`UNREACHABLE HOSTS`** alerts.
   - Automatically embeds a 3-turn **Runner-Up** preview whenever another app worked on the same topic within 72h, preventing a brief 1-line poke in an old app from masking deeper work in another app.
3. **Callback, Split-Brain, Shared-Git & Bilingual Sub-Task Guards**:
   - Queries live `pending`/`running` cards on `/run` (`tools/ask_run.py`), peeks unread letters in `state/inbox/<box>/`, re-attaches AGY card watchers, and records active claims in `state/takeover/active-claims.json` (`0600`) to warn on concurrent split-brain full takeovers within 45 min.
   - Classifies dirty git files into `own` vs `foreign` (`SHARED CHECKOUT SAFETY GUARD`), extracts referenced media paths (`.png/.jpg/.mp4/.pdf`), and expands Thai/English sub-task synonyms (`อัดหน้าจอ` <-> `screencast`, `ตัดต่อ` <-> `cut/render`, `คิวโพสต์` <-> `poster/queue`).

## 2. Inspect, Isolate Worktree & Continue Immediately

1. Read every `SKILL.md` under **Active Org Skills to Read Before Acting** plus any **Runner-Up** turns, **Unread Inbox Letters**, and **Pending `/run` Cards**.
2. Never run `git reset`, `git stash`, or `git commit -a` in a shared root checkout — always create an isolated sparse `git worktree` when editing code.
3. Follow `ALL_Protocol_RunInbox` via `tools/ask_run.py` for any CEO question or command card (never leave `?` or `!` commands in chat); legacy callers using `tools/agy_takeover.py` remain supported.

## Field notes

- 2026-12-01 [MISSING] §1 — Looking only at `~/.claude/projects` missed newer handoffs done in Codex (`~/.codex/sessions/**/rollout-*.jsonl` & `state_*.sqlite`) or AGY (`~/.gemini/antigravity/brain/*/transcript.jsonl` & `conversation_summaries.db`); `tools/takeover.py` scans all three apps across `mac`, `contabo`, and `winbox` and picks the newest substantive `last_ts` · evidence: PR #845, CTO chain `Claude #f69c4825 -> AGY #0ac2294e -> Codex #31ea4b02 -> Claude #f69c4825` · status: promoted
- 2026-12-01 [COSTLY] §1 — Six operational traps hardened in code: stranded `/run` callbacks & unread source `state/inbox/`, concurrent split-brain takeovers, shared Mac git checkout dirty-file collisions, false-latest timestamp pokes, untitled new-tab bare `/takeover`, and Thai-vs-English sub-task keyword mismatches · evidence: `tools/takeover.py` hardening suite `tests/test_universal_takeover.py` · status: promoted
- 2026-12-22 [MISSING] §1: before scheduling its own send, a takeover lists systemd transient timers on Contabo (`systemctl list-timers`); the queued work may already send itself, and a second send duplicates it · evidence: session cmo-e785343f, Codex MYPASAKON EP0_v4 and EP3_v2 timers · status: pending
