---
name: CMO_Rules_JadeTally_Production
kind: rules
description: 'RULES — Binding Jade Tally (@JadeTally) rules: back up every rendered shot to Drive with MD5 and clear local disk, EP01 full-frame prologue [3B], EP02+ recap [4B], Emerald-Green UI only (never blue), 100% literal 3D action sync, and mandatory 6-language Cover + Viral-Hook Topic + Audio gate before starting the next EP. Trigger on /CMO_Rules_JadeTally_Production, "Jade Tally", "YT: คลิปจีน", "กฏช่อง Jade Tally", "เช็คปกครบทุกภาษา", "เช็ค topic ครบทุกภาษา".'
owner: CMO
audience: [cmo, cto, project_head, video_editor, script_writer, developer]
created_by: agent
author: {role: project_head, date: "2026-12-06"}
improved_by:
  - {role: project_head, date: "2026-12-06", what: "Rule 5 HARD gate: mandatory 6-language Covers + Viral-Hook Topics + 1.0x Audio verified in YouTube Studio before starting next EP; Rule 3 updated to [3B]/[4B] full-frame borders (CEO rulings 2026-12-06)"}
aka: []
---

# Jade Tally (`@JadeTally`) — Binding Production, Backup & Story Structure Rules

Binds every session (`CMO`, `CTO`, `PH`, `video_editor`, `script_writer`, `developer`) producing episodes, clips, covers, or UI/UX assets for **Jade Tally** (`https://www.youtube.com/@JadeTally`, channel ID `UCR_-P9I4Cyp5iDCltw7fk5w`, Google Drive branch `ALL DRAFT/YT: คลิปจีน/` ID `1fnB7jNkOWf-nJj9VrELEC-4iL8sR1C5c`). Visual layout specs live in `CMO_Standard_JadeTally_ChannelDNA`; Drive filing rules live in `CXO_Rules_GDrive_Filing` and `ALL_Rules_DiskHygiene`.

## Rules

1. **HARD — Back up every rendered shot (`ทุก Shot`) and episode deliverable to Google Drive immediately upon render completion, verify by `md5Checksum`, and clear local staging once verified (CEO ruling 2026-12-06).**
   Every shot generated on Google Colab or Google Flow goes straight into `ALL DRAFT/YT: คลิปจีน/EP<nn> <ชื่อเรื่อง>/All Scene/` (and finished cuts, multi-language `.m4a` audio masters, and covers into `Final Draft/`) with its `md5Checksum` read back from Drive's folder listing (`CXO_Rules_GDrive_Filing` rule 12) and a 9-field `logs.txt` line appended in the same turn. Once an episode is assembled and its Drive `md5Checksum` matches, delete the local media staging copies on `Winbox`, `Contabo`, and `Mac` (`ALL_Rules_DiskHygiene` §Green) while keeping small `.py`/`.json`/`.tsv` ledgers and scripts.
   **Why hard:** irreversible — on 2026-11-24..27 Contabo hit 92% red disk while `33.25 GB` of `EP05`, `EP06`, and `Full Movie` renders sat only on `Winbox` unfiled in `YT: คลิปจีน`; immediate per-shot Drive backup prevents disk exhaustion and guarantees any machine or takeover session can resume seamlessly from Drive in an emergency.

2. **HARD — Channel brand UI/UX is locked 100% to Signature Emerald-Jade Green (`#0D6B50` / `#00C875` / `#8CE0BD` + Imperial Gold `#D4A237`), NEVER blue, navy, or red (CEO ruling 2026-12-06).**
   Modeled on `@iQIYIAnimeThailand`: every channel-owned UI element — the top-left language/dub pill (`พากย์ไทย`), top-right `JT` channel bug, `EP01` Prologue pill, `EP02+` Recap pill, character introduction nameplates, `FULL` compilation bar, and endframe — stays **Jade Tally Emerald-Green** across every series. Differentiate Series 1 vs Series 2 strictly through **custom series title calligraphy, unique episode medallion shapes, and story key-art lighting** (`CMO_Standard_JadeTally_ChannelDNA`), never by recoloring channel UI/nameplates to blue.
   **Why hard:** scope — CEO ruling 2026-12-06: *"ใน EP1 ที่คุณทำ คุณใส่สีน้ำเงินมา ซึ่งไม่ควรและไม่ถูกต้อง ทั้งที่ LOGO ของเรามันคือ สีเขียว ลองไปดูช่องนี้เป็นหลัก https://www.youtube.com/@iQIYIAnimeThailand"*. Recoloring channel UI destroys Jade Tally's brand recognition.

3. **HARD — Every `EP01` must open with a visually marked Story Prologue (`[3B] PROLOGUE · บทนำ`), and every `EP02+` must open with a visually marked "ความเดิมตอนที่แล้ว" (`[4B] PREVIOUSLY ON`) Recap (CEO rulings 2026-12-06, `Q-20261206-1251-52c1`).**
   - **`EP01` of every series:** Open (`0:00` up to the Series Title Sequence, ~`1.5–3.0 min`) with an overarching Prologue Narration that sets up the premise, stakes, and central conflict of the entire series. Frame this segment with the **Full-Frame `16:9` Jade-Gold Border + `[JT] PROLOGUE ◆ 序幕 · บทนำ · MỞ ĐẦU` Crest (`[3B]`, `CMO_Standard_JadeTally_ChannelDNA` §2.3)** (`[SUPERSEDED 2026-12-06]` black letterbox bars replaced by `[3B]` full-frame border per `Q-20261206-1251-52c1`) so viewers immediately know it is the opening narration and not yet the chronological scene; retract cleanly to full `16:9` when Act 1 starts.
   - **`EP02` through `Final` of every series:** Open (`0:00–1:15`) with a brisk **"ความเดิมตอนที่แล้ว"** recap of the previous episode's cliffhanger and emotional stakes, framed with the **Rounded `16:9` Jade Memory Window + `[JT] PREVIOUSLY ON ◆ 前情提要 · ความเดิม · TẬP TRƯỚC` Crest (`[4B]`, `CMO_Standard_JadeTally_ChannelDNA` §2.4)**, before transitioning to full `16:9` for the new episode.
   **Why hard:** scope — CEO ruling 2026-12-06: *"เนื้อเรื่องเริ่มต้น อาจจะต้องทำให้คนดูรู้หน่อยว่ามันคือการบรรยาย ยังไม่ใช่เนื้อเรื่องจริง และ EP2 ++ ของทุกๆ เรื่อง ต้องมีความเดิมตอนที่แล้ว ด้วยนะ เพื่อให้คนดูได้ Continue ต่อจากเดิมได้เลย และ EP1 ของทุกๆ เรื่องใน Jade Tally จะต้องมีการบรรยายต้นคลิปเพื่อปูว่า เราจะเล่าอะไรทั้งหมด"*.

4. **HARD — 100% literal clause-synced moving 3D donghua video (`0%` generic B-roll, `0%` empty-room filler, `0%` static stills, `0` character clones, `0` red/pink cheeks, `0` burned dialogue subtitles) (CEO ruling 2026-12-05/06).**
   Every spoken sentence and clause must be matched on screen by moving 3D animation depicting that exact character action, prop event, or expression, verified via beat-paired Thai Script-vs-Frame Contact Sheets before assembly. Spoken dialogue captions stay in YouTube's multi-language tracks (`TH, VI, EN, ZH-TW, ZH-CN, ES`), never burned into video frames.
   **Why hard:** money and scope — generic B-roll and mismatched scenery make viewers drop off immediately and cost full re-renders to fix (`S2 EP01 V3 -> V4`, 2026-12-05).

5. **HARD — Every episode across every series MUST publish with 100% 6-Language Localized Covers, Viral-Hook Topics (`Title`), Descriptions, and `1.0x` Audio (`TH`, `VI`, `EN`, `ZH-TW`, `ZH-CN`, `ES`), live-verified in YouTube Studio `/translations` BEFORE starting the next episode (CEO rulings 2026-12-06).**
   - **`[SUPERSEDED 2026-12-06]`** Former soft advice #5 (*"Use 1.0x natural storyteller pacing synchronized identically across all 6 audio tracks..."*) is promoted to a binding **6-Language Release & Pre-Next-EP Gate** after `S2 EP01` initially went live with a bare global title (`太陽神殿 · EP01 | THE CELESTIAL ODYSSEY`) on the primary `TH` slot instead of Series 1's viral story-hook formula.
   - **All 6 Language Slots Required on Every Episode (`TH` primary + `VI, EN, ZH-TW, ZH-CN, ES` in `/translations`):**
     1. **6 Localized Covers (`1280×720`) + Thumbnail A/B Test:** Upload each foreign language's dedicated cover (`cover_VI.jpg`, `cover_EN.jpg`, `cover_ZHTW.jpg`, `cover_ZHCN.jpg`, `cover_ES.jpg`) into its `/translations` row, and configure YouTube Thumbnail `Test & Compare` (or the winning cover style from the latest A/B test) on the primary `TH` slot (`CMO_Standard_JadeTally_ChannelDNA` §3.1).
     2. **6 Viral Story-Hook Topics (`Title`) Matching Series 1 `EP01`'s Proven CTR Formula:** NEVER publish a bare series-name-only title (`太陽神殿 · EP01`) without a dramatic story hook. Every language's `Title` — especially the primary `TH` slot (`73.8%` core audience) — MUST lead with a **1-sentence high-stakes conflict/twist hook + dub tag + `| <Localized Series Name> EP<NN>`** (`CMO_Standard_JadeTally_ChannelDNA` §3.2, e.g. `[พากย์ไทย] ถูกลบความจำ จอมทัพตื่นขึ้นมาช่วยลูกเมีย! | มหาศึกคืนบัลลังก์สุริยัน EP01 · 太陽神殿`).
     3. **6 Concise Low-Text Descriptions + Synchronized `1.0x` Audio Tracks (`.m4a`):** Wait `>= 13s` after selecting each `.m4a` file on `/translations` (confirming `"%"` and `"กำลังอัปโหลด"` are gone before clicking `เผยแพร่` so no language ever saves as `audio: "–"`).
   - **Mandatory Pre-Next-EP Verification Gate:** Before starting `EP<N+1>` or a new series, inspect `/video/<id>/translations` in YouTube Studio, capture a live screenshot proving **6/6 languages** show `เผยแพร่แล้ว` for `Title & Description`, localized `Cover`, and `1.0x Audio`, and back up all 6 covers + `.m4a` masters in Drive `Final Draft/`.
   **Why hard:** scope and growth — CEO rulings 2026-12-06: *"ก่อนทำ EP ต่อไป เชคก่อนว่า Cover ครบทุกภาษา ไหม และ Topic ครบทุก ภาษาเหมือน EP1 ไหม"* and *"Update Skill หน่อยจะได้ไม่พลาดเรื่องการทำปก และ topic ของแต่ละคลิป ใน EP ต่อๆ ไปหรือเรื่องต่อๆ ไป เพราะตอนนี้ เรื่องแรก เราทำมาได้ดีมากๆ แล้ว อย่าพลาดตรงนี้"*. Series 1 scaled rapidly because every episode carried both dramatic viral hooks and complete multi-language covers/dubs; missing any language or dropping the story hook directly hurts CTR and international watch-time.

## When the CEO changes a rule

Record the CEO's exact Thai words with date and card/session ID above, keeping any replaced line tagged `[SUPERSEDED <YYYY-MM-DD>]` per `ALL_Protocol_SkillAuthor` §5.

## Field notes
