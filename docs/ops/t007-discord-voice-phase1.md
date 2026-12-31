# T007 Discord Voice Meeting Room — Phase 1 ("Option B-Lite — $0 Fast-Path")

Template service and read-only bridge for the MoonieX Discord voice meeting room (CEO GO `Q-20261230-2051-8d63`).

## Safety Guarantees (7 CFO / Security Circuit Breakers)
1. **Isolated Gemini Key & Budget:** Reads only `GEMINI_DISCORD_VOICE_API_KEY` (alias `DISCORD_VOICE_GEMINI_KEY`) from Infisical `Agents-Core/prod` folder `/discord-voice`; refuses reuse of `CARE_GEMINI_API_KEY` or `GEMINI_API_KEY`. Strict allowlist: `gemini-2.5-flash-lite`, `gemini-3-flash-preview`, `gemini-3-flash`. Sliding context `<= 12` turns (`<= 1,200`-char rolling summary). Monthly list-credit cap `<= $10.00` (`$0.00` real cash) tracked in `state/voice-bridge/usage.json` (`0600`, `O_NOFOLLOW`). Paid LLM/TTS providers are hard-banned in code.
2. **Colab Guard Disabled:** `COLAB_VOICE_ENABLED = False` in Phase 1.
3. **Single Ear & Anti-Loop:** Dynamic `2..5` bot loader; only `cos` joins with `selfDeaf: false`. All other bots (`cto`, optional `cmo`/`cgo`/`cfo`) join with `selfDeaf: true`. Audio packets are accepted only from `DISCORD_CEO_USER_ID` (numeric snowflake). Floor Lock enforces 1 speaker at a time, immediate barge-in (`<200ms`), `max_consecutive_agent_turns = 2`, and `120` LLM calls/hour.
4. **Read-Only 2-Layer Architecture:** Layer 1 serves zero-model snapshots (`docs/plans/*-STATUS.md`, latest CGO funnel JSON, host fill, portfolio summary) and `edge-tts` Thai presets. Layer 2 writes `0600` `O_NOFOLLOW` JSON queries stamped `[VOICE-ADVISORY READ-ONLY NO-EXEC]` under `state/voice-bridge/queries/`, wakes at most 1 explicitly named CXO only when `idle` (`>= 60s` cooldown), and blocks merge/deploy/git/spend/secret/delete/customer-send commands with a `/run` advisory refusal.
5. **Host Fill & Memory Cap:** Preflight refuses boot when RAM/CPU `>= 85%` or disk `>= 89.5%`. Systemd template enforces `MemoryHigh=300M`, `MemoryMax=384M`, `CPUQuota=40%`, `NoNewPrivileges=yes`, and `ProtectSystem=strict`.
6. **Zero-Cost Transport & Clean Git:** Discord Voice WebSocket directly (`ngrok` banned). Phase-2 tunnels allow only Cloudflare Tunnel (`.trycloudflare.com`) or Tailscale (`.ts.net` / CGNAT). Never commit `tools/discord_voice/node_modules/`.
7. **Shared Community Guild Isolation & Intruder Kill-Switch:** Reuses the existing MoonieX Community Discord server safely by hard-requiring `DISCORD_GUILD_ID`, `DISCORD_VOICE_CHANNEL_ID`, and optional `DISCORD_EXEC_TEXT_CHANNEL_ID` (defaults to the voice channel's built-in text chat). Before joining voice or sending any text, `sidecar.mjs` verifies `@everyone` explicitly denies both `ViewChannel` and `Connect` (`0x100400`) and no unauthorized user/overwrite is present. Real-time `voiceStateUpdate` kills audio, drops voice connections, and locks down all further `speak`/`post_text` if any non-CEO, non-bot user enters the executive voice channel.

## Winbox Compatibility
- `probe_host_fill()` uses Windows `GlobalMemoryStatusEx`, `GetSystemTimes` (150ms delta), and `shutil.disk_usage` when `os.name == "nt"` (no `/proc/meminfo` or `os.getloadavg`).
- `build_edge_tts_command()` checks `.venv/Scripts/edge-tts.exe` on Windows as well as `.venv/bin/edge-tts` on Linux.

## `/run`-Gated Community Admin CLI
- `sidecar.mjs` performs zero guild mutations.
- Use `tools/discord_community_admin.py` for community/channel management:
  - Read-only check: `python tools/discord_community_admin.py audit-exec-room --json`
  - Dry-run plan: `python tools/discord_community_admin.py plan-op --op lock_exec_room --params-json '{}' --json`
  - Mutating apply: requires both `--approved-card <RUN_OR_Q_ID>` and `DISCORD_COMMUNITY_APPLY=1` set on an approved CEO `/run` card.

## CEO Setup Checklist (Never paste tokens in chat)
1. Reuse the existing MoonieX Community Discord server and record:
   - Guild ID (`DISCORD_GUILD_ID`)
   - Private Executive Voice Channel ID (`DISCORD_VOICE_CHANNEL_ID`, `@everyone` View Channel = Deny & Connect = Deny)
   - Optional Executive Text Channel ID (`DISCORD_EXEC_TEXT_CHANNEL_ID`, defaults to voice channel's built-in text chat)
   - Your Discord User ID (`DISCORD_CEO_USER_ID`)
2. Create Bot Applications (recommended demo: 2 bots `cos` + `cto`; full team adds `cmo`, `cgo`, `cfo`):
   - Enable `Message Content` and `Guild Voice States` intents only.
   - Invite with `Connect`, `Speak`, `View Channels`, and `Send Messages` only (no Administrator).
3. Store secrets in **Infisical `Agents-Core/prod` folder `/discord-voice`**:
   - `GEMINI_DISCORD_VOICE_API_KEY` (dedicated key, never Care or org default)
   - `DISCORD_GUILD_ID`, `DISCORD_CEO_USER_ID`, `DISCORD_VOICE_CHANNEL_ID`, optional `DISCORD_EXEC_TEXT_CHANNEL_ID`
   - `DISCORD_COS_BOT_TOKEN`, `DISCORD_CTO_BOT_TOKEN`
   - Optional (zero code change): `DISCORD_CMO_BOT_TOKEN`, `DISCORD_CGO_BOT_TOKEN`, `DISCORD_CFO_BOT_TOKEN`

## Install & Preflight (Contabo)
1. Install Node sidecar dependencies locally outside git (never commit `node_modules/`):
   `npm --prefix tools/discord_voice install --omit=dev`
2. Run preflight via Infisical (prints pass/fail checks only, never secret values):
   `python3 tools/infisical_setup.py run Agents-Core prod --path /discord-voice --as contabo -- .venv/bin/python tools/discord_voice_bridge.py preflight --json`
3. Only after preflight returns `"ok": true`:
   - Copy `deploy/systemd/org-discord-voice.service` to `/etc/systemd/system/org-discord-voice.service`
   - Run `systemctl daemon-reload` and `systemctl enable --now org-discord-voice.service`

## Rollback
1. Run `systemctl disable --now org-discord-voice.service`.
2. Reset bot tokens in the Discord Developer Portal if compromise is suspected.
