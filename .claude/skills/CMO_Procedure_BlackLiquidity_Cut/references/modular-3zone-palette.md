# BLACK LIQUIDITY — 3-Zone Non-Linear Modular Skill Palette (V8.4)

**CEO Rulings**:
- `2026-11-27` (`Q-20261127-1634-86ea` & chat alignment): Split cutting into **3 extensible zones** (`Zone 1 Hook Cover`, `Zone 2 Non-Linear Middle Body`, `Zone 3 Ending + CTA`). Never cut every episode in a rigid `1 -> 2 -> 3 -> 4` pattern; the editor chooses whichever module best proves each sentence.
- `2026-11-28` (`Q-20261128-1838-47ed`): Approved adding **3 new Zone-2 Motion Skills** immediately into the BL library (`M7 VS Split-Screen Battle`, `M8 Margin-Call Push Alert`, `M9 X-Ray Candle Anatomy`), bringing Zone 2 to **9 distinct modules**.
- `2026-11-29` (`Q-20261129-0436-1a3d`): Approved **both `@stockrichter` 1:1 Big-Type Hook Cover sub-patterns** (`1A White + #EFBE3D Gold` and `1B Pure-White Giant Scale`, `96–122px Kanit 600` zero stroke, sharp `0px` `#D6292D` bars, locked at Frame `0`) + **Full-Bleed Upper-Half Cover BG Rule** (`y = 0..840px` full-bleed hero subject so `y = 858..1445px` text never covers the subject).
- `2026-12-13` (`EP69 V5` CEO approval): Approved **`M12_hybrid_evidence_motion`** (`tools/bl_evidence_v5.py`): frameless 100% transparent logo, zero repeated footage (`1` asset = max `1` contiguous spot), PC/web docs zoomed directly to `9:16` (`1080×1920`) with **zero** blur/reflection bars + `Range.getClientRects()` per-line DOM highlights (`0px` error), interleaved with real moving `16:9` subject/hardware videos (using mirrored slight-blur reflection **only** on genuine `16:9` frames), and varied human camera modes (`STILL`, `PUNCH_HOLD`, `PAN_HOLD`, `SLOW_ZOOM_IN`, `ZOOM_OUT`, `STEP_HOLD`, `SCROLL <= 25%`).
- **Proactive Skill Evolution Rule**: Whenever a new visual pattern would strengthen TikTok retention or cover a gap, build a short `15–25s` demo clip and raise a `/run` Question Card asking whether to add it to Zone 1, 2, or 3.

Helper libraries: `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_modular_palette.py` (`--list`, `--self-test`) and `tools/bl_evidence_v5.py` (`--self-test`).

---

## Zone 1 · Hook Cover (`0.0 – 10.0s`) — `@stockrichter` 1:1 Big-Type + Full-Bleed Upper-Half Subject (`Q-20261129-0436-1a3d`)

**Mandatory Two-Part Zone 1 Contract (CEO rulings `2026-11-27` & `Q-20261129-0436-1a3d`)**:
1. **Full-Bleed Upper-Half Cover BG (`y = 0 .. 840px`)**:
   - Use the **real person, institution, product, or physical object** of that episode's story (never defaulting to the Western sunglassed BL avatar).
   - **Fill the frame right to `y = 0px` edge-to-edge** (zero empty black void at the top!) and **position 100% of the Hero Subject in the upper half (`y = 80 .. 835px`)** so `y = 858 .. 1920px` fades smoothly into deep `#020203` shadow (`grade_upper_half_cover_bg()`) — the typography **never** covers the important subject of the image!
2. **`@stockrichter` 1:1 Big-Type Typography (`y = 858 .. 1445px`, `cx = 492px`, locked 100% visible at `t = 0.00s` Frame 0)**:
   - Helper generators: `stockrichter_hook_cover_css()` + `stockrichter_hook_cover_js(..., variant="1A" | "1B")` in `scripts/bl_modular_palette.py`.
   - **Copy Budget**: Strictly **`9–14` base characters (`3–4` short words) per headline line** (never cramming 25–30 char sentences at `49px`!).
   - **4-Layer Geometry (`cx = 492px` -> clears right-rail icons `x >= 873px` and left `97px` phone crop)**:
     * **Layer 1 (Top Sharp Crimson Bar)**: `y = 858px`, `height = 71px`, `#D6292D`, `border-radius: 0px` (sharp corners), `Kanit 600` `39px` `#FFFFFF`.
     * **Layer 2 (Massive Clean 2-Line Headline — `Kanit 600` SemiBold, ZERO `-webkit-text-stroke`)**:
       - **Sub-Pattern `1A` (`White + Warm Gold #EFBE3D` — 345K Gold ref)**: Line 1 `104–116px` `#FFFFFF` + Line 2 `102–108px` `#EFBE3D` (e.g. `ปั่นทองคำ 8 ปี` / `ปรับ 32,200 ล้าน`).
       - **Sub-Pattern `1B` (`Pure-White Giant Scale` — 215K Scale ref)**: Line 1 `88–96px` `#FFFFFF` + Line 2 `120–126px` `#FFFFFF` (e.g. `วางออเดอร์ผี 8 ปี` / `32,200 ล้าน`).
     * **Layer 3 (Sharp Crimson Rule)**: `y = 1290px`, `598×14px`, `#D6292D`, `border-radius: 0px`.
     * **Layer 4 (Bottom Sharp Curiosity Box)**: `y = 1346px`, `height = 99px`, `#D6292D`, `border-radius: 0px`, `Kanit 600` `48px` `#FFFFFF` (`<= 18` chars open loop).

| Hook ID | Cover BG Upper-Half Subject (`y = 0..840px`) | Typography Sub-Pattern (`y = 858..1445px`) | Choose When |
|---|---|---|---|
| `H1_real_object_cover` | Full-bleed upper-half macro of real object (gloved hand holding gold bar, WTI barrel, server rack) | `1A` (`White + #EFBE3D`) or `1B` (`Pure White`) | Market manipulation, commodity crash, algo failure (`EP.27`, `EP.30`) |
| `H2_real_person_institution` | Full-bleed upper-half press/documentary portrait (Wall Street desk trader, Fed chair, courtroom) | `1A` or `1B` | Named scandal, regulator fine, hedge-fund or rogue-trader case |
| `H3_product_macro_pain` | Full-bleed upper-half real product close-up or 02:00 AM trader eye-strain shot | `1A` (`White + #EFBE3D`) | TikTok Shop episodes (`EP.29`) |
| `H4_shock_number_scale` | Full-bleed upper-half hero visual + dark lower fade | `1B` (`96px` setup + `122px` giant baht figure) | Retail fee/rebate drain (`EP.28`) or flash-crash wipeout |

---

## Zone 2 · Non-Linear Middle Body — 12 Modules (Editor Picks Per Sentence)

**Hard Anti-Repetition Rule (`validate_nonlinear_plan`)**:
1. Never place the same module twice in a row (`m[i] != m[i-1]`).
2. Use **>= 5 distinct modules** per episode, ordered strictly by what each spoken sentence needs to prove — never a fixed `1 -> 2 -> 3 -> 4` loop across episodes.

| Module ID | Visual Skill | Best Used When the Script Line... | Safe-Zone / Geometry Contract |
|---|---|---|---|
| `M1_real_news_footage` | Real `@CNBC` / `@Bloomberg` / floor broadcast (2-shot cut) | Describes market panic, Wall Street floor reaction, or macro crash | `1080×1920` center-focus crop + top/bottom dark scrim so caption & watermark read cleanly |
| `M2_web_smart_zoom` | Real web capture (`justice.gov`, `cftc.gov`, `sec.gov`, `wikifx`) `1:1` establish -> `cubic_in_out` Smart-Zoom + live gold/red highlighter sweep | Cites an official ruling, fine amount, license score, or legal filing | Framed browser viewport `x=68..904, y=560..1214` (clears right rail `x>=873`); draw highlighter on source pixels before zoom crop |
| `M3_real_mt5_chart` | Real moving MT4/MT5 mobile screen centered inside **Photorealistic Titanium iPhone 16 Pro Mockup** (`TitaniumIPhoneMockup`, zero red rectangle border!) | Explains price whipsaws, stop-hunting wicks, spread cost, or floating loss on mobile MT4/MT5 | Centered at `cx=540px` (`x=282..798, y=404..1184`, clears top-right watermark & right rail `x>=873`), Dynamic Island + `02:14` status bar + Home Indicator; crop `raw[464:1188, 264:815]` to strip old red border & notch |
| `M4_tangible_scale_grid` | Plain-Thai jargon card + bespoke SVG physical scale grid (`8` armored gold trucks, Boeing 747s, Olympic pools) | Introduces a hard financial term (`Spoofing`, `Liquidity Sweep`) or an abstract billion-baht figure | Keep jargon translation `<= 1` spoken sentence + tangible everyday analogy; SVG grid inside `x=64..880, y=455..1180` |
| `M5_bl_narrator_ring` | Reusable BL avatar lipsync (`lipsync_part_{a,b,c}.mp4`) inside glowing Crimson-Gold Ring | Delivers insider commentary, transition, or hard truth without needing custom paid lipsync | Crop `lip_frame[245:1065, 95:915]` (`820×820` centered at `(505, 655)`). Use **`RING_CENTER_TOP` (`cx=540, cy=408, d=336`)** above cards, or **`RING_TOP_LEFT` (`cx=232, cy=390, d=284`)** above `M2` zoomed web pages |
| `M6_bl_action_montage` | Full-body or over-the-shoulder BL character non-speaking cutaways + dark cinema (`Gavel`, `Handcuffs`, `hands-off-mouse`) | Punctuates criminal verdict, discipline rule, or dramatic turning point | Closed-mouth poses only (never un-synced open mouth); `2–3s` per shot |
| `M7_vs_split_battle` | **VS Split-Screen Battle** (`รายย่อย 95%` crimson left vs `สถาบัน 5%` emerald right + glowing gold `VS` badge) *(Approved `Q-20261128-1838-47ed`)* | Contrasts retail crowd psychology vs institutional whale execution at the exact same moment | Generator: `vs_split_battle_js()` (`x=64..880, y=455..920`, `VS` orb at `left=434, top=635`) |
| `M8_margin_call_alert` | **iOS Margin-Call / Stop-Out Push Alert Stack** (`MARGIN CALL 24.6%` -> `CLOSED: -$3,480` with GSAP haptic shake) *(Approved `Q-20261128-1838-47ed`)* | Dramatizes late-night forced liquidation, over-leverage wipeout, or broker stop-out | Generator: `margin_call_alert_js()` (`x=68..876, y=485..1060` over `31px`-blurred dark 02:00 AM chart plate) |
| `M9_xray_candle_anatomy` | **X-Ray Single Candle Anatomy** (SVG pin-bar dissected into `ZONE 1 ไส้บนลากหลอก`, `ZONE 2 เนื้อเทียนทุบขังดอย`, `ZONE 3 ไส้ล่างกวาด SL`) *(Approved `Q-20261128-1838-47ed`)* | Teaches beginners how to read institutional footprints inside a single candlestick in 5 seconds | Generator: `xray_candle_anatomy_js()` (`x=68..876, y=465..1125`, staggered `0.40s / 1.15s / 1.90s` zone callouts) |
| `M10_rumor_truth_flip` | **Rumor vs Truth-Flip Timeline** *(Approved `Q-20261206-1521-eb55`)* | Shows a viral market claim followed by primary-source correction and price reaction | SVG price line + 3 stacked step cards (`cx=540`, `34×36px` padding) |
| `M11_content_source_hook` | **`#content` Source Hook** *(EP67–EP69)* | Opens or anchors an episode with the redacted screenshot/clip supplied in `#content` | `40–50%` real archive/primary-source runtime target on news/public-figure episodes |
| `M12_hybrid_evidence_motion` | **Hybrid `9:16` Phone-Zoomed Docs + `16:9` Moving Subject Video & DOM-Exact Highlights** *(Approved `2026-12-13` `EP69 V5`)* | Alternates full-screen `9:16` primary documents/code (`0px` DOM `getClientRects()` per-line highlights, zero reflection bars) with real moving `16:9` hardware/subject videos (reflection + slight blur **only** on `16:9`) | Module & validator: `tools/bl_evidence_v5.py` (`validate_ep_shot_plan`, `frameless_transparent_bug_css`, `dom_line_rects_js`, `paint_dom_line_highlights`, `apply_human_camera`) |

---

## Zone 3 · Ending + CTA (`Last 7–10s`)

Pair `RING_CENTER_TOP` (`cx=540, cy=408`) + concise takeaway card with the episode's goal-matched CTA from `CMO_Procedure_TikTok_CTAMotion`:
1. **`Z3_save_follow`** (Viral educational episodes): `ctaSave` (`🔖`) + `ctaFollow` (`+`) pixel-locked to the right-rail icons.
2. **`Z3_rebate_keyword`** (Rebate funnel episodes): Annual spread/commission recovery math + `ctaComment` live keyword typing.
3. **`Z3_shop_basket`** (TikTok Shop episodes): Real product footage + lower-left yellow basket pointer.
