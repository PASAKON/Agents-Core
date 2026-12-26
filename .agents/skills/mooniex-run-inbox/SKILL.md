---
name: mooniex-run-inbox
description: Use MoonieX Run Inbox for CEO decisions, media review, approvals, or command results when working on a MoonieX task in Codex or ChatGPT Work. Route results back to the originating job.
---

# MoonieX Run Inbox

Read the canonical `Agents/Core/.claude/skills/ALL_Protocol_RunInbox/SKILL.md` from MoonieXHQ, or `.claude/skills/ALL_Protocol_RunInbox/SKILL.md` from Agents-Core. It defines permissions, card limits, media and spend requirements.

- Use Run Inbox for CEO review, choices and approvals. Use a Question Card for selections and a Command Card for a command that needs the CEO's approval. Keep chat for progress, blockers and the card link. The CEO approves on Run Inbox.
- Attach the actual review files with `ask_run.py ask --media`. Match the pick mode to the decision. If a card is already open or the upload fails, check the existing card and report the exact upload error. A working Drive link and a working Run Inbox attachment are separate status checks.
- Use the assigned project and lane. For a Codex PH on Mac, use `--role project_head --project <project> --lane <lane> --session "project_head-codex-${CODEX_THREAD_ID}"`. Confirm the UUID is the current chat's. For questions, `--host` identifies the requester host. For command cards, it identifies the execution host.
- After creating the card, confirm the hub returned an ID and give the CEO the direct link at `https://terminal.mooniex.com/run#<id>`. A confirmed response should wake the originating Codex chat through the Mac relay. If a result must be read explicitly, use `ask_run.py wait <id> --json`. On cards with multiple selections, `answer.picks` contains zero-based indexes, `answer.picked` contains labels, and `answer.text` contains the note. A comment may call for revision without approving execution or spend.
- A handoff includes the owning chat and host, the artifact or card ID, what proves completion, and the next gate. With the CEO's authorization, send the result or confirmed blocker to the owner's exact Codex chat after verification so work can resume.
- In ChatGPT Work or another environment without an authorized Run Inbox client, route the brief and actual media paths to an authorized MoonieX Codex session when the user has authorized that handoff. Confirm the returned card ID before reporting that a card was created. Keep credentials in their existing store.
