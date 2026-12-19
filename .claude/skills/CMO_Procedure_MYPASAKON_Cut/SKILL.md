---
name: CMO_Procedure_MYPASAKON_Cut
kind: procedure
description: 'PROCEDURE — Cut a MYPASAKON (@mypasakon) 9:16 TikTok episode combining the channel''s measured viral visual grammar (2-layer RVM cutout Hook, headroom pop-up headlines above the RICH beanie, clean full mobile viewports and intentional presenter inserts) and the Black Liquidity V7.8 HyperFrames/GSAP motion engine (timed motion and Brown/Gold visual emphasis, 2-part split chips, animated UI callouts, bespoke vector motion infographics, 17 curated SFX, -24dB BGM, and pixel-locked TikTok CTA motion). Trigger on /CMO_Procedure_MYPASAKON_Cut, "ตัดต่อคลิป MYPASAKON", "ตัดสไตล์ไวรัล MYPASAKON", "MYPASAKON cut". Do NOT use for BLACK LIQUIDITY (@black_liquidity -> CMO_Procedure_BlackLiquidity_Cut).'
owner: CMO
audience: [cmo, cto, project_head, video_editor, developer]
created_by: agent
author: {role: project_head, date: "2026-11-25"}
improved_by:
  - {role: project_head, date: "2026-11-25", note: "Added HARD Desktop Smart-Zoom rule (1:1 Full-Screen Establish -> cubic_in_out True-Center zoom at x=540 with 20-30% surrounding UI context & source-locked focus spotlight) per Q-20261125-1324-fa7a"}
  - {role: project_head, date: "2026-12-17", what: "Linked CMO_Standard_IOSAppIcons for trademark-safe official iOS App Store squircle icons + 30-day freshness check via tools/ios_app_icons.py (CEO ruling 2026-12-17)"}
  - {role: project_head, date: "2026-12-18", what: "Added HARD Rule 7 Partner Link & Code Iron Rule (CEO ruling 2026-12-18 00:24 TH: zero partner links/codes shown or spoken in video, 100% mosaic if typed in footage, 'เดี๋ยวแอดมินส่งให้' only, zero links in public captions/comments except Linktree on Bio, 1-on-1 private Inbox on user request only)"}
  - {role: cmo, date: "2026-12-19", what: "Added HARD Rule 8 Heavy Real MT5/Chart Footage & Live-MT5 Trade Simulation Motion (CEO Q-20261218-2139-5083: 'ใช้ footage จริงเยอะๆ และ motion ที่เหมือนเขาเทรดจริงๆ ใน MT5' — real MT5/TradingView screen captures + HyperFrames/GSAP live order ticket, Bid/Ask spread lines, Lot selector, draggable SL/TP lines, and live floating P&L over real candles)"}
  - {role: cmo, date: "2026-12-19", what: "Added HARD Rule 9 Selective Smart Audio Overlap J-Cut (--pace-mode smart-overlap --overlap-ms 135) & 6 Protected Thinking/Countdown/Reveal/UI-Tap/CTA Hold Zones (CEO Q-20261219-1234-5a11)"}
aka: [mypasakon-cut]
---

# MYPASAKON — Cutting a Viral Episode (`@mypasakon` Viral × `BL V7.8` Motion Engine)

**Current visual standard (2026-12-13):** use [Warm Brown/Gold](../CMO_Standard_MYPASAKON_BrownGold/SKILL.md) for every episode. EP3 and EP4 are the primary visual references. Use brown/gold tokens for frames, rings and general layout. Preserve the intended semantic colors in headlines and the real source footage.


Input: Gate-1 CEO-approved trimmed master audio (`MYPASAKON_<EP>_Trimmed_Clean.mp3` + `edit_decision_list.json`), optional frame-locked presenter material for selected beats, and episode screen capture / B-roll · Output: Finished `1080×1920 @ 30fps` (`-14.0 LUFS`) MP4 + `4×2` iPhone TikTok Viewer UI Simulation QC Sheet · Tools: `tools/mypasakon_audio_trim.py`, `tools/footage_catalog.py`, `tools/bgm_bed.py`, and GSAP `3.14` / HyperFrames (`1080×1920`).

Every visual constant in this procedure is measured directly from `@mypasakon`'s top viral TikTok clips (`7499778762058370322` `228.7K` views, `7606637998528089365` `107.7K` views, `7608147598175718677` `84.6K` views, `7636687482821676308` `59.4K` views, `7647208931168734485` `45.4K` views) fused with the battle-tested `CMO_Procedure_BlackLiquidity_Cut` (V6.3–V7.8) motion grammar, adapted to `MYPASAKON`'s warm brown and muted gold palette.

## Current Brown/Gold rules from EP5 v5

Use these settings when editing a regular MYPASAKON lesson.

- Open with a clean real recording when it clearly shows the hook. Give the viewer time to see the action, then introduce the presenter. Keep mobile screen recordings uncropped by default. Fill both side margins with reflected edge pixels and a soft blur. Preserve the center and the original UI proportions.
- Place explanatory motion later in the cut. Use a quiet Brown/Gold canvas when the diagram carries the idea. Group related visual cues long enough to read before switching between screen recordings, presenter, motion, and B-roll.
- Center a standalone presenter circle above the headline. Give it 15–25% of frame area and check clearance around the hat, cheeks, and chin across the complete shot.
- Spread contextual B-roll through later beats and target 10–15% of runtime. Use MYPASAKON or neutral ALL Assets. Track source ranges and avoid repeat excerpts. The shared photo library is available for a restrained push-in or pull-out. File approved new B-roll in the MYPASAKON library using the scene, date, and model naming pattern.
- For organic episodes, choose neutral imagery and close on the lesson or a relevant comment prompt. Keep narration in front of the music and place SFX on meaningful actions.


## When to invoke / when NOT to

- **Invoke** whenever cutting, re-cutting, or reviewing a vertical `9:16` (`1080×1920`) episode for **`MYPASAKON` (`@mypasakon`)** once `gate1_audio` in `CMO_Workflow_MYPASAKON` has passed.
- **Do NOT invoke** for `BLACK LIQUIDITY` (`@black_liquidity`, which uses crimson `#D4282D`, raw `กู / มึง` `Achird` TTS, and top-right `#bug` — see `CMO_Procedure_BlackLiquidity_Cut`), client script drafting (`CMO_Procedure_ClientScript_Handoff`), or raw audio Dead-Air trimming before Gate 1 (`CMO_Workflow_MYPASAKON` Step 4).

## Channel-Specific Rules (`MYPASAKON` vs `BLACK LIQUIDITY`)

1. **HARD — Polite `ผม / เพื่อนๆ / นะครับ` Register Only (`Agents/Memory/feedback_mypasakon_on_camera_register.md`).**
   **Why hard:** brand identity — the CEO appears as himself (`กอล์ฟ พัสกร`); `กู / มึง` belongs strictly to `BLACK LIQUIDITY` and must never appear in `MYPASAKON` audio, captions, or cards.
2. **HARD — Zero Top-Right `/MY PASAKON` Watermark and Zero Date Stamp (`Q-20261109-0447-822a`, channel watermark rule).**
   **Why hard:** CEO ruling — explicitly rejected on `MYPASAKON` (`"ไม่เอา 9 พ.ย. 69 และไม่เอา /MY PASAKON ข้างบนขวา"`). Do not copy BL's `#bug` watermark onto `MYPASAKON`.
3. **HARD — Never Trap the Host Inside Cramped Static Boxes (`CEO feedback 2026-11-25`, `Q-20261125-1144-8cf6`).**
   **Why hard:** retention & channel authenticity — across `@mypasakon`'s `108K–228K` viral clips, talking-head beats are **full-screen natural shots** (with bold headlines in the headroom above the `RICH` beanie) or **RVM background-removed cutouts** (`PeterL1n/RobustVideoMatting` `mobilenetv3` on MPS) composited over full-bleed charts/screens — never boxed into a 50/50 split or static cyber-HUD grid.
4. **HARD — Ultra-Minimal Copy (`2–5 words` per card/headline), Zero Unicode Emoji, & Official iOS App Store Squircle Icons (`CMO_Standard_IOSAppIcons`, CEO ruling 2026-12-17).**
   **Why hard:** mobile comprehension, luxury look, & trademark compliance — replace all Unicode emojis (`🔥`, `⚠️`, `✅`) with clean Vector SVG icons (`stroke-width: 2.4–3.0`, muted gold or semantic headline color), and whenever speaking about or referencing an actual app, broker, terminal, AI tool, or social platform (`XM`, `Exness`, `Bitunix`, `MT5`, `TradingView`, `TikTok`, `LINE`, `Facebook`, `ChatGPT`, `Claude`), render its unmodified official iOS App Store squircle icon (`border-radius: 22.5%`, verified `< 30` days fresh via `tools/ios_app_icons.py check`) under nominative fair use per `CMO_Standard_IOSAppIcons` (never plain `[MT5]` text boxes, and never clean iOS icons on scam accusation cards).
5. **HARD — Desktop Screen Footage: Full-Screen Establish -> True-Center `cubic_in_out` Smart-Zoom with `20–30%` Surrounding Context & Strict `1:1` Uniform Aspect Ratio (`CEO feedback 2026-11-25`, `Q-20261125-1324-fa7a`).**
   **Why hard:** viewer orientation & readability — never squash a desktop window into a fixed non-uniform box or crop paragraph edges; always establish the full `1:1` desktop browser window first (`แสดงเต็มจอก่อน`), then smoothly zoom (`3u² - 2u³`) so the exact mouse cursor / spoken UI target lands **dead-center at `x = 540px, y = stage_cy`** while keeping `20–30%` surrounding UI visible (`เว้นพื้นที่ให้เห็นรอบข้างบ้าง`) and zero sliced words.
6. **Presenter source and optional restyle.** Reuse the original-speed Warm A master. When a brief requires a new studio, price and approve it first, then verify appearance, cadence and mouth sync. Apply an audio phase lock when the returned shot adds a lead-in.
7. **HARD — Partner Link & Code Iron Rule Across Video, Audio, Caption, & Comments (CEO ruling 2026-12-18 00:24 TH).**
   **Why hard:** evergreen asset longevity & public compliance — never insert any partner link or partner code into video graphics/edits (if typed inside tutorial footage, blur/mosaic 100% including keyboard suggestion bars), and never speak the link/code name in narration (say **only** `"เดี๋ยวแอดมินส่งให้"`). Never place any URL in Descriptions, Captions, or public Comments (the sole public link allowed on Bio is **Linktree**); partner links/codes are delivered **strictly inside 1-on-1 private Inbox (DM / LINE OA) only when the user messages first to ask**.
8. **HARD — Heavy Real MT5 / Chart Footage (`>= 50–65%` of visual beats on trading lessons) & Authentic Live-Trade MT5 Motion Overlays (`CEO Q-20261218-2139-5083`, `"ใช้ footage จริงเยอะๆ และ motion ที่เหมือนเขาเทรดจริงๆ ใน MT5"`).**
   **Why hard:** beginner comprehension & credibility — never pad Forex/Gold lessons with generic stock AI B-roll when teaching trading mechanics. Anchor the cut in **real `MT5` mobile/desktop screen captures and real moving `XAUUSD` / `Forex` candlestick charts** (`ALL DRAFT/ASSETS/ALL Assets/MT4/MT5 APP.` `1kH_g7CtodO-gFR0_pkvbsisRf-sptBDK`, live chart captures, and official `MT5` iOS squircle icon), enhanced with **HyperFrames/GSAP motion that looks and behaves like executing a real trade inside MT5**: live `Lot` stepper (`0.01` vs `0.10`), `BUY / SELL` market execution tap, animated dual `Bid / Ask` spread lines widening/narrowing, draggable red `SL` and green `TP` dashed price levels snapping onto real candle wicks, and live ticking floating `USD` P&L (`+$` / `-$`) synced to candle movement (with any real account numbers/balances censored if PII).
9. **HARD — Selective Smart Audio Overlap J-Cut (`--pace-mode smart-overlap --overlap-ms 135`) & 6 Protected No-J-Cut Thinking/UI-Tap Hold Zones (`CEO Q-20261219-1234-5a11`).**
   **Why hard:** pacing vs comprehension — the Gate-1 voice master (`tools/mypasakon_voice_master.py`) uses 2-track checkerboard Audio Overlap J-Cut (`75–135 ms` sentence-tail overlap across `>= 155 ms` phrase breaks, `< 115 ms` Thai stop-consonant guard) to cut runtime `~12–15%`, **EXCEPT** across the **6 Protected Hold Zones** where natural `250–800 ms` breathing/thinking pauses MUST be preserved (`0` overlap via `--hold-ranges` / `--dramatic-pause-ms 520`): (1) `3... 2... 1...` countdowns & viewer calculation prompts, (2) shock-number / plot-twist reveals, (3) rhetorical viewer questions, (4) live `MT5` / `TradingView` / app button-tap & callout-zoom windows (`--pace-mode dead-air` on pure step-by-step UI tutorials), (5) Hook-to-Body transition whoosh (`~3.5–5.5 s`), and (6) the closing CTA line. Always lock all visual beat cues to the final paced audio track.


## Steps — Six Beat Archetypes & Exact Pixel Geometry (`1080×1920`)

1. **Extract RVM MPS Cutouts for Hook & Composite Avatar Beats.**
   - Run `PeterL1n/RobustVideoMatting` (`mobilenetv3` on Apple Silicon `mps`, `downsample_ratio=0.4` at `540×960` with soft `35×35` Gaussian 3D contact drop shadow `opacity=0.68`) on the selected Hook or composite presenter spans.
   - *Stop if* any avatar clip is not frame-locked (`0`-frame drift) to `MYPASAKON_<EP>_Trimmed_Clean.mp3` via `tools/mypasakon_audio_trim.py sync-lip` (demo) or `chunks` (production).

2. **Build the Base Plate Track (`1080×1920 @ 30fps`) Using `@mypasakon`'s 6 Measured Viral Beat Archetypes:**
   - **Archetype 1 · 2-Layer RVM Parallax Viral Hook (`0.00–4.80s`, `v2_108k` `2.4s` & `v5_45k` `1.8s`):**
     - **Layer 1 (Background):** Full-bleed (`0..1080, 0..1920`, zero black margins) warm dark brown trading chart (`1.00 -> 1.055×` parallax zoom + headroom/bottom vignette).
     - **Layer 2 (Foreground):** RVM-matted CEO cutout (`width = 920 -> 948px`, `cx = 540px`, `RICH` beanie crown at `y ≈ 610px`, 3D contact shadow).
     - **Layer 3 (GSAP):** Giant 2-line `Kanit 800` (`62px`, heavy black stroke) Hook Headline in headroom (`top: 255px`, `expo.out` wipe) + 3 floating tilted market chips (`XAU/USD`, `FED · USD`, `AI REALTIME` popping in with `back.out(1.8)` around `y = 575–745px`).
   - **Archetype 2 · Smooth `sine.out` RVM Avatar Shrink Over Live Screen (`BL §6d` Measured Motion):**
     - Swap the zoomed live web/news viewport (`y = 260..1020px`) behind the full CEO cutout, then tween scale & position over **`24 frames` (`0.80s`, `sine.out`)** down to chest-up bottom-left (`width = 610–620px`, `cx = 310–315px`, flush to bottom `y = 1920px`), pairing with an animated muted-gold `calloutBox` on the upper evidence and a 2-part Split Keyword Chip (`top: 965px`, right-aligned clear of the shoulder).
   - **Archetype 3 · Full-Screen Natural Talking-Head + Headroom Headline (`v1_228k` `8.6s/70.1s` & `v2_108k` `20.1s/29.0s`):**
     - Shift close-up selfie plates (`1080×1920` where beanie crown is `y ≈ 380px`) down by **`+148px`** (extending vertical background lines seamlessly at top + smooth top headroom vignette `0.32× -> 1.0×`) so the `RICH` beanie crown sits at `y ≈ 530px`.
     - Place bold `Kanit 800` (`62px`) 2-line headlines OR crisp cream and gold pop cards (`.mp-hr-card`, `back.out(1.7)`) in **`y = 255..485px`** — never over the speaker's moving mic hand (`y = 1400..1880px`) and never under TikTok's bottom caption (`y > 1550px`).
   - **Archetype 4 · Smart-Zoom Desktop Camera + Optional Desktop Presenter Insert (`v5_45k_tv_ai` `35.4s` × `Q-20261125-1324-fa7a`):**
     - Strip macOS top bar, Dock, and sidebar PII (`extract_clean_desktop_window`, attaching a clean `46px` dark browser header `[ ● ● ●  domain ]`), and render over a **full-bleed blurred warm dark brown ambient backdrop** (`GaussianBlur * 0.27`, `0..1080, 0..1920`, zero black margins; convert white `TradingView` charts to dark mode via `255 - bgr` + HSV `+90` hue rotation).
     - **Phase 1 (`0.00–1.15s` Establish):** Render the entire desktop window edge-to-edge (`stage_w = 1040px`, strict uniform `scale_x == scale_y == 1040 / W_win`) so viewers see what the real computer screen looks like first.
     - **Phase 2 (`1.15–2.05s` True-Center Smart-Zoom):** Smoothly tween (`cubic_in_out`) `(cx, cy, view_w)` so the exact mouse click / spoken UI element (`(cx, cy) == (focus_cx, focus_cy)`) lands at **exact true center (`x = 540px, y = stage_cy`)**. Measure real content column pixel width first (e.g., `1,680px` column -> `view_w = 2,020–2,040px`) so `100%` of Thai/English text fits uncut with `20–30%` surrounding browser context (`~180px` side margins), paired with a `24%` peripheral spotlight dim (`76%` outer brightness, `100%` target), a source-locked muted-gold double-keyline focus frame (`#E4C68B`), and an animated click ripple. Pre-verify all screen beats on a crosshair (`540, stage_cy`) preview sheet before full encode.
     - For a presenter over an app, reserve clear space away from the control and captions. Use the centered 15–25% frame-area treatment for a standalone presenter beat. Validate hat and chin clearance at the beginning, middle and end.
   - **Archetype 5 · Bespoke `BL V7.8` Minimal GSAP Motion Infographics (`#191410` Warm Brown Studio Canvas):**
     - Transition in with a **`-8°` Diagonal muted-gold Slash Wipe (`fireSlashWipe(at)`)**.
     - Build **100% distinct episode-specific GSAP frames** per concept (e.g., `3-Step Numbered Roadmap` with `expo.out` slide, `Myth vs Truth + USD ⟷ XAU Inverse Scale`, `Dual AI vs TradingView Chart Match`, `Head-to-Head VS Cards`, `50% / 50% Animated Progress Split Bar`).
   - **Archetype 6 · Real Moving Chart Cutaways + Pixel-Locked TikTok Ending CTA Motion:**
     - Pull real moving `XAUUSD` M5/M15 candle cutaways via `tools/footage_catalog.py search --channel MYPASAKON` (`broker=NONE` unless matching the episode's sponsor) so pure voice stretches never stall.
     - In the closing `6–8s`, fire `ctaSave` (`955, 1538`) and `ctaFollow` (`955, 1122`) from `CMO_Procedure_TikTok_CTAMotion` recolored in `MYPASAKON` muted gold (`#E4C68B`), keeping `.bl-legal` standing at `top = 1668px` and spoken `.cap` cards at `cy = 1375px` (`left: 90px, right: 130px`).

3. **Mix Curated 17-Pack SFX + `-24.0 dB` Sidechain-Ducked BGM (`-14.0 LUFS`).**
   - Pre-roll align sparse, purposeful SFX from `Assets/BlackLiquidity/sfx-mass-pack/curated-48k/manifest.json` (`t_start = t_visual - peak_time_ms / 1000`, `CMO_Standard_EditorSFX`), mix `BL07` (`104 BPM Sniper-Execution`) or situation-matched track via `tools/bgm_bed.py --ceiling-db -24.0 --speech-duck-db -3.0 --fade-in 4.0 --fade-out 4.0`, and master to **`-14.0 LUFS` / `-1.5 dBTP`**.

4. **Verify via `verify-cut` + `4×2` iPhone TikTok Viewer UI Simulation Sheet.**
   - Run `tools/mypasakon_audio_trim.py verify-cut --video <final.mp4> --audio <trimmed.mp3>`.
   - Composite 8 spread frames (including Hook, Composite, Headroom, Screen+PiP, Infographic, Dual Chart, and Ending CTA) onto the real iPhone TikTok viewer screenshot (`scale = 933/1920`, `54.34px` side crop, right-rail icons blended on top) and inspect via `read_file` before raising `gate2_video` on `/run`.

## Reusable modules

Open the [MYPASAKON editing module palette](references/modular-palette.md) before assembling an episode. It specifies the source templates, selection by beat, and the short-sample approval for each new module. Confirm sponsor status before choosing logos, CTA or tie-in. A regular MYPASAKON lesson can use neutral footage and end on the teaching point.

## Verify

```bash
/Users/gob/MoonieXHQ/Agents/Core/.venv/bin/python /Users/gob/MoonieXHQ/Agents/Core/tools/mypasakon_audio_trim.py verify-cut \
  --video <final.mp4> --audio <trimmed.mp3> --sheet <qc_sheet.jpg>
```
Done looks like: `verify-cut` prints `"ok": true` (`1080×1920`, `30.0 fps`, `-16.5..-11.5 LUFS`), visual inspection of the `4×2` iPhone TikTok UI Simulation Sheet confirms zero face/beanie overlap, zero TikTok right-rail/caption collision, zero desktop Dock/Launchpad leaks, and bullseye CTA ring alignment, and every screen-recording highlight box passes the `callout_boxes_qc.jpg` (`[t_in, t_mid, t_out]` zoomed crop) pixel-alignment gate (`CMO_Procedure_BlackLiquidity_Cut` §5a.4 item 9, CEO `Q-20261217-1500-36c6`).

## Field notes
- 2026-11-25 [WRONG] Static cyber-HUD boxes (`Style A` 50/50 split & bottom `y=1610` chest subtitles) rejected on `Q-20261125-1144-8cf6` (`"ยังไม่ใช่ Style Mypasakon ที่ฉันอยากได้นะ ลองหาคลิป Viral อื่นๆ มาตัดตาม ... อีกอย่างคือ Skill ของ Black Liquidity ทำไว้ดีมากๆ เอาใช้และปรับให้เข้ากับเรา"`); measured 5 real `@mypasakon` viral hits (`228.7K`, `107.7K`, `84.6K`, `59.4K`, `45.4K`) and fused headroom talking-head + RVM cutout composite + circular PiP with BL V7.8 GSAP/HyperFrames motion · evidence: Q-20261125-1144-8cf6 · status: promoted
- 2026-11-25 [WRONG] Fixed-box non-uniform desktop crops (`1960×1440` squashed into `964×760` with no full-screen establish, slicing Thai paragraph edges and leaving right-column targets off-center) rejected on `Q-20261125-1324-fa7a` (`"ส่วนอื่นๆ ดีหมดแล้ว ยกเว้นแต่ภาพ จอจริง จาก footage ที่มาจากในคอม ... แสดงเต็มจอ ให้คนได้เห็นว่าจอจริงเป็นยังไง และ ใช้การ zoom เข้าในจุดที่ mouse และ ฉันพูดถึง ... เว้นพื้นที่ให้เห็นรอบข้างบ้าง ... ให้มันเป็น center จริง"`); replaced with `smart_screen_camera` (`1:1` uniform Full-Screen Establish -> `cubic_in_out` True-Center zoom at `x=540` with measured column margins + source-locked spotlight frame) · evidence: Q-20261125-1324-fa7a · status: promoted
- 2026-11-26 [WRONG] Circular PiP crop `[x=110..970, y=340..1200]` sliced across the host's lower mouth/chin (`y_chin=1365`) and placed the ring over his jaw (`Q-20261125-1618-f177`: `"ภาพ 15s ในวงกลม พยายามทำให้หน้าของฉันอยู่ center และไม่มีส่วนของกรอบวงกลม ทับหน้าฉันจะดีมากนะ"`); replaced with `304×304px` circle fed by a `1340×1340px` mirror-padded square centered on `(head_cx=505, head_cy=815)` with zero border overlap · evidence: Q-20261125-1618-f177, Q-20261126-1038-beb0 · status: promoted
- 2026-11-26 [MISSING] §Rule 6 `Omni 1.2 Flash` `1080p` winter knit sweater + sharp studio restyle & `sync-omni` phase lock — CEO approved upgrading all `15s` Lipsync clips via `tools/flow_shoot_card.py --model "Omni 1.2 Flash"` (`<VIDEO_REF_0>`, `12 cr` measured on `4s` `1080p`) and aligning the `+292.7ms` Flow lead-in via `tools/mypasakon_audio_trim.py sync-omni` (`"ผ่านเลย! บรรจุเข้า MYPASAKON Workflow ใช้กับคลิปจริงทุกตอน"`) · evidence: RUN-20261126-1015-8e87, Q-20261126-1038-beb0 · status: promoted
- 2026-12-18 [MISSING] §Rule 7 Partner Link & Code Iron Rule — banned displaying or speaking any partner link/code in video (`"เดี๋ยวแอดมินส่งให้"` only; 100% mosaic if typed in tutorial footage), banned all links in public captions/descriptions/comments (Linktree on Bio is the sole public exception), and restricted link/code delivery strictly to 1-on-1 private Inbox when the user messages first · evidence: CEO ruling 2026-12-18 00:24 TH → §Channel-Specific Rules item 7 · status: promoted
- 2026-12-17 [MISSING] §Rule 4 / §Verify — linked `CMO_Standard_IOSAppIcons` (`tools/ios_app_icons.py check`, 30-day freshness check) and the `callout_boxes_qc.jpg` screen-recording callout box alignment gate across MYPASAKON & BLACK LIQUIDITY · evidence: Q-20261217-1500-3f68, Q-20261217-1500-36c6 → §Channel-Specific Rules 4, §Verify · status: promoted
- 2026-12-19 [MISSING] §Rule 9 — codified Selective Smart Audio Overlap J-Cut (`--pace-mode smart-overlap --overlap-ms 135` via `tools/mypasakon_voice_master.py`) paired with 6 Protected No-J-Cut Hold Zones (`3-2-1` countdowns/thinking beats, shock-number reveals, rhetorical questions, live UI button-tap callouts, hook-end whoosh reset, and closing CTA) across MYPASAKON and BLACK LIQUIDITY · evidence: Q-20261219-1234-5a11, CEO ruling 2026-12-19 19:43 TH → §Channel-Specific Rules 9 · status: promoted
