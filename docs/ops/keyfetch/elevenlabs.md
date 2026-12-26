# keyfetch · ElevenLabs · Scoped API key

First run: 2026-12-19 (`project_head-e785343f` / CMO). One scoped API key created via `scripts/keyfetch/capture_key.mjs`
straight into Infisical (`Agents-Core/prod` `ELEVENLABS_API_KEY_RW`), no model saw it. No value, last4 or screenshot is
recorded here.

## Where things are

| | |
|---|---|
| Key page | `https://elevenlabs.io/app/developers/api-keys` (Developers → MCP and API → API Keys) |
| Browser | Contabo Browser Home `google-home` (`http://127.0.0.1:9280`, Google SSO) or a dedicated relay Browser Home (`relay-login`) |
| Dialog | **Create Key** → "Create API Key": `input[placeholder="API Key Name"]`, "Expire After" Radix combobox, "Restrict Key" switch (on by default), `input[placeholder="Unlimited"]` ("Usage Limits (Credits) Per credit refresh period"), granular permission rows, **Create Key** |
| Expiration options | 15 minutes · 1 hour · 1 day · 7 days · 30 days · 90 days · Never |
| Credit limit | Per credit refresh period (`input[placeholder="Unlimited"]`); set `30000` on Starter (30k credits/mo) |

Pick **90 days** (`expires=YYYY-MM-DD`, today + 90 days) so the provider's expiry matches the `-expYYYY-MM-DD` suffix in
`provider_name`.

## Permissions (Restrict Key = on)

By default every permission row in "Create API Key" starts at **No Access** (clicking **Create Key** with none enabled
opens a "No Permissions Selected" confirmation sub-dialog instead of minting). Scroll each needed row into view and
click its toggle button with real CDP mouse events (`Input.dispatchMouseEvent`), then verify `data-state="active"`:

- `Text to Speech` → **Access** (`POST /v1/text-to-speech/{voice_id}`)
- `Speech to Text` → **Access** (`POST /v1/speech-to-text`, `scribe_v2` word-level Thai STT)
- `Voices` → **Write** (`GET /v1/voices`, `POST /v1/voices/add` Instant Voice Clone)
- `Models` → **Access** (`GET /v1/models`)
- `User` → **Access** (`GET /v1/user/subscription`)
- `Forced Alignment` → **Access** (word-level subtitle alignment)
- `History` → **Read**

## Flags that worked (wire mode)

```bash
NODE_OPTIONS=--experimental-websocket \
INFISICAL_SETUP_PY=tools/infisical_setup.py PYTHON=.venv/bin/python \
node scripts/keyfetch/capture_key.mjs http://127.0.0.1:9280 \
  --tab '^https://elevenlabs\.io/app/developers/api-keys' \
  --project Agents-Core --env prod --as keyfetch-writer --new-only \
  --click '^Create Key$' \
  --match 'user/create-api-key' \
  --field 'xi_api_key=ELEVENLABS_API_KEY_RW' \
  --comment '<purpose>' \
  --meta provider_name=<mx-core-prod-rw-expYYYY-MM-DD> \
  --meta console_url=https://elevenlabs.io/app/developers/api-keys \
  --meta scope=tts-voices-write-models-user-alignment-history-ro \
  --meta expires=<YYYY-MM-DD> \
  --meta owner=CMO
```

- **Create Key** calls `POST https://api.us.elevenlabs.io/v1/user/create-api-key` (HTTP 200) and returns JSON with
  top-level `xi_api_key` (string) plus `metadata`.
- A single `Escape` closes the post-create "API Key – `<name>`" sheet (`dialogs still open: 0`). Move the tab off
  `/app/developers/api-keys` afterwards.

## Verify without seeing the value

1. `.venv/bin/python tools/infisical_setup.py last4 Agents-Core prod ELEVENLABS_API_KEY_RW --as contabo` (or `--as mac`).
2. Authenticated status-only check under `infisical_setup.py run Agents-Core prod --as mac -- ...`:
   `GET https://api.elevenlabs.io/v1/user/subscription` with header `xi-api-key: <ELEVENLABS_API_KEY_RW>` answers HTTP 200.

## Quirks

- Anchor `--tab` with `^https://elevenlabs\.io/` — Stripe's anti-fraud iframe (`https://m.stripe.network/inner.html#url=https%3A%2F%2Felevenlabs.io...`) contains `elevenlabs.io` in its URL fragment and can appear in `/json/list`.
- Permission toggles are Radix segmented controls: synthetic `element.click()` leaves `data-state="inactive"`. Always scroll the button into view and dispatch CDP `mousePressed` + `mouseReleased`, then assert `getAttribute("data-state") === "active"`.
- Revoking a key on the list: click the row's **Open menu** button → **Delete** (`[role="menuitem"]`) → **Delete** in the confirmation dialog.
