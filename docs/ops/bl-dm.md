# Black Liquidity TikTok DM Automation (`tools/bl_dm`)

Operational guide and API research for the Black Liquidity (BL) TikTok DM funnel powered by SendPulse (Standard $12 plan, account `login.sendpulse.com`).

Companion to `tools/bl_comment_reply.py` (read-only consumer of its comment ledger; never edits it).

---

## §Facts (Verified API & Platform Constraints)

> Research date: 2026-12-16. Verified via web documentation queries against SendPulse TikTok Chatbot API docs, SendPulse Knowledge Base, and TikTok Business Messaging API docs. Note: Raw OpenAPI JSON fetch from `api.sendpulse.com/tiktok` over shell HTTP was not executed under the AGY file-only shell contract; first live dry-run/probe with credentials should verify exact response shapes against `tools/bl_dm/sendpulse.py`.

### 1. SendPulse OAuth 2.0 Authentication

- **Endpoint:** `POST https://api.sendpulse.com/oauth/access_token`
- **Grant type:** `client_credentials`
- **Request JSON fields:**
  - `grant_type`: `"client_credentials"`
  - `client_id`: string (from SendPulse Settings → API → Client credentials; env `SENDPULSE_CLIENT_ID`)
  - `client_secret`: string (env `SENDPULSE_CLIENT_SECRET`, never logged)
- **Response JSON fields:**
  - `token_type`: `"Bearer"`
  - `expires_in`: integer (seconds, typically `3600`)
  - `access_token`: string (sent as header `Authorization: Bearer <access_token>`)
- **Source:** https://sendpulse.com/integrations/api

### 2. SendPulse TikTok Chatbot API (`https://api.sendpulse.com/tiktok`)

- **Base URL:** `https://api.sendpulse.com/tiktok`
- **Key endpoints:**
  - `GET /bots` — list connected TikTok bots
  - `GET /bots/statistics` — bot statistics
  - `GET /contacts/get` — get contact info (`bot_id`, `contact_id`)
  - `GET /contacts/getByTag` — list contacts by tag (`bot_id`, `tag`)
  - `GET /contacts/getByVariable` — list contacts by custom variable (`bot_id`, `variable_name`, `variable_value`)
  - `POST /contacts/send` — send a DM to an existing subscriber
  - `POST /contacts/setTag` / `POST /contacts/deleteTag` — manage contact tags
  - `POST /contacts/setVariable` / `POST /contacts/deleteVariable` — manage custom variables
  - `POST /contacts/disable` / `POST /contacts/enable` / `POST /contacts/delete` — manage contact status
- **`POST /contacts/send` request body fields:**
  ```json
  {
    "contact_id": "<sendpulse_contact_id>",
    "message": {
      "type": "text",
      "text": "<message body>"
    }
  }
  ```
  - `contact_id` (string, required): SendPulse internal subscriber ID (TikTok has **no** `sendByPhone` or `sendByUsername` endpoint).
  - `message.type` (string, required): `"text"` (TikTok chatbots support text and standard emojis; rich media/buttons/checkout cards are restricted; plain-text URLs are allowed).
  - `message.text` (string, required for `type: "text"`): message body.
- **Sources:**
  - https://sendpulse.com/integrations/api/chatbot/tiktok
  - https://sendpulse.com/knowledge-base/chatbot/tiktok

### 3. SendPulse Global Webhooks (Bot Settings → Webhooks)

- **Delivery:** HTTPS `POST` with `Content-Type: application/json` (SendPulse may deliver either a single JSON event object or a JSON array of event objects).
- **Top-level fields:**
  - `service`: `"tiktok"` (channel enum: `"tiktok"`, `"instagram"`, `"telegram"`, `"whatsapp"`, `"messenger"`, `"viber"`)
  - `title`: event enum:
    - `"incoming_message"` — user sent a DM to the bot
    - `"outgoing_message"` — bot or operator sent a DM to the user
    - `"new_subscriber"` — user subscribed to the bot
    - `"unsubscribe"` — user unsubscribed
    - `"bot_block"` — user blocked the bot
    - `"failed_delivery"` — message failed to deliver (includes platform error)
  - `bot`: object (`id`, `name`)
  - `contact`: object (`id`, `external_id`, `first_name`, `last_name`, `username`, `name`, `avatar`, `channels`, `variables`, `tags`)
  - `info`: object (or string) containing event payload:
    - Flat shape: `info.message_id`, `info.text`, `info.timestamp` (Unix epoch)
    - Nested shape: `info.message.id`, `info.message.type`, `info.message.text`
    - Failure shape: `info.error` / `info.error_description`
    - `tools/bl_dm/webhook.py` accepts all three shapes and normalizes epoch or ISO timestamps to UTC ISO-8601.
- **Source:** https://sendpulse.com/knowledge-base/chatbot/webhooks

### 4. TikTok 48-Hour Messaging Window & Platform Rules

- **User-must-message-first rule:** A TikTok Business Account cannot cold-initiate a DM thread via API; the user must send the first DM to open a conversation and create a SendPulse `contact_id`.
- **48-hour window:** Once a user messages the Business Account, the bot may reply within **48 hours** of the user's last direct message. Every new user DM resets the 48-hour clock.
- **10-message cap:** Within an active 48-hour window (for non-mutual followers), the bot may send at most **10 outbound messages** before the user must reply again (which resets both the 48h timer and the 10-message allowance).
- **Window closure:** Once 48 hours pass OR 10 outbound messages are sent without a user reply, outbound API calls fail (`failed_delivery`) until the user sends a new DM.
- **Regional availability:** TikTok Business Messaging API is blocked for accounts registered in the **US, UK, EU/EEA, and Switzerland** (Thailand accounts are supported).
- **Sources:**
  - https://sendpulse.com/knowledge-base/chatbot/tiktok
  - https://developers.tiktok.com/doc/business-messaging-api-overview

### 5. Offense Route Verdict (Can We DM a Commenter First on SendPulse Standard $12?)

| Offense Route | Works on SendPulse Standard ($12)? | Why |
|---|---|---|
| **Cold API DM to arbitrary commenter** (`POST /tiktok/contacts/send` without prior DM) | **NO** | TikTok Business Messaging API enforces **user-must-message-first**. A public comment does not create a SendPulse `contact_id` or open a 48h window, and SendPulse has no `sendByUsername` endpoint. |
| **Native SendPulse Comment-to-DM / Private Reply trigger on TikTok** | **NO** (as of Dec 2026) | Although TikTok has piloted a native Comment-to-Message feature in select APAC markets (Thailand, Vietnam, Indonesia) for whitelisted partners, SendPulse's TikTok integration currently lists comment triggers as upcoming/in development (unlike Instagram/Facebook). |
| **Route A — Comment-to-DM Handoff** (public reply CTA → user DMs keyword → instant Defense bot script) | **YES** | `tools/bl_comment_reply.py` publicly replies to keyword-matched commenters inviting them to DM a short keyword. `tools/bl_dm/cli.py offense` logs every matched commenter in the DM ledger at stage `commented` (and queues the exact first-message script). The moment they DM in, `webhook.py` matches them, opens the 48h window, and replies immediately. |
| **Route B — Direct API DM to existing subscribers with an active 48h window** | **YES** | Standard plan ($12) includes unlimited messages and full API access. If the commenter already exists as a SendPulse TikTok subscriber (`contact_id` resolved in our ledger or via `GET /contacts/getByVariable`) **and** their 48-hour window is active (`< 10` outbound messages sent), `POST /tiktok/contacts/send` delivers the offense first message directly. |

**Operational consequence:** `tools/bl_dm/cli.py offense` handles both working routes transparently:
- If the commenter has a known `sendpulse_contact_id` and an active 48h window → sends (or dry-runs) the offense first DM via `POST /contacts/send` and moves stage to `dm_first_sent`.
- If the commenter has **no** `sendpulse_contact_id` or an expired/closed 48h window → does **not** call the API blindly; logs `status="blocked_no_48h_window"` (or `"dry_run_no_contact"` / `"dry_run_window_closed"` in dry-run) at stage `commented` so `report` surfaces them in `open_no_reply` for handoff tracking and nobody is dropped.

---

## Funnel Stages

Every user in the SQLite ledger (`<state-dir>/bl_dm.sqlite3`) progresses monotonically through:

1. `commented` — matched from `bl_comment_reply` ledger (or initial offense intake)
2. `dm_first_sent` — first outbound DM sent (offense route)
3. `replied` — user sent an incoming DM (48h window active)
4. `intent_matched` — incoming DM matched a configured intent (`rebate`, `open_account`, `signal_vip`, `other`)
5. `closing_sent` — broker-specific closing instructions sent:
   - **EXNESS:** move account under our partner (partner/IB change) using `{exness_link}`
   - **XM:** open an additional account with partner code `{xm_code}`
6. `done` — user completed closing / marked done

---

## Configuration & Private Placeholders

- **Public config (in repo):** `config/bl-dm.yaml`
  - Contains intents, Thai/English keywords, synonyms, common misspellings, thresholds, and **DRAFT** Thai placeholder scripts (`[DRAFT]`).
  - Contains **no** customer names, **no** amounts, **no** real broker codes, and **no** real URLs.
- **Private runtime values (outside repo, gitignored):** `<state-dir>/private.yaml`
  - Default path: `/opt/MoonieXHQ/Work/bl-dm/state/private.yaml`
  - Example schema:
    ```yaml
    xm_code: "YOUR_XM_PARTNER_CODE"
    exness_link: "https://example.invalid/partner-change"
    ```
  - When `private.yaml` is absent (e.g. dry-run / tests), placeholders `{xm_code}` and `{exness_link}` remain unexpanded safely rather than crashing.

---

## Live Safety Gate (Fail-Closed)

Dry-run is **always** the default. Nothing is ever sent to SendPulse unless **all three** hold:

1. Caller explicitly requests live mode (`--live` or `dry_run=False`).
2. Environment variable `BL_DM_LIVE=1` is set.
3. File `<state-dir>/LIVE_APPROVED` exists and contains a valid CEO question-card approval ID matching `^Q-[A-Za-z0-9][A-Za-z0-9_-]*$` (same gate pattern as `bl_comment_reply`).

Credentials (`SENDPULSE_CLIENT_ID`, `SENDPULSE_CLIENT_SECRET`) are read from environment variables only (managed via Infisical) and are never logged or printed.

---

## How to Run

Default state directory: `/opt/MoonieXHQ/Work/bl-dm/state` (override with `--state-dir`).

### 1. Test defense intent matching & script preview
```bash
/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m tools.bl_dm defense-test "สนใจรีเบท exness ครับ"
```

### 2. Offense dry-run from a comment ledger
```bash
/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m tools.bl_dm offense \
  --from-comment-ledger /path/to/comment_ledger.sqlite3 \
  --state-dir /opt/MoonieXHQ/Work/bl-dm/state
```

### 3. Generate JSON report for AI analysis
```bash
/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m tools.bl_dm report \
  --state-dir /opt/MoonieXHQ/Work/bl-dm/state
```

### 4. Run local webhook server (127.0.0.1 only)
```bash
/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m tools.bl_dm serve \
  --host 127.0.0.1 --port 8765 \
  --state-dir /opt/MoonieXHQ/Work/bl-dm/state
```

### 5. Run unit tests
```bash
/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_bl_dm.py
```
