---
name: CMO_Procedure_MoonieXPoster_Queue
kind: procedure
owner: CMO
aka: [mooniex-poster-queue]
origin: mooniex-org
description: 'PROCEDURE — Submit TikTok episodes (BL, MyPasakon, Trader Uncut, ILAG) into MoonieX Poster: Stage 1 Review, Stage 2 Auto Draft, Stage 3 /run copy_post. Trigger on /CMO_Procedure_MoonieXPoster_Queue, "MoonieX Poster", "ส่งคลิปเข้าคิว TikTok", "คิวโพสต์ TikTok".'
created_by: agent
author: {role: project_head, date: "2026-11-22"}
improved_by:
  - {role: project_head, date: "2026-11-23", what: "Q-20261122-1706-dd92 1-Card Pure Auto-Clean Flow: removed Card [2/2] completely so 1 Clip = 1 Review Card, and auto-cleans staged files + bl_episodes row immediately upon TikTok Draft + Telegram + MoonieX Poster Gmail delivery"}
  - {role: cmo, date: "2026-12-18", what: "CEO ruling 2026-12-18 00:24 TH: HARD Rule 5 — zero links/codes in video, edit, spoken audio ('เดี๋ยวแอดมินส่งให้' only), descriptions, or public comments across all channels; Linktree is the sole public exception; links go strictly in 1-on-1 private Inbox when the user asks"}
  - {role: cmo, date: "2026-12-18", what: "CEO ruling Q-20261217-2055-46fa (04:11 TH): for BLACK LIQUIDITY organic episodes, 1 Review Card approval triggers TikTok Draft (SEND_TO_USER_INBOX) + immediate YouTube (@blackliquidityth) & Facebook Page (facebook.com/blackliquidity) API publishing before staged-file auto-clean"}
  - {role: cmo, date: "2026-12-18", what: "CEO ruling Q-20261217-2137-16e7 (04:40 TH): Smart Queue 16:00 TH primary anchor + 3-mode Review Card (ทันที / ตามคิวต่อท้าย 16:00 / ระบุเลขวัน 1-31 พร้อมดักวันผิดและถามซ้ำเมื่อไม่ชัวร์) + dynamic anti-spam spacing (Max 5 clips/day) + top-right date-stamp 03:00 grace window & $0 auto re-render"}
  - {role: cmo, date: "2026-12-18", what: "CEO ruling 2026-12-18 19:17 TH: HARD decoupled TikTok Draft Immediate-on-Approval vs YouTube/Facebook Scheduled-Slot Queue - deliver TikTok Draft immediately upon approval (after HEADER_DATE sync) even when queued for future days, while holding staged files in AWAITING_YTFB_ONLY until scheduled_slot_ts (16:00 TH) for YouTube & Facebook auto-publish"}
  - {role: cmo, date: "2026-12-26", what: "CEO order O-20261226-1936-a1a1 & QG-20261226-1225-36d2 (PR #1179/#1180): RETIRED Telegram Cover+Description delivery permanently; moved to 3-Stage /run flow (Stage 1 Video+Cover Review -> Stage 2 Auto TikTok Draft waking CMO on result/error -> Stage 3 /run copy_post card with --quiet, timing_post badge, Save Cover iOS Web Share, 1-tap Copy combined caption, and silent Confirm)"}
  - {role: cto, date: "2026-12-29", what: "CEO 23:46 TH / Q-20261226-0206-ca69 Single-Door Code Gate: tools/tiktok_post.py post --draft (and post-photo --draft) enforces --cover + --description-file/--description + 4-tag/HumanVoice + auto token refresh + atomic Stage 3 copy_post --quiet card before exit 0 (--called-by-flow-manager reserved for bl_flow_manager.py)"}
audience: [cmo, cto, developer, video_editor]
---

# MoonieX Poster - Shared Multi-Channel TikTok 3-Stage /run Auto-Queue, Draft API & Copy Card Pipe

Input: Approved or candidate vertical `9:16` MP4 video, `1080x1920` cover image (`JPG`), and pure copy-ready Thai description (`<=4` AI `#tags`, brand tag first, Slot `#5` reserved for CEO) | Output: Stage 1 Review Card (`Q-...` with Video + Cover + Title + Desc + 4 Tags attached, `wake`) -> Stage 2 Immediate TikTok API Draft (`SEND_TO_USER_INBOX`, waking CMO with status/publish_id/error) -> Stage 3 `/run` `copy_post` Card (`--quiet`, timing badge + Save Cover + 1-tap Copy combined caption + silent Confirm; Telegram retired permanently) + Zero-Token **`MoonieX Poster`** Gmail + Auto-Cleanup (`bl_completed_log`) | Tool: `tools/mooniex_poster.py` & HTTP API `http://127.0.0.1:8095/api/v1/poster/*` (`bl-flow-daemon.service` on Contabo).

Every TikTok channel in the org (`Black Liquidity` `@black_liquidity`, `MyPasakon` `@mypasakon`, `Trader Uncut`, `ILAG`, `KhaoHom`) shares this single delivery pipe and rule set so projects never duplicate upload scripts, never collide across channels, and never waste AI tokens during publishing or cleanup.

## HARD - Every TikTok delivery goes through the TikTok Draft API + `/run` `copy_post` Card (CEO 2026-12-05 & 2026-12-26, O-20261226-1936-a1a1)
CEO (2026-12-26): "เมื่อตรวจผ่านแล้ว ระบบจะส่งเข้า TikTok ทันที ... ออกแบบ Card ที่จะมี ปก ชื่อ tag description + ช่อง Copy ในตัว (ไม่ต้องส่งเข้า telegram แล้ว ต่อจากนี้ เอากฏเก่าออกได้เลย) เมื่อคอนเฟิร์มแล้ว Card นั้นจะหายไป ส่งข้อความมาหาคุณแบบเงียบ".
- Video **and** image (photo carousel) both go into the channel's TikTok Draft through the API (`SEND_TO_USER_INBOX` / `MEDIA_UPLOAD` only, never public `DIRECT_POST`). Every delivery reports its `publish_id` and wakes CMO with status (so CMO acknowledges briefly on success, or fixes & resends on failure).
- **One `/run` format on every channel (Telegram Cover/Description RETIRED 2026-12-26):** never send TikTok Cover or Description to Telegram anymore. `tools/tiktok_post.py post --draft` (and `post-photo --draft`) now enforces `--cover` + `--description-file`/`--description` + 4-tag/HumanVoice + Stage 3 `copy_post --quiet` deterministically as a Single-Door Code Gate (refusing `exit 2` before upload if missing/invalid, and passing `--called-by-flow-manager` only from `tools/bl_flow_manager.py`), carrying:
  1. Prominent target-time badge (`timing_post`, e.g. `ลง 19:00 น.`, shown immediately per `Q-20261226-1225-9c93`).
  2. Cover preview + strictly **2 utility buttons** (`Q-20261226-1225-78b1`): **`บันทึกรูปปก`** (iPhone iOS Web Share / download) and **`คัดลอกข้อความโพสต์`** (1-tap Copy of combined `Title + Description + 4 Hashtags`).
  3. Optional comment box + **`ยืนยันโพสต์แล้ว`** Confirm button -> closes card and queues a **`quiet`** receipt (and any CEO comment) into CMO's mailbox without waking (`0` wake tokens; batched on next turn). Only `ถามกลับ`, `ขอรอบใหม่`, or a failure overrides to `wake`.
- `[SUPERSEDED 2026-12-26]` Legacy Telegram `send_media_to_ceo(cover, caption=description)` delivery is permanently removed from `bl_flow_manager` and forbidden in new workflows.
- **Why HARD:** CEO ruling on operator speed and token efficiency - eliminates Telegram switching, keeps Cover + Copy + Draft synced on `/run`, and saves wake tokens on post confirmations.

## When to invoke

- Delivering any finished TikTok video from any channel (`Black Liquidity`, `MyPasakon`, etc.) for CEO review (Stage 1), automatic TikTok Draft upload (Stage 2), `/run` `copy_post` handoff (Stage 3, `--quiet`), and Gmail ready-to-post notification.
- Connecting a new TikTok channel account (`tools/mooniex_poster.py auth --account <slug>`) or inspecting/flushing the multi-channel queue (`tools/mooniex_poster.py status` / `flush`).

## When NOT to invoke

- Editing or rendering the episode's video/graphics itself: use the channel's own production skill (`CMO_Procedure_BlackLiquidity_RealEventFootage`, `CMO_Procedure_BlackLiquidity_Cut`, `CMO_Procedure_MYPASAKON_Cut`, `CMO_Workflow_KhaoHomEpisode`).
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
   - The CLI automatically compresses videos `>9.5 MB` into a faststart 1-chunk H.264/AAC MP4, stages `<account>_<ep>.mp4` and `<account>_<ep>_cover.jpg` to Contabo, calls `POST http://127.0.0.1:8095/api/v1/poster/enqueue`, and returns the **Stage 1 Review Card (`Q-...`, attaching BOTH Video MP4 and Cover JPG + Title/Desc/4 Tags, 7-day TTL, `delivery=wake`)**.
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
   - **Platform Execution Split (`TikTok Immediate Draft + /run copy_post on Approval` vs `YouTube + Facebook Scheduled-Slot API Auto` - CEO 2026-12-18 & 2026-12-26):**
     - **TikTok (`@black_liquidity`, `@mypasakon`, etc. - DELIVER IMMEDIATELY UPON APPROVAL, NEVER WAIT FOR FUTURE `scheduled_slot_ts`):** the moment CEO approves the Stage 1 Review Card (even if queued days ahead via `ตามคิว 16:00` or `ระบุเลขวัน 1..31`), first ensure `HEADER_DATE` matches `target_publish_date` (`$0` auto re-render if needed), then **immediately** upload to TikTok API `--draft` (`SEND_TO_USER_INBOX`) as soon as a 5-slot/24h Snowflake slot is open, **wake CMO** with the upload status (`publish_id`, `stage3_card_id`, `timing_post`, or exact error on failure), **immediately** raise Stage 3 `/run` `template=copy_post` (`--quiet`, timing badge + Save Cover + 1-tap Copy combined caption + silent Confirm; **ZERO Telegram send**), and **immediately** send the **`MoonieX Poster` Gmail** (`From: MoonieX Poster`) linking straight to Stage 3 `/run#<stage3_card_id>`.
     - **YouTube (`@blackliquidityth`) & Facebook (`facebook.com/blackliquidity` - HOLD UNTIL `scheduled_slot_ts`):** if `scheduled_slot_ts > now`, transition the row to **`AWAITING_YTFB_ONLY`** and **keep the staged `.mp4` and `cover.jpg` on disk** until `scheduled_slot_ts` (`16:00 น.` on the scheduled day) arrives; when `scheduled_slot_ts` is due, Contabo publishes YouTube Shorts + Facebook Reels automatically via API (`0` AI tokens, zero links/codes), then runs `Edit Kit/` + `Finals/` MD5-verified Drive archive (`tools/episode_kit.py archive`) and cleans up staged files.

## Rules

1. **HARD - NEVER send TikTok Cover photos, Videos, or Descriptions to Telegram; deliver exclusively via `/run` `template=copy_post` (`--quiet`, `<=4` AI `#tags` reserving Slot `#5` for CEO, brand hashtag `#1`) AND ALWAYS pass explicit `--option "ยืนยันโพสต์ลง TikTok แล้ว (กดหลังโพสต์จริง)" --option "ขอแก้ไขแคปชันหรือปก" --recommended 1` alongside `--media <cover>` (CEO orders `O-20261226-1936-a1a1`, `QG-20261226-1225-36d2`, & 2026-12-30).**
   - `[SUPERSEDED 2026-12-26]` Previous Telegram `send_media_to_ceo(cover, caption=description)` rule (2026-11-22 / 2026-12-18) is permanently retired.
   - **Never omit `--option` on a `copy_post` or `client_copy` card that attaches `--media`:** omitting `--option` causes `Console/src/run/questions.js` to inject `DEFAULT_VERDICTS` (`ใช้ได้ / แก้ / ไม่เอา`), which leads to premature card dismissal on `/run` before the clip is actually published (`PUBLISH_COMPLETE`) from TikTok Drafts.
   **Why hard:** operator speed, zero clutter, & anti-miss safety - CEO copies the combined Title + Description + 4 Hashtags and saves the Cover directly on `/run`, and only dismisses the card after actually publishing the Draft on TikTok.

2. **HARD - Every ready-to-post Gmail notification must come from sender display name `MoonieX Poster` (never `MoonieX Run`) with subject `พร้อมโพสต์! [<Channel>] <EP.X> <Title>` linking to the Stage 3 `/run` `copy_post` card with zero AI token spend / zero agent wakeup (CEO rulings 2026-11-22 & 2026-12-26).**
   **Why hard:** inbox signal clarity & quota conservation - separating `MoonieX Poster` from `MoonieX Run` lets the CEO scan Gmail immediately without waking any LLM session.

3. **HARD - Keep queue state and 24-hour retry timers strictly isolated per `account` (`PRIMARY KEY (account, ep)`) so one channel's 5-clip/24h TikTok API window never blocks another channel (CEO ruling 2026-11-22).**
   **Why hard:** multi-channel throughput - TikTok enforces `spam_risk_too_many_pending_share` (5 pending shares per rolling 24h) per creator user account, not per developer app.

4. **HARD - Stage 1 Approval -> Automatic Stage 2 TikTok Draft Upload -> Automatic Stage 3 `/run` `copy_post` Card (`--quiet`); NEVER raise a manual upload Command Card in between, and auto-clean staged files as soon as Draft + Stage 3 `copy_post` + Gmail succeed (or after YT/FB if `AWAITING_YTFB_ONLY`) (`O-20261226-1936-a1a1`, 2026-12-26).**
   - `[SUPERSEDED 2026-12-26]` Previous 1-Card Telegram flow (`Q-20261122-1706-dd92`) is upgraded to the 3-Stage `/run` flow where Stage 3 is a quiet `copy_post` utility card (not a quota-cleanup `[2/2]` card).
   **Why hard:** zero extra upload taps and zero wasted wake tokens on Confirm.

5. **HARD - Zero Links or Partner Codes in the Video, Description, or Public Comments Across Every Channel; Sole Public Exception Is `Linktree`, and Links Go Only in 1-on-1 Private Inbox When the User Asks (CEO ruling 2026-12-18).**
   **Why hard:** evergreen clip longevity & compliance/attribution protection - before calling `tools/mooniex_poster.py submit`, verify that neither the rendered video/audio nor `desc.txt` (nor any first-comment/reply text) contains a URL or partner code (say `"เดี๋ยวแอดมินส่งให้"` only; `Linktree` on Bio is the sole public link, and links are sent strictly in 1-on-1 private Inbox after the user requests them - `ALL_Rules_HumanVoice` Rule 7).

6. **HARD - `BLACK LIQUIDITY` Smart Queue (`16:00 น.` Anchor | Max `5` Clips/Day), 3-Mode Review Card, Smart Numeric Date Parser & `03:00 น.` Top-Right Date-Stamp Sync (CEO `Q-20261217-2055-46fa` & `Q-20261217-2137-16e7`, 2026-12-18).**
   **Why hard:** news time-reference accuracy, anti-spam pacing, & zero manual re-upload - `16:00 น.` (`Asia/Bangkok`) is the primary API posting rule, urgent inserts dynamically space `3-4.5h` apart up to a hard ceiling of **5 clips/day** without dropping scheduled clips, ambiguous numeric dates (`>31` or mixed text) always ask again via a confirmation card instead of guessing, and any new clip scheduled past `03:00 น.` of its stamped top-right date MUST auto re-render `HEADER_DATE` (`$0`) to match the real publish date so viewers never see an outdated news timestamp.

7. **HARD - Deliver TikTok Draft + Stage 3 `/run` `copy_post` Card (`--quiet`) + `MoonieX Poster` Gmail Immediately Upon Review Card Approval (Even When Queued for a Future Day), While Holding Staged Files in `AWAITING_YTFB_ONLY` Until `scheduled_slot_ts` for YouTube & Facebook Auto-Publish (CEO rulings 2026-12-18 & 2026-12-26).**
   **Why hard:** CEO workflow ergonomics & data safety - CEO receives the Draft and ready-to-copy `/run` card immediately upon approval so nothing is forgotten, while staged `.mp4`/`cover.jpg` files stay safe until YouTube & Facebook finish publishing at `scheduled_slot_ts`.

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
- 2026-12-18 [WRONG] §Steps-4/§Rules-7 - holding TikTok Draft upload until future `scheduled_slot_ts` prevented the CEO from saving the clip into his TikTok Drafts immediately after reviewing (`EP78` sat in `SCHEDULED_SLOT` with `publish_id=None`); decoupled TikTok Draft + `MoonieX Poster` Gmail to fire immediately upon approval (right after `HEADER_DATE` sync) while `AWAITING_YTFB_ONLY` holds staged files until `scheduled_slot_ts` (`16:00 น.`) for YouTube & Facebook API auto-publish · evidence: CEO ruling 2026-12-18 19:17 TH, session `project_head-e785343f` (`356efc81`) -> §Steps-4, §Rules-7 · status: promoted
- 2026-12-26 [WRONG] §Steps/§Rules-1,4,7 - CEO ordered retiring Telegram Cover+Description delivery permanently (`O-20261226-1936-a1a1`, `QG-20261226-1225-36d2`) and moving final Copy & Post onto `/run` (`template=copy_post`, `--quiet`, timing badge + Save Cover iOS Web Share + 1-tap Copy combined caption + silent Confirm); CTO shipped PR #1179 & PR #1180 (`Agents-Core 3879b4ae`, `MoonieX-Console d657a66`) across all TikTok channels · evidence: `docs/plans/run-quiet-and-copy-cards-2026-12-26.md` -> §Steps, §Rules-1,4,7 · status: promoted
- 2026-12-30 [MISSING] §Steps-2 - `bl_flow_manager.py` `build_stage1_why()` copies the first 176 characters of `desc.txt` into `tools/ask_run.py ask --why`, so any pipe (`|`) or CLI-flag-like leading dash (`- `) in the opening lines of `desc.txt` triggers `ask_run: refused: command_shaped` (`HTTP 400` from `:8095`); write clean prose without `|` or `- ` bullets in `desc.txt` · evidence: task-10910 vs task-10985 (`Q-20261230-0328-0c03`, `MYPASAKON EPRISK1PCTV3`) · status: pending
- 2026-12-30 [WRONG] §Steps-4/§Rules-1 - `tools/tiktok_post.py emit_copy_post_card()` and `bl_flow_manager.py raise_stage3_copy_post_card()` passed `--media <cover>` without `--option`, causing `Console/src/run/questions.js` to inject `DEFAULT_VERDICTS` (`ใช้ได้ / แก้ / ไม่เอา`), while `Console/public/js/run.js` `questionRow()` omitted the `copy_post` box/buttons on the main `/run` feed; CEO tapped `"ใช้ได้"` on `Q-20261230-0308-606a` (`FXTM1`, `14:53 TH`) and `Q-20261230-0255-e931` (`GOLD2027V6R7`, `14:45 TH`), dismissing both cards before posting while `BITUNIX4` (`RUN-20261226-1051-8331`) predated `copy_post` with no `SEND_TO_USER_INBOX` reconciliation watchdog; fixed `emit_copy_post_card()` to always pass explicit `--option "ยืนยันโพสต์ลง TikTok แล้ว (กดหลังโพสต์จริง)"` + persist `copy_post_card_id` in `drafts.jsonl`, and escalated Console `questionRow` + `questions.js` + `bl_flow_manager.py` watchdog fixes to CTO · evidence: `Q-20261230-0308-606a`, `Q-20261230-0255-e931`, `RUN-20261226-1051-8331`, `Q-20261230-1040-0483/439f/cb3b/a499` -> §Rules-1 · status: promoted
