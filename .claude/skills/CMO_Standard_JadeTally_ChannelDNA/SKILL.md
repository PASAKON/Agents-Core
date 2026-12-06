---
name: CMO_Standard_JadeTally_ChannelDNA
kind: standard
description: 'STANDARD — Emerald-Jade (@iQIYIAnimeThailand-modeled) UI/UX and thumbnail system for Jade Tally (@JadeTally): green dub pill, JT bug, EP01 prologue letterbox, EP02+ recap frame, emerald character nameplates, and series-crest covers. Trigger on /CMO_Standard_JadeTally_ChannelDNA, "ธีมช่อง Jade Tally", "กรอบ UIUX Jade Tally".'
owner: CMO
audience: [cmo, cto, project_head, video_editor, script_writer, developer]
created_by: agent
author: {role: project_head, date: "2026-12-06"}
improved_by: []
aka: []
---

# What a good Jade Tally (`@JadeTally`) Emerald-Green UI/UX & Cover package is

Defines the unified **Imperial Emerald-Jade & Burnished Gold** visual identity for **Jade Tally** (`@JadeTally`, `1920×1080 @ 24fps` video + `1280×720` multi-language covers), modeled directly on **`@iQIYIAnimeThailand`** per CEO ruling 2026-12-06. Binding production rules live in `CMO_Rules_JadeTally_Production`.

## When to invoke / when NOT to

- **Invoke** whenever building thumbnails, series logos, episode medallions, character introduction nameplates, `EP01` Prologue framing, `EP02+` Recap framing, channel watermarks, or endframes for **Jade Tally (`@JadeTally`)**.
- **Do NOT invoke** for `MYPASAKON` (`CMO_Standard_MYPASAKON_NeonDNA`), `BLACK LIQUIDITY` (`CMO_Workflow_BlackLiquidity`), or `ILAG` moral drama (`CTO_ILAG_LakornTheme`).
- **Refusal precondition:** Refuse to ship any Jade Tally cover or episode overlay if:
  1. Any channel UI element (dub pill, nameplate, prologue/recap tag, `FULL` bar, border, or episode pill) uses **blue/navy** (`#1E2D52`, `#1D54C4`) instead of the **Jade Tally Emerald-Green palette** below;
  2. `EP01` lacks the **Opening Prologue (`บทนำปฐมบท`)** visual treatment (`0:00` to Title Sequence);
  3. `EP02+` lacks the **"ความเดิมตอนที่แล้ว" (`PREVIOUSLY ON`)** recap treatment at `0:00`.

## The spec

### 1. Canonical Jade Tally Brand Color Tokens (Sampled from `setD_avatar_800.png` + `@iQIYIAnimeThailand`)

| Token | Hex / RGBA | Usage |
|---|---|---|
| **Signature Jade Green** | `#00B865` → `#0D6B50` | Top-left dub pill (`พากย์ไทย`), `FULL` badge, nameplate left spine (`10px`), active brand accents |
| **Deep Jade Obsidian** | `#051912` (`rgba(5, 25, 18, 0.90)`) | Prologue/Recap cinematic letterbox bars (`70px`), character nameplate card surface |
| **Celadon Jade Mist** | `#8CE0BD` / `#99F6E4` | Secondary role subtitle text on nameplates, inner jade hairline glow, abacus bead highlights |
| **Burnished Imperial Gold** | `#D4A237` / `#F3CA68` | Outer ring of `JT` seal, double-hairline trim, Pinyin/Chinese subtitle accent |
| **Ivory Jade White** | `#F7F4EA` / `#FFFFFF` | Primary Thai display typography, `JT` monogram, episode numerals |

### 2. In-Video UI/UX Architecture (`1920×1080 @ 24fps`)

1. **Top-Right Official Channel Bug (`JT` Seal Watermark — All Scenes `0:00..End`):**
   - Asset: Circular `JT` Jade Abacus seal (`84×84px` at `x=1798, y=34`, `84%` opacity, soft drop shadow `rgba(0,0,0,0.55)`). Never recolor; stays `#0D6B50` Emerald + `#D4A237` Gold on every series.
2. **`EP01` Opening Prologue Mode (`บทนำปฐมบท` — `0:00` until Series Title Sequence):**
   - **Cinematic Letterbox Bars:** Top (`y=0..72`) and Bottom (`y=1008..1080`) bars in `#051912` (`94%` opacity) edged with a `2px` `#00B865` + `1px` `#D4A237` dual hairline so viewers immediately distinguish the Prologue Overview from the live chronological plot.
   - **Top-Left Prologue Capsule (`x=48, y=16`, `h=42px`):** Emerald gradient pill (`#00B865` → `#0B6B4F`, `1.5px` `#8CE0BD` rim) carrying `[JT Seal] บทนำปฐมบท · PROLOGUE` in crisp white + celadon type.
   - **Transition to Main Story:** At the end of the Title Sequence (`~02:45`), the letterbox bars retract cleanly to **full-bleed `1920×1080`** so the viewer feels the main story begin.
3. **`EP02+` "ความเดิมตอนที่แล้ว" Recap Mode (`0:00–0:40` of Every `EP02..Final`):**
   - Uses the same `72px` top/bottom `#051912` letterbox bars + subtle emerald-gold memory vignette + top-left Emerald capsule **`[JT Seal] ความเดิมตอนที่แล้ว · PREVIOUSLY ON`** (`x=48, y=16`), opening to full-bleed `1920×1080` after a `0.5s` golden-jade flash transition into the new episode.
4. **Character Introduction Nameplate (`ป้ายแนะนำตัวละคร` — Once Per Character Per Series, `3.8s` fade-in/out):**
   - Position: Lower-left (`x=72, y=884`, `w=650, h=124`), clearing `72px` letterbox if shown during Prologue.
   - Shape (`Jade Chamfer Plaque`): `#051912` → `#0B3B2B` (`90%` opacity) surface, **`10px` solid `#00C875` left spine**, `18px` `45°` chamfered top-right & bottom-right corners, `1.5px` `#D4A237` gold outer trim + `1px` `rgba(140,224,189,0.45)` inner hairline.
   - Left Emblem (`58×58px`): Circular `#0D6B50` + `#D4A237` Jade Tally / Clan crest.
   - Line 1: **Thai Character Name (`38px Bold`, `#FFFFFF`)** + **Chinese/Pinyin (`21px SemiBold`, `#F3CA68`)**.
   - Line 2: **Character Role / Faction (`21px Medium`, `#8CE0BD` Celadon Jade)**.
5. **Universal `8.0s` Emerald-Jade Endframe (`ท้ายคลิปทุกตอน`):**
   - Deep Jade Obsidian `#051912` + animated jade-gold stardust background, centered `JT` seal, Youtube End-Screen safe slots (`Next Episode` card left + `Full Playlist` card right in `2px` `#00B865` / `#D4A237` chamfered frames).

### 3. `@iQIYIAnimeThailand`-Style Thumbnail & Series Differentiation System (`1280×720`)

Modeled directly on `@iQIYIAnimeThailand` (`385K` subscribers): **100% full-bleed 3D character art (zero outer colored box frame)**, **100% consistent Emerald-Green channel badges**, and **distinct per-series calligraphy + episode medallion**:

1. **Fixed Channel Brand Layer (Identical Emerald-Green Across Every Series):**
   - **Top-Left Dub Pill (`x=24, y=22`, `h=44px`, pill radius `22px`):** Signature `#00C875` → `#0B7A4B` green fill, `2px` white/celadon rim, left circular mini `JT` icon + bold white label:
     - `TH`: `พากย์ไทย` · `VI`: `THUYẾT MINH` · `EN`: `ENG DUB` · `ZH-TW`: `國語配音` · `ZH-CN`: `国语配音` · `ES`: `ESPAÑOL`
   - **Top-Right Official Brand Lockup (`x=1080, y=20`):** `JT` Emerald-Gold circular emblem (`52×52px`) + crisp white stroked `JADE TALLY` wordmark.
   - **Full-Series Compilation Badge (`EP01–06 Full Movie` only, flush bottom-left `x=0, y=646`, `h=54px`):** `@iQIYIAnimeThailand` slanted two-tone ribbon: left segment `#00C875` **`● FULL`** + right white segment **`EP01–06`** in bold `#086646` green text.
2. **Per-Series Differentiation Layer (How Viewers Tell Story 1 vs Story 2 Apart in `0.2s`):**
   - **Right `60%` of Canvas:** Full-bleed close-up 3D hero render in that series' distinct lighting world:
     - *Series 1 (`ลูกคิดประเมินฟ้า`)*: Warm Antique Auction-Hall Gold & Deep Shadow.
     - *Series 2 (`มหาศึกคืนบัลลังก์สุริยัน`)*: Celestial White-Jade Palace & Solar-Lightning Gold.
   - **Middle-Left (`x=36..520, y=250..490`):** **Unique 2-Line Series Calligraphy Logo** (custom font/stroke/metallic gradient per series — e.g., Ivory-Jade Brush Script for *ลูกคิดประเมินฟ้า* vs Chiseled Blazing Solar-Gold Script for *มหาศึกคืนบัลลังก์สุริยัน*).
   - **Bottom-Left (`x=88, y=520..650`, single episodes `EP01..EP06`):** **Unique Series-Crest Episode Medallion** holding the big 2-digit episode number (`01`, `02` … `06`):
     - *Series 1*: **Hexagonal Antique Bronze-Jade Abacus Plaque** (`01`..`06`).
     - *Series 2*: **Circular Blazing Sunburst Gold Medallion** (`01`..`06`).

## The check

Before uploading or scheduling any episode, render the 4-panel Channel UI/UX & Cover strip and inspect by eye:
1. **Zero Blue Channel UI:** Sample every badge, pill, border, and nameplate — RGB blue channel never dominates (`G > B` on all channel UI surfaces).
2. **Prologue / Recap Clarity:** `EP01` `0:00` shows the `[JT] บทนำปฐมบท` letterbox; `EP02+` `0:00` shows `[JT] ความเดิมตอนที่แล้ว`; main story opens to clean full-bleed `1920×1080`.
3. **Thumbnail Grid Test:** Place Series 1 `EP01` and Series 2 `EP01` side-by-side at `320×180px` (mobile YouTube feed size): both clearly belong to **Jade Tally** (top-left green pill + top-right `JT` mark) while their Series Logos, Episode Medallions, and lighting look unmistakably like two different shows.

## Good vs bad

- **Good (`@iQIYIAnimeThailand` Emerald-Brand System):**
  - Full-bleed 3D hero art, top-left `#00C875` `พากย์ไทย` green pill, top-right `JT` emerald seal, distinct left-side Series Calligraphy + Series Medallion (`01`..`06` or green `● FULL | EP01–06`), `#051912` + `#00C875` Emerald Character Nameplates, and `EP01` Prologue / `EP02+` Recap letterbox pills.
- **Bad (Rejected 2026-12-06):**
  - Turning Series 2's outer cover border, `พากย์ไทย` corner ribbon, `EP.01` pill, and character nameplates into Royal/Navy Blue (`#1D54C4` / `#1E2D52`), clashing with the green `JT` logo (`"คุณใส่สีน้ำเงินมา ซึ่งไม่ควรและไม่ถูกต้อง ทั้งที่ LOGO ของเรามันคือ สีเขียว"`).
  - Starting `EP01` narration cold with no visual Prologue indicator, leaving viewers confused whether the main plot has started, or starting `EP02+` with no `ความเดิมตอนที่แล้ว` recap.

## Field notes
