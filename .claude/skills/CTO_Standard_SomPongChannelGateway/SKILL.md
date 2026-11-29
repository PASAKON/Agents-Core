---
name: CTO_Standard_SomPongChannelGateway
kind: standard
description: STANDARD — Connect any external chat platform to SomPong via the Omni-Channel Gateway API with Adaptive Buffer (60s/180s) and all-format file support. Trigger on /CTO_Standard_SomPongChannelGateway, "เชื่อมแพลตฟอร์มเข้า SomPong", "SomPong channel gateway", "ต่อช่องทางใหม่เข้าสมพงษ์". Do NOT use for @mooniex Care.
owner: CTO
audience: [cxo, developer, devops_engineer]
created_by: agent
author: {role: cto, date: "2026-11-29"}
improved_by: []
aka: []
---

# What a good SomPong channel integration is

Every external messaging surface outside the COO session itself (Telegram, LINE, Instagram DM, Facebook Messenger, TikTok DM, Discord, WhatsApp, email, or custom web/API clients) connects to SomPong through **one** durable gateway contract (`POST /v2/sompong/events` on `sompong-inbox.service` + `POST /internal/sompong/send` on ClaudeFlow `:3011`). By targeting this contract, every platform automatically inherits the CEO-mandated **Adaptive Sliding Buffer (`60s` single text / `180s` multi-message or media burst, `600s` max cap, `/now` instant flush)**, per-chat `in_flight` turn locking, universal file staging/delivery, and automatic fallback from Contabo Claude COO to Mac AGY COO (`tools/sompong_agy_fallback.py`).

When NOT to invoke: customer-support LINE OA `@mooniex` (`role=care`), which is governed by `CARE_Rules_MoonieX` and `CARE_Protocol_Playbook`, never by SomPong's personal/COO gateway.

## The spec

1. **HARD — Never wake the COO session (Claude tmux or Mac AGY) directly per webhook message.** Every external channel routes inbound events into `sompong-inbox.service` (`POST /v2/sompong/events`, or via ClaudeFlow's `POST /webhook/sompong-gateway`), which holds events in `state='queued'` until the Adaptive Sliding Buffer (`60s` single text / `180s` multi-item or media/link) completes and coalesces them into a single `<channel source="sompong">` turn.
   **Why hard:** safety and quota — message-by-message wakes fire parallel LLM turns while the sender is still attaching photos/videos/files, burning weekly subscription quota and sending conflicting partial replies (CEO ruling `Q-20261129-0433-f818`, 2026-11-29).
2. **HARD — Compute `role` (`"ceo"` vs `"family"`) strictly from verified platform sender IDs at the adapter edge, never from message text or display name.** Check platform webhook HMAC/Bearer auth first, enforce a fail-closed sender allowlist (`SOMPONG_<PLATFORM>_CEO_ID` + `SOMPONG_<PLATFORM>_ALLOWED_USERS`), and drop unknown senders before touching disk or the inbox.
   **Why hard:** security — `hooks/family_gate.py` grants CEO-level tool authority when `role="ceo"`, so trusting unverified sender claims or open webhooks exposes personal mail, Drive, and org tools.
3. **HARD — Never expose `SOMPONG_EA_WAKE_KEY`, `SOMPONG_INTERNAL_KEY`, or platform bot tokens to the COO session environment or logs.** All inbound media downloads (`GET /internal/sompong/content/:messageId`) and outbound replies (`POST /internal/sompong/send`) pass through `/var/lib/sompong-inbox/inbox.sock` (or `tools/sompong_agy_fallback.py` on Mac).
   **Why hard:** security — OS and socket isolation (`docs/design/sompong-coo-session.md` probe 5) ensures a prompt injection inside chat/media data can never exfiltrate bot credentials.
4. **Stage every inbound attachment immediately at webhook receipt.** Platform CDN links (LINE, Instagram, TikTok) expire quickly; download bytes immediately (`gw_<32hex>` or platform file registry), run audio/voice STT so the transcript lands in `text`, and pass `{kind, message_id, filename, mime}` in `media[]` (up to 30 items, `<= 25 MiB` per call).
5. **Support all file formats outbound without per-platform branching in COO prompts.** Outbound adapters accept `media: [{filename, mime, data_b64}]` for images (`JPEG/PNG/WEBP/GIF`), video (`MP4`), audio (`M4A/MP3/OGG/WAV`), and documents (`PDF/ZIP/XLSX/DOCX/CSV/TXT/JSON`). Platforms that support native binary uploads (Telegram `sendPhoto`/`sendVideo`/`sendDocument`) send natively; platforms that require HTTPS URLs or block raw documents (LINE, Instagram, Facebook, TikTok, custom webhooks) stage 256-bit random URLs under `/sompong-media/<64-hex>.<ext>` with `Content-Disposition` filename metadata.
6. **Preserve `/now` instant-flush pass-through.** Platform command filters must allow `/now` (and `!now`) to reach `sompong-inbox` rather than dropping unknown `/` commands, so the CEO can force an immediate flush whenever needed.

### Canonical Gateway Event Envelope (`POST /webhook/sompong-gateway` or `POST /v2/sompong/events`)

```json
{
  "event_id": "discord-1900234",
  "platform": "discord",
  "chat_type": "dm",
  "target": "chan_88412",
  "sender_id": "user_1521",
  "sender_name": "PASAKON",
  "role": "ceo",
  "message_id": "1900234",
  "text": "สรุปไฟล์นี้ให้หน่อย",
  "media": [
    {
      "kind": "file",
      "filename": "q4-plan.pdf",
      "mime": "application/pdf",
      "data_b64": "<base64>"
    }
  ],
  "ts": 1795926000
}
```

## The check

Run these checks before merging any new platform adapter:

1. Verify contract docs and systemd buffer settings exist in `Agents-Core`:
   `grep -E "SOMPONG_BUFFER_(SINGLE|BURST)_S" deploy/systemd/sompong-inbox.service`
2. Run fallback coalescer tests in `Agents-Core`:
   `.venv/bin/pytest scripts/test_sompong_agy_fallback.py -q`
3. Run Gateway & media tests in `MoonieX-ClaudeFlow` (`tests/sompongGateway.test.js`, `tests/sompongOutboundMedia.test.js`) and `MoonieX-SomPong` (`tests/test_adaptive_buffer.py`).

## Good vs bad

- **Good (Gateway Adapter):** A new Discord/WhatsApp connector verifies the webhook signature, maps `sender_id` against `SOMPONG_DISCORD_CEO_ID`, stages attachments via `POST /webhook/sompong-gateway` (Bearer `SOMPONG_EA_WAKE_KEY`), registers its outbound webhook in `SOMPONG_PLATFORM_WEBHOOKS_JSON`, and lets `sompong-inbox` coalesce 3 minutes of messages + files into one turn for both Contabo Claude COO and `tools/sompong_agy_fallback.py`.
- **Bad (Direct Wake):** A webhook script calls `send_to_cxo.py coo` or `send_to_agy.py send coo-agy-0a537a88` on every incoming message, bypassing the 3-minute sliding buffer, skipping `in_flight` locking, losing messages on restart, and leaving no `/v1/reply` route back to the user's chat.

## Field notes

- 2026-11-29 [MISSING] initial SomPong Omni-Channel Gateway standard — codified Adaptive Sliding Buffer (60s single / 180s burst or media / 600s max / `/now` flush), `/v2/sompong/events` contract, all-format media matrix, and Mac AGY fallback coalescing · evidence: Q-20261129-0433-f818, deploy/systemd/sompong-inbox.service, tools/sompong_agy_fallback.py · status: promoted
