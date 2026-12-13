---
name: CMO_Standard_JadeTally_ChannelDNA
kind: standard
description: 'STANDARD — Global Low-Text Emerald-Jade UI/UX, Chinese-first floating brush nameplates, English-primary emerald time-jump screens, full-frame prologue/recap borders, 6-language covers (full S1 Thai scale + Global Low-Text), 6-language Viral-Hook Topics, 10-voice cast dubbing, and 100% native 1.0x zero-slow/zero-freeze 24fps assembly (<=1s trim) for Jade Tally (@JadeTally). Trigger on /CMO_Standard_JadeTally_ChannelDNA, "ธีมช่อง Jade Tally", "กรอบ UIUX Jade Tally", "ป้ายชื่อตัวละคร Jade Tally", "ปกคลิป Jade Tally", "ตั้งชื่อคลิป Jade Tally", "Topic Jade Tally", "พากย์แยกเสียง Jade Tally".'
owner: CMO
audience: [cmo, cto, project_head, video_editor, script_writer, developer]
created_by: agent
author: {role: project_head, date: "2026-12-06"}
improved_by:
  - {role: project_head, date: "2026-12-06", what: "§2.5 rotating endscreen backgrounds (Q-20261109-0459-262f), §3 6-language Cover + A/B test + Viral-Hook Topic matrix, §4 10-voice 6-language cast dubbing (Q-20261128-1754-bb24), zero-drift 24fps tpad+trim formula, and YouTube Studio publish checklist (F_JwTxYMXZA)"}
  - {role: project_head, date: "2026-12-13", what: "§4.2 [SUPERSEDED 2026-12-13] replaced tpad/slow-stretch with 100% native 1.0x animation continuity formula (Video >= Voice, 0 slow/fast-forward/freeze, <=1.0s head/tail trim, post-voice 1.0x visual follow-through); §3.1 recorded measured 6-day S2 EP01 A/B tie (#1 Full-Scale S1 Big Thai 74px/84px 35.8% = #1 Global Low-Text 35.8% > iQIYI Poster 28.5%)"}
aka: []
---

# What a good Jade Tally (`@JadeTally`) Global Low-Text Emerald-Jade UI/UX & Cover package is

Defines the unified **Global Low-Text Imperial Emerald-Jade & Burnished Gold** visual identity for **Jade Tally** (`@JadeTally`, `1920×1080 @ 24fps` video + `1280×720` multi-language covers + `2560×1440` banner), approved across CEO rulings `Q-20261206-0806-a941`, `Q-20261206-1212-93dc`, `Q-20261206-1251-52c1`, and `Q-20261206-1354-906f` (2026-12-06). Binding production and backup rules live in `CMO_Rules_JadeTally_Production`.

## When to invoke / when NOT to

- **Invoke** whenever building thumbnails/covers, episode `Topics` (`Titles`), channel banners, descriptions, character introduction nameplates, time-jump divider screens, `EP01` Prologue framing, `EP02+` Recap framing, channel watermarks, or endframes for **Jade Tally (`@JadeTally`)**.
- **Do NOT invoke** for `MYPASAKON` (`CMO_Standard_MYPASAKON_NeonDNA`), `BLACK LIQUIDITY` (`CMO_Workflow_BlackLiquidity`), or `ILAG` moral drama (`CTO_ILAG_LakornTheme`).
- **Refusal precondition:** Refuse to ship any Jade Tally cover, metadata pack, or episode overlay if:
  1. Any channel UI element uses **blue/navy** (`#1E2D52`, `#1D54C4`) instead of the **Jade Tally Emerald-Green & Imperial Gold palette**;
  2. Any video overlay or nameplate is Thai-centric or cluttered with long role sentences instead of **Global Low-Text**;
  3. `EP01` lacks the **Full-Frame `16:9` Jade-Gold Prologue Border (`[3B]`)** or `EP02+` lacks the **Rounded `16:9` Jade Memory Window (`[4B]`)**;
  4. Any episode is missing **any of the 6 localized Covers (`TH, VI, EN, ZH-TW, ZH-CN, ES`)** or **any of the 6 Viral Story-Hook `Topics` (`Titles`)**, or uses a flat series-name-only title with no dramatic story hook (`CMO_Rules_JadeTally_Production` rule 5);
  5. Any video beat uses **fast-forwarding (`กอ`), slow-motion stretching (`Slow` / `setpts != 1.0`), or end-frame freezing (`หยุดช่วงท้าย` / `tpad=stop_mode=clone`)**, or trims more than `1.0s` (`24` frames) off a rendered clip (`CMO_Rules_JadeTally_Production` rule 8).

## The spec

### 1. Canonical Jade Tally Brand Color Tokens

| Token | Hex / RGBA | Usage |
|---|---|---|
| **Signature Jade Green** | `#00C875` → `#085A40` | Top-left `[JT] MULTI-AUDIO` pill, crest borders, Chinese clan seal stamp, active glow |
| **Deep Jade Mist** | `#0C5940` → `#020F0A` | Emerald Mist Ring time-jump divider screen (`[2B]`), soft feathered shadow behind floating brush text |
| **Celadon Jade Mint** | `#A7F3D0` / `#D5FFF0` | Secondary localized name token (`ไทย`) and clean international subtitles |
| **Burnished Imperial Gold** | `#FFE082` / `#D4A237` | `JT` seal ring, `16:9` Prologue/Recap corner brackets, Chinese calligraphy gradient, `EP 01` badge |
| **Ivory Jade White** | `#FFFFFF` / `#FFF8E1` | Primary Chinese brush calligraphy, English time-jump headline, `JADE TALLY` wordmark |

### 2. In-Video Global Low-Text UI/UX Architecture (`1920×1080 @ 24fps`)

1. **Character Introduction Nameplate — `Style C` Frameless Floating Calligraphy (`Q-20261206-1212-93dc`):**
   - **Zero opaque box:** Soft feathered radial dark-jade glow (`rgba(3,22,16,0.84)` fading smoothly to `0%` alpha before its bounding edge) at lower-left (`x=80, bottom=86`), never blocking 3D artwork.
   - **Hero Row (Chinese-First because it is a Chinese Donghua series):** Giant `94px` `'Ma Shan Zheng'` / `'Noto Serif TC'` gold-ivory brush characters (`趙無極`, `蘇瑤`, `白雲霄`, `蓮華`, `白辰`, `孟武`) + `42×42px` `#00C875` / `#FDE68A` square jade clan seal (`[趙]`, `[蘇]`, `[白]`, `[蓮]`, `[孟]`).
   - **Divider:** `140px` `#00C875` glowing jade bar flowing into a `420px` `#F3CA68` → transparent gold hairline.
   - **Low-Text Multi-Language Row (Names ONLY, zero long role prose):** **`EN` (`Cinzel 23px #FFF`) `|` `TH` (`Kanit 24px #A7F3D0`) `|` `VI` (`Be Vietnam Pro 22px #FDE68A` authentic Hán-Việt)** — e.g. `BAI YUNXIAO | ไป๋อวิ๋นเซียว | BẠCH VÂN TIÊU`.
2. **Time-Jump / Scene Divider Emerald Screen — `Style 2B` Celestial Jade Mist Ring (`Q-20261206-1251-52c1`):**
   - Full `1920×1080` deep radial emerald mist (`#0C5940` → `#020F0A`) with subtle concentric dashed gold/jade rings (`680px` & `540px`) in the center, crossfaded for `~2.6s` at major time/location shifts (`20 YEARS AGO`, `DAY 1 · 7 DAYS LEFT`, `3 DAYS EARLIER`, `DAY 3 · MIDNIGHT`, `THE FINAL NIGHT`).
   - **Centered English Primary Headline (`96px Plus Jakarta Sans Black #FFF`):** e.g. **`20 YEARS AGO`**.
   - **Centered Multi-Language Glass Capsule underneath:** **`二十年前  |  20 ปีก่อนหน้า  |  20 NĂM TRƯỚC  |  HACE 20 AÑOS`**.
3. **`EP01` Opening Prologue Frame — `Style 3B` Full-Frame `16:9` Jade-Gold Border (`Q-20261206-1251-52c1`):**
   - Full `1920×1080` picture (no black letterbox bars cropping the image), framed by a `2.5px` `#00C875` + inner `#D4A237` border at `22px` inset with `4px` `#FFE082` corner brackets + top-center crest **`[JT] PROLOGUE ◆ 序幕 · บทนำ · MỞ ĐẦU`**. Retracts cleanly when chronological Act 1 begins.
4. **`EP02+` "Previously On" Recap Frame — `Style 4B` Rounded Jade Window `16:9` (`Q-20261206-1251-52c1`):**
   - Full `1920×1080` picture framed by a `26px`-radius `#FFE082` / `#00C875` memory vignette window + top-center crest **`[JT] PREVIOUSLY ON ◆ 前情提要 · ความเดิม · TẬP TRƯỚC`**.
5. **Top-Right Corner Bug & `8.0s` Universal Icon-Only Endscreen (`Q-20261109-0459-262f`):**
   - Subtle `[JT] JADE TALLY` emerald capsule (`top=30, right=38`) during main story, and `8.0s` zero-text icon-driven Emerald Endscreen (`⏭` Next EP card slot, `☰▶` Series Playlist slot, `🔔+` Subscribe emblem, `🎧 ⚙ 🔊` + 6 language flags).
   - **Rotating Background Plates (`Q-20261109-0459-262f`):** Keep the icon-only Emerald-Gold HUD layout identical, while rotating dark-emerald tinted 3D story plates (palace, celestial abacus, sky-bridge, cliffhanger vista) across episodes so endscreens stay visually fresh (*CEO ruling: "end screen สามารถใส่พื้นหลังได้หลายๆ แบบ สลับๆ ไปได้ ไม่ต้องเจาะจงว่าต้องใช้อันนี้เท่านั้น"*).

### 3. Mandatory 6-Language Cover Matrix, Thumbnail A/B Spec, & 6-Language Viral-Hook `Topic` (`Title`) System (`Q-20261206-1251-52c1`, `Q-20261206-1354-906f` & CEO rulings `2026-12-06`)

Binding release gate lives in `CMO_Rules_JadeTally_Production` rule 5; this section defines the exact deliverable spec for all 6 covers and all 6 `Topics` (`Titles`).

1. **6-Language Cover Deliverable Pack (`1280×720`, `< 2 MB` JPEG per file) + Primary Thumbnail A/B Test:**
   - Every episode (`EP01`..`Final` + `Full Movie`) produces **6 localized cover files** uploaded to their matching YouTube Studio `/translations` rows (`cover_TH.jpg`, `cover_VI.jpg`, `cover_EN.jpg`, `cover_ZHTW.jpg`, `cover_ZHCN.jpg`, `cover_ES.jpg`):
     - **Visual composition (Global Low-Text base):** Full-bleed high-contrast 3D hero key-art on the right (`faces & action focal point in right 60%`), dark-emerald readability vignette on the left, top-right `[JT] JADE TALLY` capsule, bottom-left giant `108px` Imperial Chinese Series Title (`太陽神殿` / `玉算天機`) + burnished gold `EP <NN>` (`or FULL MOVIE`) badge + localized subtitle/dub pill:
       - `EN` (Global): `[JT] MULTI-AUDIO · 6 DUBS` + `THE CELESTIAL ODYSSEY`
       - `TH`: `[JT] พากย์ไทย · 6 ภาษา` + Thai series subtitle (`มหาศึกคืนบัลลังก์สุริยัน`)
       - `VI`: `[JT] THUYẾT MINH · 6 NGÔN NGỮ` + Hán-Việt series subtitle (`ĐẾ VƯƠNG THÁI DƯƠNG`)
       - `ZH-TW`: `[JT] 多語配音 · 國語原聲` + Traditional subtitle
       - `ZH-CN`: `[JT] 多语配音 · 国语原声` + Simplified subtitle
       - `ES`: `[JT] MULTI-AUDIO · ESPAÑOL` + Spanish series subtitle (`LA ODISEA CELESTIAL`)
   - **Primary `TH` Slot Full-Scale Typography & Measured A/B Benchmark (`F_JwTxYMXZA`, `2026-12-07..13`):**
     - On `S2 EP01` (`1,400+` views, 6-day YouTube `Test & Compare` completed `2026-12-10`), **Full-Scale Series-1 Big Thai Hook (`35.8%` Watch-Time Share)** and **Global Low-Text (`35.8%` Watch-Time Share)** tied for **`#1`**, outperforming `@iQIYIAnimeThailand` Poster (`28.5%`) by `+7.3 pp`.
     - Whenever rendering the Series-1 Big Thai Hook cover (`TH` primary / 2-way tiebreaker), lock typography & badges 1:1 to Series 1 (`EP06`/`EPFULL`): `74px` white Line 1 + `84px` `#FFC400` gold Line 2 (`Kanit Black`, `15px/16px` `#050807` stroke), `41px` `พากย์ไทย` crimson ribbon, `37px` top emerald pill, `96×96px` `JT` logo + `28px` `EP.<NN>` pill, `238×238px` circular zoom inset, and `11px` `#00E085` emerald rim — while serving localized Global Low-Text covers across all 5 foreign `/translations` rows (`EN, VI, ZH-TW, ZH-CN, ES`).

2. **6-Language Viral Story-Hook `Topic` (`Title`) Formula (Preserving Series 1's Proven CTR Engine):**
   - **Core principle:** In-video visuals stay **Global Low-Text**, while YouTube `Titles` (`Topics`) do the heavy storytelling click-work per language! Because YouTube automatically serves localized `/translations` titles to `VI, EN, ZH-TW, ZH-CN, ES` viewers and serves the primary `TH` title to `73.8%` Thai viewers, **every single language row MUST carry a dramatic 1-sentence story hook + dub tag + series/episode identifier** (never a bare series name alone):

   | Slot / Row | Mandatory `Topic` (`Title`) Formula (`<= 95 chars`) | Verified Live Benchmark (`S2 EP01` `F_JwTxYMXZA`) |
   |---|---|---|
   | **`TH` (Primary)** | `[พากย์ไทย] <ปมดราม่า/จุดหักมุมสุดขีดของตอนนี้>! \| <ชื่อเรื่องไทย> EP<NN> · <ชื่อจีน>` | `[พากย์ไทย] ถูกลบความจำ จอมทัพตื่นขึ้นมาช่วยลูกเมีย! \| มหาศึกคืนบัลลังก์สุริยัน EP01 · 太陽神殿` |
   | **`VI` (`/translations`)** | `[THUYẾT MINH] <Hook kịch tính 1 câu>! \| <Tên truyện Hán-Việt> EP<NN>` | `[THUYẾT MINH] Bị chuốc trà quên vợ con, chiến thần tỉnh lại! \| Đế Vương Thái Dương EP01` |
   | **`EN` (`/translations`)** | `<1-Sentence High-Stakes Story Hook>! [Multi-Audio] \| <English Series Title> EP<NN>` | `Poisoned to Forget His Family, the Marshal Wakes! [Multi-Audio] \| The Celestial Odyssey EP01` |
   | **`ZH-TW` (`/translations`)** | `第<NN>集｜<高張力劇情鉤子>！ \| <中文劇名> EP<NN>【3D國漫】` | `第01集｜失憶戰神被困仙島，斷槍刺掌喚醒記憶！ \| 太陽神殿 EP01【3D國漫】` |
   | **`ZH-CN` (`/translations`)** | `第<NN>集｜<高张力剧情钩子>！ \| <中文剧名> EP<NN>【3D国漫】` | `第01集｜失忆战神被困仙岛，断枪刺掌唤醒记忆！ \| 太阳神殿 EP01【3D国漫】` |
   | **`ES` (`/translations`)** | `¡<Gancho dramático de 1 frase>! [Español] \| <Título en Español> EP<NN>` | `¡Le borran la memoria y el mariscal despierta! [Español] \| La Odisea Celestial EP01` |

   - **Full Compilation Movie (`EP01-06 เต็มเรื่อง`) Adaptation:** Replace `EP<NN>` with `เต็มเรื่อง (EP01-06 จบบริบูรณ์)` / `FULL MOVIE [Complete Series]` / `TRỌN BỘ FULL` / `全集大結局` / `PELÍCULA COMPLETA` while keeping the series' strongest dramatic hook in front.

3. **Channel Banner (`2560×1440`) & 6-Language Concise Descriptions:**
   - Safe-zone (`1546×423`) centered `JT` Emerald-Gold Emblem + **`JADE TALLY 玉算天機`** + **`ORIGINAL 3D DONGHUA · MULTI-AUDIO: 中文 · EN · VI · TH · ES`**.
   - Every language's episode description stays concise Low-Text: `2-line` localized cliffhanger hook + `🎧 Audio Track` switch instruction + `00:00` Chapter timestamps (`00:00 Prologue / Previously On` -> acts) + `5` targeted tags (`#JadeTally #Donghua #3DAnimation` + 2 localized genre tags).

### 4. Multi-Voice Cast Architecture, Zero-Drift `24fps` Assembly, & YouTube Studio Publish Mechanics (`Q-20261128-1754-bb24` & `Q-20261206-1354-906f`)

1. **10-Voice Theatrical Cast Mapping Across All 6 Languages (`Q-20261128-1722-5cce` & `Q-20261128-1754-bb24`):**
   - Assign distinct persona-matched TTS voices across all 6 languages (`TH, VI, EN, ZH-TW, ZH-CN, ES`) for: **(1) Epic Narrator**, **(2) Male Protagonist** (steady baritone), **(3) Female Lead / Wife** (warm emotional soprano), **(4) Youth / Son**, **(5) Main Villain / Emperor** (resonant bass), **(6) Rival / Sorceress**, **(7) Loyal General**, and **(8–10) Elders / Guards / Messengers**.
   - Render and pad/time-fit every beat (`B01`..`B<N>`) so all 6 language `.m4a` tracks (`AAC 192kbps 48kHz`) have **identical beat boundaries and identical total duration** at `1.0x` natural pacing (`9–11` Thai chars/s), mixed over subtle cinematic donghua BGM (`-22 dB` under speech) and sword/magic SFX.

2. **100% Native `1.0x` Animation Continuity & Zero-Drift `24fps` Beat Assembly (`CMO_Rules_JadeTally_Production` Rule 8, CEO Rulings `2026-12-13`):**
   - **`[SUPERSEDED 2026-12-13]`** Former `tpad=stop_mode=clone` / `setpts` stretch formula is retired per CEO ruling (*"คลิปที่ Render ต้องไม่มีการ กอ หรือ Slow หรือ หยุดช่วงท้ายเลย ... Video คลิปต้องยาวเพียงพอ ให้เสียงบรรยาย ได้ ถ้า Video คลิปยาวเกินไป Diff ได้ไม่เกิน 1 วิ เพื่อตัดช่วงท้าย หรือช่วงต้นออกได้ เสียงสามารถ เล่าจบแล้ว ภาพค่อยบรรยาย จนจบได้"*).
   - **Step A — Size Native `1.0x` Footage to Cover Every Beat (`F_native >= F_beat`, `0 <= Diff <= 24` frames = `1.0s`):**
     - On MiniMax H3 (`24fps`, `5 + 17k` trained frame grid: `107, 124, 141, 158, 175, 192, 209, 226, 243, 260, 277, 294, 311, 328, 345, 362` frames = `4.46s..15.08s`, grid step `17` frames = `0.708s < 1.0s`), choose `1–3` consecutive camera angles (`Shot 1` primary character action + `Shot 2/3` reverse reaction / wide follow-through in the same scene, passing explicit character + location plates and avoiding loose substring ref matches like `"RAM"` inside `"FRAMING"`) whose native `1.0x` frame sum `F_native` satisfies `0 <= F_native - F_beat <= 24` frames (`<= 1.0s`).
   - **Step B — Assemble Strictly at `1.0x` (`setpts=PTS-STARTPTS`, Zero `tpad`, Trim `<= 24` Frames):**
     - Assert `avail_24fps_frames >= target_frames` and `avail_24fps_frames - target_frames <= 24` (`<= 1.0s`) on every clip; encode with pure `1.0x` trim only:
       `fps=24,scale=1920:1080:flags=lanczos,trim=start_frame={head_trim}:end_frame={head_trim + target_frames},setpts=PTS-STARTPTS,format=yuv420p`
     - Place each language's `1.0x` voiceover at the beat's exact `start_frame / 24.0` boundary: when a shorter language track finishes speaking early, the continuous `1.0x` 3D animation + BGM/SFX score carries the remaining seconds smoothly until the next beat cut. Assert `ffprobe` `nb_frames == expected_total_frames` (`< 0.02s` drift) before muxing.

3. **YouTube Studio Draft-Completion & Multi-Audio Upload Mechanics (`F_JwTxYMXZA` Verified):**
   - **Complete the 3-step upload wizard first:** A newly uploaded video sits in `ฉบับร่าง` (`Draft`), where `/edit` disables Thumbnail `Test & Compare` (`"ไม่มีสิทธิ์"`) and hides the visibility selector. Always advance through `แก้ไขฉบับร่าง -> ถัดไป ×3 -> บันทึก/เผยแพร่` first.
   - **13-Second `.m4a` Upload Settle on `/translations`:** After attaching a foreign `.m4a` audio track in the `/video/<id>/translations` dialog, wait `>= 13s` and verify `"%"` and `"กำลังอัปโหลด"` are no longer in the dialog text before clicking `เผยแพร่` (clicking early drops the audio track and saves `audio: "–"`).
   - **Clean Channel Drafts:** Whenever a revised master (`e.g. V6`) replaces an earlier upload, lock all superseded uploads to `ส่วนตัว` (`Private`) in the same turn.

## The check

Before publishing any episode — and again **before starting production on the next episode** (`CMO_Rules_JadeTally_Production` rule 5) — verify all 4 gates:
1. **Zero Blue UI & Zero Rectangular Glow Clipping:** Every UI element is Emerald-Jade & Gold; `Style C` floating brush nameplates feather to `0%` alpha with no visible box edge.
2. **Language Priority Inside Video:** Character nameplates lead with **Chinese** (`Style C`); green time-jump divider screens lead with **English** (`Style 2B`); `[3B]` (`EP01` Prologue) or `[4B]` (`EP02+` Recap) frames the opening segment cleanly.
3. **100% Native `1.0x` Animation & Audio Lock (`0` Slow, `0` Speed-Up, `0` Tail-Freeze):** Every beat has `F_native >= F_beat` with `<= 1.0s` (`<= 24` frames) head/tail trim, `0` `tpad` freeze frames, `0` `setpts` speed changes, and `ffprobe` video `nb_frames` matches all 6 `1.0x` audio tracks (`TH, VI, EN, ZH-TW, ZH-CN, ES`) to within `< 0.02s`.
4. **Live 6-Language YouTube Studio `/translations` Readback (`6/6` Complete):** Capture a live screenshot of `/video/<id>/translations` confirming all **6 rows (`TH, VI, EN, ZH-TW, ZH-CN, ES`)** have:
   - Published **Viral-Hook `Topic` (`Title`)** + concise **Description** (`เผยแพร่แล้ว`);
   - Uploaded **Localized `Cover`** (`mqdefault_<lang>.jpg` on all 5 foreign rows + active A/B Test or winning cover on `TH`);
   - Published **`1.0x` Audio Track** (`เผยแพร่แล้ว` or `กำลังประมวลผล...`, NEVER `–`).

## Good vs bad

- **Good (Approved V6 Global Low-Text Video + 6-Language Viral-Hook Metadata System, `F_JwTxYMXZA` 2026-12-06):**
  - **Video UI:** `Style C` frameless floating Chinese brush nameplates (`白雲霄 [白] | BAI YUNXIAO | ไป๋อวิ๋นเซียว | BẠCH VÂN TIÊU`), `Style 2B` emerald mist time-jump screens (`20 YEARS AGO`), `Style 3B`/`4B` full-frame `16:9` Prologue/Recap borders.
  - **Covers & Topics (`6/6` Languages):** Primary `TH` Title `[พากย์ไทย] ถูกลบความจำ จอมทัพตื่นขึ้นมาช่วยลูกเมีย! | มหาศึกคืนบัลลังก์สุริยัน EP01 · 太陽神殿` with 3-Way Thumbnail A/B Test + `5/5` localized foreign Viral-Hook Titles, localized `1280×720` covers, and `1.0x` `.m4a` dubs verified live on `/translations`.
- **Bad (Rejected 2026-12-06):**
  - Blue UI elements (`#1D54C4`); Thai-heavy opaque nameplate boxes with 10-word Thai role descriptions; bare flat YouTube Title `太陽神殿 · EP01 | THE CELESTIAL ODYSSEY` on the primary `TH` slot with zero story hook; missing foreign covers or `audio: "–"` from clicking publish before `.m4a` upload finishes.

## Field notes

- `2026-12-13` · `project_head-agy-f22cf62a` (`CnDrama` `S2 EP02`) · **Evidence (§4.2 & §3.1):** Retired `tpad=stop_mode=clone` / `setpts` speed-stretch per CEO ruling (`2026-12-13`, *"คลิปที่ Render ต้องไม่มีการ กอ หรือ Slow หรือ หยุดช่วงท้ายเลย ... Diff ได้ไม่เกิน 1 วิ"*). Also caught a substring trap where `"RAM" in vis_prompt.upper()` matched `"IMAX FRAMING"` on `_P2` cutaways; documented explicit character/location ref pairing + `5 + 17k` H3 native `1.0x` sizing (`max diff 0.686s <= 1.0s`) and `S2 EP01` 6-day A/B test winner (`35.8%` vs `35.8%` vs `28.5%`).
