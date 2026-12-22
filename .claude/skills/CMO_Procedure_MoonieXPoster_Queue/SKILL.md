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
  - {role: cmo, date: "2026-12-18", what: "CEO ruling Q-20261217-2137-16e7 (04:40 TH): Smart Queue 16:00 TH primary anchor + 3-mode Review Card (ทันที / ตามคิวต่อท้าย 16:00 / ระบุเลขวัน 1-31 พร้อมดักวันผิดและถามซ้ำเมื่อไม่ชัวร์) + dynamic anti-spam spacing (Max 5 clips/day) + top-right date-stamp 03:00 grace window & $0 auto re-render"}
  - {role: cmo, date: "2026-12-18", what: "CEO ruling 2026-12-18 19:17 TH: HARD decoupled TikTok Draft Immediate-on-Approval vs YouTube/Facebook Scheduled-Slot Queue — deliver TikTok Draft + Telegram Cover/Description + MoonieX Poster Gmail immediately upon approval (after HEADER_DATE sync) even when queued for future days, while holding staged files in AWAITING_YTFB_ONLY until scheduled_slot_ts (16:00 TH) for YouTube & Facebook auto-publish"}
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
       --stamped-date "2026-11-27" \
       --edit-kit-dir /path/to/Edit_Kit \
       --title "ชื่อคลิปสั้นกระชับ" \
       --video /path/to/master.mp4 \
       --cover /path/to/cover.jpg \
       --description-file /path/to/desc.txt
     ```
   - The CLI automatically compresses videos `>9.5 MB` into a faststart 1-chunk H.264/AAC MP4, stages `<account>_<ep>.mp4` and `<account>_<ep>_cover.jpg` to Contabo, calls `POST http://127.0.0.1:8095/api/v1/poster/enqueue`, and returns the **single Review Card (`Q-...`, attaching the Video MP4, 7-day TTL)**.
   - Print the returned Card ID + `https://terminal.mooniex.com/run#<id>` in one short line and end your turn.

4. **Smart Queue (`16:00 น.` Anchor · Max `5` Clips/Day), 3-Mode Review Card, Smart Numeric Date Parser & `03:00 น.` Date-Stamp Sync (`Q-20261217-2137-16e7`, CEO 2026-12-18).**
   - **Review Card Options (4 buttons on the Final Video Review Card — zero extra workflow cards):**
     1. **`อนุมัติ · ทันที (โพสต์ภายในวันนี้ AI จัดสล็อตไวที่สุดให้)`** — Urgent / breaking-news insert for today without dropping or canceling today's already-scheduled clip(s).
     2. **`อนุมัติ · ตามคิว (เอาไปต่อท้ายสุด เวลาหลัก 16:00 น.)`** — Appends to the next open tail day at the primary **`16:00 น.` (`Asia/Bangkok`)** API anchor time.
     3. **`อนุมัติ · ระบุวันที่เอง (พิมพ์เฉพาะตัวเลขวันในช่องคอมเมนต์)`** — CEO types just the day number (`1`–`31`) in the card comment box.
     4. **`ขอแก้ไขเนื้อหา / ตัดใหม่`** — Wakes the originating AI session with the CEO's text note and up to 5 attached comment images.
   - **Smart Numeric Date Parser (`1..31`) & Ask-Again Safety Gate:**
     - `n >= today.day` (and valid in current month) -> schedules on day `n` of **this month** (`16:00 น.` anchor, or evenly spaced if other clips already occupy that date).
     - `n < today.day` (e.g., today is `18` or `31` and CEO types `1`, `2`, `3`, `4`) -> automatically resolves to day `n` of the **next month** (rolling Dec -> Jan year automatically).
     - **Non-existent calendar day in current month** (e.g., typing `31` in a 30-day month like Apr/Jun/Sep/Nov, or `29..31` in Feb) -> automatically rolls forward to **day `1` of the next month**.
     - **Ambiguous / invalid input (`Ask-Again Safety Card` — NEVER guess):** if the comment contains `n > 31` (e.g., `34`), words/letters mixed with digits, multiple conflicting numbers, an empty comment when Option 3 was tapped, or a target date already full at `5/5` clips -> **hold publishing and immediately raise a short confirmation Question Card (`Q-...`)** to confirm the exact publish date first.
   - **Dynamic Same-Day Anti-Spam Slot Redistribution (`Asia/Bangkok`, Hard Cap = `5 Clips/Day`):**
     - **Primary Anchor (`1` clip/day):** **`16:00 น.`**
     - **`2` clips/day (`4–4.5h` gap):** `12:00, 16:00` (or `16:00, 20:30` when inserted in the afternoon/evening)
     - **`3` clips/day (`4h` gap):** `12:00, 16:00, 20:00`
     - **`4` clips/day (`3.5h` gap):** `10:30, 14:00, 17:30, 21:00`
     - **`5` clips/day (`Hard Cap = 5` · `3h` gap):** `09:30, 12:30, 15:30, 18:30, 21:30`
     - **Urgent Insert Non-Disruption Rule:** If an urgent clip (`Option 1: ทันที`) is approved `>= 3h` away from today's scheduled `16:00` clip (e.g. `11:30`), publish the urgent clip immediately and keep `16:00` untouched. If approved within `< 3h` of `16:00` (e.g. `15:20`), publish the urgent clip immediately and **shift today's unpublished scheduled clip later the same day (`+3.5 to 4h`, e.g. `19:20`)** so both still publish on the same calendar day without spam clustering. Never exceed **5 clips/day** (if `5/5` is already full and an urgent clip must go out today, move 1 unpublished evergreen clip to tomorrow `16:00` and re-render its top-right date stamp).
   - **Top-Right Date Stamp (`วันที่มุมบนขวามือ` / `HEADER_DATE`) + `00:00–03:00 น.` Grace Window + `$0` Auto Re-Render:**
     1. **Same calendar day (`03:01–23:59 น.` of stamped date):** matches -> ship immediately.
     2. **Post-midnight grace window (`00:00–03:00 น.` of the next morning):** allowed to keep the previous night's date stamp without re-rendering (`Diff ได้ช่วงหลังเที่ยงคืน แต่ไม่เกินตี 3`).
     3. **Past `03:00 น.` (`>= 03:01 น.`) or scheduled onto any future date where `HEADER_DATE != target_publish_date`:** **never** publish a new episode carrying a stale top-right date stamp — automatically update `HEADER_DATE` in the episode's `Edit Kit` and **re-render the visual overlay at `$0`** (reusing approved TTS & lipsync) before API scheduling and TikTok Draft upload! *(Historical backlog clips already published in the past retain their original historical date stamp.)*
   - **Platform Execution Split (`TikTok Immediate Draft on Approval` vs `YouTube + Facebook Scheduled-Slot API Auto` — CEO 2026-12-18 19:17 TH):**
     - **TikTok (`@black_liquidity`, `@mypasakon`, etc. — DELIVER IMMEDIATELY UPON APPROVAL, NEVER WAIT FOR FUTURE `scheduled_slot_ts`):** the moment CEO approves the Review Card (even if queued days ahead via `ตามคิว 16:00` or `ระบุเลขวัน 1..31`), first ensure `HEADER_DATE` matches `target_publish_date` (`$0` auto re-render if needed), then **immediately** upload to TikTok API `--draft` (`SEND_TO_USER_INBOX`) as soon as a 5-slot/24h Snowflake slot is open, **immediately** send **ONLY `cover.jpg` + pure 4-hashtag Description** to Telegram (`0` schedule clutter in caption), and **immediately** send the **`MoonieX Poster` Gmail** (`From: MoonieX Poster`) noting the assigned publish date/time (`เช่น ส่งเข้า TikTok Draft แล้ว · คิวโพสต์แนะนำ: 19 ธ.ค. 16:00 น.`), so CEO can save the clip into his phone's TikTok Drafts right after reviewing while it is fresh in mind.
     - **YouTube (`@blackliquidityth`) & Facebook (`facebook.com/blackliquidity` — HOLD UNTIL `scheduled_slot_ts`):** if `scheduled_slot_ts > now`, transition the row to **`AWAITING_YTFB_ONLY`** and **keep the staged `.mp4` and `cover.jpg` on disk** until `scheduled_slot_ts` (`16:00 น.` on the scheduled day) arrives; when `scheduled_slot_ts` is due, Contabo publishes YouTube Shorts + Facebook Reels automatically via API (`0` AI tokens, zero links/codes), then runs `Edit Kit/` + `Finals/` MD5-verified Drive archive (`tools/episode_kit.py archive`) and cleans up staged files.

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

6. **HARD — `BLACK LIQUIDITY` Smart Queue (`16:00 น.` Anchor · Max `5` Clips/Day), 3-Mode Review Card, Smart Numeric Date Parser & `03:00 น.` Top-Right Date-Stamp Sync (CEO `Q-20261217-2055-46fa` & `Q-20261217-2137-16e7`, 2026-12-18).**
   **Why hard:** news time-reference accuracy, anti-spam pacing, & zero manual re-upload — `16:00 น.` (`Asia/Bangkok`) is the primary API posting rule, urgent inserts dynamically space `3–4.5h` apart up to a hard ceiling of **5 clips/day** without dropping scheduled clips, ambiguous numeric dates (`>31` or mixed text) always ask again via a confirmation card instead of guessing, and any new clip scheduled past `03:00 น.` of its stamped top-right date MUST auto re-render `HEADER_DATE` (`$0`) to match the real publish date so viewers never see an outdated news timestamp.

7. **HARD — Deliver TikTok Draft + Telegram Cover/Description + `MoonieX Poster` Gmail Immediately Upon Review Card Approval (Even When Queued for a Future Day), While Holding Staged Files in `AWAITING_YTFB_ONLY` Until `scheduled_slot_ts` for YouTube & Facebook Auto-Publish (CEO ruling 2026-12-18 19:17 TH).**
   **Why hard:** CEO workflow ergonomics & data safety — CEO puts every approved clip into his TikTok Drafts immediately after reviewing so nothing is forgotten, then taps Post from Drafts when ready (`"Draft ร่างใน Tiktok ต่อให้เข้าคิวลากยาวไปวันอื่น แต่เมื่ออนุมัติคลิปแล้ว ต้องส่งทันทีได้เลยนะ เพราะฉันตรวจคลิปเสร็จ ก็จะเอาเข้า Draft ร่าง Tiktok ด้วยตัวเอง ฉันจะได้ไม่ลืม ... ส่วน Facebook YouTube คุณทำตามระบบเดิมได้"`). Never delay TikTok Draft delivery until a future `scheduled_slot_ts`, and never delete staged `.mp4`/`cover.jpg` files before YouTube & Facebook finish publishing at `scheduled_slot_ts`.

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
- 2026-12-18 [WRONG] §Steps-4/§Rules-7 — holding TikTok Draft upload until future `scheduled_slot_ts` prevented the CEO from saving the clip into his TikTok Drafts immediately after reviewing (`EP78` sat in `SCHEDULED_SLOT` with `publish_id=None`); decoupled TikTok Draft + Telegram + `MoonieX Poster` Gmail to fire immediately upon approval (right after `HEADER_DATE` sync) while `AWAITING_YTFB_ONLY` holds staged files until `scheduled_slot_ts` (`16:00 น.`) for YouTube & Facebook API auto-publish · evidence: CEO ruling 2026-12-18 19:17 TH, session `project_head-e785343f` (`356efc81`) → §Steps-4, §Rules-7 · status: promoted
