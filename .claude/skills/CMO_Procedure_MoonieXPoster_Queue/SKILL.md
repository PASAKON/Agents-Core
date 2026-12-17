---
name: CMO_Procedure_MoonieXPoster_Queue
kind: procedure
owner: CMO
aka: [mooniex-poster-queue]
origin: mooniex-org
description: 'PROCEDURE — Submit any TikTok channel episode (Black Liquidity, MyPasakon, Trader Uncut, ILAG) into the shared MoonieX Poster 1-Card Auto-Queue API (`tools/mooniex_poster.py`), delivering TikTok Drafts, pure 5-hashtag Cover+Description in Telegram, zero-token MoonieX Poster Gmail alerts, and instant auto-cleanup. Trigger on /CMO_Procedure_MoonieXPoster_Queue, "MoonieX Poster", "ส่งคลิปเข้าคิว TikTok", "คิวโพสต์ TikTok".'
created_by: agent
author: {role: project_head, date: "2026-11-22"}
improved_by:
  - {role: project_head, date: "2026-11-23", what: "Q-20261122-1706-dd92 1-Card Pure Auto-Clean Flow: removed Card [2/2] completely so 1 Clip = 1 Review Card, and auto-cleans staged files + bl_episodes row immediately upon TikTok Draft + Telegram + MoonieX Poster Gmail delivery"}
  - {role: cmo, date: "2026-12-18", what: "CEO ruling 2026-12-18 00:24 TH: HARD Rule 5 — zero links/codes in video, edit, spoken audio ('เดี๋ยวแอดมินส่งให้' only), descriptions, or public comments across all channels; Linktree is the sole public exception; links go strictly in 1-on-1 private Inbox when the user asks"}
  - {role: cmo, date: "2026-12-18", what: "CEO ruling Q-20261217-2055-46fa (04:11 TH): for BLACK LIQUIDITY organic episodes, 1 Review Card approval triggers TikTok Draft (SEND_TO_USER_INBOX) + immediate YouTube (@blackliquidityth) & Facebook Page (facebook.com/blackliquidity) API publishing before staged-file auto-clean"}
audience: [cmo, cto, developer, video_editor]
---

# MoonieX Poster — Shared Multi-Channel TikTok 1-Card Auto-Queue, API & Gmail Pipe

Input: Approved or candidate vertical `9:16` MP4 video, `1080×1920` cover image (`JPG`), and pure copy-ready Thai description (`≤5` `#tags`, brand tag first) · Output: Single Review Card (`Q-...` with Video attached) -> Per-Channel 5-Clips/24h Auto-Queue -> TikTok API Draft (`SEND_TO_USER_INBOX`) + Telegram Cover & Pure Description + Zero-Token **`MoonieX Poster`** Gmail Notification + Instant Auto-Cleanup (`bl_completed_log`) · Tool: `tools/mooniex_poster.py` & HTTP API `http://127.0.0.1:8095/api/v1/poster/*` (`bl-flow-daemon.service` on Contabo).

Every TikTok channel in the org (`Black Liquidity` `@black_liquidity`, `MyPasakon` `@mypasakon`, `Trader Uncut`, `ILAG`, `KhaoHom`) shares this single delivery pipe and rule set so projects never duplicate upload scripts, never collide across channels, and never waste AI tokens during publishing or cleanup.

## HARD — Every delivery to the CEO goes through the TikTok API with its Description (CEO 2026-12-05 02:10 TH)
CEO: "ไม่ว่าจะเป็น Image หรือ VIdeo การส่ง จะต้องส่งมาใน API TIKTOK + Description เท่านั้น ทำตามกฏด้วย อย่าส่งมา ให้ฉันต้องโพสเอง".
- Video **and** image (photo carousel) both go into the channel's TikTok Draft through the API. Every delivery reports its publish_id; a buried Draft is re-sent, not left for him to dig out.
- If the API route is missing (photo posts need PULL_FROM_URL from a verified prefix), file the gap to the CTO and hold the delivery. Never fall back to a manual upload.
- **One format on every channel (CEO 02:15 TH: "ทำไม ไม่ทำให้เหมือนๆ กัน ทุกช่อง มันเสียเวลา"):** the Telegram delivery is ONE message, the cover with the copy-ready Description (+ the client's tags) as its caption, `send_media_to_ceo(cover, caption=description)` as `bl_flow_manager.complete_delivery_and_clean` does. No separate text, no preamble. Use `tools/mooniex_poster.py submit` so the system does it the same way each time.
- **Why HARD:** a CEO ruling on how work reaches him. On 5 Dec two carousels went out as Telegram albums, and Bitunix EP.02 went as a cover and a separate text message, so he had to post them himself.

## When to invoke

- Delivering any finished TikTok video from any channel (`Black Liquidity`, `MyPasakon`, etc.) for CEO review, queuing, TikTok Draft upload, Telegram description handoff, and Gmail ready-to-post notification.
- Connecting a new TikTok channel account (`tools/mooniex_poster.py auth --account <slug>`) or inspecting/flushing the multi-channel queue (`tools/mooniex_poster.py status` / `flush`).

## When NOT to invoke

- Editing or rendering the episode's video/graphics itself: use the channel's own production skill (`CMO_Procedure_BlackLiquidity_RealEventFootage`, `CMO_Procedure_BlackLiquidity_Cut`, `CMO_Standard_MYPASAKON_NeonDNA`, `CMO_Workflow_KhaoHomEpisode`).
- Publishing multi-language YouTube long-form A/B/C tests: use `CMO_Rules_YouTube_MultiLangAB`.

## Steps

1. **Link the TikTok channel account once (if no `state/tiktok/tokens-<account>.json` exists on Contabo yet).**
   - Run:
     ```bash
     /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/mooniex_poster.py auth --account mypasakon
     ```
   - Send the authorize URL via `/relay` (`relay-login`) once so `tokens-mypasakon.json` is stored on Contabo (`0600`).
   - *Stop if* `auth` fails due to missing `TIKTOK_CLIENT_KEY` in Infisical.

2. **Prepare the Cover Image and Pure Copy-Ready TikTok Description (4-Hashtag AI Cap — Reserving Slot `#5` for CEO).**
   - Extract the episode's `1080×1920` cover still (`cover.jpg`, e.g. at `t = 2.5s` where the full headline and narrator are sharpest).
   - Write the pure copy-ready TikTok Description text file (`desc.txt`) with **zero extra headers/labels** and **at most 4 `#tags`** (CEO ruling 2026-12-18: reserving TikTok's 5th hashtag slot for the CEO to add 1 tag manually before posting; YouTube & Facebook API descriptions may carry purposeful topic tags in moderation, e.g. `3–6` real tags), where **`#tag` #1 is always the channel's brand tag**:
     - `black_liquidity` -> `#blackliquidity` + 3 situation-specific tags
     - `mypasakon` -> `#mypasakon` + 3 situation-specific tags
   - *Stop if* the TikTok `desc.txt` contains more than 4 `#tags` (`CMO_Rules_TikTok_Hashtags` Rule 1).

3. **Submit the episode into the shared MoonieX Poster API Pipe (1 Review Card per Clip).**
   - From any host (Mac, Contabo, or Winbox), run:
     ```bash
     /Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/mooniex_poster.py submit \
       --channel "MyPasakon" \
       --account mypasakon \
       --project MYPASAKON \
       --ep "EP.01" \
       --date "27 NOV 2026" \
       --title "ชื่อคลิปสั้นกระชับ" \
       --video /path/to/master.mp4 \
       --cover /path/to/cover.jpg \
       --description-file /path/to/desc.txt
     ```
   - The CLI automatically compresses videos `>9.5 MB` into a faststart 1-chunk H.264/AAC MP4, stages `<account>_<ep>.mp4` and `<account>_<ep>_cover.jpg` to Contabo, calls `POST http://127.0.0.1:8095/api/v1/poster/enqueue`, and returns the **single Review Card (`Q-...`, attaching the Video MP4, 7-day TTL)**.
   - Print the returned Card ID + `https://terminal.mooniex.com/run#<id>` in one short line and end your turn.

4. **Automatic Zero-Trigger Execution, Live `/run` Countdown & Auto-Clean (`bl-flow-daemon.service` + `MoonieX-Console` — 0 AI Tokens, 0 API Spam).**
   - **When CEO taps Option 1 (`ยืนยัน — ส่งขึ้น TikTok Draft + ส่งปก & Description เข้า Telegram`) on the Review Card**:
     - Each channel (`account`) has its **own independent 5-clips/24h TikTok API quota bucket** (`PRIMARY KEY (account, ep)`), tracked to the **exact TikTok server second** via `tiktok_slot_ledger` (`publish_id` Snowflake `int(v2_id) >> 32` + `86400s` + `5s` safety buffer).
     - **If a slot is open right now (`<5` active `SEND_TO_USER_INBOX` shares)**: refreshes any expiring token (`<1h`), uploads the video to TikTok API `--draft` (`SEND_TO_USER_INBOX`) immediately, and persists `publish_id` before downstream notifications.
     - **If all 5 slots for that channel are currently active (`QUEUED_FOR_TIKTOK_SLOT`)**:
       - **Live `/run` Countdown Card**: `terminal.mooniex.com/run` (`GET /api/run/poster-queue` -> `#grp-live` `กดแล้ว กำลังรัน`) keeps the approved card visible on `/run` with a **live 1-second countdown (`ส่งใน HH:MM:SS`)** and exact unlock wall-clock time (`ส่งอัตโนมัติ 23 พ.ย. 15:17:15 น.`), hiding it from `เสร็จแล้ว` until delivery actually finishes.
       - **Zero-Spam Anti-Rate-Limit Discipline**: Never polls `video/init` while waiting for `exact_unlock_ts` (`0` wasted `spam_risk_too_many_pending_share` upload attempts); checks read-only `POST /v2/post/publish/status/fetch/` at most once every **20 minutes** (`3/hr`) so if the CEO publishes a pending draft early (`PUBLISH_COMPLETE`), the slot unlocks ahead of 24h automatically.
     - **The moment TikTok accepts the video**:
       1. **Telegram**: Sends **ONLY `cover.jpg` with the pure copy-ready Description as its caption** (NEVER sends the `.mp4` video file to Telegram).
       2. **Gmail (`MoonieX Poster`)**: Sends **1 unread Gmail notification** (`0` AI tokens, `0` agent wakeup, via `run-mail-sender.mjs`) with:
          - **From**: `MoonieX Poster`
          - **Subject**: `พร้อมโพสต์! [<Channel>] <EP.X> <Title>`
          - **Body**: Concise 4-line summary (`ช่อง`, `คลิป`, `กำหนดลง`, `สถานะ`).
       3. **Immediate Multi-Platform API Publish for `BLACK LIQUIDITY` (`Q-20261217-2055-46fa`, CEO 2026-12-18):** For organic `black_liquidity` episodes (excluding TikTok Shop Basket clips and private Customer-Care Tutorials), approval on the Review Card also publishes **immediately via API** to **YouTube (`@blackliquidityth`, `UCOAepnUB9kmEj75ofIrbgjg` via `tools/yt_jadetally.py --channel blackliquidity`, `containsSyntheticMedia=True`, custom cover)** and **Facebook Page (`facebook.com/blackliquidity`)** with zero links/codes in the video description, while TikTok continues delivering as **TikTok Draft (`SEND_TO_USER_INBOX`)** as normal (**before** staged files are deleted in sub-step 4).
       4. **Instant Auto-Clean & `Edit Kit/` Drive Archive (`Q-20261122-1706-dd92` & `Q-20261213-1754-0163`)**: Logs completion in `bl_completed_log`, deletes staged `<account>_<ep>.mp4` and `<account>_<ep>_cover.jpg` files, deletes the row from `bl_episodes` immediately (**zero Card `[2/2]`**), and clears the countdown card from `กดแล้ว กำลังรัน` on `/run`. The owning editor session ensures `Audio/`, `AI Drafts/`, `Edit Kit/` (portable code + `Pure-Art.jpg` + `plates.tar.gz` + `SHARED_ASSETS.json` + `BUILD.md`), and `Finals/` are archived and MD5-verified on Google Drive via `python3 tools/episode_kit.py archive --drive-episode <id> ...` and wipes the episode's `Work/` & `winbox:<ep>-render/` folders across Mac, Contabo, and Winbox immediately (pulling back via `tools/episode_kit.py pull` only if a revision is requested).
   - **When CEO taps Option 2 (`แก้ไข / ทำใหม่`) on the Review Card**:
     - The daemon wakes the originating AI session (`tools/send_to_agy.py`) with the CEO's exact revision note so the AI rebuilds the clip and re-runs `tools/mooniex_poster.py submit`.

## Rules

1. **HARD — Never send the `.mp4` video file to Telegram, and never include extra headers/status text in the Telegram caption; send ONLY the Cover Photo (`JPG`) with the 100% pure copy-ready TikTok Description (`≤4` `#tags` from AI so Slot `#5` stays open for the CEO's manual tag, brand hashtag `#1`) as its caption (CEO rulings 2026-11-22 & 2026-12-18).**
   **Why hard:** operator speed & zero clutter — the CEO already reviews the video inside the `/run` Review Card, and long-presses the Cover Photo in Telegram to copy the caption directly into TikTok in 1 tap; TikTok also truncates hashtags beyond 5 (`"วิธีการส่ง Description อยากให้ส่ง ปก Video + Description ที่พร้อม Copy เลยได้ไหม ไม่ต้องส่งข้อความอื่นๆ มา ... Tiktok จำกัดแค่ 5 #tags เท่านั้น ... Video ไม่ต้องส่งมาใน Telegram"`).

2. **HARD — Every ready-to-post Gmail notification must come from sender display name `MoonieX Poster` (never `MoonieX Run`) with subject `พร้อมโพสต์! [<Channel>] <EP.X> <Title>` and zero AI token spend / zero agent wakeup (CEO ruling 2026-11-22).**
   **Why hard:** inbox signal clarity & quota conservation — separating `MoonieX Poster` from `MoonieX Run` lets the CEO scan Gmail immediately for clips ready to post on TikTok without waking any LLM session (`"ไม่ใช้ MoonieX Run ได้ไหม อยากให้เป็น MoonieX Poster ตามด้วย Topic พร้อมโพสต์! [ช่องไหน เช่น Black Liquidity, MyPasakon อื่นๆ] EP.X [ชื่อคลิป] แล้วก็รายละเอียดเล็กน้อย ... ไม่เปลือง Token และไม่ปลุก Agent"`).

3. **HARD — Keep queue state and 24-hour retry timers strictly isolated per `account` (`PRIMARY KEY (account, ep)`) so one channel's 5-clip/24h TikTok API window never blocks another channel (CEO ruling 2026-11-22).**
   **Why hard:** multi-channel throughput — TikTok enforces `spam_risk_too_many_pending_share` (5 pending shares per rolling 24h) per creator user account, not per developer app.

4. **HARD — 1 Clip = 1 Review Card only; never raise a second confirmation card (`[2/2]`) after TikTok upload — auto-delete staged files and clear the `bl_episodes` row immediately once TikTok Draft + Telegram + `MoonieX Poster` Gmail succeed (`Q-20261122-1706-dd92`, CEO ruling 2026-11-23).**
   **Why hard:** operator speed — deleting local phone drafts or tapping a post-upload `[2/2]` card does not speed up TikTok's server-side rolling 24-hour API quota, so a second card only created unnecessary manual clicks (`"ตัดใบ [2/2] ออกเลย — ส่งเข้า TikTok+TG+Gmail เสร็จแล้วเคลียร์ตาราง Auto ทันที"`).

5. **HARD — Zero Links or Partner Codes in the Video, Description, or Public Comments Across Every Channel; Sole Public Exception Is `Linktree`, and Links Go Only in 1-on-1 Private Inbox When the User Asks (CEO ruling 2026-12-18).**
   **Why hard:** evergreen clip longevity & compliance/attribution protection — before calling `tools/mooniex_poster.py submit`, verify that neither the rendered video/audio nor `desc.txt` (nor any first-comment/reply text) contains a URL or partner code (say `"เดี๋ยวแอดมินส่งให้"` only; `Linktree` on Bio is the sole public link, and links are sent strictly in 1-on-1 private Inbox after the user requests them — `ALL_Rules_HumanVoice` Rule 7).

6. **HARD — `BLACK LIQUIDITY` Multi-Platform Delivery Upon Approval (`TikTok Draft` + Immediate `YouTube` & `Facebook` API Publish — CEO `Q-20261217-2055-46fa`, 2026-12-18).**
   **Why hard:** multi-platform reach with zero manual re-upload — every newly approved organic `BLACK LIQUIDITY` episode goes to **TikTok Draft (`@black_liquidity`)** as normal AND publishes **immediately via API** to **YouTube (`@blackliquidityth`)** and **Facebook Page (`facebook.com/blackliquidity`)** upon Review Card approval (historical backlog episodes drip at `2–3` clips/day via `tools/bl_multi_drip.py`, backfilling any missing `Finals/` master with the full-quality watermark-free download from TikTok Studio).

## Verify

```bash
/Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/mooniex_poster.py status
```
Done looks like:
- Prints JSON `{"ok": true, "episodes": [...]}` from `http://127.0.0.1:8095/api/v1/poster/status`.
- Every active episode shows its `account`, `channel_label`, `ep`, `state` (`WAIT_STAGE1` | `QUEUED_FOR_TIKTOK_SLOT`), and active Review Card ID; delivered episodes are logged in `bl_completed_log` and auto-removed from `bl_episodes`.

## Field notes

- 2026-11-22 [MISSING] §Steps/§Rules — Created shared multi-channel `MoonieX Poster` API, CLI (`tools/mooniex_poster.py`), and `MoonieX Poster` Gmail sender format per CEO rulings on 2026-11-22 across `Black Liquidity` and `MyPasakon` *(Stage 2 `[2/2]` cleanup card `[SUPERSEDED 2026-11-23]` by `Q-20261122-1706-dd92`)* · evidence: tools/mooniex_poster.py, POSTER-black_liquidity-EP.14-1795361514 → §Steps, §Rules · status: promoted
- 2026-11-22 [WRONG] §Steps-4 — TikTok `access_token` expires every 24h (`expires_in: 86400`), and systemd minimal `PATH` omits `/usr/local/bin/infisical`; fixed permanently in `bl-flow-daemon.service` (`Environment=PATH=/usr/local/sbin:/usr/local/bin:...`) and `ensure_fresh_tiktok_token()` (auto-refreshes when `<1h` left + auto-retries on `401 access_token_invalid` + alerts Telegram on any non-quota error + persists `publish_id` before downstream calls) · evidence: v_inbox_file~v2.7711038848037308434, Q-20261122-1650-09be → §Steps · status: promoted
- 2026-11-23 [WRONG] §Steps-4/§Rules-4 — CEO ruled in `Q-20261122-1706-dd92` (`"ตัดใบ [2/2] ออกเลย — ส่งเข้า TikTok+TG+Gmail เสร็จแล้วเคลียร์ตาราง Auto ทันที"`) to eliminate Card `[2/2]` completely because TikTok's 5-clip/24h quota unlocks strictly by server timestamp, not by local draft deletion or manual confirmation; updated `bl_flow_manager.py` and skill to 1-Card Pure Auto-Clean Flow · evidence: Q-20261122-1706-dd92 → §Steps, §Rules-4 · status: promoted
- 2026-11-23 [MISSING] §Steps-4 — CEO requested keeping queued episodes visible on `terminal.mooniex.com/run` with an exact, zero-guess, zero-spam countdown until delivered (`"ให้ RunCard ยัง Show อยู่ที่ Terminal Run ได้ไหม ฉันจะได้รู้ว่า ยังมีงานที่กำลัง นับเวลา ถอยหลัง รออยู่นะ ... ถ้าคำนวณเวลาได้แม่นยำจะดีมาก แบบไม่บัคและไม่ Error หรือ ไม่ประมาน และไม่เชคถี่ จน Tiktok หาว่า Spam"`): implemented `tiktok_slot_ledger` decoding TikTok's exact server Snowflake second (`publish_id >> 32` + `86400s` + `5s`), eliminated blind `video/init` polling (0 upload spam; gentle 20-min read-only `status/fetch` check for early `PUBLISH_COMPLETE`), and wired live 1s countdown rows in `#grp-live` (`กดแล้ว กำลังรัน`) on `/run` · evidence: Projects/MoonieX/Console/public/js/run.js, /opt/MoonieXHQ/Work/bl-tiktok-queue/bl_flow_manager.py → §Steps-4 · status: promoted
