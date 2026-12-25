---
name: CXO_Protocol_AGYMessaging
kind: protocol
description: "PROTOCOL — Discover, message, and wake live Antigravity (AGY) rooms across Mac, Contabo, and Winbox via tools/send_to_agy.py. Trigger on /CXO_Protocol_AGYMessaging, \"ปลุก AGY\", \"ปลุก BL\", \"ส่งข้อความหา AGY\", \"สั่งงานห้อง AGY\", \"ทักหา AGY\", \"send_to_agy\". Not for new worker briefs (CXO_Protocol_DelegateExternal)."
owner: CTO
audience: [cxo, project_head]
created_by: agent
author: {role: cto, date: "2026-12-06"}
improved_by: []
aka: []
---

# Messaging and Waking Live Antigravity (AGY) Rooms

Trigger: whenever a Claude C-level (`CTO`, `CMO`, `COO`, `CFO`, `CGO`) or Project Head needs to discover, message, wake, or check status on an active Antigravity Desktop App or CLI room (such as BlackLiquidity `project_head-bl-autoqueue` / `1ec08f78`, MYPASAKON `5e00df47`, Jade Tally `f22cf62a`, or a taken-over CXO/PH room).

`scripts/live-sessions.sh` hides AGY rooms by default (`ORG_LIVE_SESSIONS_AGY=0`) to keep routine C-level lists under 1k tokens. Therefore, `SendMessage` and `send_to_cxo` only reach Claude tmux panes — **every message to an AGY room goes through `tools/send_to_agy.py`**, which delivers over the Org Mesh (`agy_resume`) and triggers the open Mac Desktop App window immediately (`<0.2s`) via `language_server agentapi send-message` (auto-discovering the live port from `~/.gemini/antigravity/daemon/hub_*.json`, PR #872 & #873).

## Steps

1. **Discover the live AGY room (never guess a box or UUID from memory):**
   ```bash
   bash scripts/hub/org-python.sh tools/send_to_agy.py list --host mac
   ```
   *(To view Claude panes and AGY rooms together: `ORG_LIVE_SESSIONS_AGY=1 bash scripts/live-sessions.sh`.)*
   - Refusal condition: if no matching unparked room appears in `list`, stop and verify the host (`--host all`) before sending.

2. **Send and wake the AGY room in one call:**
   ```bash
   bash scripts/hub/org-python.sh tools/send_to_agy.py send <box|uuid8> "<message>" --from <your-role>-<your-sid> --host mac
   ```
   - Example (CMO on Contabo waking BlackLiquidity on Mac):
     ```bash
     bash scripts/hub/org-python.sh tools/send_to_agy.py send project_head-bl-autoqueue "เช็คสถานะตัดคลิป BL ล่าสุด และตอบกลับเข้า cmo-e785343f" --from cmo-e785343f --host mac
     ```
   - Verify stdout prints **`[woke=True · agentapi]`** — that confirms the Mac Desktop App window woke up and started its turn immediately.
   - If stdout prints `[woke=False · ...]`, the letter is queued in `state/inbox/<box>/` and Mac's Desktop App is closed or asleep; report `queued (Mac App offline/asleep)` instead of claiming the room read it.

3. **Receive the reply automatically (zero polling):**
   - The woken AGY room answers back via:
     ```bash
     bash scripts/hub/org-python.sh tools/send_to_agy.py reply <c-level-box> "<reply>" --from <agy-box> --host contabo
     ```
   - `send_to_agy.py reply` and `tools/node_dispatch.py` automatically resolve `<role>-fresh` (or an ended C-level `sid`) to the live `state/locks/<role>-active` session on Contabo and wake your tmux pane with `[woke=True]`. Do not poll in a loop.

4. **Handling `[CARD-FALLBACK]` 1-line notices from `/run`:**
   - `tools/card_answer_fallback.py` routes both `Q-` and `RUN-` card outcomes to the owning Mac AGY room **first** (`agentapi`). When `woke=True`, C-levels are not interrupted at all.
   - You receive `[CARD-FALLBACK] <card_id> (requester <box>) | answer: ... | room_delivered: no/queued_unconfirmed` **only** when the AGY room could not be woken directly (e.g. Mac asleep). Re-wake via step 2 once Mac is online.

## Who is involved

- **Senders:** `CTO`, `CMO`, `COO`, `CFO`, `CGO`, and `project_head` sessions on `contabo`, `mac`, or `winbox`.
- **Recipients:** Antigravity Desktop App (`App`) and headless (`CLI`) conversations registered in `state/agy-sessions/*.json` across `mac`, `contabo`, and `winbox`.

## What it never does

- **HARD — Never spawn headless `agy --app_data_dir antigravity -p --conversation <uuid>` over SSH against an open Mac Desktop App room.**
  **Why hard:** collides with the live Desktop App trajectory (`tool call id not found in map`), hits macOS Keychain prompts under `sshd`, and leaves zombie processes; `tools/send_to_agy.py` uses `agentapi` automatically.
- **HARD — Never ask the CEO to copy-paste messages between Claude and an AGY window.**
  **Why hard:** breaks autonomous cross-host execution (CEO order 2026-11-19 & 2026-12-06) when a verified `<0.2s` direct transport exists.
- Never call `SendMessage` or `send_to_cxo` with an `agy-*` box name (those tools address Claude sessions only).

## Output format

```text
sent to AGY project_head-bl-autoqueue (1ec08f78-528c-484f-be60-038384d3be35) on mac [App] [woke=True · agentapi]: [cmo-e785343f] : <message>
```

## Field notes
- 2026-12-25 [MISSING] §Steps — newly spawned Mac Paseo PH rooms (before their AGY hook registers itself) are NOT woken by `tools/send_to_agy.py`; use `ORG_MESH_DISPATCH=1 bash scripts/hub/org-python.sh tools/send_to_cxo.py --kind ask project_head-<sid> "<msg>"` instead · evidence: O-20261225-0937-668e, letters 800/801/818/819 · status: pending
