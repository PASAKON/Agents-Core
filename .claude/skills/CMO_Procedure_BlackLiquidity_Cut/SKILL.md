---
name: CMO_Procedure_BlackLiquidity_Cut
kind: procedure
owner: CMO
aka: [blackliquidity-cut]
description: >-
  PROCEDURE — Cut a BLACK LIQUIDITY episode — an AI-avatar talking-head video for the
  channel's TikTok — from a delivered Drive project folder into a finished
  1080x1920 30fps MP4 with Thai kinetic graphics, using HyperFrames HTML and
  the channel's measured motion grammar. Use this whenever a task says cut,
  edit, or finish a BLACK LIQUIDITY / BL clip, names a BL episode number, or
  points at a Drive folder holding `_MANIFEST.json`, `lipsync_part_*.mp4` and
  `S##` scene clips. Do NOT use it for MYPASAKON, LUNGNOTE, TRADER UNCUT or
  ILAG (different channels, different look), for a plain phone-shot talking
  head with no manifest (that is `CMO_Procedure_ReelEditor_TH`), or for a still image.
created_by: agent
audience: [cmo, video_editor]
improved_by:
  - {role: project_head, date: "2026-11-28", what: "§6h 3-Zone Modular Skill Palette + 3 newly approved Zone-2 Motion Skills (VS Battle, Margin Alert, X-Ray Candle — CEO Q-20261128-1838-47ed)"}
  - {role: project_head, date: "2026-12-13", what: "§5a.1 Module M11 #content source hook (40-50% real evidence), §5a.2 adaptive narrator ring (480px vs 350px), and §6i frame geometry"}
  - {role: project_head, date: "2026-12-13", what: "§5a.3 Module M12 hybrid 9:16 phone-zoomed docs + 16:9 moving subject video, DOM Range.getClientRects() 0px highlights, frameless transparent logo, 0-repeat footage gate, and varied human camera modes (tools/bl_evidence_v5.py — CEO EP69 V5 approval)"}
  - {role: project_head, date: "2026-12-17", what: "§5a.4 item 2 Tier A น้อย, item 7 CMO_Standard_IOSAppIcons, item 9 callout_boxes_qc.jpg gate, and §5a.6 Module M15 Customer-Care Step-by-Step App Tutorial Mode (CEO rulings 2026-12-17)"}
  - {role: project_head, date: "2026-12-18", what: "CEO Iron Rule 2026-12-18 00:24 TH in §5a.6 items 4 & 6: 100% mosaic on any typed partner link/code + QuickType bar in tutorial footage, never speak link/code names ('เดี๋ยวแอดมินส่งให้' only), zero links in public captions/comments (Linktree on Bio only), send links/codes strictly in 1-on-1 private Inbox when user asks"}
  - {role: project_head, date: "2026-12-18", what: "§5a.3 items 1a & 1b: $0 HEADER_DATE top-right date-stamp contract (id='header-date' data-role='header-date' + literal HEADER_DATE = 'DD MMM YY' + --stamped-date/--edit-kit-dir for 03:00 Smart Queue sync, CEO Q-20261217-2137-16e7) and classic EP72..76 cover lock (CEO 2026-12-18 'กลับไปใช้ปกคลิปแบบเก่าดีกว่า แบบที่เคยทำใน EP ก่อนๆ หน้าไม่ปรับแล้ว')"}
  - {role: project_head, date: "2026-12-18", what: "§5a.4 item 8: HARD <=45s / <=750-char chunked fal_tts.py synthesis (3-4 calls per 2-min episode + per-chunk RMS match) eliminating -8.6..-13.2 dB single-call late-clip HF muffling (CEO Q-20261218-0954-f8b9)"}
  - {role: cmo, date: "2026-12-19", what: "§5a.4 item 8 & §5a.6 item 1: HARD Selective Smart Audio Overlap J-Cut (--pace-mode smart-overlap --overlap-ms 135 on Viral Exposé episodes; --pace-mode dead-air / --hold-ranges on Module M15 App Tutorials & 6 Protected Thinking/Countdown/Shock-Number/UI-Tap/CTA Hold Zones, CEO Q-20261219-1234-5a11)"}
  - {role: cmo, date: "2026-12-23", what: "§5a.0 HARD full-screen no-frame for real photos/screenshots/footage; §6a brand bug rewritten as exact geometry + date format table (CEO chat 2026-12-23); template .dt2 backing box removed"}
  - {role: cmo, date: "2026-12-29", what: "#120 CEO order: locked HUMAN_VOICE_TEXT_GATE timeline.json on_screen_texts[] export contract & tools/video_qc.py check before Drive upload; removed legacy middle dot from .bl-legal footer strings"}
---

# BLACK LIQUIDITY — cutting an episode

This produces a specific look on purpose. Every constant below was measured
off an edit the CEO paid a human ฿1300 for; none of it is taste. The first cut
made this way was approved with no changes ("นี่คือคลิปการตัดต่อมืออาชีพเลยนะ"),
so **match the constants before you improve on them.**

Reference for the bar: `reference/bl51-140s-reference.jpg` — 24 frames of the
approved cut in one image. **Read that image, not a video.** Reading frames out
of an MP4 costs far more than reading one contact sheet, and it is the reason
`bl_tools.py sheet` exists. For the avatar-composite constants specifically,
read `reference/avatar-composite-reference.jpg` — see §6d.

## What you are given

A Google Drive folder containing:

| file | what it is |
|---|---|
| `_MANIFEST.json` | the project: script lines, categories, which scenes rendered |
| `audio-hq-*.mp3` | the full voice track — **this is the clock** |
| `lipsync_part_*.mp4` | the avatar with a matched mouth, usually 3 × 15 s |
| `S## - <role> (~Ns).mp4` | generated scene plates, some with the avatar, some pure b-roll |
| `real/` + `real/REAL_MANIFEST.json` | REAL footage (from EP55 on): the broker's logo, its website and the WikiFX pages, already censored; see step 5a |
| `Finals/` | a previous editor's cut — **ignore it, it is not the bar** |

Read `_MANIFEST.json` first: `stages.scene_prompts.items[]` gives every script
line with its true wording and `has_character`; `stages.scenes.items[]` says
which ones actually rendered (`drive_file_id` present) and which were skipped.

**Reference images not in git** (`assets/icons/`, the `v6_2`, `v6_3` and `v8_0` jpgs in `reference/`): if a host lacks them,
copy them from Drive `BACKUP/MoonieX HQ/skill-reference-images/CMO_Procedure_BlackLiquidity_Cut/` (same relative paths,
ID in `CXO_Knowledge_GDrive_FolderMap`) and check md5 before rendering.

## The pipeline — do these in order

### 1. Pull the project and read the manifest
Files download with `curl -sL "https://drive.google.com/uc?export=download&id=<id>"`.
Note which scenes exist. On BL51 only 12 of 37 had footage; the gaps become
motion-graphic blocks, which is normal, not a blocker.

### 2. Find the REAL lipsync offsets — never trust the filenames
```bash
python3 <skill>/scripts/bl_tools.py offsets \
  --master audio-hq.mp3 \
  --parts A=lipsync_part_a_0s-15s.mp4 B=lipsync_part_b_63s-78s.mp4 \
  --json offsets.json
```
On BL51 the names said 0 s / 63 s / 125 s and the parts really sat at
**0.00 / 62.71 / 125.42** — 9 and 13 frames of lip error if you believe the
name. If a part comes back with `r < 0.9` the tool warns. Before assuming a
different take, correlate the part directly at its filename's nominal offset
(the tool's own `pcm`/`nrm` helpers, 10 s window): on BL50 the scan returned
84.39 s at r=0.031 for a part that really sat at 145.49 s (r=0.999) because it
ran to the last sample of the track — fixed in the tool 2026-09-18, and the
worker who caught it did exactly this. If the direct check is also weak, stop
and ask.

### 3. Transcribe for timing
```bash
source ~/.claude/skills/CMO_Procedure_ReelEditor_TH/.venv/bin/activate
python3 -c "import mlx_whisper,json; r=mlx_whisper.transcribe('audio16k.wav', \
 path_or_hf_repo='mlx-community/whisper-large-v3-turbo', language='th', \
 word_timestamps=True, condition_on_previous_text=False, verbose=False); \
 json.dump(r, open('transcript.json','w'), ensure_ascii=False)"
```
**Use the ASR for timings and the manifest's `script_text` for wording.** The
ASR mishears the channel's vocabulary — on BL51 it produced "แชร์" for "แฉ",
"ทันวา" for "ธันวา" and "Forex CD" for "Forex 4D".

**Never time anything from the manifest's `recommended_sec`.** On BL51 those
summed to 157 s against a 140.36 s track.

### 4. Measure where text may sit on each plate
```bash
python3 <skill>/scripts/bl_tools.py safearea lipsync_part_a.mp4
```
It prints the chin and a `SAFE TEXT TOP`. A block whose `top` is above that
number crosses the speaker's face. Run it per clip — do not assume two parts
of one set are framed alike, and do not decide this by looking at two frames
(that is exactly how a wrong rule got written the first time).

### 5. Normalise the media to one format
```bash
# lipsync is 640x1024 @24fps against a 1080x1920 @30 target
ffmpeg -i lip.mp4 -an -vf "scale=-2:1920:flags=lanczos,crop=1080:1920,\
unsharp=5:5:0.7:5:5:0.0,fps=30" -c:v libx264 -crf 16 -pix_fmt yuv420p out.mp4
# scene plates are 1076 or 1080 wide - same filter without the unsharp
ffmpeg -i s04.mp4 -an -vf "scale=-2:1920:flags=lanczos,crop=1080:1920,fps=30" ...
```
Keep the ORIGINAL lipsync files too: step 9 needs their audio.

### 5a. Real footage first — `real/` outranks every plate and every B-roll clip
**CEO, 2026-09-23: "Realfootage สำคัญกว่า B-Roll".** From EP55 on, the project
folder can carry a `real/` subfolder: screen recordings and stills of the named
broker's logo, its real website and the real WikiFX page with the real numbers.
They are produced by `tools/bl_realfootage.py` and are already censored. Signup
buttons, bonus offers, promo codes and complainants' names are pixelated, and
part of the logo is too.

Before placing any scene plate or catalogue clip, read `real/REAL_MANIFEST.json`.
Every entry lists the script tags it proves (`covers: ["CONTEXT-3"]`). Wherever a
tag has real footage, the real clip or still goes on screen for that line.
A generated plate or a B-roll clip may fill only the lines no real footage covers.
A real still of a number (the WikiFX score, a complaint amount) is the strongest
shot the episode has. Give it the full frame long enough to read, and never shrink
it into a corner behind a kinetic text block.

Never re-crop a real clip in a way that pulls a censored region back into view or
cuts a censor box off the element it hides. Never add an uncensored copy from
anywhere else. If a censor looks wrong, stop and report it. Do not fix it in the
cut.

### 5a.0. HARD: real photos, screenshots and footage go full screen, no frame (CEO 2026-12-23)

CEO: "หน้าจอ มือถือ ไม่ตรงใส่กรอบนะ ทำเต็มจอได้เลย คนดู ชอบเต็มจอมากกว่านะ ... ภาพจริง screen shot หรือ footage เต็มจอไม่มีกรอบดีสุด" (on an EP81 still that showed MT5 inside a boxed panel on a dimmed background).

- Every real photo, screenshot, screen recording and footage clip, phone screens included, fills 1080x1920 edge to edge: crop or zoom to 9:16 on the part being spoken about.
- No border, card, rounded window, device mockup (the Titanium iPhone module too), shadow box or dimmed backdrop around real material. Titles, subtitles and the brand bug sit on top of it.
- **No shadow on real material (CEO 2026-12-23, `Q-20261223-0803-f20c`: "ภาพที่ 2 ที่มีเงาๆ อันนั้นเอาออกได้เลยนะ ใช้ footage เต็มแบบไม่มีเงาได้เลย"):** no top or bottom gradient, scrim, dim, `brightness()` filter or drop shadow laid over or around it. The footage is shown at its own brightness, full frame. Readability comes from the text itself (subtitle pill, chip, the bug's own contour shadows); if text is hard to read, move the crop or the text, never darken the picture. A generated background plate that only sits under a full-screen graphic card (§6d `.plate-darkened`) is not footage on show and keeps its treatment.
- A pre-composed clip that already bakes the screen into a panel is not used: go back to the raw capture, or crop the screen out of it up to full frame.
- Fallback only when a 9:16 crop would destroy the evidence (a true 16:9 video or a wide chart): §5a.3 item 3 reflected fill, still with no border.
- Privacy masks still apply before the crop or zoom.
- This supersedes, for real material only: the §5a.1 "36 px inner padding" evidence plate, the framed iPhone screen in §6h and any padding-inside-a-frame rule in §6i. Those stay valid for BL's own graphic cards.
- **Why hard:** a CEO ruling on what viewers like; a boxed screen shrinks the proof to a thumbnail on a phone.
- **HARD: Balanced visual mix + 10–15s retention resets (CEO 2026-12-25, `Q-20261225-1428-38f6`):** *"ทุกส่วนที่มาจาก footage จริง หรือ Screenshort ควรเต็มจอเท่านั้น และสัดส่วนการใส่ B roll + screen + footage จริง ควรเท่าๆ กัน และห้ามใส่ติดๆ กันจนดูน่าเบื่อเกินไป จัดสรรการวางในแต่ละช่วงให้เหมาะสม มีจุดดึงคนดูตลอดทุกๆ 10–15 วินาที"*.
  - Keep roughly **equal proportions** across the episode of: **B-roll**, **real screenshots/UI**, **real footage**, and **character/motion-card beats** — never let one category dominate.
  - **No back-to-back monotony:** do not stack 3+ shots of the same visual kind (e.g. 4 consecutive Dupe cards, 2 consecutive plain charts, or 2 consecutive motion cards) — interleave categories so the viewer gets a fresh **attention hook / pattern interrupt every 10–15 seconds**.
  - **Re-crop, never letterbox:** for real phone/MT5 captures that contain empty black top/bottom margins inside the raw file, crop tightly to the active content band before scaling to `1080×1920` edge to edge.
  - **Verify before rendering:** confirm every real clip/screenshot is full-bleed (`0` visible borders/frames/black bands) and run a visual-type check on the sequence table so adjacent cues alternate cleanly.
- **Why hard:** a CEO ruling: the same kind of shot back to back gets boring, and viewers need a new hook every 10–15 seconds.
- **HARD: Mandatory real trading footage & screen recording in EVERY trading episode (CEO 2026-12-27, EP84 revision):** *"ขาด Footage จริง + screen record อันนี้เน้นย้ำว่าต้องมีเพราะเราพูดเกี่ยวกับการเทรด ทุกรอบ มีน้อยทีมากไม่ว่ากันแต่ต้องมี ทุกคลิป"*. Every BL episode discussing trading MUST contain genuine full-screen trading footage and/or real screen recordings (e.g. cropped edge-to-edge MT5 chart/order history with zero black borders and zero account-ID leaks, real phone trading screen, real web/news capture) — never zero.
- **Why hard:** a CEO ruling: the clip talks about trading, so every episode has to show real trading.
- **Experimental Hook Option — Duanju Cinema Hook (CEO 2026-12-27, EP84 V2 A/B):** Open with 5-role Dupe character cinema acting cut tightly to spoken beats; show Hook Cover/text banner **only for the first 3 seconds**, then drop text overlay so the acting holds attention; immediately follow the cinema hook with real trading/news footage before alternating `Motion Card ⇄ B-roll ⇄ Real Footage/Screen Record ⇄ Dupe Cinema` through the end.

### 5a.1. Module M11 · #content source hook

When the CEO supplies a screenshot, still, or clip in `#content`, check the original intake attachment before selecting the opening shot. Use it in the first seconds, before or beside the approved Hook Cover, when it immediately shows the claim, event, or object the viewer needs to understand. Use it later at the relevant explanation if that is the first place it makes sense.

- Match the attachment to the script and intake note. Record its origin, date, and the exact crop or clip timecode in the episode notes or real-footage manifest. Follow the original post or primary source when available, and check the exact footage, wording, date, numbers, and context. An authentic screenshot verifies what was displayed. Treat any underlying result as unverified until there is independent evidence.
- When the episode does not cite the poster, crop or cover only identifying parts such as the account name, handle, identifiable avatar or face, and profile link or QR code. Check the CEO's own account and unrelated profiles too. When the episode explicitly cites the public author as a relevant source, keep the credited public identifier visible when permitted. Continue to mask unrelated identifiers and private account details. Preserve relevant figures, units, charts, and visual context.
- Work from a separate redacted edit asset. Use a crop, or an opaque mask tracked over motion, applied before any zoom, pan, or transition. Inspect the encoded first frame, zoom endpoints, transition frames, and frame edges for leaks.
- [SUPERSEDED 2026-12-23 by §5a.0 for real material] Use the BL evidence plate with 36 px inner padding. Full screen, no plate. Establish the source, then zoom to the exact claim if it helps. Use a short on-screen label such as `ภาพต้นทางจาก #content` or `คำกล่าวอ้างในคลิป · ยังไม่ยืนยันผล`. If the supplied source is missing or unsuitable, use verified same-event material with its own credit, or a clearly labeled illustration.
- For a real screen recording or still, frame the part being discussed as a sharp edge-to-edge 9:16 crop. If a single crop would lose key details, use successive focused reframes. Use a blurred or reflected duplicate of the already redacted source only when the essential evidence needs its original proportions and a wider view. Check legibility, labels, and privacy at phone size.
- When the first shot is real footage, use its first crop as the ImageGen reference for the cover background. Reuse the approved cover's text layout, typography, and copy, and composite the original `assets/bl-logo.png` separately. Hold one visual through the first 1–3 seconds. Use a short dissolve or let the cover title fade over the shot.
- `[SUPERSEDED 2026-12-13 by CEO EP69 ruling: "ห้ามใส่ Footage ซ้ำ ใน 1 คลิปมากกว่า 1 จุด" -> see §5a.3]` Count a source asset at most twice across the episode, including different crops and excerpts of the same original. **Current HARD rule (2026-12-13):** Each footage clip, web page, code file, or chart (`asset_id`) may appear in **at most ONE contiguous spot (`1 จุด`)** across the entire episode (`validate_ep_shot_plan` in `tools/bl_evidence_v5.py`). A continuous shot that steps, zooms, or updates its caption counts as one spot; cutting away and returning to the same asset later is forbidden — source additional distinct evidence or real moving footage instead.
- After the cover, use relevant primary-source news and actual EA tester action early when they illustrate the hook. Crop toward the chart and order changes viewers need to see. Label any speed-up and keep historical simulation distinct from live trading.
- For a narrator ring, center the face using the geometry of the actual lipsync asset. Check the hat, both sides of the face, and the chin across the speaking motion, and leave clear space between them and the inner ring. Enlarge the ring when needed and keep its outer edge clear of the headline, captions, and CTA.
- Look for accessible footage or a screen recording of the same event first. When using primary-source documents or real footage or data from a different event or time, identify its role on screen and record the source and date in the manifest. If the original footage is inaccessible, record what could be verified from the supplied still and keep that distinction visible in the cut.
- For a news or public-figure episode with suitable source material, aim for roughly 40–50% of the runtime using genuine archive footage, credited photos or news captures, and excerpts from the original source shown at the relevant narration cue. Count each covered second once. Visually distinguish source excerpts from BL's explanatory takeaways.

EP67 approved example: dissolve from a cover based on the supplied Reel chart into the matching portrait crop. Then show the primary-source news notice and cut to an EA Strategy Tester recording framed around order activity. Label the 2.5× speed-up and the different system. Return to the Reel only once for terminal details. Leave the social header, handle, and comments outside both crops. Record source ID, in/out times, crop, speed, on-screen credit, and the evidence the shot supports.

### 5a.2. Module M5 · Closing narrator ring

EP68 V3 review, 2026-12-13: for future narrator-only beats with clear space, increase the circle diameter toward one quarter of the 9:16 frame height (about 480 px at 1080×1920). Keep the centered face and leave room for the head and jaw. When the shot carries a checklist, captions near the portrait, or footage the audience needs to inspect, use the smaller approved ring (about 350 px in EP68) or reduce it until the material is clear. EP68 at 1:02 is the larger-ring candidate; EP68 at 1:51 is the approved smaller checklist reference.

For BL previews and renders, check the font actually used to draw Thai in captions, evidence boxes, and checklist rows. The BL template sets Kanit on `#root`; standalone previews must inherit Kanit from their own wrapper or body and wait for the bundled fonts to load. Browser-based renderers can use `CSS.getPlatformFontsForNode` to catch fallback fonts even when computed CSS lists Kanit.

Use the original centered lipsync in a circular matte above the checklist or CTA when the standard head frame would intersect the text. Fit the whole head from the native clip before resizing the matte. Check the hat, cheeks, and chin in the first frame, a speaking frame with the jaw open, and the last frame. Position the circular matte and its glow clear of the title, checklist, CTA, subtitles, and upper-right BL logo/date.

EP67 V6 reference on a 1080×1920 canvas: ring 350 px across, center at (490, 475), with the checklist/CTA starting at y=690. Its 640×1024 lipsync clip was padded to a 680 px square around native center approximately (330, 300) before masking. Keep this as a starting point for similar assets, then measure the actual clip and verify the exported frames. [Approved EP67 export](https://drive.google.com/file/d/1JDD--ceLYwleU-9Dmzp-kPexS0P/view)

### 5a.3. Module M12 · Hybrid `9:16` Full-Screen Docs + `16:9` Moving Subject Video, DOM-Exact Highlights & Human Camera Grammar (HARD — CEO EP69 V5 approval, 2026-12-13)

Module & pre-render validator: `tools/bl_evidence_v5.py` (`python3 tools/bl_evidence_v5.py --self-test`, unit tests in `tests/test_bl_evidence_v5.py`). Built and approved across EP69 V1→V5 (`EP69-Review-V5-Ready.mp4`, Drive `1SF7zSJjxsQ71xUXDRjdATN9gKQduep4h`):

1. **HARD — 100% Transparent Frameless Brand Logo (`frameless_transparent_bug_css()`) & `$0` Parameterized `HEADER_DATE` (`Q-20261217-2137-16e7`).**
   - Never draw a dark box, card, border, oval pocket (`.bug-pocket`), or opaque `.bug .dt2` pill behind the `BLACK LIQUIDITY` logo or date stamp (CEO 2026-12-13: *"Logo ไม่ต้องมี กรอบนะ เป็น แบบโปรงใส"*).
   - Use multi-stop contour `drop-shadow` on `.bug .logo` and `text-shadow` on `.bug .dt2` (`background: transparent !important; padding: 0 !important;`) so the transparent mark reads cleanly over both dark and white plates while `tools/bl_checker.py` (`brand_mark`) verifies the solid `#FF2D40` rule bar.
   - **Mandatory `HEADER_DATE` `$0` Smart-Queue Contract (`03:00 น.` Grace Rule, `tools/poster_smart_queue.py::patch_edit_kit_header_date`):** Every episode's `Edit Kit/` (`template/index.html`, `cover.html`, `render*.py`, `graphics*.cjs`) MUST expose the top-right date stamp via **both** `<div class="dt2" id="header-date" data-role="header-date">18 DEC 26</div>` in HTML and a standalone literal assignment `HEADER_DATE = "18 DEC 26"` followed by `if os.environ.get("HEADER_DATE"): HEADER_DATE = os.environ["HEADER_DATE"]` (never `HEADER_DATE = os.environ.get(...)` on one line, which breaks regex literal patching!). When submitting to `tools/mooniex_poster.py submit`, always pass `--stamped-date YYYY-MM-DD --edit-kit-dir <path>` so any publish date shifted past `03:00 น.` re-renders the visual layer at `$0` (`tools/mooniex_poster.py update-media`) without re-running TTS or lipsync.
   - **Classic `EP72..76` Hook Cover Layout Locked (CEO 2026-12-18 on `EP76` V4: *"กลับไปใช้ ปกคลิปแบบเก่าดีกว่า ... แบบที่เคยทำใน EP ก่อนๆ หน้าไม่ปรับแล้ว"`):** Keep the proven classic `BL` cover typography & layout (`#d6292d` top pill, `84px` white `.h1`, `78px` `#efbe3d` gold `.h2`, `13px × 610px` `#d6292d` rule bar, `#d6292d` bottom box, `.bl-legal` at `top:1446px`) — do not swap in experimental minimal or mixed intra-line font-size cover layouts on `BLACK LIQUIDITY`.
   - **Why hard:** brand identity & date accuracy — CEO rejected boxed/framed logo backings on EP69 V2, locked the classic cover layout on EP76 V4 (`Q-20261217-2121-eac1`), and mandated `$0` `HEADER_DATE` re-rendering past `03:00 น.` (`Q-20261217-2137-16e7`).

2. **HARD — Zero Repeated Footage (`1` Asset = At Most `1` Contiguous Spot).**
   - Never place the same web capture, code file, chart, or video B-roll in more than one spot in an episode (CEO 2026-12-13: *"ห้ามใส่ Footage ซ้ำ ใน 1 คลิปมากกว่า 1 จุด ... หา Footage เพิ่มได้"*).
   - Run `validate_ep_shot_plan(shots)` from `tools/bl_evidence_v5.py` before encoding; any non-contiguous reuse fails the gate.
   - **Why hard:** viewer retention — repeating the same screen or simulated terminal across multiple cues makes an episode feel padded and artificial.

3. **HARD — Smart `9:16` Full-Screen vs `16:9` Reflected Framing (`ผสมๆ กัน` — Never Over-Use Blur/Reflection).**
   - **PC Web Articles, Official Statements & Source Code (`9:16` Full-Screen, ZERO reflection bars):** Render in Chromium at a phone-proportioned viewport (`540×960` CSS px @ `deviceScaleFactor: 2` = `1080×1920` native pixels), or zoom-crop straight to the relevant half/column of the PC screen that viewers need to read (`render_full_9x16_page()`). Fill `1080×1920` edge-to-edge with **no** top/bottom blurred reflection bars (CEO 2026-12-13: *"แนว PC เราสามารถ zoom ให้ตรงกับ ขนาดมือถือได้ นะ เพื่อที่จะได้ไม่ต้อง ใช้ เบลอ และ สะท้อน มากไป การใช้ เบลอและสะท้อนไว้ใช้กับ หน้าจอ ที่ไม่เต็มจริงๆ"*).
   - **True `16:9` Widescreen Moving Videos & Wide Horizontal Dashboards (`wrap_16x9_with_reflection()`):** Keep genuine `16:9` clips (e.g. real moving Quantum Computer hardware videos) and wide horizontal charts/dashboards (`TradingView`, `mempool.space`) in crisp widescreen (`1080×620` at `y = 472..1092`) and fill **only** their remaining top/bottom space with a vertical mirror reflection (`cv2.flip`) + slight Gaussian blur (`sigma ≈ 5.6`, recognizable glass reflection rather than heavy mush).
   - **Why hard:** legibility & visual variety — shrinking tall text pages into a narrow middle strip with top/bottom blur wastes screen area, whereas mixing full-screen `9:16` zoomed documents with true `16:9` moving video looks natural on mobile.

4. **HARD — Browser-Exact Per-Line DOM Highlights (`dom_line_rects_js()` + `paint_dom_line_highlights()`, `0.0px` Misalignment).**
   - Never eyeball or hand-enter `[x1, y1, x2, y2]` pixel coordinates for document highlights (CEO 2026-12-13 on EP69 V4 screenshot `0:55`: *"กรอบไม่ตรง"*).
   - At capture time in Chromium, locate the exact target substring via `TreeWalker` + `document.createRange().getClientRects()` (`dom_line_rects_js()`), multiply each line's `DOMRect` by `devicePixelRatio`, and sweep the marker line-by-line (`paint_dom_line_highlights()`) so every wrapped line hugs its exact first and last glyph (`0px` overhang into blank margin).
   - **Why hard:** credibility — a highlight box that clips a word or overshoots short wrapped lines immediately signals an automated render.

5. **HARD — Varied Human Camera Grammar & Interleaved Moving Subject Video (`apply_human_camera()`).**
   - Never apply the same scroll or zoom motion across consecutive shots (CEO 2026-12-13: *"พยายาม อย่า ใช้การเลื่อนที่เหมือนกัน มีการ เลื่อน การ zoom การ อยู่นิ่งๆ บ้าง พอมันเหมือนกัน ทั้งหมดมันดูแปลกมากๆ"*).
   - Vary across `STILL` (`อยู่นิ่งๆ` for key short quotes), `PUNCH_HOLD` (0.45s expo-out punch-in then rock-steady hold), `PAN_HOLD` (horizontal chart pan then hold), `SLOW_ZOOM_IN`, `ZOOM_OUT`, `STEP_HOLD` (steady headline -> single step to highlighted paragraph -> hold), and `SCROLL` (capped at `<= 25%` of non-video shots for long tables/commit logs only). `validate_ep_shot_plan()` refuses consecutive identical camera modes.
   - Do not stack static web screenshots for the whole episode: source real moving `16:9` video footage of the actual physical subject/hardware (e.g. official IBM Quantum / Google Quantum AI cryogenic lab & processor `.mp4` videos, Wikimedia Commons press footage) and interleave them with `9:16` primary documents to match spoken narration (`<= 4` consecutive still plates).
   - **Why hard:** human editorial feel — uniform top-to-bottom scrolling across every screenshot looks robotic, while interleaving real moving subject video with locked/zoomed primary evidence feels human-directed.

### 5a.4. Module M13 · Real-Trading Evidence + Ultra-Minimal Frameless Motion + Single-Line Pop Subtitles (HARD — CEO EP72 V5_v3 approval, 2026-12-14, `Q-20261214-0145-1129`: *"สวยมากชอบสุดๆ update skill ได้เลย"*)

Reference cut: `BL EP72 V5_v3` (`EP72-Review-V5_v3.mp4`, Drive `1pTKEMcecI8VIqqTVW9bx57BEX8oUanLN`; TikTok Draft `v_inbox_file~v2.7718970728032421906`). Sources of truth: `[72]/Edit Kit/` (`render-v5-v3.py`, `graphics-v5-v3.cjs`, `cues-v3.json`, `capture-dsi-censored.cjs`). Extends M12 (§5a.3), never replaces it.

1. **HARD — Right after the hook, lead with REAL trading-world news and REAL MT5 screens.** Real Thai/regulator news (e.g. DSI Forex raids, coach arrests; capture by DOM with `Range.getClientRects()` highlights) and real vertical MT5 screen recordings (`ALL Assets/MT4/MT5 APP.`) whenever the line talks about opening/closing orders, `พอร์ตแดง` / `พอร์ตฟ้า`. Censor per `CMO_Procedure_RealFootageCapture`: faces of suspects/officers/bystanders pixelated, personal names in headlines pixelated by DOM text rect, unrelated brokers/promo banners/account numbers pixelated. A blocked page (`dsi.go.th` returns a WAF page) is not evidence — use a news outlet that quotes it and say so on the source line. **Why hard:** trust & retention — synthetic AI B-roll right after the hook breaks factual credibility (`Q-20261217-2026-2972`).
2. **HARD — Lock every custom Motion plate to Tier A `น้อย` (Ultra-Minimal — CEO 2026-12-17, `Q-20261217-1320-9cb0`: picked `A · น้อย` over `กลาง` and `มาก`, *"น้อยแต่ Value ห้ามใส่เยอะเด็ดขาด"*).** Zero outer card frames, zero simulated multi-field UI forms, zero paragraphs: put **at most 1 giant hero number/value (or 1 `AppIcon → Arrow → Symbol` 3-node visual) + 1–2 short floating pills (`<= 6` words total on screen)** with `>=44px` breathing room, readable in **`0.2s`**. Bid/Ask gap bar, lot counter bar, or `+$14.63` + `[เทรดต่อ]` `[ถอนเงินสด]` → `XM → ฿` + `✓ โอนเข้าธนาคารไทย`. Never a boxed dashboard, simulated multi-row receipt card, or dense sentence (CEO: *"Minimal ที่สุด คนอ่านอ่านไม่ทัน"*). **Why hard:** mobile legibility — dense boxed cards cannot be read at `1.15×` speech pace (`Q-20261217-1320-9cb0`).
3. **HARD — No dark clutter.** No black lower-third curtain over footage, no black subtitle box, no `ที่มา · …` bar. Real footage stays full brightness. Disclaimer sits at the very bottom edge as a quiet website-style footer (`bottom:18px`, muted, no box), ignoring the TikTok red zone. **Why hard:** visual clarity — CEO rejected dark lower-third curtains and dark boxes on EP72 V5_v1 (`Q-20261214-0006-19ab`).
4. **HARD — Subtitles = one line, 2–5 key words, frameless, popping in.** Not every spoken word. White Kanit 800 with dark stroke + accent colour (`.y` gold / `.r` red / `.g` green) on the key word, `white-space:nowrap` and measured `<=980px` wide (the render script throws if a cue wraps). Each cue springs in over 8 frames (scale `0.72→1.08→1.0`, rise `26px`, back-out) at the moment it is spoken and fades in its last 3 frames. **Why hard:** focus — two-line verbatim captions obscure evidence and fight spoken narration (`Q-20261214-0114-12ce`).
5. **HARD — Checklist/“3 steps” screens (`1:45` style) are spaced, not stacked,** and a ring label (`REBATE`) must be centred by flex (`getBoundingClientRect` dx,dy `<=2px`, EP72: `0.0`). **Why hard:** layout polish — stacked cramped rows and off-center ring labels failed CEO review on EP72 (`Q-20261214-0114-12ce`).
6. **HARD — Spoken explanations use the CEO's plain lead-ins, never "แปลเป็นภาษามนุษย์":** `"เดี๋ยวกูจะอธิบายแบบภาษาบ้านๆ ให้มึงฟัง"`, `"อธิบายแบบภาษาชาวบ้านเลยก็คือ"`. **Why hard:** human voice — `"แปลเป็นภาษามนุษย์"` is a stock AI cliché banned by the CEO (`ALL_Rules_HumanVoice`).
7. **Rebate/XM/Exness funnel & Official iOS App Store Icons (CEO 2026-12-14 & 2026-12-17, `CMO_Standard_IOSAppIcons`):** show real XM MyWallet→MT5 rebate footage (account numbers pixelated) and render every referenced app, broker, terminal, or social platform (`XM`, `Exness`, `MT5`, `MT4`, `TradingView`, `TikTok`, `LINE`, `Facebook`) as its **official unmodified iOS App Store squircle icon** (`border-radius: 22.5%`, base64 data URI via `tools/ios_app_icons.py`, verified `< 30` days fresh — never plain `[MT5]` text boxes, and never clean iOS icons on scam accusation cards); no public affiliate links.
8. **HARD — Chunked TTS (`<= 45s` / `<= 750` spoken chars per `fal_tts.py` call) + Per-Chunk RMS Match + Selective Smart Audio Overlap J-Cut (`--pace-mode smart-overlap`) + Whisper Re-Timing (CEO 2026-12-18 `Q-20261218-0954-f8b9` & 2026-12-19 `Q-20261219-1234-5a11`):**
   - Never synthesize a full 2-minute episode in 1 single `fal-ai/gemini-3.1-flash-tts` call (`EP.77` `183s` & `EP.78` V1 `208s` single-call tracks lost `-8.6` to `-13.2 dB` of `3–10 kHz` vocal clarity). Always synthesize `3–4` beat-aligned chunks (`<= 750` spoken chars / `<= 45s` raw each), match each chunk's active-speech RMS (`±0.3 dB`), and verify `[0..end]` `HF/LF` drift `<= 2.5 dB`.
   - **Selective Smart Audio Overlap J-Cut (`tools/mypasakon_voice_master.py pace --pace-mode smart-overlap --overlap-ms 135`, `Q-20261219-1234-5a11`):** Before running Whisper cue timing or paid Lipsync, pass the joined voice track through `tools/mypasakon_voice_master.py pace --input <joined_raw.wav> --output <audio-hq-jcut.mp3> --pace-mode smart-overlap --overlap-ms 135 [--hold-ranges "<t0-t1,...>"]` (keeps BL's native `Achird` timbre untouched while cutting runtime & paid Lipsync seconds by `~12–15%` at `-14.0 LUFS / -1.5 dBTP`). Normal narrative sentence breaks (`155–519 ms`) stagger across 2 checkerboard tracks so the next sentence enters `75–135 ms` over the decaying tail of the previous sentence (`< 115 ms` Thai stop-consonant closures like `พอร์ตแตก`, `กดออเดอร์`, `ตัดขาดทุน` are strictly protected), **EXCEPT on the 6 Protected No-J-Cut Hold Zones (pass `--hold-ranges` or `--dramatic-pause-ms 520` so the viewer has time to think and watch):**
     1. **Countdowns & Viewer Calculation Prompts (`"3... 2... 1..."`, `"กดเครื่องคิดเลขตามกู..."`, `"ลองคิดตามนะ..."`):** Keep full `450–800 ms` thinking pauses (`0` overlap).
     2. **Shock Number / Twist Landings (`"เงินหาย 2 แสนล้าน!"`, `"พอร์ตแตกยกห้อง!"`):** Keep `300–450 ms` dramatic hold right before/after the shock figure so impact SFX and the number sink in.
     3. **Rhetorical Challenge Questions (`"มึงเคยสงสัยไหมว่า..."`, `"มึงคิดว่าเงินไปอยู่ที่ใคร..."`):** Keep `250–350 ms` hold after the question so the viewer answers mentally before the reveal.
     4. **Live App / UI Button-Tap & Evidence Zoom Windows (`MT5`, `WikiFX`, `XM`, `Exness` highlight boxes):** Keep `250–400 ms` hold so the viewer's eyes locate the callout box before the next step.
     5. **Hook-to-Body Pivot (`~3.5–5.5 s` transition whoosh) & Major Act Breaks:** Keep a clean `220–280 ms` breath reset.
     6. **Final Closing CTA (`5–7 s` ending line):** Keep natural `180–280 ms` pacing (`0` overlap) so the closing instruction lands clearly and calmly.
   - Always ear-audit (`read_file`) the paced master for zero swallowed Thai compound words, and run Whisper cue timing **after** J-Cut pacing so `audio-hq-jcut.mp3` is the single master clock (never reuse pre-pace cue times). **Why hard:** retention, clarity, & cost — wall-to-wall unpaced TTS drags retention, whereas blind overlap across `3-2-1` thinking beats or compound words ruins viewer comprehension (`Q-20261218-0954-f8b9`, `Q-20261219-1234-5a11`).
9. **HARD — Screen-Recording Callout Box Pixel-Lock & Mandatory `callout_boxes_qc.jpg` Gate (CEO ruling 2026-12-17, `Q-20261217-1500-36c6`: *"A 0:34 ช่วงนี้ กรอบไม่ตรง ตามกฏ แนะนำ จุดไหนที่มีการตีกรอบตรวจด้วยตาก่อนทุกครั้งก่อนส่ง คุณมีสิทธิ์สั่งแก้ไขได้ โดยยังไม่ต้องส่งถึงฉันได้ การแก้ไข ถ้ามันบ่อยเกินไป อาจจะเกิดจาก Skill ที่ไม่มีคุณภาพ"*).**
   - **Never hand-eyeball `[x, y, w, h]` coordinates** for highlight boxes (`กรอบชี้เป้า`) on mobile/desktop screen recordings (where HTML DOM `getClientRects()` does not exist).
   - Measure every target UI button, input field, balance figure, dropdown, or toast bounding box `(x0, y0, x1, y1)` directly on the **already-composited `1080×1920` clean base frame** via pixel/color/contour edge measurement (`pad = 6..8px` symmetric on all 4 sides, zero overlap onto glyph edges or neighbouring text).
   - **Stationary-window lock:** verify the target UI element stays stationary across `[t_in, t_out]` — start the box **after** any bottom-sheet/toast slide-in settles, and end it **before** any tap causes a page scroll, keyboard shift, or loading-spinner jump (or track the bbox per frame).
   - **Mandatory Per-Box Zoomed QC Sheet (`callout_boxes_qc.jpg`):** a multi-tile overview sheet hides `15–40px` box drift. Before raising ANY Run Card, render `callout_boxes_qc.jpg` with **`1 row per callout box × 3 columns [t_in + 0.16s, t_mid, t_out - 0.16s]`** (`1:1` zoomed crops around every box), inspect **every single crop** via `read_file`, and send the worker back to fix any misalignment (`> 2px` drift or glyph touch) before the CEO ever sees the cut.
   - **Why hard:** credibility & CEO review bandwidth — a single shifted highlight box (`0:34` `การโอน` button in `XM-Carbon-V2`) immediately looks automated and wastes a CEO review round that eye-QC on zoomed box crops catches in 10 seconds.

### 5a.5. Module M14 · Viral V1.1: the script carries the hit, M13 carries the look (CMO 2026-12-15, CEO order "แก้ไขสูตรที่อัพเดทใหม่จากที่คุณวิเคราะห์ … ลองดูว่าเวอร์ชั่น 2 ได้ผลไหม")

> Canonical, versioned and cross-channel home: `CMO_Standard_ViralFormula` (V1.1 = this module). A/B and rollback follow its §2; this copy is kept for BL cutters.

**Status: TRIAL (n=1).** Built from one hit. Measured in TikTok Studio on 15 Dec 22:26 TH:

| EP | views | avg watch | shares / saves | new follows |
|---|---|---|---|---|
| 71 Barings 88888 | 1,807 | 37.4 s | 2 / 5 | 1 |
| 72 free-signal coach + spread | 21.6K | 34.3 s | 192 / 189 | 87 |
| 73 new Fed chair, 4 news | 184 (6 h) | 21.7 s | 3 / 4 | 1 |

EP71 and EP72 share the M13 look, so the look is not what separated them; the script is. M14 becomes a rule
only after 2 more EPs built on it beat 5K views. If they don't, it is retired with its numbers.

1. **One story, one enemy, one shock number.** The first sentence names an enemy the viewer already resents
   or fears (a free-signal coach, a celebrity coin's insiders) and one number that hurts. Open on a question:
   "มึงเคยสงสัยไหมว่า ทำไม <enemy> <gains> ทั้งที่ <victims> <lose>". Never a news calendar, a list of events,
   or "ห้ามกะพริบตา" (EP73).
2. **The viewer's own money.** One line makes the viewer compute their own loss ("กดเครื่องคิดเลขตามกู").
3. **The payoff is the answer to the story, never a bolt-on.** EP72: the coach earns from your spread, so you
   take the spread back (คืนสเปรด). A rebate CTA goes only on a spread/broker story; any other story gets a
   CTA that answers it (a checklist keyword) and its reply text lands in
   `knowledge/brand-knowledge/brands/black-liquidity/inbox-replies.md` before the post.
4. **Shelf life ≥ 1 month.** No price levels, entry/exit scenarios or this-week dates (that is signal content,
   job C, and it dates in days).
5. **Length ≤ 140 s, script 1,700–2,150 chars** (EP72 2,385 chars = 135 s; EP73 2,424 = 154 s).
6. **Foreign story Thai viewers have not seen yet, or Thai local news** (EP72 DSI raid). A distant history
   story (EP71, 1995) earns watch time but not shares.
7. **Every number has a source line** in the script's FACTS table; an unsourced claim is cut, not softened.
8. **Look = M13, plus:** 16:9 footage gets a BLURRED fill or a 9:16 zoom, never a sharp vertical mirror
   (EP73: people upside down, reversed name plate); average shot ≤ 9 s; no still plate held > 3 s.

### 5a.6. Module M15 · Customer-Care Step-by-Step App Tutorial Mode (`กรณีการสอนการใช้งานละเอียดให้ลูกค้าทำตามตอนตอบแชท` — CEO rulings 2026-12-17 & 2026-12-18)

**Canonical Gold-Standard Reference Set (CEO 2026-12-18: *"3 คลิปนี้ คุณภาพมากๆ แล้วนะ ฉันชอบสุดๆไปเลย เป็นตัวอย่างให้กับ คลิปต่อๆ ไปที่สอนการใช้งานได้ด้วยนะ"*):**
1. **Tutorial 03 (`XM เปิดบัญชีเทรดเพิ่ม + ใส่รหัสพันธมิตร`, `73.7s`):** Drive Episode `1vAmgcs7baOdWBORCVHeItpEbwBGWN4lr` · Final MP4 `1JucaHvSV-FtoCNzDp-3OcZOpjvAr6sh3` · Edit Kit `1no4tymUZPeOylOJbB33gInwHF0D7D_75` (`Q-20261217-1755-583f`, TikTok Draft `v_inbox_file~v2.7720333818368690184`).
2. **Tutorial 02 (`Exness ย้ายพาร์ทเนอร์ + MT5 Auto-Rebate D-NULL & ถอนจริง`, `95.0s`):** Drive Episode `1RKEPPZ92VagIWDpoaCDXOo9XLv69-OJz` · Final MP4 `1zApW7k0JvO6OKQnWi6PJ4r9OFMqucAhi` · Edit Kit `1melpX9_BMujVzXQs07jBhhfOJSfnwF-V` (`Q-20261217-1727-0361`, TikTok Draft `v_inbox_file~v2.7720328226606614536`).
3. **Tutorial 01 (`XM โอนเงินคืนสเปรด MyWallet → MT5`, `87.5s`):** Drive Episode `1nRAxsieWAINNhoQ_GiJCYlgOvof_-f5_` · Final MP4 `1FnJdPoX83uFGpM0ie-KPO8BpG110QY1n` · Edit Kit `1uolTmzLdCYOcPP6E0gdUEkfwan3pBEn1` (`Q-20261217-1533-2ce2`, TikTok Draft `v_inbox_file~v2.7720298560423495681`).

**Why this mode is distinct from Viral Exposé episodes (CEO 2026-12-17: *"อันนี้เป็นกรณีการสอนการใช้งาน จะต่างกับ Viral คลิปที่เราทำทั่วไป พวกนี้จะไม่เน้นยอดวิวเท่าไหร่ จะเอาไว้สอนขั้นตอนแบบละเอียดไว้ให้ลูกค้าทำตามตอนตอบแชท"*):**
Regular `BLACK LIQUIDITY` episodes chase viral discovery via dramatic scam/broker exposés (`กู / มึง`). **Module M15 Tutorial clips** are self-service operational guides posted on `@black_liquidity` so `@mooniex` Care / admins can send the link in chat and let customers complete every step on their phone with **zero confusion and zero repetitive follow-up questions**:

1. **Advisor Voice, Step-Tagged Script (`[STEP-1..N]`, Polite `ครับ` Register, `Charon` TTS), & Step-Hold Pacing (`--pace-mode dead-air` / `--hold-ranges`):**
   - Switch from raw `กู / มึง` to a calm, friendly, brisk step-by-step male advisor (`หนึ่ง... สอง... สาม... ได้เลยครับ`, `fal-ai/gemini-3.1-flash-tts` `Charon`). No avatar lipsync cutouts needed — the real app screen is the star.
   - Because customers follow button taps live on their phone, **never J-Cut overlap across `[STEP-n]` UI tap transitions** (`Q-20261219-1234-5a11` CEO Thinking/UI-Tap Hold Rule): tighten dead air within spoken explanations via `tools/mypasakon_voice_master.py pace --pace-mode dead-air --dead-air-gap-ms 25` while preserving `250–400 ms` visual step-holds at every button tap / screen transition so customers never fall behind.
2. **100% Real Button-by-Button Screen Footage with Raw Interruptions Excised:**
   - Render real vertical phone captures full-bleed (`886×1920` centered + `97px` soft blurred mirror glass wings, zero shrunk gray phone bezel).
   - Excise **100%** of FaceID/password logins, Partner Portal back-office screens, iOS app-switcher flashes, **iOS screenshot flashes + Markup pen editor overlays**, **password validation typo loops & iOS Keychain save/strong-password modals**, **long loading skeletons/spinners**, and **top iOS push-notification banners dropping down mid-recording** (which can leak live MT5 account IDs!).
   - Hold the stationary frame clearly before each tap so the customer recognizes the exact menu/button before the screen transitions.
3. **Pixel-Locked, Geometrically Centered Callout Rings + Backed Pills Over Dense UI (§5a.4 item 9 & `Q-20261217-1629-0424`):**
   - Every tap or input field gets a pixel-measured glowing ring (`px_box` measured on the `1080×1920` base frame, `6–8px` symmetric padding, stationary `[t_in, t_out]` window stopping strictly *before* tap spinners or toast slide-outs) paired with an **opaque dark numbered pill** (`rgba(10, 14, 20, 0.98)` — never `0.72` translucent where underlying white row labels like `"Balance"` bleed through!).
   - **True Geometric Center Symmetry (`Q-20261217-1629-0424` `0:09` `โปรไฟล์` fix):** `0px` temporal drift across `[in, mid, out]` is not enough — verify `|ring_cx - icon_glyph_cx| <= 2px` and `|ring_cy - container_cy| <= 2px` so rings inside floating iOS/app tab capsules sit dead-center horizontally and vertically without poking outside the capsule border.
   - **Dark-Pill Backed Subtitles on Dense Screens:** Over dense dark/white app tables (e.g. `MT5` `ประวัติ` trade rows or withdrawal sheets), back `Kanit 800` 1-line pop-subtitles (`<= 980px`) with a clean dark rounded pill (`rgba(8, 11, 16, 0.90)`, `1.5px solid rgba(255,255,255,0.16)`, `radius 18px`) placed with `>= 28px` clearance from callout rings and bottom tab bars, and use a soft frameless vignette behind the top-right `BLACK LIQUIDITY` watermark when white numbers sit behind it. Verify **every** box on `callout_boxes_qc.jpg` (`1 row per box × [t_in+0.16s, t_mid, t_out-0.16s]`) via `read_file` before raising a Run Card.
4. **Surgical Mosaic Censoring — Full Keyboard Keypad + Bottom-Sheet Handle Guard (`censor_audit.jpg` Gate, CEO Iron Rule 2026-12-18 00:24 TH):**
   - Apply coarse unreadable mosaic (`block >= 20–28`, never large black rectangles hiding surrounding UI) across every account ID (`#...`), wallet/transaction reference ID (`-USC-...`), ticket `#`, email, personal name, unrelated personal balance/deposit row (including its `"Balance"` row label when adjacent to a callout pill, and clamping bottom-edge redactions strictly below `y_tab_bottom` so bottom navigation icons stay crisp), and broker promo banner (`$25,000` contests), while keeping educational figures (`D-NULL` auto-rebate credits, `$0.00` new port, `3 วันทำการ`) sharp.
   - **HARD — Mosaic the Entire Keyboard Grid During Code/Link Typing:** Mosaicking only the input box + QuickType bar still leaks partner codes frame-by-frame via **iOS/Android pop-up keycap magnifiers** (`M → N → V...`). Track the keyboard toolbar (`✓`) across open/close and mosaic from the QuickType bar all the way down through the QWERTY/number keys (`ky + 150 .. RAW_H - 105`, `block=28`) while keeping the input label and minimum-length rule above it sharp. **Why hard:** attribution & compliance — leaking a partner code via pop-up keycaps violates the CEO Partner Link/Code Iron Rule (`2026-12-18`).
   - **Sliding Bottom-Sheet Clamping:** When clamping background promo-banner mosaics above a sliding bottom sheet, detect the sheet's neutral-gray drag handle (`min_RGB > 120` strictly below primary white action buttons `y > 1260`) so white page buttons never false-trigger early mosaic cutoff. Inspect a multi-frame `censor_audit.jpg` across all transitions via `read_file`.
5. **Pre-Answer Every Customer Edge Case & Payout Schedule Inside the Clip (`ลูกค้าจะได้ไม่มีคำถามเยอะ`):**
   - **Error / `$0` states:** Explicitly show and explain what to do if the user hits an error or empty state (e.g. `XM` MyWallet `$0.00` = account not yet linked → comment `"XM"` / message admin; `Exness` `"Rejected - Client not eligible"` = existing account restricted → open a new account via admin's chat link, whereas eligible transfers take `~3 วันทำการ` + open `+1` new `MT5` account after confirmation email).
   - **Daily Rebate Schedule & Cash Withdrawal:** State clearly that rebates credit **every next day between `08:00–12:00 น.`** (e.g. trade Monday → enters Tuesday morning; trade Friday → enters Saturday morning), clarify manual MyWallet→MT5 transfer (`XM`) vs automatic USD deposit straight into the newly opened MT5 account (`Exness` — no manual claim needed, show real `MT5` `XAUUSDm` / USD deposit & withdrawal evidence when available), and confirm funds can be traded or withdrawn to bank/cash daily.
6. **Visual & Compliance Finish (`Tier A น้อย` + `CMO_Standard_IOSAppIcons` + Partner Link/Code Iron Rule 2026-12-18 00:24 TH):**
   - Open with a clear task Hook Cover (`[Broker iOS Squircle] -> [MT5 iOS Squircle]` + task title), keep all non-footage explanation beats strictly Tier A `น้อย` (`<= 6` words, zero outer card boxes, `100%` unmodified official iOS squircles), mix `-24dB` channel BGM + sparse `curated-48k/` studio SFX to `-14.0 LUFS`, and keep `.footer-legal` (`เนื้อหาเพื่อการศึกษา - การเทรดมีความเสี่ยงสูง ไม่ใช่คำแนะนำการลงทุน`).
   - **HARD — Zero Partner Links/Codes in Video, Audio, Caption, or Public Comments:** Never display any partner link/code on graphics or edits (mosaic 100% if typed in footage), never speak a link/code name in audio (say **only** `"เดี๋ยวแอดมินส่งให้"` so the clip stays evergreen when links change), and never place any link in captions, descriptions, or public comments (**Linktree** on Bio is the sole allowed public link); partner links/codes go **strictly in 1-on-1 private Inbox (DM / LINE OA) only after the user messages to ask**, with zero `%`/`$` per-lot promises. **Why hard:** evergreen clip shelf life & platform compliance — public partner links/codes expire on link rotation and expose the channel to broker/platform policy strikes (CEO Iron Rule `2026-12-18 00:24 TH`).

### 5b. Pull B-roll from the channel's catalogue — grep, do not browse
The manifest's own scene clips cover about half the runtime; the rest is text on
the kit background, and that is the approved look (BL51 ran 61 % that way). But a
long text-only stretch whose claim has a matching clip is a hole, so start by
listing them:
```bash
python3 <skill>/scripts/bl_tools.py coverage cut/index.html
```
For every flagged hole grep the catalogue for the claim on screen at that time.
A match with `fit=BL` goes in; no match means keep the kinetic plate — never
force an unrelated clip in to fill time (BL50 round 3: 16 s and 32 s holes on
"Deepfake" and "เช็กก่อนโอน", both of which the catalogue covers).

The channel has 65 catalogued Seedance clips (plus the 19 Kling ones). They live
in Drive `AI Assets/BLACK LIQUIDITY (9:16)`, but you never list that folder:
```bash
C=/Users/gob/MoonieXHQ/Agents/Core/prototypes/bl-broll-catalog
grep -i "ล็อกถอน\|deadline\|lock" $C/CATALOG.md        # Thai or English, either works
```
Shortlist at most three. Open ONE `$C/sheets/<drive_id>.jpg` (4 frames, ~40 KB;
the file is named by the row's `drive_id`, every one of the 84 rows has one) to
confirm — that is the whole "look", never the video. Then fetch ONE clip by the
`drive_id` column of that same catalogue line:
```bash
curl -sL "https://drive.google.com/uc?export=download&id=<drive_id>" -o media/raw/<purpose>.mp4
```
Normalise it like any plate (step 5). Rules: `fit=BL` first for this channel;
`fit=GEN` only when nothing BL fits; a row with `caution` says exactly how it may
be used (e.g. #48 has readable Thai text baked in — never full-frame). Avatar rows
(`AV`) are non-speaking poses and are fine as cutaways; see trap 8.

### 6. Copy the template and write the cut
The kit background `#bg` is always on and sits under the clips (z-index 0): a
footage plate covers it, a text-only plate shows it. Do not window it with
`show/hide` — the list goes stale the moment you add a plate (BL50 round 4: new
B-roll rendered invisible behind the grid while `npm run check` stayed green).

```bash
cp -r <skill>/template <workdir> && cd <workdir>
```
`index.html` already holds the kit, the fonts, five block generators and one
caption generator.
**Copy it from the skill, never from a sibling `prototypes/bl51-*` project** —
a sibling carries another episode's video track, timings and copy, and you will
spend longer deleting them than writing your own.

**The kit is the CSS, the five block generators and the one caption generator.
Everything else is content and you are expected to replace it:** the
`<video>` plates, the `<audio>` element, the composition's `data-duration`,
the `#bg` windows, and every block/caption call below the `THE CUT` banner.
Do not rewrite the generators themselves, do not invent a sixth block type
without a reason, and never give `caption()` a mode/kind parameter or an
inline style override (§6f — that is exactly how EP57's three-caption-look
bug happened).

| generator | use it for |
|---|---|
| `kinetic(top, in, out, lines, ruleW)` | 1-3 lines of headline text |
| `cards(top, in, out, title, items, visibleRows)` | a list that builds and scrolls |
| `check(top, in, out, title, items)` | a numbered or ticked checklist |
| `rules(top, items)` | one big numbered rule at a time |
| `stats(top, in, out, title, items)` | one or two large figures |
| `caption(at, out, text, cy)` | the spoken-line caption band — same look in every mode, §6f; `cy` (the pill's centre y) is optional and only a COMP beat sets it, §6f-1 |

Video plates are `<video class="clip" muted playsinline data-start data-duration
data-media-start>`; the audio is one separate `<audio>`. Put `#bg` up only over
the stretches where no plate is underneath. Every plate's `data-duration` (and
every block/caption's `out` argument) must reach to the START of the next
plate, not stop at its own line's end — see §6g.

A worked cut with all five types and real timings lives in the Agents repo at
`prototypes/bl51-first30/index.html`. **It is there to read, not to copy.** On the
second test run a worker found it in its worktree and reused it wholesale, which
produced a perfect BL51 and proved nothing about cutting the next episode. The one
case where reuse is right: the task is a re-render of the *same* episode that
composition was built for — then say so in your report and reuse it. For any
other episode, author from the template.

### 6a. The brand bug: same logo, same place, same date, every clip

CEO 2026-12-23: "logo BL มุมบนขวา มือ มันควรเป็น transparent แบบไม่มีกรอบนะ แบบเดียวกับ ที่ BL ทำมาหลายๆ EP position ตำแหน่ง และ จุกมันควรอยู่จุดเดิมตลอด ไม่ว่าจะ EP ไหน และ วันที่ควรอยู่ที่ position ไหน ขนาดเท่าไรห่". Values below were measured on the EP78 final render (1080x1920) and match `tools/bl_checker.py`.

| Part | Box on 1080x1920 | Style |
|---|---|---|
| Anchor `.bug` | `right:125px; top:310px`, column, `align-items:flex-end`, `gap:10px` | right edge of all three parts = x 955 |
| Logo `assets/bl-logo.png` (698x256, transparent) | x 791 to 955, y 310 to 370 (`height:60px`, width auto 163.59) | original colours, contour drop-shadow only |
| Red rule `.rl` | x 881 to 955, y 380 to 385 (74x5, radius 3) | `#FF2D40` |
| Date `.dt2` | right edge x 955, ink about x 848 to 955, y 403 to 422 | Kanit 600, 24px, `#E8EAEC`, letter-spacing .02em, `padding:0`, contour text-shadow only |

```css
.bug { position:absolute; right:125px; top:310px; z-index:40;
       display:flex; flex-direction:column; align-items:flex-end; gap:10px; }
.bug .logo { height:60px; width:auto; display:block;
  filter: drop-shadow(0 1px 2px rgba(0,0,0,1)) drop-shadow(0 2px 7px rgba(0,0,0,.95)) drop-shadow(0 6px 16px rgba(0,0,0,.75)); }
.bug .rl { width:74px; height:5px; background:#FF2D40; border-radius:3px; }
.bug .dt2 { font-family:Kanit; font-weight:600; font-size:24px; color:#E8EAEC; letter-spacing:.02em;
  background:transparent; padding:0; border:0;
  text-shadow: 0 1px 3px rgba(0,0,0,1), 0 2px 8px rgba(0,0,0,.95), 0 0 14px rgba(0,0,0,.85); }
```

- **Nothing behind it.** No box, pill, card, border or darkened pocket behind logo, rule or date.
- **Never move, resize or recolour it,** in any scene, module, cover or episode. If something collides, move that thing. Any script that draws its own HUD copies these numbers, never invents them.
- **Same pixels on the Hook Cover** as in the video (x 791 to 955, y from 310), so it does not jump at the cut.
- **Date text:** `DD MMM YY`, English, upper case, e.g. `23 DEC 26`, the day the episode is planned to publish with the 03:00 grace rule, set through `HEADER_DATE` (§5a.3 item 1). `[SUPERSEDED 2026-12-23]` "the date is the day the episode was MADE, Thai short form with the Buddhist year (20 พ.ค. 69)": EP72 onward ships the English publish date and `HEADER_DATE` patches it.
- **Check before review:** extract one frame from three different scenes plus the cover, crop x 725 to 985, y 290 to 440, and compare side by side: identical position, no backing.
- Never a CSS text imitation of the logo.

Why this spot: CEO 2026-12-23, `Q-20261223-0802-1a98`, picked `right:125px`. TikTok full screen on a 19.5:9 phone crops x below 97 and above 983: at 125 the whole bug shows (28px spare), at 75 it clips the "K" and the date's "6". `top:310` clears the top nav and search icon; `top:350` was rejected as too low. `[SUPERSEDED 2026-12-23]` `right:150px` (CEO's phone 2026-09-18/19).

Source file and its uncropped original are on Drive in `ALL DRAFT/BLACK LIQUIDITY`, beside the lipsync reference videos.

### 6b. The legal label — every clip, no exceptions

The kit carries `.bl-legal`, a one-line label at y=1430 that is present on every
frame and is never animated, never moved, never faded and never covered:

> เนื้อหาเพื่อการศึกษา ไม่ใช่คำแนะนำหรือการชักชวนลงทุน - การลงทุนมีความเสี่ยง

It is already in the template. Do not remove it to make room, do not shorten it,
do not schedule it. A cut that ships without it is not finished. (Use keyboard hyphen `-`, never middle dot `·`, per `ALL_Rules_HumanVoice` & CEO order `#120`.)

**Why it is not decoration.** The CEO made it a requirement on every Forex
surface on 2026-09-17, and the statute it answers to aims at the marketing layer
specifically: BOT's 25 Jun 2026 statement puts anyone who "โฆษณา ประกาศ หรือ
ชักชวนประชาชน" to trade FOREX under พ.ร.ก. การกู้ยืมเงินที่เป็นการฉ้อโกงประชาชน
2527, and it writes no carve-out for people who promise no returns.

**What the label cannot do.** It states intent; it does not change conduct. If
the script itself offers an affiliate link in a public post — "เปิดผ่านลิงก์กู
รีเบทเต็ม …" — the label does not cover that, and the CEO's own rule from the
same ruling says those links belong in closed channels only. If the script you
were handed does that, say so in your report rather than cutting around it.

The script you were handed should already obey the compliance rules in the
`CMO_Standard_BlackLiquidity_Script` skill — no broker the channel earns from, no link, no
account CTA. If it does not, say so in your report instead of cutting around it.

The full-length version belongs in the post caption, where there is room:

> คลิปนี้จัดทำเพื่อให้ความรู้และวิเคราะห์ข้อมูลสาธารณะเท่านั้น ไม่ใช่คำแนะนำการลงทุน
> และไม่มีเจตนาชักชวนให้ลงทุนหรือซื้อขายผลิตภัณฑ์ทางการเงินใด ๆ ผู้จัดทำไม่ได้รับ
> ใบอนุญาตเป็นที่ปรึกษาการลงทุนจาก ก.ล.ต. การลงทุนมีความเสี่ยง ผู้ลงทุนควรศึกษาข้อมูล
> และตรวจสอบใบอนุญาตของผู้ให้บริการก่อนตัดสินใจทุกครั้ง

### 6c. The TikTok safe area — the frame is not what the viewer sees

A 9:16 video on a 19.5:9 phone is scaled to **cover** the screen, not to fit it.
Measured on the CEO's own device from a real post (1188x2576, 2026-09-18):

| what | in this canvas's pixels |
|---|---|
| cropped off each side, never rendered | `x < 97` and `x > 983` |
| app nav (For You / Following / search) | `y 138-186` |
| right rail (avatar, like, comment, share) | `x 873-983`, from `y ~960` down |
| caption + username block | `y 1550-1700` |
| scrub bar | `y ~1789` |

TikTok's published safe area is a 540x960 reference with margins 126 top / 60
left / 120 right / 378 bottom. Doubled onto this canvas and widened at the
bottom to the measured organic figure (the spec's 378 exists to clear an ad
unit's CTA button, which an organic post does not have):

```
--safe-left: 120px    --safe-top: 252px
--safe-right: 240px   (content ends at x=840)
--safe-bottom:        (content ends at y=1500)
```

`.blk` is already bound to those variables, so a block written the normal way is
safe by construction. `.blk.wide` pulls the right margin back to 120 and is only
for a block that **ends above y=900**, before the rail starts.

**Apply `wide` from the block's own top, do not decide it by eye.** The right
margin of 240 is there for the rail; above the rail it only pushes the line
off-centre. On EP52 every block sat in the narrow box, so an upper line was
centred on 480 while the frame's centre is 540 — the CEO saw it immediately as
"เบี้ยวไปทางซ้าย" and asked why the right-hand space was going unused. Put the
rule in the `block()` helper so it cannot be forgotten:

```js
var wide = (top < 900) ? " wide" : "";
```

Measured on EP52: 18 of 40 blocks are above the rail and belong wide; the other
22 sit at y 1090-1320 and must keep 240 or they run under the like/comment
icons. Widening all of them is not the fix — that was the first wrong attempt.

Three real defects this found the day it was written, all of them invisible in
the preview and obvious on the phone:

- `.blk` sat at `left: 62px` — inside the 97px the phone crops, so the first
  characters of every left-aligned line were cut off the screen entirely
- the legal label sat at `y=1790`, which is the scrub bar
- the subtitle layer sat at `y=1600`, inside TikTok's own caption block

Check it, do not eyeball it:

```bash
python3 scripts/bl_tools.py safezone cut/index.html
```

It reads every absolutely-positioned rule in the composition and names each one
that leaves the box. Descendant rules (`.bl-card .badge`) are positioned against
their own parent and are skipped.

### 6b. Thai breaks mid-word, and only `nowrap` stops it

Thai writes without spaces between words. The render's Chrome has no ICU Thai
dictionary, so it breaks a line wherever it runs out of room. On EP54 that split
**สเปรด** across two lines as `...ของส` / `เปรด...`.

Two things that look like the fix and are NOT, both measured on that frame:

- **`lang="th"`** — already set on the template and on every delivered cut. The
  breaking happens in the render's Chrome, not in ours.
- **`word-break: keep-all`** — CSS Text 3 scopes it to the CJK line-break
  classes (NU / AL / AI / ID). Thai is class SA and is untouched. The identical
  break rendered with and without it. A ZWSP does not help either: it *adds* a
  break opportunity without removing the others.

What works is `white-space: nowrap` on the run itself. The template carries a
`.nb` utility for this — wrap any Thai word that must never split:

```js
{ c: "bl-md", h: '<span class="y">Rebate</span> คือส่วนหนึ่งของ<span class="nb">สเปรด</span>หรือค่าคอม' }
```

**No gate can see this defect.** `npm run check`, `hyperframes inspect`,
`bl_tools.py safezone` and the contrast audit all passed the EP54 frame before
and after the fix — the frame was correct in every respect except which
characters sat on which line. The only check that works is step 8: read the Thai
in the rendered frame **as words**, not as pixels, and read it off the encoded
MP4 (`ffmpeg -ss <t> -frames:v 1`), not off a DOM snapshot.

### 7. Gate the composition
```bash
npm run check                                        # lint + runtime + layout + motion + contrast
python3 scripts/bl_tools.py safezone cut/index.html  # nothing under the app's own UI
```
Fix every error. This catches overlap, occlusion and WCAG failures you will
not see by reading the code.

### 8. Look at it — the gates do not see everything

First thing to look for: the legal label is on the frame and nothing covers it.
```bash
npx hyperframes snapshot --at 5,12,20,35,50,65,80,95,110,125,135 --no-end -o snapshots
```
Then **open `snapshots/contact-sheet.jpg` and actually look.** On the first
build the gates were green while the text sat across the avatar's sunglasses,
every beat printed its line twice, and the card stack was sliced in half. None
of that is machine-detectable; all of it is obvious in one image.

### 9. Render and verify the FILE, not the preview

`verify` also measures **loudness** and fails outside **-16..-12 LUFS**. TikTok
and YouTube normalise toward -14: a quieter file gets turned UP by the platform,
which lifts its noise floor, and in a feed it just sounds weak beside everything
else. EP52 shipped at -20.2 with every other gate green because nothing measured
it — while the hired TRADER UNCUT edit we criticised on craft hit -14.0 exactly.
Fix it on the master, never by touching the mix:

```bash
ffmpeg -i in.mp4 -af loudnorm=I=-14:TP=-1.5:LRA=11 -c:v copy out.mp4
```
```bash
npm run render          # a full episode renders in windows, see below
python3 <skill>/scripts/bl_tools.py verify <render.mp4> \
  --audio audio-hq.mp3 --duration <track length> \
  --seat A=<ORIGINAL lipsync_a>=0.00 B=<ORIGINAL lipsync_b>=62.71
```
`verify` fails on wrong resolution, wrong fps, missing audio, audio drift over
one frame, and a lipsync part seated more than a frame out. Seating is checked
by audio because frame differencing waves a 9-frame error through — a talking
head barely moves in 9 frames. Pass the ORIGINAL lipsync files here; the
normalised copies were made with `-an` and have no audio to compare.

Then the checker: empty frames at 30 fps (§6g), a second caption style (§6f),
kinetic lines wider than the safe box. A hand cut has no `beats.json`; an
empty list skips only the beat-geometry checks. Exit 1 is a failed cut.
```bash
echo '[]' > no-beats.json
python3 tools/bl_checker.py --video <render.mp4> --beats no-beats.json --composition cut/index.html
```

**HARD — Export ALL Rendered On-Screen Text in `*_timeline.json` & Pass `HUMAN_VOICE_TEXT_GATE` Before Drive Upload (CEO order #120, 2026-12-29):**
- Every render script MUST export every visible on-screen string rendered into the MP4 inside `*_timeline.json` using UTF-8 (`ensure_ascii=False`) under the exact contract fields read by `tools/video_qc.py` (`config/video_qc/rules.yaml` v1.2.0 `HUMAN_VOICE_TEXT_GATE`): `on_screen_texts[]` (mandatory non-empty list of all visible strings), `subtitles[]`, `overlays[]`, `pills[]`, `chart_labels[]`, `footer_text`, and optional `caption`, `first_comment`, `bio_text`.
- Zero banned social glyphs (`—`, `–`, `…`, `“`, `”`, `‘`, `’`, `«`, `»`, `·`, `→`, `←`, `×`) may appear anywhere on screen — use `-`, `/`, `->`, spaces, or line breaks instead. Keep `กู/มึง` strictly inside spoken/subtitle avatar dialogue (NEVER in `caption` or `first_comment`), and enforce `ALL_Rules_HumanVoice` Rule 7 (zero URLs/affiliate codes anywhere except `linktr.ee` in `bio_text`).
- Before uploading to Drive or handing off for review, run BOTH `bash scripts/check-post-text.sh --mode social <timeline.json> <caption.txt>` AND `bash scripts/hub/org-python.sh tools/video_qc.py --channel black_liquidity --format 9x16 --platform tiktok --video <render.mp4> --timeline <timeline.json> --caption <caption.txt>` — `HUMAN_VOICE_TEXT_GATE` fails closed (`BLOCK`) if `timeline.json` has 0 on-screen strings.
**Why hard:** hollow-pass prevention & public brand credibility — on `VQC-1228 V3`, `*_timeline.json` without `on_screen_texts[]` produced 5/5 false passes while `·` and `→` were visibly rendered on screen in all 5 clips (CEO order `#120`, 2026-12-29).

**Render in windows of ≤ 9 s, not in one pass.** A long render stalls ("no
frame progress for 60000ms") near the same frame on every retry: 353/466 on
the avatar-composite demo (task-4bce29e5); ~400 on EP57 whatever the window
length (task-501f1d89, an 8 GB Mac shared with six Claude sessions, memory
growing during the render); ~390-400 on EP57 seg03 with repeated avatar-matte
seeks, 7 retries (task-99f3d2e8). The cause is not settled. What worked in
both EP57 tasks: windows of ≤ 9 s (270 frames) cut at line boundaries, a
fresh render process for each, the video joined with `-c copy` and
`audio-hq.mp3` muxed once at the end. All 24 EP57 windows rendered first
time. On the Mac, gate each window on `memory_pressure | tail -1` ≥ 25 % free;
`vm_stat` free pages stay low by design and never clear a gate. Driver:
`prototypes/bl57-cut/render_windows.sh` on origin/agent/video_editor-task-501f1d89
(read it, its paths are that task's). A beats.json cut renders each segment
with `tools/bl_compose.py --t0 … --t-max …` and joins them with
`tools/bl_merge.py`, which gates the result.

The seams break, and no single window shows it:
- **Frame-exact windows.** Every boundary on the 1/30 s grid, frames counted
  as `round(dur × 30)`. The renderer rounds a declared duration up to the next
  frame, and a floor on float noise drops one (795 vs 796, task-99f3d2e8); one
  frame per window across EP57's 24 windows drifted the lipsync ~300 ms and
  `verify` failed part B at r=0.807 (task-501f1d89).
- **A window's first frame shows what the full render shows at that time.**
  The first plate starts AT the window start (a 0.2 s lead left 6 empty frames
  at the 104.5 s seam, task-99f3d2e8). Whatever is already on screen is placed
  with `tl.set` at 0: a GSAP tween at a negative position never runs (EP57's
  CHECK block rendered 3.1 s of empty frame), and a replayed entrance blinks
  the brand bug out and back (task-501f1d89).

### 10. Deliver — outside the worktree, before you report
`merge_task` deletes the worktree and `renders/` is gitignored, so an MP4 left
there is gone the moment the task is accepted. On BL51 the worker's render was
lost exactly this way. Before `submit_report`:
```bash
mkdir -p ~/Projects/Agents/output/bl/<episode>
cp renders/<final>.mp4 ~/Projects/Agents/output/bl/<episode>/<episode>-WORKER.mp4
python3 <skill>/scripts/bl_tools.py sheet ~/Projects/Agents/output/bl/<episode>/<episode>-WORKER.mp4 \
  --at 5,20,40,60,80,100,120,135 --out ~/Projects/Agents/output/bl/<episode>/<episode>-WORKER-sheet.jpg
```
Never `git add` anything under `output/`. Name both paths in your report so the
reviewer reads one image and opens one file.

**What a cut costs.** EP57, cut in one worker session: 4 h, 760 turns, $99.79
API-equivalent, and 466M of its 467.7M tokens were cache reads, the context
re-read on every turn (session 5b6517b0; `docs/ops/bl-ab-2026-09-25/REPORT.md`
§Correction). Count a transcript by `message.id` (`tools/token_profile.py`):
Claude Code writes one line per content block, so a raw line sum reads about
double (EP57: 1,418 lines for 760 turns).

## The constants — measured, not chosen

**Motion.** Every reveal is `expo.out`. Fitted against eight standard curves on
the paid editor's cut: a strikethrough at RMSE 0.0078 and a text wipe at 0.0479,
against 0.1104 for the next-best curve. Text arrives by a left-anchored
`clip-path` wipe and reaches full luminance on its first visible frame — it is
never a fade. Rules, strikes and connectors scale from a left or top origin.
Chips and cards stagger at 110-160 ms.

**Theme** (CEO 2026-09-18): black, red, white; the red is always emissive neon.
`--ink #07080A` · `--red #E0202F` · `--neon #FF2D40` · `--yellow #F4DF14`
(measured off the reference) · `--white #F4F6F7`. A flat red line is off-theme;
anything neon carries a glow. Full catalogue: `BL-KIT.md`.

**Rhythm.** The reference cuts hard only about every 6 s but moves a graphic
roughly every second — 91 animation events against 13 cuts across 85 s. Change
comes from graphics building, not from cutting. Do not cut faster to compensate
for having no footage; build a block instead.

**Captions.** A bottom caption and a kinetic block never carry the same line.
The kinetic text *is* the caption. Use the rail only where no block is up.

**Copy must describe what is actually on screen.** If you are cutting a shorter
edit than the full episode, retitle the blocks to match what fits: a header
reading "10 ตัว" over a list that only has room to reveal two is wrong, even
though the script says ten. Call it "2 ตัวแรก" instead.

## Traps, each one a real defect

1. **Lipsync filenames lie.** Step 2 exists for this. A fine scan around the
   nominal offset is not enough — on BL51 part B scored r=0.025 there and had
   to be found by scanning the whole track.
2. **Thai needs more line-height than Latin.** Upper vowels and tone marks sit
   above the Latin ascender and collide with the line above. The template is
   already set to 1.26-1.38; do not tighten it back.
3. **A scroll pitch must be measured, not assumed.** `cards()` reads the
   rendered card's real height. Hard-coding it sliced cards in half.
4. **Translucent surfaces fail over the avatar.** Rows and cards use a dark
   scrim (`rgba(10,11,13,.78)`), not a white wash — the bright shirt shows
   through anything lighter and the copy loses its ground.
5. **A scrolling stack escapes upward** over the brand bug unless its window
   is clipped.
6. **`el()` returns `firstElementChild`.** A multi-root HTML string silently
   drops everything after the first node; wrap it in one `<div>`.
7. **Don't put copy over a busy plate.** Rule text over a bright laptop screen
   was unreadable despite the outline; the rules now run on a clean ground.
8. **An avatar clip whose mouth moves without matching lipsync is unusable.**
   Viewers catch it instantly. That is the episode's own `S##` avatar plates,
   which are generated mid-speech. The catalogue's `AV` rows are different: the
   avatar walking, arms crossed, drawing in the air — mouth closed. Those are
   proper cutaways. Check the sheet; if the mouth is open in any frame, skip it.
9. **A finished sibling composition is not a starting point.** It carries that
   episode's plates, offsets and copy; every one of them is wrong for yours, and
   the ones that look right (a 62.71 s seat, a "10 ตัว" header) are the most
   dangerous because they pass the gates.

10. **The manifest is not the whole B-roll.** Round 3 of BL50 used the 16 scene
   clips it was given and left 83 s of text on black, including one 32 s stretch,
   while the catalogue held clips for exactly those claims. The folder you are
   given is the editor's material; the channel's library is step 5b, every time.

### 6e. Brand names and image credits on screen (CEO rulings 2026-09-23)

**A brand appears on screen in its real spelling, even when the voice reads a
Thai transliteration.** The script spells `วิกิเอฟเอ็กซ์` so the TTS pronounces
it right, but the caption shows `WikiFX`. The captions otherwise still follow
the audio word for word (the BL carve-out in `VIDEO_EDITOR_Protocol_Playbook`); a
brand's spelling is the one exception. Apply
`brand-display.yaml` (spoken form → display form) to every caption and text
block. When a script introduces a brand that has no row yet, add the row
rather than hand-fixing one caption.

**A picture taken from someone else carries a credit in its own top-left
corner**, small: `ขอบคุณภาพจาก <source>` (e.g. `ขอบคุณภาพจาก WikiFX`). The credit sits
on the image plate, not on the frame. That keeps it clear of the brand bug,
which lives top-right (§6a), and it stays attached to the image when the
image zooms. Use the same dark backing as `.bl-legal`, so it reads on a light
image. Screenshots we captured ourselves (`real/`) need no credit. A
publisher's own artwork (a WikiFX review card, a news graphic) always does.

### 6d. Avatar composite — matte the avatar, lower it onto a plate

The reference edit (the CEO's ฿1300 editor cut, `reference/avatar-composite-reference.jpg`,
measured 2026-09-23, task-4bce29e5) doesn't stay full-frame the whole time. It
switches, shot by shot, between two modes:

| mode | when | measured (n, mean ± stdev) |
|---|---|---|
| **full-frame avatar** | pure talking-head beats, no evidence to show | height **88.7%** of the 1920 frame, top at **11.3%**, x-center **52.4%** (n=2) |
| **composited avatar** | a website screenshot, chart, or other evidence has to stay on screen while the avatar keeps talking | height **55.8% ± 3.1** (min 52.9 max 64.0), top at **44.2% ± 3.1** (y≈850px), x-center **≈37%** (left of centre), **always cut off by the frame bottom** — chest-up, never full body (n=10) |

#### How the avatar moves — measured frame by frame (2026-09-23, CEO-directed)

Tracked on every frame of the reference (TikTok `@black_liquidity/video/7612158317695159573`,
85 s) with a multi-scale head matcher (beanie + sunglasses, NCC 0.77-0.91 on every
frame). Strips: `reference/avatar-shrink-motion.jpg` (four switches, every 2nd
frame) and `reference/hook-avatar-drop.jpg`.

**Going INTO composite = an animated shrink, not a cut** (3 of 4 switches):

| switch | plate swaps behind the full avatar | shrink runs | frames | scale | head centre y | head centre x | best easing (RMSE) |
|---|---|---|---|---|---|---|---|
| 9 s | 8.93-9.13 | 9.33 → 10.23 | 27 | 1.04 → 0.69 | 608 → 1056 px | 564 → 349 px | sine.out 0.035 · power1.out 0.040 |
| 19 s | 18.87-18.93 | 19.13 → 19.83 | 21 | 1.11 → 0.68 | 581 → 1040 px | 528 → 318 px | sine.out 0.067 · linear 0.088 |
| 51 s | 50.87-51.13 | 51.27 → 52.17 | 27 | 1.12 → 0.67 | 572 → 1051 px | 493 → 327 px | sine.out 0.032 · power1.out 0.062 |
| 64.5 s | — | hard cut | 0 | 1.07 → 0.68 | 603 → 1085 px | 539 → 321 px | — |

Build it this way:
1. **The plate changes first, behind the still full-size avatar** (a quick
   dissolve, ~0.2 s). The headline or question for that section lands too
   ("ค่า SPREAD สูงเพราะ?" at 9.07 s). The viewer sees that something new is
   behind the presenter.
2. **~0.2 s later the avatar shrinks out of the way.** Tween scale + position
   together over **0.7-0.9 s** with **`sine.out`** (`power1.out` is the close second).
   It ends at **~62% of its full size**, moves down by about a quarter of the
   frame, and moves left to a head centre at x≈30% (≈320-350 px). The first
   frames move fastest: 32-36 px per frame, with a visible motion blur.
3. **Coming back to full frame is a hard cut** (46.2 s: 0 in-between frames).
   The return lands on a new spoken sentence in the red studio plate.
4. A hard cut *into* composite also happens once (64.5 s). It sits where a new
   section starts ("ใครฟังมาถึงตรงนี้", the CTA block). Use the animated shrink
   by default, and a hard cut when the script turns to a new section.

**The hook opening is a third move, a slide rather than a shrink.** From
0.23 → 1.43 s the avatar slides straight down at the same size: scale
1.00 → 1.00, x unchanged, head centre y 839 → 1137 px (+298 px ≈ 15.5% of the
frame). The curve is **`power1.out`** (RMSE 0.056, sine.out 0.072), with a peak of
20 px/frame in the first frames. The space it opens above the head is where the
hook text sits, and the brand logo pops into it at 0.60 s, on the frame the
voice says "XM". It then holds until the hard cut to the first evidence plate
at 1.87 s.

- [SUPERSEDED 2026-09-23] "Composite mode is a **hard cut**, not an animated
  shrink … don't tween scale/position." Beaten by frame-by-frame tracking of
  the reference (3 of 4 entries are 21-27-frame `sine.out` shrinks). The CEO
  also saw it by eye: "การเอาลง เอาลงแบบ smooth ด้วย มี Animation". The
  original n=10 measurement sampled the settled shots, not the transitions.

#### Focus devices on the evidence plate — measured

The plate is never just placed behind the avatar. Every screenshot is worked
so that the viewer's eye lands on one spot at the moment the voice names it:

- **Scroll and zoom the page so the focus row sits in the free band above the
  head**, at **25-40% of the frame height**. Across the clip the yellow focus marks
  centre at y 25-33% and x 45-60%. The centre of the space the avatar left
  open, not the centre of the whole frame. The XM page (2.0-4.4 s) is panned
  and pushed in continuously, not held (zoom amount read by eye, not measured).
- **Spotlight circle.** The page dims to grey except a bright circle around
  the one value being talked about ("สเปรดต่ำสุด GOLD 3", 4.40-5.15 s, circle
  centre ≈ x 25% / y 28%, radius ≈ 20% of the width), with the recorded mouse
  cursor resting on the number. See `reference/focus-spotlight-circle.jpg`.
- **Yellow highlighter, left → right, on the spoken word.** Table rows get a
  yellow bar that sweeps left to right in ~0.9 s (the centroid runs x 40% → 55-60%).
  Measured onset against the word: SPREAD 9.07 vs spoken 9.22 · REBATE chip
  34.47 vs 34.40 · Exness row 57.20 vs 57.18 · logo pop 0.60 vs 0.60. **Land the
  highlight on the word, ±0.15 s, never late.** The only yellow is the kit's
  `--yellow` #F4DF14.
- [SUPERSEDED 2026-09-25] "In composite mode the spoken caption is a small
  dark chip just above the head (≈37-40% of the height), directly under the
  focus spot. In full-frame mode it sits at chest height. The chip reads as a
  label on the evidence, not as a subtitle." Beaten by the CEO rejecting the
  episode built on this rule: "sub title style ที่ขึ้น มันไม่ใช่แบบเดียวกับที่
  EP ก่อนหน้าทำไว้ … Skill issue แน่นอน" — EP57's per-mode chip produced three
  different caption looks in one episode (a 38px chip whose height changed
  per line and collided with the page text and the brand bug, a flat
  full-width strip, and plain outlined text with no backing on plain avatar
  lines). There is now exactly ONE caption look in every mode — see §6f and
  the `caption(at, out, text)` generator in `template/index.html`.

**Why the switch happens (script → mode), from the transcript:** the avatar
is full frame for **verdict and emotion** lines ("ผมบอกความจริงที่ไม่มีใครบอกมึง",
"มึงเป็นคนกด มึงเป็นคนเสี่ยง แต่คนอื่นกินเงินมึงเงียบ", the closing "เงินทุกล็อต…
ควรเป็นของมึง"). Those blocks run 4-5 s each and total ~24 s of 85 (28%), all on
the same red studio plate. It is composited for every line that names
something that can be **shown**: a website, a number, a table row, a wallet
balance, a tier ladder (~61 s, 72%). The rhythm is show (composite) → verdict
(full frame) → show again. Tag each script line as show or verdict before
cutting, and the modes follow from the tags.

**Where the text goes:** always above the avatar's head (above y≈850px on the
1920 canvas), never overlapping it — the composite exists precisely to free
that space.

**HARD — the avatar must never cover the evidence element on a real-footage
plate.** A score, an amount, a licence line — whatever `real/REAL_MANIFEST.json`
says that still proves — has to stay fully visible once the avatar is
composited on top of it. On the first cut of this demo the avatar's head sat
directly on the "1" of a WikiFX **1.69/10** score, the single most important
number in the shot; the CTO caught it by reading 6 frames and rejected the cut
on sight (task-4bce29e5, 2026-09-23 17:40 review). Why hard: the composite's
whole purpose is to keep evidence AND the avatar both on screen — if it hides
the evidence instead, the composite is actively worse than just cutting to the
still full-frame with no avatar. **Fix by moving the plate, not the avatar** —
the evidence box and the avatar's box are usually each wider than half the
frame, so sliding the avatar left/right rarely clears a wide box; shifting the
still vertically (crop/pad it so the evidence sits above y≈800, with margin
above the avatar's y≈845 top) does. Check it by eye before it ever reaches a
render — read the still against the avatar's fixed box (bottom-anchored,
56% of the 1920 height, ≈24-37% of the width from the left edge) — there is no
automated check for this yet; `bl_tools.py safezone` only knows about kinetic
text blocks, not arbitrary evidence coordinates inside a still. Verified clear
in `reference/avatar-composite-evidence-clear.jpg` (v2, 2026-09-23): shifting
the WikiFX still up 380px moved the score box to y 395-770, well above the
avatar's y=845 top.

**The fix itself can re-create the same bug one level up.** After shifting the
still, a kinetic caption placed at top=560 (in the space the shift freed)
landed squarely on the now-relocated score box — same defect, moved, not
fixed. There is no scrap of the frame that is simultaneously clear of a wide
evidence box (usually the top half) AND the avatar (the bottom 56%) AND still
has room for two lines of caption text; on this still there wasn't one, so the
right call was to drop the caption on that segment entirely rather than force
one in. Check any new text block you add against the evidence box too, not
just against the avatar.

**Plate darkening — measured, not assumed, and it's NOT uniform:**

| plate type | measured mean luminance (0-255) | treatment |
|---|---|---|
| real-footage screenshot (bright/white UI) | **227-237** — essentially undarkened | **none.** Rule 5a already says real footage outranks B-roll and must stay legible; darkening it would fight that rule. |
| B-roll / chart / graphic plate | **17-42** | naturally dark source material in the reference, not necessarily graded darker on top — use `.plate-darkened` (brightness 0.4, slight blur) only on this kind of plate |

Do not apply one rule to both. Two of the ten composite frames measured were
real-footage screenshots at 227+ luminance; treating them like the dark ones
would directly violate rule 5a.

**The matte edge:** feathered, not hard — a thin (~8px) ring right at the
cutout boundary measured **~15-20% darker** than the plate immediately behind
it in every sample (ratio 0.48-1.01, mostly 0.83-0.92), consistent with a soft
contact-shadow/feather blend, not a razor cutout and not a bright glow.

#### The matte command

```bash
# needs torch - this ONE bl_tools.py command isn't numpy+Pillow-only
/Users/gob/.claude/skills/CMO_Procedure_ReelEditor_TH/.venv/bin/python3 <skill>/scripts/bl_tools.py matte \
  lipsync_part_a.mp4 --out media/matte/lip_a-matte.webm --preview check.jpg
```

Picked **RVM (Robust Video Matting, mobilenetv3, MPS)** over rembg(u2net) and
an attempted mediapipe selfie-segmenter, compared 2026-09-23 on EP55's real
`lipsync_part_a/b/c.mp4` (beanie, sunglasses, moving hands, dark/red-lit
background — the hard case):

| | edge quality | speed |
|---|---|---|
| **RVM mobilenetv3** | clean on every scene incl. the red-lit set; ~1% of frame pixels soft/fractional | 481.8s for 350 frames (25fps, 14s clip) — 1.4s/frame steady state |
| rembg (u2net) | **leaked badly on the red-lit set specifically** — 15-17× more soft-alpha pixels than RVM on the exact same frames (300k+ vs 17-20k out of 2.07M), a visible diagonal semi-transparent tear across the jacket. Fine on the darker b/c scenes. | slower too (1.1s/frame vs RVM's ~0.65s in a shorter test) |
| mediapipe selfie-segmenter | not evaluated — the bundled Tasks API in this mediapipe version (1.0.1) threw on `ImageSegmenterOptions`/`segment()` before producing a mask, and RVM already won decisively | — |

Model: `rvm_mobilenetv3.pth`, **14.5 MB**, lives at
`~/.cache/torch/hub/checkpoints/` (the default torch.hub cache — no
`TORCH_HOME` override needed). No paid API was needed or evaluated.

#### Traps hit building this — all measured, not guessed

- **A WebM with `-pix_fmt yuva420p` written to `ffmpeg`'s DEFAULT decoder on
  read comes back fully opaque (alpha≡255).** `ffmpeg -i x.webm -pix_fmt rgba`
  silently drops the alpha side-stream. Force it: `ffmpeg -c:v libvpx-vp9 -i
  x.webm ...`. `bl_tools.py matte`'s own output is correct — this only bites
  anyone reading it back with a bare `ffmpeg -i`.
- **Without `-disposition:v default` on the muxer, a real `<video>` element
  never leaves `readyState 0`.** No error, no console warning — it just spins
  forever. `bl_tools.py matte` now sets this flag itself; if you ever hand-roll
  the ffmpeg command, don't skip it.
- **This skill's own sandboxed Chrome (claude-in-chrome) cannot play ANY WebM
  at all** — confirmed against a known-good public test file, not just the
  matte output. Don't debug alpha-webm problems by loading them in that
  browser; it will look broken even when the file is fine. The REAL check is
  `hyperframes render` (its own headless Chrome), which played this skill's
  matte output correctly end to end — verified live 2026-09-23 building
  `DEMO-avatar-composite.mp4`.
- **A full-frame real-footage plate breaks the standing legal label's and
  brand-bug date's contrast, and a text-shadow does NOT fix it.** Both were
  tuned for the kit's normal dark/red backgrounds; a bright white real-footage
  plate under them (new since rule 5a) drops `.bl-legal` to 1.1:1 against the
  WCAG-required 3:1. First attempt — give `.bl-legal` the kit's own `--outline`
  4-way stroke, same as `.bug .dt2` already had — **measured to still fail**,
  same 1.6-2.1:1 numbers, because `hyperframes check`'s contrast pass reads the
  text's own `color` against the background and does not credit a shadow.
   What actually works, verified (`check` went from 9 errors to 9/9 pass): a
  real opaque backing, `background: rgba(7,8,10,.72)` behind `.bl-legal` — the
  same technique `.bl-card`/`.bl-row` already use. `[SUPERSEDED 2026-12-13 for .bug .dt2 only — CEO EP69 ruling "Logo ไม่ต้องมี กรอบนะ เป็น แบบโปรงใส": .bl-legal keeps its opaque backing, while .bug .logo and .bug .dt2 MUST remain 100% frameless/transparent using contour drop-shadow/text-shadow via frameless_transparent_bug_css() in tools/bl_evidence_v5.py; see §5a.3.]` Both `.bl-legal` and
  (formerly) `.bug .dt2` carried it, and §6f's caption band is the same backing. Any
  other text over a real page needs its own, or a still placed so the text
  lands on empty page space: on EP55 a top/bottom vignette passed `npm run
  check` while the captions sat on the page's own tab row, paragraph and
  heading, text over text (task-52c669bb).

Sound effects are deliberately out of scope until the channel has a licensed,
human-annotated library. An AI placing SFX blind is what made earlier attempts
sound wrong.

### 6f. One caption style, every mode (CEO ruling 2026-09-25)

**The template's `caption(at, out, text)` generator is the only way any
episode writes a spoken-line caption, full stop.** It takes no mode/kind
argument and produces exactly one look every time — EP55's approved band
(`.cap`: `rgba(5,6,8,.90)` background, `padding: 20px 30px`, `border-radius:
18px`, `48px`/weight 600 text, max two lines, sitting in the standing
`.caplayer` at `top: 1300px`, the same safe-box width every other overlay
uses). Call it for a full-frame avatar line, a composited line, and a line
over a real-footage screenshot alike — the caption never changes shape
because of what's behind it.

This replaces the §6d rule above (now [SUPERSEDED]) and the per-episode
`addCap(t0, t1, text, kind, y)` pattern some episodes hand-rolled (EP57's
`kind` took `"chip-ff"` / `"chip-comp"` / `"rail"`, each its own inline style
— that is precisely the bug). **Do not reintroduce a kind/mode parameter or
an inline `style=` override on a `.cap` element** — if a caption needs to
move because it collides with something, move the *evidence plate* instead
(§6d's own fix for the score-box collision is the pattern: shift the still,
never restyle the caption). `tools/bl_checker.py`'s one-caption-style gate
(`--composition <index.html>`) fails a render that violates this — it reads
every `addCap()`/`caption()` call in the composed script and counts distinct
style signatures; more than one is a hard fail, same as an empty frame.

Reference frame: `reference/caption-ep55.jpg` — a full-res still rendered
from the template with a sample Thai caption over a white real-footage
screenshot (EP55's own final render is on Drive and not reachable from a
worker session, so this is the template's `caption()` output on a
representative background, not a frame pulled from the delivered EP55 file).

#### 6f-1. COMP only: the caption pill sits above the avatar's head (2026-10-04, task-f35f2935 / 32991e09)

`[SUPERSEDED 2026-10-04]` "…sitting in the standing `.caplayer` at `top: 1300px`" for every mode. On a COMP beat that
puts the pill (y 1218-1382) on the composited avatar's face: `text_over_face` with real boxes failed arm B 14/14 and
arm A 17/40 beats (task-cc55e620, task-3cf9c2f8), and under the chin there is no room (chin ~1416-1461 against the
legal pill at 1430). The artefact is the failing gate, so the old line cannot hold.

- **The look is unchanged** (still one style signature, still no inline override). Only the vertical position moves:
  `caption(at, out, text, cy)` takes the pill's CENTRE y as an optional 4th argument. A COMP beat carries it as
  `extra.cap_cy`; FF, EVID and KIN stay at 1300 (`bl_compose` refuses `cap_cy` on any other mode).
- **cy = head top - 24 - 82** (a 2-line pill is 164 px tall, so its bottom is cy+82). EP58: lip_a 797, lip_b 862,
  lip_c 893 (`COMP_TAKES` in `tools/bl_checker.py`).
- **`COMP_TAKES` is EP58's numbers.** Another episode's takes sit differently: measure each take with
  `python3 tools/bl_face_box.py` (a 30 fps scan of the frames the cut can show; a 0.5 s sample read 111 where frame 0
  is 104, enough for the pill to touch the hat), add the take to `COMP_TAKES`, then use its cy.
- **Evidence region.** A COMP still lands BELOW the brand bug (y 460.8; 560 under an arm-A headline plate) and ABOVE
  the pill (pill centre - 82 - 12 - 10). COMP `shift` lifts still and spotlight together (placed y = box y - shift).
  `check_comp_evidence_landing` fails a beat that lands outside it.
- **The gate:** `python3 tools/bl_checker.py --video <final> --beats <beats.json> --per-take-face-boxes
  --composition <index.html>` judges `text_over_face` per take (COMP head+neck+shoulder box at the template's 56 %,
  FF at 1:1). Without `--per-take-face-boxes` or `--face-box` the gate is skipped silently.
- The empty-frame mask does NOT read the caption band (it uses the static legal band .66-.74 H and the bug zone), so
  moving the pill cannot change an empty-frame result.
- Known cosmetic leftovers of the v3 cut (accepted, not defects of this rule): a 230-265 px dark band at the top where
  a still is landed below the bug; shift 990 / 570 exposes the dark brand background right of the avatar.

### 6g. Plates hold until the next plate

**A plate's end is the next plate's start.** Nothing on screen — a video
clip, a still, a kinetic block, the avatar composite — may end at its own
spoken line's `t1`; it holds until whatever comes next actually begins.
Promoted from the 2026-09-24 field note below: EP57's first render went
empty (only the dark kit background, the bug and the legal label — no
plate, no avatar, no text) for 0.25-1.0 s at almost every line boundary, 35
stretches totalling 16.8 s (11% of the episode), because every plate/block
stopped exactly at the end of its own line and the TTS pause before the next
line was left uncovered. The reference edit the CEO paid for never goes
empty — a shot is always still or already changing to the next one.

Build every composition's timing this way: compute each entry's *effective*
end as `min(next entry's t0, total duration)`, not its own line's `t1`, and
drive every `data-duration` / block `out` argument from that extended value.
`prototypes/bl57-cut/build_cut.py`'s `EXT_END` map (origin/agent/video_editor
-task-501f1d89, read-only reference, do not copy its caption code) is a
worked example of this exact computation. `tools/bl_checker.py`'s empty-frame
gate (§9) now checks for this mechanically at 30fps, including a
single-frame dip — it is not a substitute for building the timing right in
the first place, but it will catch it if you don't.

### 6h. 3-Zone Non-Linear Modular Skill Palette (V8.3 — CEO rulings 2026-11-27, Q-20261128-1838-47ed, Q-20261129-0436-1a3d & 2026-12-13)

To prevent episodes from looking cookie-cutter (`1 -> 2 -> 3 -> 4`), divide every cut into **3 extensible zones** and pick Zone-2 visual modules **non-linearly per spoken sentence** (`references/modular-3zone-palette.md`, generator & validator: `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_modular_palette.py`):

1. **Zone 1 · Hook Cover (`0–10s`, `@stockrichter` 1:1 Big-Type + Full-Bleed Upper-Half BG — CEO `Q-20261129-0436-1a3d`)**:
   - **Full-Bleed Upper-Half Hero BG (`y = 0..840px`)**: Fill the frame right to `y = 0px` edge-to-edge (zero top black void) and place the **real object, trader/public figure, courtroom evidence, or product** strictly in the **upper half (`y = 80..835px`)** with `y = 858..1920px` graded smoothly into `#020203` (`grade_upper_half_cover_bg()`) so text never covers the hero subject.
   - **Both Approved `@stockrichter` 1:1 Big-Type Sub-Patterns (`y = 858..1445px`, `cx = 492px`, locked 100% visible at `t = 0.00s` Frame 0, `9–14` base chars/line, `Kanit 600` SemiBold with ZERO `-webkit-text-stroke`, sharp `0px`-radius `#D6292D` crimson top bar `h=71px` + `598×14px` rule + bottom curiosity box `h=99px`)**:
     * **Sub-Pattern `1A` (`White + Warm Gold #EFBE3D`)**: `104–116px` `#FFFFFF` Line 1 + `102–108px` `#EFBE3D` Line 2 (`stockrichter_hook_cover_js(..., variant="1A")`).
     * **Sub-Pattern `1B` (`Pure-White Giant Scale`)**: `88–96px` `#FFFFFF` Line 1 + `120–126px` `#FFFFFF` Line 2 (`stockrichter_hook_cover_js(..., variant="1B")`).
   - Smash-cut cleanly around `~2.0–6.5s` into moving proof (see `§5a.1 Module M11` when `#content` supplies real footage).
2. **Zone 2 · Non-Linear Middle Body (12 Modules — never repeat back-to-back, use >= 5 distinct modules per episode)**:
   - `M1_real_news_footage` — Real `@CNBC` / `@Bloomberg` / floor broadcast footage (`2-shot` pace).
   - `M2_web_smart_zoom` — Real web capture (`justice.gov`, `cftc.gov`, `sec.gov`, `wikifx`, `nist.gov`, `github.com`) `1:1` establish -> `cubic_in_out` Smart-Zoom + live highlighter sweep (`x=68..904, y=560..1214`).
   - `M3_real_mt5_chart` — Real moving MT4/MT5 mobile screen centered inside a **2x-supersampled Titanium iPhone 16 Pro Mockup** (`cx=540, x=282..798, y=404..1184`, Dynamic Island, `02:14` status bar, Home Indicator, soft 3D shadow — **never** a plain red rectangle border; CEO ruling `Q-20261128-1838-eb00`).
   - `M4_tangible_scale_grid` — Plain-Thai 1-sentence jargon translation + bespoke SVG physical scale comparison grid (e.g. `8` armored gold trucks).
   - `M5_bl_narrator_ring` — See `§5a.2 Module M5 · Closing narrator ring` and `§6i`: fit the whole head with clear headroom/side room (`~480px` diameter on open narrator-only beats, `~350px` above checklists/CTA, or `460×505px` rounded head frame per `§6i`).
   - `M6_bl_action_montage` — Full-body or over-the-shoulder BL character non-speaking cutaways (`hands-off-mouse`, courtroom gavel/handcuffs).
   - `M7_vs_split_battle` *(Approved `Q-20261128-1838-47ed`)* — `vs_split_battle_js()`: side-by-side `รายย่อย 95%` (crimson left) vs `สถาบัน 5%` (emerald right) + glowing gold `VS` orb.
   - `M8_margin_call_alert` *(Approved `Q-20261128-1838-47ed`)* — `margin_call_alert_js()`: dark-glass iOS `MARGIN CALL WARNING` + `SYSTEM LIQUIDATION · STOP OUT` push alerts with GSAP haptic shake over blurred 02:00 AM chart.
   - `M9_xray_candle_anatomy` *(Approved `Q-20261128-1838-47ed`)* — `xray_candle_anatomy_js()`: single candlestick SVG dissected into 3 institutional trap zones (`ไส้บนลากหลอก`, `เนื้อเทียนทุบขังดอย`, `ไส้ล่างกวาด Stop Loss`).
   - `M10_rumor_truth_flip` *(Approved `Q-20261206-1521-eb55`, EP65)* — breaking-rumour vs truth-flip timeline: SVG price line runs the drop (e.g. -20%) and the rebound, synced to 3 stacked step cards (rumour → correction → after), `cx=540`, card padding 34×36px. Use when a story turns on a claim that was later withdrawn.
   - `M11_content_source_hook` *(EP67–EP69, 2026-12-13)* — `#content` source hook & primary-source evidence target (`40–50%` of runtime on news/public-figure episodes, sharp edge-to-edge 9:16 crops with punch-ins and moving highlights; full spec in `§5a.1`).
   - `M12_hybrid_evidence_motion` *(Approved 2026-12-13, EP69 V5)* — Hybrid `9:16` full-screen phone-zoomed primary documents/code (`0` reflection bars + `Range.getClientRects()` per-line `0px` DOM highlights) interleaved with real moving `16:9` hardware/subject videos (mirrored slight-blur reflection **only** on `16:9`), frameless transparent logo, `0` repeated footage, and varied human camera grammar (`tools/bl_evidence_v5.py`; full spec in `§5a.3`).
   - Module catalogue & self-tests: `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_modular_palette.py` and `tools/bl_evidence_v5.py`.
3. **Zone 3 · Ending + CTA (`Last 7–10s`)**: Pair closing narrator ring (`§5a.2`) + takeaway rules with `CMO_Procedure_TikTok_CTAMotion` (`Z3_save_follow`, `Z3_rebate_keyword`, or `Z3_shop_basket`).
4. **Proactive Short-Demo Evolution**: Whenever a new visual module could fill a gap in Zone 1, 2, or 3, render a `15–25s` demo clip and raise a `/run` Question Card to confirm adding it to `bl_modular_palette.py`.

### 6i. Frame geometry — padding, centred highlights, the BL head frame, the cover (HARD, CEO 2026-12-06, Q-20261206-1451-1942 → samples approved Q-20261206-1521-eb55)
CEO on EP65 v1: "กรอบมันชิดกับภาพและตัวอักษรเกินไป" · "การตีกรอบ highlight แก้กี่รอบก็เป็นแบบเดิม ... ไม่ Center ไม่มีช่องว่าง" · "BL character กรอบหน้าเต็มวงกลมเกินไป มันควรจะเป็นส่วนหัวทั้งหมด และมีช่องว่างให้หัวขยับได้" · "ปกคลิป ... ควรเป็นรูปบุคคล". Approved samples: Drive EP65 Finals `sample_2_card_padding.jpg`, `sample_3_highlight_exact.jpg` (+ `_3x_proof`), `sample_4_character_framing.mp4`, `sample_1a_cover_hooded.jpg`.
1. **Padding.** An image frame keeps a 36px inner matte on every side; a text card keeps 28px top/bottom and 36px left/right. Nothing touches a frame edge.
2. **Highlight boxes are measured, never eyeballed.** Box = the glyph bounding box measured on the rendered 1080×1920 frame, grown by the SAME padding on all 4 sides (12px at body size); the stroke is drawn outside that padding, never over a glyph. Centre error must be 0px in x and y. The report states, per box: glyph bbox, inner box, the 4 paddings, dx/dy. A box with unequal padding or dx/dy ≠ 0 fails the gate.
3. **BL head frame / narrator ring.** Fit the whole head + cap + shoulders with generous headroom and side clearance so the head can move without touching the frame (never a tight face-cropped circle; see `§5a.2` for `480px` vs `350px` circular mattes on EP67–EP69, or `460×505px` rounded rectangle at `cx=540`).
4. **Cover.** When the story is about a person, the cover's hero is a person, not a chart or a graphic. If the person has no known face (e.g. Satoshi), use a faceless figure (hooded silhouette); never invent a face.
5. **Every EP adds 1 new module** (`CMO_Workflow_BlackLiquidity` §Fix by sample first): shown as a short sample, approved on a card, then added to the palette list above.

## Field notes
- 2026-09-23 [MISSING] §5a — CEO ruling: real footage (broker logo, real site, real WikiFX page with real numbers, partly censored) outranks B-roll; the runner is task-67f82679 (tools/bl_realfootage.py). Written into the rule body directly because it is a CEO ruling, not an n=1 sighting · evidence: CEO message 2026-09-23 "Realfootage สำคัญกว่า B-Roll", commit 6f4a7658 · status: promoted
- 2026-09-23 [MISSING] §5a — real footage is usually a LIGHT web page, and the kit's captions were tuned for dark AI plates. On EP55 a standing top/bottom vignette passed `npm run check` contrast, but captions still sat on the page's own text: a tab row, an article paragraph, a heading. Unreadable text-over-text; the same defect the CEO rejected a clip for that day. On a real-page plate put the caption on a solid, near-opaque band, or place the still so the caption lands on empty page space · evidence: task-52c669bb frames t=34.5/52.5/57.5/63 s → §6d traps (bright plate), §6f · status: promoted
- 2026-09-23 [WRONG] §5a/§6d — confirms the pending note above on a second, independent task, and extends it two ways. First: it isn't only kinetic captions that lose contrast over a bright real-footage plate — the STANDING legal label and brand-bug date do too (`.bl-legal` measured 1.1:1, need 3:1). Second, and the real trap: a text-shadow does NOT fix this, not even the kit's own `--outline` 4-way stroke — tried it, `hyperframes check` still failed at the same 1.6-2.1:1 numbers, because the checker reads the text's flat `color` against the background and gives a shadow no credit. Only an actual opaque `background` band (same trick `.bl-card`/`.bl-row` already use) passed — verified 9 errors → 9/9 · evidence: task-4bce29e5, `hyperframes check` on a white-plate fixture, before (9 errors incl. `.bl-legal`/`.bug .dt2` at t=0.833-2.833s) and after (9/9 pass) · status: promoted
- 2026-09-23 [MISSING] §6d — n=1, flag for confirmation: `bl_tools.py matte` on RVM mobilenetv3+MPS runs at ~1.4s/frame steady state (~8 min for a 14s/25fps lipsync part), so mattes all 3 parts of one episode before render eats 25-40 min. Budget for it; don't start it as the last step before a deadline · evidence: task-4bce29e5, full `lipsync_part_a_0s-14s.mp4` matte run, 481.8s/350 frames; 2026-09-28: the 2026-09-25 voice-fix note measured 2.4 fps on the same matte code (unchanged since 74dd4159), ~3x faster, so the budget is unsettled · status: pending
- 2026-09-23 [MISSING] §6d — CTO caught the avatar covering a WikiFX 1.69/10 score on the first cut of the demo by reading 6 frames; the HARD evidence-overlap rule above and `reference/avatar-composite-evidence-clear.jpg` came from fixing it. Fixing it by shifting the still up then re-introduced the exact same bug one level up — a kinetic caption placed in the newly-freed space landed on the relocated score box · evidence: task-4bce29e5, CTO-FEEDBACK.md 17:40 review; fix verified `hyperframes check` 10/10 contrast, DEMO-avatar-composite-v2.mp4 (Drive, EP55 folder) read at 9 timestamps full-res · status: promoted
- 2026-09-23 [COSTLY] no owner — `hyperframes render` stalled twice at the identical frame (353/466) with the exact same composition, both times with the Mac down to ~110-150 MB free RAM (`top -l 1`, PhysMem). Not a composition bug — a clean retry on the third attempt, unchanged, completed in 5m29s (vs ~2m30s when memory is free). If a render stalls ("no frame progress for 60000ms"), check system memory before touching the composition · evidence: task-4bce29e5, render_v2.log timestamps 17:47-17:57, renderJobIds be0a6e61/ca6082c3 → §9 render in windows (merged with 2026-09-24 §9 render, 2026-09-26 §render) · status: promoted
- 2026-09-23 [WRONG] §6d — "composite mode is a hard cut, don't tween scale/position" was false. Frame-by-frame head tracking of the reference shows 3 of 4 entries into composite are 21-27-frame sine.out shrinks after the plate swaps behind the full avatar; only exits (and one section-change entry) are hard cuts. Rule flipped to the measured motion; the old line is kept [SUPERSEDED] in §6d · evidence: CEO ruling 2026-09-23 ("เอาลงแบบ smooth ด้วย มี Animation") + reference/avatar-shrink-motion.jpg, commit 1eb280fa · status: promoted
- 2026-09-23 [MISSING] §6e — no rule for a brand's on-screen spelling (captions showed the TTS transliteration) or for crediting a third-party image; both set by the CEO for EP57 (WikiFX XXLMARKETS review card) · evidence: CEO ruling 2026-09-23 · status: promoted
- 2026-09-24 [MISSING] §9 verify — no gate catches EMPTY frames between shots. EP57's first render went bare (only the dark plate, bug and legal label) for 0.25-1.0 s at almost every line boundary: 35 stretches, 16.8 s = 11 % of the episode, because plates ended with their line and the TTS pauses between lines were left uncovered. The reference never goes through empty. Hold each plate until the next begins. Check it mechanically: fps=4 gray frames, mask the bug (y 12-24 %, x > 55 %) and the legal band (y 66-74 %), flag std < 12; the target is 0 stretches after 0.25 s. It belongs in `bl_tools.py verify` as a gate · evidence: task-501f1d89 render #4, the CTO's detector, frames 31 s / 80 s; §6g rule text; gate moved from `bl_tools.py verify` into `tools/bl_checker.py`'s `detect_empty_frames`, task-1678d38e · status: promoted
- 2026-09-24 [MISSING] §9 render — on this 8 GB Mac, with several Claude sessions live, a HyperFrames render of EP57 died at ~frame 400 five times, whatever the window length and even when it started at 38 % memory_pressure: memory grows during a render. The editor's `vm_stat` free ≥ 500 MB gate never clears (macOS keeps free pages low). Gate on `memory_pressure` ≥ 25 %, render windows of ≤ 9 s cut at line boundaries with a fresh process each, concat with -c copy, and mux the audio once at the end · evidence: task-501f1d89 renders #1-#5, prototypes/bl57-cut/RUNLOG.md + render_windows.sh on origin/agent/video_editor-task-501f1d89 → §9 render in windows · status: promoted
- 2026-09-25 [MISSING] §budget — the EP57 cut worker (task-501f1d89, Sonnet 5) ran 1,418 turns while its context grew 316k → 844k tokens/turn (max 913k); 873M cache-read tokens = $175 of a ≈$189 API-equivalent bill, machine time is cents (render 15 min on the Mac, ≈€0.05 on hourly Hetzner). Split a cut into plan → render → verify tasks or compact near 200k; never trust cost-guardian's per-session $ (ignores cache reads, 5.6× under) · evidence: transcript 5b6517b0, mooniex:research/2026-09-25-cost-per-bl-episode-cut-ep57.md — superseded: a raw line sum; deduplicated it is 760 turns / $99.79 (the 2026-09-25 [WRONG] §budget note below), and the split/compact advice is n=1 · status: superseded
- 2026-09-25 [MISSING] §gate/§render — why EP57 took 4 h (measured): first cut submitted at 1 h 46; the other 2 h 14 were rework. Chain: the Mac (8 GB, six Claude sessions) killed the headless browser near frame ~400 → 13 full-render launches, ~5 deaths → the render was re-engineered mid-task into 24 windows (12 launches) → two new bugs (per-window frame rounding = 300 ms lipsync drift; GSAP negative-position tween = 3.1 s empty window). The review defects (35 empty stretches = 11 % of the episode; clipped credit) had no pre-submit detector — the CTO wrote one at review time. 122 poll-only turns (ReadNotifications/Monitor) at ~740k context = 90M cache-read tokens ≈ $18 spent waiting. Thinking was not the cost: median 243 output tokens/turn. Fix candidates: render on a box with free RAM (Contabo/Hetzner), a `bl_gate` detector required before submit_report, one synchronous render call instead of polling, split plan → render → verify into fresh tasks · evidence: transcript 5b6517b0 (task-501f1d89), worktree CTO-FEEDBACK.md, mooniex:research/2026-09-25-cost-per-bl-episode-cut-ep57.md → §9 (windows, seams, the checker before submit); its token/$ figures are raw line sums and its other fix candidates (another box, one synchronous render, plan → render → verify) n=1, not folded · status: promoted
- 2026-09-25 [WRONG] §budget — the note above quotes 1,418 turns / 873M cache read; that is a raw line sum. Claude Code writes each assistant message.id on ~2 lines; deduped the EP57 cut worker is **760 turns, 467.7M tokens (466M cache read), $99.79**, not $189. Count with `jev_edit_lib.sum_transcript_usage` · evidence: session 5b6517b0 (1,418 lines / 760 ids) → §10 What a cut costs · status: promoted
- 2026-09-25 [WRONG] §budget — the A/B/C numbers first reported (arm A $7.54/161 turns, B $3.59/83, C $1.10/10) came from `tools/bl_scripter.py::usage_from_transcript`, which summed raw transcript lines; deduplicated by message.id they are A $3.73/82, B $1.66/46 (Scripter $0.26/3 + Editor $1.40/43), C $0.26/3 — ranking unchanged, checker verdicts unchanged. Tool fixed (dedup; returns `lines` beside `turns`), docs corrected · evidence: docs/ops/bl-ab-2026-09-25/REPORT.md §Correction; transcripts task-9ba58d91 / task-4ccc2495 (Contabo), 440ba051 (Mac), every repeat byte-identical → §10 What a cut costs (merged: the count-by-message.id method; the A/B figures stay in REPORT.md) · status: promoted
- 2026-09-25 [MISSING] §gate — the 4 fps std<12 empty-frame check misses a ONE-frame black flash: BL-EP57-final.mp4 has an empty dark frame at 76.37 s between two identical WikiFX plates (whole-frame mean 13 vs 147 either side). Also check per-frame mean drop at 30 fps; and the final still shows 7 empty 0.25-0.75 s moments (0:00, 0:31, 0:55, 1:02, 1:45, 1:48, 2:00) the worker had called "fade frames" · evidence: task-501f1d89 final 03:49 +07 09-24; `tools/bl_checker.py::detect_empty_frames` now samples at 30fps with a whole-frame-mean single-frame-dip check on top of std<12, task-1678d38e · status: promoted
- 2026-09-25 [WRONG] §6d composite caption — "in composite mode the spoken caption is a small dark chip just above the head (≈37-40 % of the height)" came from the ฿1300 reference, not from this channel. EP57's worker followed it: 38 px chips whose height changes every line, up where they collide with the page text and the BLACK bug (t=13 s, 78 s), while full-frame lines got plain outlined text with no chip, and screenshot lines got a flat full-width strip: three caption looks in one episode. CEO 2026-09-25: "sub title style ที่ขึ้น มันไม่ใช่แบบเดียวกับที่ EP ก่อนหน้าทำไว้ … Skill issue แน่นอน" · evidence: BL-EP57-final.mp4 t=4.2/13/78 s vs EP55-NoLicense-FINAL-v2.mp4 t=12 s; rule change proposed to the CEO; §6d marked [SUPERSEDED], §6f written, task-1678d38e · status: promoted
- 2026-09-25 [MISSING] template — the caption the CEO approved on EP55 (`.cap.band`: rgba(5,6,8,.90), padding 20px 30px, radius 18px, 48 px/600, two lines, fixed at chest height top 1300 px, safe-box width) was a CTO-review fix written only into `prototypes/bl55-cut/index.html:291`. It never went back into `template/index.html`, whose `.cap` (line 306) is plain outlined text, so the next worker started without it and re-invented a backing per line kind · evidence: the two files; `.cap` in `template/index.html` now IS the EP55 band, plus a `caption()` generator so no worker has to hand-roll one again, task-1678d38e · status: promoted
- 2026-09-25 [COSTLY] CTO review — the 09-24 review note about a watermark left uncovered at 98 s was read as a rule for EVERY screenshot caption: the worker made the whole "rail" kind full-bleed (`left:0;right:0`), which is the flat strip the CEO saw. A review fix must say its scope (this one line) · evidence: task-501f1d89 index.html addCap() comment "CTO review 2026-09-24" · status: pending
- 2026-09-25 [MISSING] §voice fix — how to fix one word's pronunciation without re-cutting: re-TTS only the lines that carry it (voice spelling only, e.g. โบร๊ก; captions keep the display spelling โบรก), trim silence, atempo 1.15 (the pipeline's own speed-up, videogen.js) then atempo the residual so each line lands exactly on its old [t0,t1] (EP57 residuals 0.91-1.10), match the old line's RMS, 8 ms edge fades, splice → the master stays 153.00 s and no timing moves. Re-lipsync only the parts whose lines show the avatar's mouth (EP57: A 0-14.97 and C 137.16-152.56; B-roll/KIN lines need nothing), cut the audio at the parts' true_s from offsets.json, normalise to 30 fps h264 no audio, re-matte (bl_tools.py matte, 2.4 fps on MPS, ~2.5 min per 15 s part). Cost ≈ $0.38 (TTS ~$0.02 + Sync Labs 30.4 s ~$0.36, ledger prices) · evidence: EP57 v2, Work/task-501f1d89/in/ep57-v2/, Drive Audio 18uRNZOkn3jJyi0ljaORlyPHmN-1VfI-3 · status: pending
- 2026-09-26 [MISSING] §render — a HyperFrames range render with repeated avatar-matte seeks stalls deterministically around frame 390–400 (EP57 seg03, 7 retries, same frame each time); the fix that worked is ≤9 s windows, each a fresh process, then concat. Also: a range render's first beat must start AT the window start (a 0.2 s lead left 6 empty frames at the 104.5 s seam) and a range length must round, not floor (795 vs 796 frames) — both now in tools/bl_compose.py · evidence: task-99f3d2e8 RUNLOG, rerender seg02=796 / seg04=1455 frames (docs/ops/bl-split-ab-2026-09-25/TOOLING.md) → §9 render in windows, seams · status: promoted
- 2026-09-28 [COSTLY] §9 — the "range render stalled at frames 390–400" note cites the task-99f3d2e8 RUNLOG, but that RUNLOG (docs/ops/bl-split-ab-2026-09-25/) never mentions a stall; only TOOLING.md's 796/1455 frame counts check out, so the stall rests on the note alone — cite the log line when you record a failure · evidence: grep of docs/ops/bl-split-ab-2026-09-25/, commit 32f551bb (fold worker, session 14cc900f) · status: pending
- 2026-09-28 [MISSING] §9 — `tools/bl_checker.py` requires `--beats`, which a hand cut does not have; an empty list works (exit 0) but the tool does not say so · evidence: tools/bl_checker.py:421, fold worker run 2026-09-28 · status: pending
- 2026-10-01 [MISSING] §3 Transcribe for timing — the section assumes mlx-whisper on the Mac. Contabo has none: use faster-whisper `medium` with word timestamps, decoded through ffmpeg (PyAV 19 breaks faster-whisper 1.2.1's `decode_audio`). Thai word starts ran up to 0.3 s early; snap each line edge to a real silence (10 ms RMS, Otsu threshold) and cross-check against the lipsync parts' own cut points · evidence: task-ee30ba95 `docs/reports/task-ee30ba95/align_timings.py` · status: pending
- 2026-10-01 [MISSING] §6d The matte command — on a 4-core CPU-only box (Contabo) the matte runs ~2.1 s/frame in total (1,426 frames ≈ 56 min); two jobs in parallel gave no speedup. Needs `torchvision`, which `/root/idm-venv` lacks · evidence: task-ee30ba95, `/opt/MoonieXHQ/Work/bl-ep58/matte.log` · status: pending
- 2026-10-01 [MISSING] §5 fixture — the staged `build_cut.py` / `assemble.py` carry EP57's lip windows, `TOTAL_DUR` and the `23 ก.ย. 69` bug date. Another episode stages its own through `offsets.json` + `episode.json` (`tools/bl_ab_run.py fixture-full`, 82c133b9), or bl_compose's window refusal checks EP57's windows · evidence: task-ee30ba95 · status: pending
- 2026-10-01 [MISSING] §beats.json — beats.json may be `{"headline": {...}, "beats": [...]}` (arm A, the headline plate: 2 lines ≤30 chars, `red` = exact substring once, `bug_side`, 3 `backdrop` slots at 0/1/2 s; FF refused, bug moved top-left in the render workdir only). A bare list is arm B, byte-identical to before · evidence: task-406c21f3 `docs/reports/task-406c21f3/REPORT.md`, merged 916c2776 · status: pending
- 2026-10-01 [MISSING] §6c text sizing — Kanit 800 width per character measured in the render's Chromium: Thai 0.553 em, Latin lowercase 0.539, digits 0.556, Latin CAPITALS 0.688. A flat 0.58 estimate lets 30 capitals overflow an 840 px plate (870 px measured) · evidence: task-406c21f3 f3caf8d5 · status: pending
- 2026-10-01 [MISSING] §9 render — on Contabo software GL one window of 9 s or less takes 5-11 min; what worked for EP58 is 12 frame-aligned windows run by mkdir-lock drivers, 3-4 at once; a `while read` loop over a pipe breaks because bl_compose reads stdin (use `< /dev/null`) · evidence: task-8f940c57, cut/render_lock.sh · status: pending
- 2026-10-01 [MISSING] §6a/§6d plan evidence in the free band — the brand bug (y 310-410) and the avatar (y above about 1000 on lip_a) cover real-page text, so plan evidence between y about 420 and 950; COMP `shift` moves it, EVID cannot shift, and bl_checker ignores shift (false out_of_safe_area on lifted plates) · evidence: task-8f940c57 seg02 QC, checker.json · status: pending
- 2026-10-01 [MISSING] §5a REAL_MANIFEST location — REAL_MANIFEST.json sits in generator/real/, not media/real/; `bl_tools.py` needs PIL, so run it with /opt/MoonieXHQ/Agents/Core/.venv/bin/python · evidence: task-8f940c57 · status: pending
- 2026-10-01 [COSTLY] §beats — three segments and then nine windows were rendered twice because the checker and QC found bug overlaps and box margins only after the render; run the checker geometry (safe rectangle, bug, avatar zone) on beats.json before the first render · evidence: task-8f940c57 cut/old/ · status: pending
- 2026-10-01 [WRONG] §checker gates — empty_frames flags the 3-4 dark frames before a KIN text wipe-in (the generator starts text at t0+0.10), and bl_merge reports it as a seam failure although the continuous render is identical; the gate cannot tell the kit entrance from a real black frame (Mac CTO to fix both gates) · evidence: task-8f940c57 checker.json, EP58 29.67 s and 71.57 s · status: pending
- 2026-10-01 [MISSING] §checker gates — `bl_checker` runs `text_over_face` only when `--face-box` is passed; with none it is skipped silently, so EP58 arm B "passed" without the caption-over-face check ever running; pass the matte-measured face box per COMP window or say in the report that the gate did not run · evidence: Mac CTO #671f688f report on task-c32c40e8 (kit fix 9993bd6e), EP58 · status: pending
- 2026-10-01 [WRONG] §checker gates, the 2026-10-01 note "empty_frames flags the 3-4 dark frames before a KIN text wipe-in" — the note says the gate cannot tell a KIN entrance from a real black frame; it now can: with `--beats`, frames 1-4 of a KIN beat are excused while the brand mark and the legal pill are on screen (`tools/bl_checker.py` section 9, `excuse_kin_entry`; `bl_merge --beats` applies it) · evidence: task-c32c40e8, origin 9993bd6e · status: pending
- 2026-10-01 [MISSING] §template / assemble.py — the staged `assemble.py` splices every script line, plate and caption by replacing the exact `tl.from("#bug", …)` text and splices NOTHING when that line is absent, and the render still succeeds with no captions. The template now carries `tl.set("#bug", { x: 0, opacity: 1 }, 0)` in its place; `bl_compose` swaps the old line back for the assemble, pins the end state afterwards, and raises if any piece did not land (`check_pieces_landed`). Any template edit near that line must keep one of the two forms · evidence: task-c32c40e8, `tools/bl_compose.py` render-workdir overrides · status: pending
- 2026-10-01 [MISSING] §gates — the brand mark must be fully on from frame 0 of every window (CMO ruling 2026-10-01: a range render replays any entrance at every seam; EP58 blinked at 0.0 s and 11 seams). Check: `bl_checker --video` → `brand_mark` (≥95% of the clip's steady redness on the neon rule, every frame, arm-aware side). `bl_merge` does not run it · evidence: task-c32c40e8 · status: pending
- 2026-10-01 [MISSING] §checker gates, empty frames — the checker's "legal band" mask is .66-.74 H (y 1267-1421), but the real `.bl-legal` pill sits at y 1430-1511; the new legal-pill probe uses the real rectangle (`LEGAL_PILL_RECT`), the old mask was not moved · evidence: task-c32c40e8 · status: pending
- 2026-10-02 [WRONG] §9 render — the 2026-10-01 note's "12 windows by mkdir-lock drivers, 3-4 at once" is not safe on Contabo. task-cc55e620 ran 3 drivers on EP58 v2 while another job in `Work/bl-ep58/armA` ran 2, and chrome-headless + ffmpeg took about 4.6 of 7.9 GB. The box thrashed for 25 min, and the root tmux server died, taking every Contabo session with it. Render one window at a time on Contabo, and check `free -m` before each window. Same-host parallelism only with ≥3 GB available · evidence: task-cc55e620 (`journalctl -k` 2026-10-01 19:53–20:09 CEST, OOM task dump), counter to the task-8f940c57 note · status: pending
- 2026-10-02 [MISSING] §gates, text_over_face — on the fixed template every COMP beat puts the caption band (y 1190-1382, `caption_band("COMP")` = .62-.72 H) over the composited avatar's head (face boxes from the matte: lip_a y 903-1339, lip_b y 976-1345), so with `--face-box` all 14 COMP beats of EP58 arm B flag (HOOK-1..4, PATTERN-1..3, MAIN-5..11) and an editor cannot dodge it from beats.json; task-cc55e620 passed 6/6 gates only because the face-box gate was skipped and its "Eye review" gave a verdict for 3 of the 8 listed frames (59.9, 0.0, 71.6), not 9.3 (caption over nose/mouth) or 16.7 (30% white blank under a tall EVID still). A brief should say "a verdict line per listed frame" and the face-box gate should run on every cut · evidence: task-cc55e620 REPORT vs CMO frames f_9.3, f_16.7 (n=1; needs a template ruling before it is a rule) · status: pending
- 2026-10-02 [MISSING] §9 render — on Contabo, one window at a time is faster per window as well as safer: in EP58 v2 iteration 2, seg06–seg10 each took 1–3 min alone, with `free -m` available ≥ 6054 MB at every start, against 10–25 min each when 5 windows ran in parallel and the box swapped (seg05 took 18 min under that load). This agrees with the 2026-10-02 WRONG note above; both come from the same task, so the rule body is not changed yet · evidence: task-cc55e620 docs/reports/task-cc55e620/WORKLOG.md (iteration 2) vs iteration 1 drv-fwd2.log · status: pending
- 2026-10-02 [MISSING] §9 verify — `bl_tools.py` lives under this skill's `scripts/`, not under `tools/`, and `verify --seat` needs the ORIGINAL lipsync files from `drive/AI Drafts/` with the offsets from `offsets.json`; a brief that says `tools/bl_tools.py` costs the worker a search · evidence: task-cc55e620 REPORT (Skill learning), `find . -name bl_tools.py` · status: pending
- 2026-10-01 [MISSING] §checker gates, text_over_face — returns `[]` when `--face-box` is not passed, so a run without one looks like a pass (EP58 did). Nothing here says how to obtain a face box; until it does, say "did not run" in the REPORT instead of quoting a pass · evidence: task-c32c40e8 item 5, `tools/bl_checker.py` text_over_face · status: pending
- 2026-10-03 [MISSING] §9 seams — a window boundary must sit exactly on the next beat's own t0 (EP58 arm A: 16.63), not on the 1/30 grid: 16.6 left a bare first frame and bl_merge refused; 16.6333 made `emit_pieces` skip the beat (abs_t0 < t0_window - 0.001) so a KIN beat vanished for 2.3 s. Check each re-cut window's cut_pieces.json holds the intended beat · evidence: task-3cf9c2f8 seg03, armA/merge.log first two runs · status: pending
- 2026-10-03 [MISSING] §gates, text_over_face — second independent run agrees with the 10-02 note above: task-3cf9c2f8 ran the gate with each lip take's face box on arm A and 17 of 40 beats fail (HOOK-1..4, PATTERN-1..3, MAIN-5..11, SUMMARY-7..9), by eye the pill covers the mouth, the avatar sits where arm B has it (not lower, contrary to the brief); the kit's COMP geometry (avatar top ~845, caption top ~1250, legal pill 1430) leaves ~85 px under the chin. Waits on a CEO template ruling, then this becomes a rule · evidence: task-3cf9c2f8 REPORT, armA/checker-lip_*.json (n=2 on the facts, ruling open) · status: pending
- 2026-10-04 [MISSING] §5b B-roll — a KIN beat gets a default plate only when `media/broll/S{n}.mp4` exists; EP58 has no S08, so PATTERN-4 shows the bare brand background in both arms. Check the clip exists for every KIN line before the cut, or pick a replacement plate · evidence: task-f35f2935 REPORT cosmetic (g) · status: pending
- 2026-10-04 [COSTLY] §9 render — hyperframes "Sequential screenshot capture stalled" cost one 8-minute window plus a retry; `prototypes/bl-ep58/render_v3.sh` has no auto-retry for that exact message (the v2 "redo" logs are the same family) · evidence: Work/bl-ep58/cut/v3/build-testb.log, task-f35f2935 · status: pending
- 2026-10-04 [MISSING] §8 look at it — the v3 re-landing left two cosmetic families, both seen by eye on 16 frames: a 230-265 px dark band at the top of arm B MAIN-8/9 and PATTERN-2/3 (stills landed below the bug), and the dark brand background right of the avatar at shift 990 (MAIN-10/11, arm A SUMMARY-9 at 570). A candidate fix is to let a box with x+w <= 594 sit above y 461, since the bug zone is only on the right · evidence: docs/reports/task-f35f2935/REPORT.md (a)(b) · status: pending
- 2026-10-04 [MISSING] §5b B-roll — `ffprobe` every `media/broll/S##.mp4` right after staging and before the first window: EP59's normalisation left S05, S15 and S33 at 0 bytes and the render died at window 10 (SUMMARY-4, S33) with `moov atom not found`, after 9 windows and about 1 h · evidence: task-2db3174c (EP59 cut, merged 9be382a6) `cut/v1/build-seg10.log` · status: pending
- 2026-10-04 [MISSING] §6e arm A credit chip — in arm A the `credit()` chip (assemble.py, top:40px, z 36) lands inside the dark scrim and is unreadable; it needs `top:528px; z-index:40`, under the date stamp. Done in `prototypes/bl-ep59/armA/render_window.py`; EP58's wrapper has the same ghost chip · evidence: task-2db3174c (EP59 cut, merged 9be382a6) arm A frames 38.0 s before/after · status: pending
- 2026-10-04 [MISSING] §5 evidence stills — a dark-page crop (a footer) on a plate of its own colour is a flat dark frame with a few grey words: `bl_checker` calls std<12 empty and `bl_merge` refuses (36.6-37.1 s, 65.2-65.4 s). Lay the crop as a card on a WHITE plate · evidence: task-2db3174c (EP59 cut, merged 9be382a6) `make_plates.py card()`, merge refusal before / MERGE OK after · status: pending
- 2026-10-04 [MISSING] §5 COMP evidence — crop the page so it ends where the caption pill begins (`zone bottom + 6`), else page text runs on under the pill; the last text line should also clear the pill by >= 8 px (EP59 HOOK-3 still grazes it) · evidence: task-2db3174c (EP59 cut, merged 9be382a6) `make_plates.py page()`, B4 frames 42.3 s and 51.867 s before/after · status: pending
- 2026-10-04 [MISSING] §caption timing — there is no caption-delay option, so the first beat's caption shows at frame 0. A silent FF beat `HOOK-0` with no `cap` (0-1.0 s) passes `bl_compose`/`bl_merge` tag validation and holds the first caption back; the caption's 0.16 s fade means t=1.0 itself shows none · evidence: task-2db3174c (EP59 cut, merged 9be382a6) arm B frames 0-1.0 s · status: pending
- 2026-10-04 [MISSING] §9 loudness — `loudnorm I=-14` as written does not land -15.4 LUFS; two-pass linear `I=-15.0:TP=-1.0`, then AAC, lands exactly -15.4 (both arms) · evidence: task-2db3174c (EP59 cut, merged 9be382a6) `final-ep59-v1.mp4`, ebur128 re-read by the CMO · status: pending
- 2026-10-04 [MISSING] §9 merge gate — `bl_merge` reads the audio's container duration: an mp3 with a 25 ms start offset (90.279 s vs 90.229 s decoded) expects 2708 frames and refuses the 2706 the audio actually fills. Merge against a PCM copy (`ffmpeg -i audio-hq.mp3 -c:a pcm_s16le`) and mux the loudnormed audio afterwards · evidence: task-3ae66e7a (EP60 cut, merged e8f5b07b) `prototypes/bl-ep60/finish.sh`, gate `actual 2706 expected 2708` before / `2706 2706` after · status: pending
- 2026-10-04 [MISSING] §5 fixture — `fixture-full` copies `media/matte`, `media/real` and `media/broll` into `generator/media` once: a matte still being written was copied as a 0-byte file (every window died with `EBML header parsing failed`) and plates rebuilt later in `media/real` never reached the generator. Re-sync with `rsync -a` after the last matte and after every plate change · evidence: task-3ae66e7a (EP60 cut, merged e8f5b07b) `build-seg06.log` first render · status: pending
- 2026-10-04 [MISSING] §5 b-roll normalisation — 4 of EP60's 40 scene clips (S32, S34, S38, S39) are 1076 px wide; a crop-to-1080 normalisation writes a 0-byte mp4 (`Invalid argument`), `scale=1080:1920` works. Second sighting of the 0-byte family after EP59's S05/S15/S33 (fad83bd0): ffprobe every `media/broll/S##.mp4` before the first window · evidence: task-3ae66e7a (EP60 cut, merged e8f5b07b) `timing/norm.log` · status: pending
- 2026-10-04 [MISSING] §timings — faster-whisper medium dropped 23.2-30.0 s of the voice and `align_timings.py` then fails with "line CONTEXT-4 got no ASR words". Transcribe the gap from a cut wav (`-ss 22.8 -t 8`), merge the words at the offset, re-run · evidence: task-3ae66e7a (EP60 cut, merged e8f5b07b) `timing/asr-gap.json` · status: pending
- 2026-10-04 [MISSING] §6e credit — a COMP or EVID beat that carries a credit must also carry a box, or `check_credit_missing` reports it (no evidence top to clear). EP59's plain no-spotlight plates had no credit; they cannot be reused on a WikiFX still · evidence: task-3ae66e7a (EP60 cut, merged e8f5b07b) arm B checker run 1, `credit_missing ["SUMMARY-7","SUMMARY-8"]` · status: pending
- 2026-10-04 [MISSING] §5 mattes — RVM mattes cost 31 / 20 / 18 min for lip_a / b / c on this box (4 cores, software GL, one job at a time); they gate the take table, the plates and every COMP window, so start them first, in the background · evidence: task-3ae66e7a (EP60 cut, merged e8f5b07b) `timing/matte.log` · status: pending
- 2026-10-04 [MISSING] §captions voice — the brief did not say that BL captions keep `กู` when the voice says it; the worker had to flag a SKILL-OVERRIDE (HOOK-4, MAIN-1, SUMMARY-7). IRON §37 carves BLACK LIQUIDITY out (CEO 2026-08-03/04: established brand voice, 47+ episodes), and EP58 shipped 5 captions with it: say so in the cut brief and keep captions verbatim from SCRIPT.tsv · evidence: task-3ae66e7a (EP60 cut, merged e8f5b07b) REPORT 'Judgment calls', IRON-RULES §37 carve-out, CMO decision 2026-10-04 · status: pending
- 2026-10-07 [MISSING] §close-out disk — a BL episode's Work folder is two copies of the b-roll: `media/broll` and `generator/media/broll` are identical (`diff -rq` 0 differences on EP57, EP58, EP59, EP60), ~810 MB each. Keep one (symlink the other) and, at episode close, tar the rest to Work-Archive with md5 read back by id and clear the folder: `Work/bl-split-ep57` (3.1 GB) and its 6 stale worktrees (5.6 GB) sat 12 days until the box hit 88 % · evidence: CEO via COO 2026-10-07, EP57 split A/B (tasks 1a5eb073 .. fcd2b95d), EP58-60 archive 2026-10-04 · status: pending
- 2026-10-13 [MISSING] §close-out Drive — every BL episode folder on Drive already holds an empty `Finals` beside `AI Drafts`, `Audio`, `real`, `Brief` and `_MANIFEST.json` (the delivery makes it; EP57-60 listed 2026-10-13). The cut's A/B finals belong there, moved by changing the Drive parent (file id and md5 stay, so links already sent keep working). I asked the CEO to approve a new "Final Draft" folder without listing the episode folder first; he said yes and a second folder would have duplicated `Finals`. List the episode folder before proposing a folder · evidence: cmo-c4432bad, Finals 1xZUCMur0XWisEvK47THlsuh8gMie4G94 / 1yewy0SiAGXifG-5I0SVS25jKOXXGwf23 / 1iK-6Rf15d6fy3NrRz0W3cMwdRDsoFqn8, 6 md5s equal before and after · status: pending
- 2026-10-14 [COSTLY] §ASR/timings — `transcribe.py` ran 4656 s on the CPU-starved Contabo box and then dropped 21.4–52 s of speech. Faster and safer: run the aligner against the known SCRIPT.tsv text (Needleman-Wunsch plus snapping) and use whisper only for timestamps · evidence: task-03f18aab, `prototypes/bl-ep61/timing/` (4 boundaries still hand-fixed) · status: pending
- 2026-10-14 [MISSING] §ASR — whisper drops or loops on number-heavy speech (prices, pips, $); chunked re-transcription with `repetition_penalty=1.3` and `no_repeat_ngram_size=3` fixed it · evidence: task-03f18aab, `prototypes/bl-ep61/timing/align-report.txt` · status: pending
- 2026-10-14 [MISSING] §checker — `credit_missing` in `bl_checker.py` is geometric (a chip-shaped element exists where a real still shows), not keyed to the chip's text; the chip text must be read by eye on the sheet · evidence: task-03f18aab, both checker json files · status: pending
- 2026-10-14 [MISSING] §captions — Chrome in the render has no Thai dictionary, so captions break mid-word (ส|เปรด, เจ้า|ไหน, ข้อ|ความ) and no gate sees it; wrap each word in `<span class="nb">` (white-space:nowrap), `caption()` accepts HTML · evidence: task-03f18aab fff1ac79 (arm B re-rendered in full) · status: pending
- 2026-10-14 [MISSING] §tools — `bl_tools.py` lives in the skill's `scripts/` and needs the shared venv python (system python3 has no PIL) · evidence: task-03f18aab · status: pending
- 2026-10-14 [MISSING] §plates — the generator's `media/` is a COPY: after rebuilding plates re-sync `media/real` into `generator/media/real` or the render shows the old plate; and dark-page crops go on WHITE plates because `bl_merge` refuses a flat dark frame · evidence: task-03f18aab (floor-card label fix) · status: pending
- 2026-10-14 [MISSING] §COMP — `bl_compose` clamps the avatar windows slightly inside the take length (lip_c ends 67.58, not 67.67), so an `avatar_until` above that breaks the render · evidence: task-03f18aab SUMMARY-7 (set to 67.55) · status: pending
- 2026-10-14 [MISSING] §verify — seam sampling with `-ss` just above a frame's pts skips a frame; use 8.26 for the frame before an 8.3 s seam. Seam checks by frame difference flag every designed beat cut (diffs 16–235 at beat boundaries vs 1–6 inside a beat) — a real fault is a black/empty frame, which the merge's `empty_frames []` already covers · evidence: task-03f18aab; CMO c4432bad seam sweep of both EP61 finals · status: pending
- 2026-12-06 [WRONG] §6h M5 ring + no padding/highlight geometry — EP65 v1 failed the CEO's review: frames touched text, highlight boxes off-centre ("แก้กี่รอบก็เป็นแบบเดิม"), face-only circle, graphic cover for a person story; replaced by §6i from 4 approved samples · evidence: Q-20261206-1451-1942, Q-20261206-1521-eb55, e0c54a73 · status: promoted
- 2026-12-14 [WRONG] §5a.4 — EP72 V5_v1/v2 review: (1) dark rounded boxes around every custom card and a dark lower-third curtain ("กรอบดำๆ ... ไม่ได้ช่วยอะไร"), (2) disclaimer boxed in the TikTok safe zone, (3) 1:09 / 1:45 / 2:11 screens too dense and bunched, (4) two-line subtitles transcribing every spoken word, (5) a ring label (`REBATE`) off-centre at 1:47, (6) the cliché line "แปลเป็นภาษามนุษย์ใน 5 วินาที" instead of the CEO's own "อธิบายแบบภาษาบ้านๆ"; all fixed in V5_v3 and codified as Module M13 · evidence: Q-20261214-0006-19ab, Q-20261214-0114-12ce, approval Q-20261214-0145-1129 ("สวยมากชอบสุดๆ update skill ได้เลย") → §5a.4 · status: promoted
- 2026-12-13 [WRONG] §5a.1/§6d/§6h — EP69 V1–V4 iterative CEO review uncovered 5 compounding defects: (1) dark box/pocket behind the BL logo ("Logo ไม่ต้องมี กรอบนะ เป็น แบบโปรงใส"), (2) reusing the same web/terminal plate in >1 spot ("ห้ามใส่ Footage ซ้ำ ใน 1 คลิปมากกว่า 1 จุด"), (3) applying top/bottom blurred reflection bars to tall PC web pages instead of zooming them directly to 9:16 phone size ("แนว PC เราสามารถ zoom ให้ตรงกับ ขนาดมือถือได้ นะ เพื่อที่จะได้ไม่ต้อง ใช้ เบลอ และ สะท้อน มากไป การใช้ เบลอและสะท้อนไว้ใช้กับ หน้าจอ ที่ไม่เต็มจริงๆ"), (4) uniform vertical scroll across every shot ("อย่าใช้การเลื่อนที่เหมือนกัน มีการเลื่อน การ zoom การอยู่นิ่งๆ บ้าง"), and (5) eyeballed OpenCV highlight boxes misaligned on wrapped lines ("กรอบไม่ตรง") plus too many static web stills with no real moving Quantum Computer footage; fixed in EP69 V5 (`1SF7zSJjxsQ71xUXDRjdATN9gKQduep4h`, shipped `v_inbox_file~v2.7718784130229569554`) and codified in `tools/bl_evidence_v5.py` + Module `M12_hybrid_evidence_motion` · evidence: EP69 V5 CEO approval 2026-12-13 ("ผ่านแล้ว Update Skill ได้เลย ทำรอบหน้าจะต้องได้แบบนี้ และดีกว่านี้นะ Update Module เพิ่มด้วย"), tools/bl_evidence_v5.py → §5a.3, §6h · status: promoted
- 2026-12-17 [WRONG] §5a.4 — hand-eyeballed `raw_box(...)` coordinates on non-DOM mobile screen recording (`XM-Carbon-V2.mp4`) shifted the `0:34` `การโอน` highlight box ~38px above the blue button, mispositioned the `เลือกบัญชีเทรด` dropdown box and sliding toast box, and clipped `.63` on `$14.63`, while a 24-tile overview `qc_sheet_v2.jpg` was too small to expose them; added Tier A `น้อย` lock (`Q-20261217-1320-9cb0`), `CMO_Standard_IOSAppIcons` pointer (`Q-20261217-1500-3f68`), and mandatory pixel-edge measurement + stationary `[t_in, t_out]` window lock + `callout_boxes_qc.jpg` (`1 row per box × [t_in, t_mid, t_out]` zoomed crops) eye-QC gate before raising any CEO card · evidence: Q-20261217-1320-9cb0, Q-20261217-1500-36c6 → §5a.4 · status: promoted
- 2026-12-17 [MISSING] §5a.6 — codified Module M15 Customer-Care Step-by-Step App Tutorial Mode (`โหมดสอนการใช้งานละเอียดไว้ให้ลูกค้าทำตามตอนตอบแชท`, distinct from view-chasing Viral Exposé episodes) covering polite `Charon` advisor voice, 100% login/back-office excision, pixel-locked `callout_boxes_qc.jpg` numbered steps, surgical PII mosaic, and pre-answering daily `08:00–12:00` payout & `$0`/ineligible edge cases · evidence: CEO ruling 2026-12-17, Q-20261217-1533-2ce2 (XM-Carbon-V4 shipped `v_inbox_file~v2.7720298560423495681`), Q-20261217-1532-73ca → §5a.6 · status: promoted
- 2026-12-18 [MISSING] §5a.6 Partner Link & Code Iron Rule — banned displaying or speaking any partner link/code in video (`"เดี๋ยวแอดมินส่งให้"` only; 100% mosaic including QuickType suggestion bar if typed in tutorial footage), banned all links in public captions/descriptions/comments (Linktree on Bio is the sole public exception), and restricted link/code delivery strictly to 1-on-1 private Inbox when the user messages first · evidence: CEO ruling 2026-12-18 00:24 TH, Q-20261217-1727-0361 (Exness-Carbon-V4 shipped `v_inbox_file~v2.7720328226606614536`) → §5a.6 items 4 & 6 · status: promoted
- 2026-12-18 [WRONG] §5a.6 items 2–4 — across Tutorial 02 (`Exness-Carbon-V3->V4`) and Tutorial 03 (`XM-AddAccount-V1`), 5 real visual/censor traps surfaced and were fixed before/on review: (1) mosaicking only the QuickType bar left iOS pop-up keycap magnifiers (`M-N-V-I-P-3-0`) readable on the QWERTY grid, (2) white page buttons (`y~1150`) false-triggered bottom-sheet top detection and turned off promo-banner mosaic at `11–14s`, (3) `0px`-drift `hi_step2_profile` was `25px` off-center horizontally inside the floating tab capsule (`Q-20261217-1629-0424`), (4) frameless subtitles and `0.72`-alpha pills collided/bled over white `MT5` history rows, and (5) raw iOS screenshot markup, Keychain popups, and push notifications leaked mid-recording; pinned Tutorials `01–03` as the canonical gold-standard set and codified all 5 rules · evidence: Q-20261217-1629-0424, Q-20261217-1727-0361, Q-20261217-1755-583f, CEO 2026-12-18 01:34 TH → §5a.6 · status: promoted
- 2026-12-18 [WRONG] §5a.3 cover layout — experimental minimal and unequal intra-line font-size cover variants on EP76 (`V1..V3`) reduced instant readability on TikTok compared with the established `EP72..75` cover stack; CEO ordered reverting permanently to the classic `EP72..75` HTML/CSS cover (`"กลับไปใช้ ปกคลิปแบบเก่าดีกว่า ... แบบที่เคยทำใน EP ก่อนๆ หน้าไม่ปรับแล้ว"`) and approved `EP76-Review-V4.mp4` (`v_inbox_file~v2.7720386277383849992`) · evidence: Q-20261217-2121-eac1, Drive 1YVyY8mVc3mq9WbxltSITE2fStFkrSPEF → §5a.3 item 1 · status: promoted
- 2026-12-18 [MISSING] §5a.3 item 1 & template/index.html — parameterized top-right date stamp (`id="header-date" data-role="header-date"` in `template/index.html` & `cover.html`, plus literal `HEADER_DATE = "DD MMM YY"` followed by `os.environ.get("HEADER_DATE")` override in `Edit Kit/` scripts and `--stamped-date YYYY-MM-DD --edit-kit-dir <path>` on `tools/mooniex_poster.py submit`) so `tools/poster_smart_queue.py::patch_edit_kit_header_date` can re-render shifted publish dates past `03:00 น.` at `$0` · evidence: CEO Q-20261217-2137-16e7, PR #949 d36879ae → §5a.3 item 1, template/index.html · status: promoted
- 2026-12-18 [WRONG] §5a.4 item 8 — single-call `fal-ai/gemini-3.1-flash-tts` (`Achird`) over `183–208s` (`EP.77` & `EP.78` V1) lost `-8.6` to `-13.2 dB` of `3–10 kHz` high-frequency clarity and `+35 Hz` bass weight in the second half (`"เสียงช่วงท้ายๆ Performance มันครอบลงเรื่อยๆ"`), whereas chunked synthesis (`<= 45s` / `<= 750` spoken chars per call, `3–4` calls + per-chunk active-speech RMS matching) keeps `HF/LF` clarity flat from hook to CTA · evidence: CEO audit 2026-12-18 16:51 TH, Q-20261218-0954-f8b9 → §5a.4 item 8 · status: promoted
- 2026-12-23 [MISSING] skill reference images that are not in git had no second copy; Drive home BACKUP/MoonieX HQ/skill-reference-images/<skill>/ added (CEO ruling) · evidence: Q-20261222-2118-53c8 · status: promoted
- 2026-12-23 [MISSING] §6a brand bug on white footage — the transparent mark over a white web page reads muddy with contour shadows only; a full-width top gradient (rgba(6,8,12,.95) to 0 over 560px) keeps it readable without a box · evidence: EP81 ESMA still v2 vs v3, session d9ebb45a — rejected: CEO 2026-12-23 wants real footage with no shadow or gradient at all (§5a.0) · status: rejected
- 2026-12-29 [MISSING] §6b / §9 — `VQC-1228 V3` `BL EP85/EP86` `*_timeline.json` files passed `check-post-text.sh` with 0 hits only because they omitted rendered text strings, while eye-audit of `FixProof.jpg` caught banned `·` and `→` rendered on screen (and §6b/§5a.6 itself still showed `·` inside `.bl-legal`); locked the mandatory `on_screen_texts[]` export contract in `*_timeline.json` for `tools/video_qc.py` `HUMAN_VOICE_TEXT_GATE` (fail-closed `BLOCK` on 0 strings) and replaced `·` with `-` in `.bl-legal` · evidence: CEO order #120 (2026-12-29), `/opt/MoonieXHQ/Work/vqc-1228/CMO-120-HUMAN-VOICE-WIRING-AUDIT.md` → §5a.6, §6b, §9 · status: promoted
- 2026-12-23 [MISSING] §5a.3 M12 — `tools/bl_evidence_v5.py`, named as the pre-render validator, is not on main (only on branch kit/mac/1ec08f78-bl-ep69-v5-evidence) · evidence: EP81 build, session d9ebb45a · status: pending
- 2026-12-23 [COSTLY] renderer playback of screen recordings — holding raw frames froze the session and decoding 60/120 fps recordings in Python timed out at 550 s; pre-cut each window to 1080x1920@30 with ffmpeg (`cut_footage.py`) and keep frames JPEG-compressed in memory · evidence: prototypes/bl81-script, session d9ebb45a · status: pending
- 2026-12-23 [MISSING] caption timing — automatic pause-fit alignment drifted up to 3.5 s on the Achird voice; anchor every line with per-piece ASR times before rendering · evidence: prototypes/bl81-script/cues.json, session d9ebb45a · status: pending
- 2026-12-23 [MISSING] kit MT5 clips — edit-kit `videos/v01–v06` have a phone frame baked into the pixels; full-screen MT5 shots must come from the raw recordings in `ALL Assets/MT4/MT5 APP.` · evidence: EP81 v2 stills rejected by CEO, session d9ebb45a · status: pending
- 2026-12-23 [MISSING] raw MT5 recordings carry private and banned material — ticket numbers (bulk-close pop-up), account number in history, phone home screen, and a broker ad under the Forex Factory page; check every used window at 1 fps before render · evidence: EP81 cut windows r03, r04, r11, session d9ebb45a · status: pending
