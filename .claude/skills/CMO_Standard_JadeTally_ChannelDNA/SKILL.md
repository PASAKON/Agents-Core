---
name: CMO_Standard_JadeTally_ChannelDNA
kind: standard
description: 'STANDARD — Global Low-Text Emerald-Jade UI/UX, Chinese-first floating brush nameplates, English-primary emerald time-jump screens, full-frame prologue/recap borders, and global covers for Jade Tally (@JadeTally). Trigger on /CMO_Standard_JadeTally_ChannelDNA, "ธีมช่อง Jade Tally", "กรอบ UIUX Jade Tally", "ป้ายชื่อตัวละคร Jade Tally".'
owner: CMO
audience: [cmo, cto, project_head, video_editor, script_writer, developer]
created_by: agent
author: {role: project_head, date: "2026-12-06"}
improved_by: []
aka: []
---

# What a good Jade Tally (`@JadeTally`) Global Low-Text Emerald-Jade UI/UX & Cover package is

Defines the unified **Global Low-Text Imperial Emerald-Jade & Burnished Gold** visual identity for **Jade Tally** (`@JadeTally`, `1920×1080 @ 24fps` video + `1280×720` multi-language covers + `2560×1440` banner), approved across CEO rulings `Q-20261206-0806-a941`, `Q-20261206-1212-93dc`, `Q-20261206-1251-52c1`, and `Q-20261206-1354-906f` (2026-12-06). Binding production and backup rules live in `CMO_Rules_JadeTally_Production`.

## When to invoke / when NOT to

- **Invoke** whenever building thumbnails, channel banners, descriptions, character introduction nameplates, time-jump divider screens, `EP01` Prologue framing, `EP02+` Recap framing, channel watermarks, or endframes for **Jade Tally (`@JadeTally`)**.
- **Do NOT invoke** for `MYPASAKON` (`CMO_Standard_MYPASAKON_NeonDNA`), `BLACK LIQUIDITY` (`CMO_Workflow_BlackLiquidity`), or `ILAG` moral drama (`CTO_ILAG_LakornTheme`).
- **Refusal precondition:** Refuse to ship any Jade Tally cover or episode overlay if:
  1. Any channel UI element uses **blue/navy** (`#1E2D52`, `#1D54C4`) instead of the **Jade Tally Emerald-Green & Imperial Gold palette**;
  2. Any video overlay or nameplate is Thai-centric or cluttered with long role sentences instead of **Global Low-Text**;
  3. `EP01` lacks the **Full-Frame `16:9` Jade-Gold Prologue Border (`[3B]`)** or `EP02+` lacks the **Rounded `16:9` Jade Memory Window (`[4B]`)**.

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
5. **Top-Right Corner Bug & `8.0s` Universal Icon-Only Endscreen:**
   - Subtle `[JT] JADE TALLY` emerald capsule (`top=30, right=38`) during main story, and `8.0s` zero-text icon-driven Emerald Abacus Endscreen (`⏭`, `☰▶`, `🔔+`, `🎧 ⚙ 🔊` + flags).

### 3. Global Low-Text Cover, Channel Banner, & Metadata System (`Q-20261206-1251-52c1` & `Q-20261206-1354-906f`)

1. **YouTube Thumbnails (`1280×720` Global Low-Text):**
   - Full-bleed 3D hero render on the right; dark-emerald readability gradient on the left.
   - **Top-Left Emerald Pill:** `[JT] MULTI-AUDIO · 6 DUBS` (default/global) or subtle localized audio tag (`MULTI-AUDIO · THAI DUB`, `MULTI-AUDIO · THUYẾT MINH`, `多語配音 · 國語原聲`, `MULTI-AUDIO · ESPAÑOL`).
   - **Top-Right Lockup:** `[JT] JADE TALLY` emerald-gold capsule.
   - **Bottom-Left Hero Typography:** Giant `108px` Imperial Chinese Series Title (`太陽神殿` / `玉算天機`) above a gold `EP 01` badge + compact `Cinzel` English title (`THE CELESTIAL ODYSSEY`).
2. **Channel Banner (`2560×1440`) & Channel Bio:**
   - Safe-zone (`1546×423`) centered `JT` Emerald-Gold Emblem + **`JADE TALLY 玉算天機`** + **`ORIGINAL 3D DONGHUA · MULTI-AUDIO: 中文 · EN · VI · TH · ES`**.
   - Channel Bio & episode descriptions stay concise, international Low-Text (`2-line` hook + `🎧 Audio Track` switch line + `00:00` Chapters + `5` hashtags).

## The check

Before publishing any episode, build and inspect the 8-spot Master QC sheet + Cover board by eye:
1. **Zero Blue UI & Zero Rectangular Glow Clipping:** Every UI element is Emerald-Jade & Gold; `Style C` floating brush nameplates feather to `0%` alpha with no visible box edge.
2. **Language Priority:** Character nameplates lead with **Chinese** (`Style C`); green time-jump divider screens lead with **English** (`Style 2B`); covers lead with **3D art + Chinese calligraphy + `EP NN` + `MULTI-AUDIO`**.
3. **Frame & Audio Lock:** `ffprobe` video `nb_frames` matches the 6-language `1.0x` audio master to within `< 0.02s`.

## Good vs bad

- **Good (Approved V6 Global Low-Text System, 2026-12-06):**
  - `Style C` frameless floating Chinese brush nameplates (`白雲霄 [白] | BAI YUNXIAO | ไป๋อวิ๋นเซียว | BẠCH VÂN TIÊU`), `Style 2B` emerald mist time-jump screens (`20 YEARS AGO`), `Style 3B`/`4B` full-frame `16:9` Prologue/Recap borders, and `太陽神殿 · EP 01 · MULTI-AUDIO` covers.
- **Bad (Rejected 2026-12-06):**
  - Blue UI elements (`#1D54C4`); Thai-heavy opaque nameplate boxes with 10-word Thai role descriptions; long Thai explanation sentences on Prologue bars; Thai-only channel banner/bio.

## Field notes
