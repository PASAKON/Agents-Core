# Shadow Tab: Mac Editor Room as a Tab in the CMO Room on Contabo

Order `O-20261226-0104-10c5` · CEO decision `Q-20261225-1758-de45` ("สร้างแท็ปเงา ลองกับห้อง BL ก่อน").
Owner: PH CtoTools (`#42d94121`) · Reviewer: CTO (`cto-c93d9ff5`).

## Goal

Show Mac room `578274eb` (BLACKLIQUIDITY) as a tab named `Editor#578 (CMO) - BlackLiquidity` inside the CMO workspace on
Contabo. Messages typed in that tab go to the real room on the Mac, and the Mac room's replies stream back into the tab.
All AI work runs only on the Mac. `b912b709` (MYPASAKON) is out of scope for this test.

## 1. Route

No Paseo password on Contabo, no new secret, no new open port, and **no use of Mac port 6767**. Traffic reuses the
existing `org_dispatch` SSH forced-command mesh (`lib/mesh.py`, Tailscale only):

```text
Contabo Paseo tab (CMO workspace)
  └─ ACP stdio ─> scripts/paseo/shadow-acp.py --room 578274eb   (zero-model, 0 tokens)
                    └─ lib.mesh.dispatch("mac", verb, ...)      (ssh -F none, org_dispatch key)
                         └─ tools/node_dispatch.py on Mac       (forced command, no shell)
                              └─ allow-list check: config/shadow-rooms.yaml (578274eb only)
                                   └─ local Mac room send / read (no AI started on Contabo)
```

- `shadow-acp.py` is a standalone Python ACP server speaking JSON-RPC 2.0 over stdio (`initialize`, `session/new`,
  `session/load`, `session/prompt`, `session/cancel`). It never spawns `agy`, `claude`, or `codex`, so it spends zero
  tokens.
- On `session/new` / `session/load`, it calls `shadow_read` with position `0` to show the latest messages from `578274eb`.
- Every message sent to the Mac is prefixed with `[shadow-tab | nonce:<nonce>]` and explicitly marked as carrying no
  approval and keeping the room's own rules.
- `shadow-acp.py` pins one fixed room ID from its launch args and ignores any room ID passed inside a prompt.
- Pictures, files, or any non-text prompt content are refused in one Thai line before sending; the text is not sent
  without them.

## 2. The Two New Mac Mesh Verbs (Permission Change — Approved by CTO)

Both verbs run **only when `_self_host() == "mac"`** and require `<room_id>` to be present in `config/shadow-rooms.yaml`
(initially containing only `578274eb`). No free command, no other room, no arbitrary file reading.

| Verb | Arguments | What it does on the Mac | Returns |
|---|---|---|---|
| `shadow_send` | `<room_id> <payload_hex>` | Checks `room_id` allow-list. Decodes lowercase hex UTF-8 JSON (`{"text": str, "nonce": str}`, reusing `PAYLOAD_RE` so no shell/control-char parsing risk). Enforces max text length (8,000 chars). Checks a local small nonce ring to ignore duplicate deliveries. Prepends the `[shadow-tab | nonce:<nonce>]` notice. Queues the message into the local room (`--no-wait --behavior queue`, never interrupts a running turn). | `{"room_id", "sent", "duplicate", "cursor", "running"}` |
| `shadow_read` | `<room_id> <after_pos>` | Checks `room_id` allow-list. `<after_pos>` is a non-negative integer cursor (`0` = return last ~20 messages on open). Reads only that room's conversation entries strictly after `after_pos`, runs secret redaction (`_redact`) before returning, and reports `running` and `waiting_permission`. | `{"room_id", "cursor", "running", "waiting_permission", "messages": [{"pos", "role", "text", "ts", "nonce"?}]}` |

## 3. Delay the User Will Feel

| Action | Expected delay | Why |
|---|---|---|
| Open tab (load last messages) | ~1–2 s | One `shadow_read <room_id> 0` SSH round trip over Tailscale + Python start. |
| Send a message | ~0.8–2 s | One `shadow_send` SSH round trip to queue the text into the Mac room. |
| Receive streamed replies (first 2 min) | ~2–4 s after Mac writes | `shadow-acp.py` polls `shadow_read` every **2 s**. |
| Receive streamed replies (after 2 min) | ~5–7 s after Mac writes | Poll interval slows to **5 s** after 2 minutes. |
| Turn stop condition | Queue-safe | After `shadow_send`, `running` can still be `false` because the text is only queued. Polling stops **only** when the message's `nonce` has been seen in the room **AND** `running` is `false` after it. |
| Long turn cap | 30 min | After 30 minutes, the tab ends its wait with one Thai line saying the room is still working. |
| Mac offline / asleep notice | <= 20 s | `VERB_TIMEOUT_S` for `shadow_send` / `shadow_read` is **15 s** (with `ConnectTimeout=10`), leaving margin to emit the Thai notice and end the turn. |

## 4. What Fails and How

| Failure | Behavior | Auto-resend? |
|---|---|---|
| Mac off, asleep, or Tailscale down on `shadow_send` (`MeshUnreachable` / timeout <= 15 s) | Tab prints one Thai line within 20 s: `Mac ออฟไลน์หรือกำลังหลับอยู่ ส่งข้อความไม่ได้ (ยังไม่ส่งซ้ำ)` and ends the turn. | **Never** |
| Lost or failed `shadow_read` while polling | Safe to retry: keeps polling at the current interval (2 s or 5 s) up to the 30-min cap. Emits one short Thai notice on the first read drop. | Read retried; **send never** |
| Message typed while Mac room is mid-turn (or `running` still `false` right after queue) | `shadow_send` queues without cancelling. Polling waits until our `nonce` appears in the room AND the turn after it finishes. | **No** |
| Mac room waiting for a permission button (`waiting_permission: true`) | Tab prints one Thai line once: `ห้องบน Mac กำลังรอการกดอนุญาต (Permission) — แท็ปเงาไม่สามารถกดตอบแทนได้`. Never answers it. | N/A |
| Picture, file, or non-text block in prompt | Refuses with one Thai line (`แท็ปเงายังไม่รองรับการส่งรูปภาพหรือไฟล์ จึงยังไม่ได้ส่งข้อความนี้`). Does not send the text without it. | N/A |
| `session/cancel` from tab | Ends only the tab's own polling wait with one Thai line (`หยุดติดตามคำตอบในแท็ปนี้แล้ว (ไม่ได้หยุดห้องบน Mac)`). Never stops the Mac room. | N/A |
| Room ID not in `config/shadow-rooms.yaml` | `node_dispatch` returns `Refusal` (exit 2, logged in audit); nothing is sent or read. | N/A |
| Secret or token appears in Mac output | Redacted on the Mac before leaving the box (`_redact` + existing redaction patterns). | N/A |
| Mode switch request in Paseo (`session/set_mode`) | Rejected with JSON-RPC error `-32602` (no AI behind the tab). | N/A |

## 5. Contabo Paseo Provider Config (Reload vs Restart)

- Repo docs (`tools/paseo_ph.py:354`, `scripts/paseo/ORG-ADAPTER.md:10`) state that Paseo requires a **daemon restart** to
  load new entries in `config.json` (`wrote providers to config.json; restart the daemon to load them`). No `paseo reload`
  command is referenced anywhere in `scripts/paseo/` or `tools/paseo_ph.py`.
- Direct inspection of `/opt/mooniex-paseo/app` is outside this PH room's read boundary, so the CTO should confirm on
  Contabo whether Paseo 0.22.4 offers a live reload before planning any restart. Live Paseo is not touched by this PR.

## 6. Rollout

1. PR to `main` from branch `ctotools/shadow-tab` (design + `config/shadow-rooms.yaml` + `lib/mesh.py` +
   `tools/node_dispatch.py` + `scripts/paseo/shadow-acp.py` + `tests/test_shadow_tab.py`).
2. CTO reviews, merges, and raises the **one** card for Mac deploy + Contabo Paseo provider config (`shadow-bl` pointing
   at `scripts/paseo/shadow-acp.py --room 578274eb`). Never restart live Paseo or disturb active CMO/Mac rooms.
3. Verify from the Contabo tab: one test message gets the BL room's reply on a phone-width screenshot, and with the Mac
   unreachable the tab displays the Thai offline line. Then ask the CEO whether MYPASAKON (`b912b709`) gets one too.
