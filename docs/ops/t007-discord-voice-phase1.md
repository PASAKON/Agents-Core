# T007 Discord Voice Meeting Room — Phase 1 ("Option B-Lite — $0 Fast-Path")

Template service and read-only bridge for the MoonieX Discord voice meeting room (CEO GO `Q-20261230-2051-8d63`).

## Safety Guarantees (7 CFO / Security Circuit Breakers)
1. **Isolated Gemini Key & Budget:** Reads only `GEMINI_DISCORD_VOICE_API_KEY` (alias `DISCORD_VOICE_GEMINI_KEY`) from Infisical `Agents-Core/prod` folder `/discord-voice`; refuses reuse of `CARE_GEMINI_API_KEY` or `GEMINI_API_KEY`. Strict allowlist: `gemini-3.5-flash-lite` (default, `$0.30` input/audio, `$2.50` output incl. `thoughtsTokenCount` per 1M tokens), `gemini-2.5-flash-lite`, `gemini-3-flash-preview` (`gemini-3-flash` removed). Thinking is capped at `thinkingLevel: minimal` (or `thinkingBudget: 0` on 2.5) with `maxOutputTokens` `512` (Brain) / `384` (STT) so reasoning never starves short replies. Sliding context `<= 12` turns (`<= 1,200`-char rolling summary). Monthly list-credit cap `<= $10.00` (`$0.00` real cash) tracked in `state/voice-bridge/usage.json` (`0600`, `O_NOFOLLOW`). Paid LLM/TTS providers are hard-banned in code.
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

## Conversation Loop (Ear, Brain, Mouth, Latency)
- **Ear (`sidecar.mjs` + `floor_lock.mjs`):** `cos` (only `selfDeaf: false` bot) decodes Opus packets via `prism-media` + `opusscript` (no native build; pinned in `package.json`, startup probes decoder and exits hard if unavailable) strictly for `DISCORD_CEO_USER_ID` (all bot and other human IDs dropped at entry). `SpeakingMap` `'end'` (`100ms`) does not flush or drop the floor; `AfterSilence` (`DISCORD_VOICE_SILENCE_MS`, default `700ms`) ends the utterance, downsamples in memory to 16kHz mono WAV, wipes its audio chunk buffers immediately, and emits `ceo_utterance`.
- **Minimal Sidecar Env:** Python spawns `/opt/node-v22/bin/node sidecar.mjs` with only Discord bot tokens, Discord IDs, and minimal runtime vars (`PATH`, `HOME`, `TZ`, `NODE_ENV`, `DISCORD_VOICE_SILENCE_MS`). No Gemini key or org database env is passed to Node.
- **STT Policy (explicit disclosure):**
  - **Provider:** `Google Gemini API (generateContent)` via allow-listed model (default `gemini-3.5-flash-lite`).
  - **Destination:** CEO audio goes directly over HTTPS to `generativelanguage.googleapis.com` only (API key sent via `x-goog-api-key` header, never in URLs or logs). No third-party STT vendor is used.
  - **Cost:** Uses the isolated `GEMINI_DISCORD_VOICE_API_KEY` inside the `$10.00/mo` list-credit cap (`$0.00` real cash). Official `gemini-3.5-flash-lite` paid-tier rates: `$0.30/1M` input (incl. audio), `$2.50/1M` output (incl. `thoughtsTokenCount`). Per-call estimated spend is recorded in `state/voice-bridge/usage.json` (`0600`, `O_NOFOLLOW`).
  - **Audio Retention:** **In-memory only — zero audio is written to or kept on disk after the turn.**
- **Brain (`discord_voice_bridge.py`):** Runs each turn on a worker thread so the supervisor stays responsive to `ceo_speaking_start` barge-in (dropping stale LLM answers mid-stream) and API/TTS errors (caught per turn, logs error type only, speaks a short Thai retry prompt, always releases floor, keeps room open). Streams answers via Gemini `:streamGenerateContent?alt=sse` from the zero-model read-only status snapshot + `<= 12`-turn sliding window (`<= 1,200`-char rolling summary). Enforces HumanVoice Rule 8 (short, plain spoken Thai, `1-2` short sentences, zero markdown/URLs/AI-banned characters, short posts) and blocks exec/spend/send actions before calling the LLM.
- **Mouth (streamed `edge-tts`):** Uses `edge_tts.Communicate.stream()` (`0.27-0.35s` first audio vs `1.3s` whole-file CLI), streaming MP3 chunks into a Node `PassThrough` `AudioResource` (`speak_stream_start`/`chunk`/`end`). Barge-in destroys the active stream immediately (`speak_stream_cancel`). Async `sendText` rejections are caught and emitted as `send_text_error` without killing Node.
- **Latency Logging:** Appends numeric-only per-stage timings (`turn_id`, `eos_ts_ms`, `stt_ms`, `llm_first_token_ms`, `first_audio_ms`, `played_ms`, `total_ms`, `model`, `role` — zero chat text, audio, or tokens) to `state/voice-bridge/latency.jsonl` (`0600`, `O_NOFOLLOW`). Summarize median and p95 (target `20+` turns) with:
  `.venv/bin/python tools/discord_voice_bridge.py latency-report --json`

## On-Demand Room Control (Never Enabled at Boot)
- `start` and `stop` drive `org-discord-voice.service` via `/usr/bin/systemctl` when root, or `sudo -n /usr/bin/systemctl` when non-root (COS runs as `sompong`, uid `994`). Never direct `Popen`, so `MemoryMax=384M`, `CPUQuota=40%`, `RuntimeMaxSec=7200`, cgroup isolation, and Infisical `/discord-voice` always apply. The systemd template has **no `[Install]` section** and `Restart=no`.
- **Real startup confirmation (`start`):** Waits up to `15s` (`--wait-s`) for `/run/org-discord-voice/status.json` (`0644`, non-secret allow-list, preserved across exit via `RuntimeDirectoryPreserve=yes`) to reach `state=active` with `is-active == active`, or returns `ok: false` with safe `preflight_errors` codes if the unit exits early. `state/voice-bridge/` stays `0700 root:root` and is never loosened.
- **Exact COS sudoers line (`/etc/sudoers.d/org-discord-voice-cos`, `0440`, validated with `visudo -cf`):**
  `sompong ALL=(root) NOPASSWD: /usr/bin/systemctl start org-discord-voice.service, /usr/bin/systemctl stop org-discord-voice.service, /usr/bin/systemctl is-active org-discord-voice.service`
- **PID-verified crash-safe `stop`:** Calls `systemctl stop org-discord-voice.service` (via `sudo -n` for `sompong`). Any root fallback PID cleanup compares `/proc/<pid>/stat` field 22 (`starttime`) and `/proc/<pid>/cmdline` stored in `state/voice-bridge/session.json`; on mismatch it refuses to signal and just marks `stopped`.
- **Independent max-session timer:** Owned by the Python supervisor (`deadline_ts` checked in the non-blocking loop plus an independent `threading.Timer`), so the room tears down at the deadline even if `sidecar.mjs` hangs or dies.
- **Auto-stop on CEO leave & cancel on rejoin:** `sidecar.mjs` emits `ceo_left` and `ceo_joined` on `voiceStateUpdate`; `ceo_joined` clears the leave timer immediately even if the CEO stays quiet.
- **Reply TTS lock isolation:** `dispatch_ready_replies` runs on a single-flight background thread and synthesizes `edge-tts` outside `write_lock`, so slow TTS never blocks barge-in or the supervisor loop.
- Commands:
  - Start: `.venv/bin/python tools/discord_voice_bridge.py start --json`
  - Status: `.venv/bin/python tools/discord_voice_bridge.py session-status --json`
  - Stop: `.venv/bin/python tools/discord_voice_bridge.py stop --json`

## Install (Single Card Block — Contabo, Do NOT Enable at Boot)
Run once on Contabo after Infisical `/discord-voice` is populated and disk is `< 89.5%`:
```bash
set -euo pipefail
PATH=/opt/node-v22/bin:$PATH /opt/node-v22/bin/npm --prefix /opt/MoonieXHQ/Agents/Core/tools/discord_voice ci --ignore-scripts --omit=dev
install -d -m 0700 -o root -g root /opt/MoonieXHQ/Agents/Core/state/voice-bridge
install -m 0644 /opt/MoonieXHQ/Agents/Core/deploy/systemd/org-discord-voice.service /etc/systemd/system/org-discord-voice.service
systemctl daemon-reload
tmp_sudo="$(mktemp)"
trap 'rm -f "$tmp_sudo"' EXIT
printf '%s\n' 'sompong ALL=(root) NOPASSWD: /usr/bin/systemctl start org-discord-voice.service, /usr/bin/systemctl stop org-discord-voice.service, /usr/bin/systemctl is-active org-discord-voice.service' > "$tmp_sudo"
visudo -cf "$tmp_sudo"
install -m 0440 "$tmp_sudo" /etc/sudoers.d/org-discord-voice-cos
# Do NOT enable org-discord-voice.service at boot.
```

Then verify preflight via Infisical (checks Node `>= 22`, required `node_modules` incl. `opusscript`, `ffmpeg`, and all 7 breakers; never prints secrets):
`python3 tools/infisical_setup.py run Agents-Core prod --path /discord-voice --as contabo -- .venv/bin/python tools/discord_voice_bridge.py preflight --json`

## Rollback
1. Run `.venv/bin/python tools/discord_voice_bridge.py stop --json` (and `systemctl stop org-discord-voice.service` if started via systemd).
2. Reset bot tokens in the Discord Developer Portal if compromise is suspected.
