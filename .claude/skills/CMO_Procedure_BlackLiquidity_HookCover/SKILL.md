---
name: CMO_Procedure_BlackLiquidity_HookCover
kind: procedure
description: "PROCEDURE — Make a BLACK LIQUIDITY 1080x1920 opening Hook Cover in the Hollywood theatrical movie-poster style (world cityscape, teal-and-gold lighting, double-exposure ensemble, action metaphor) above the standard BL title block. Trigger on /CMO_Procedure_BlackLiquidity_HookCover, \"ทำปก BL\", \"Hook ปกคลิป\", \"ปกหนัง BL\". Not for lakorn covers."
owner: CMO
created_by: agent
author: {role: project_head, date: "2026-12-08"}
improved_by:
  - {role: cmo, date: "2026-12-18", what: "codified official BL AI Character Influencer name Dupe (dupe), TikTok 3:4 profile-grid check, HEADER_DATE 03:00 TH post-midnight publish-date re-render rule, zero-public-link/rate compliance, and pointer to CMO_Standard_ChannelVisualKit"}
aka: []
audience: [cmo, cto, video_editor, developer]
---

# BLACK LIQUIDITY opening Hook Cover — Hollywood theatrical movie-poster key art

Input: Episode script (`SCRIPT.txt` / `SCRIPT.tsv`), core protagonists/institutions, headline verb, and 4-line cover copy (`eyebrow`, `h1`, `h2`, `cta`, `date`) · Output: `cover.jpg` (`1080×1920`, full StockRichter typography) and `pure_bg.jpg` (`1080×1920` textless upper-half plate for the `0.00–2.25s` opening video shot) · Tool: `.claude/skills/CMO_Procedure_BlackLiquidity_HookCover/scripts/frame_bl_movie_poster_cover.py`

## What it does

Generates a textless `9:16` IMAX/Hollywood financial-thriller **theatrical movie-poster key-art plate** (`ปกหนังภาพยนตร์ฮอลลีวูด`) where the story's real protagonists, opposing forces, environment, and a physical surrealist **visual metaphor (`อุปมาอุปไมย`)** of the headline verb live inside one unified 3D cinema world (stormy cityscape, midnight-teal shadows, burnished-gold rim light, volumetric god-rays, and seamless double-exposure cloud/fog transitions), then frames the plate cleanly above `y = 858px` and renders BLACK LIQUIDITY's locked StockRichter title stack locally via Playwright. Proven and approved 4-of-4 by the CEO on `BL [66]` (`Q-20261207-2049-c2ad`: *"ได้ทั้งหมด เบย เอาประมานนี้เบย EP ต่อไป ไป"*).

## When to invoke / when NOT to

- **Invoke** whenever creating or revising the `0.00–2.25s` opening Hook Cover (`cover.jpg` and video opening plate) for any `@black_liquidity` episode.
- **Do NOT invoke** for:
  - Channel-level profile banners/avatars (Linktree Hero Cover, YouTube `2560×1440` Banner, Facebook `1640×624` Cover, LINE OA, LINE OpenChat `9:16` Cover & Silent Owner avatars -> `CMO_Standard_ChannelVisualKit`).
  - `ละครสั้นคุณธรรม` / ILAG drama posters (custom ChatGPT title logos -> `CMO_Procedure_ChatGPTImage_LakornCover`).
  - Daily ILAG knowledge posters or Story end cards (`CTO_ILAG_LakornTheme`).
  - `@mypasakon` 2-layer RVM cutout covers (`CMO_Procedure_MYPASAKON_Cut`).
  - Cutting the rest of the BLACK LIQUIDITY episode (`CMO_Procedure_BlackLiquidity_Cut`).

## Steps

1. **Precondition check (refuse if missing).** Verify you have: (a) the approved episode script or confirmed hook facts, (b) the named human protagonists / institutions on both sides of the conflict, (c) the core action verb to turn into a visual metaphor, and (d) the 4 cover copy lines (`eyebrow`, `h1`, `h2`, `cta`) checked for compliance (`CMO_Standard_BlackLiquidity_Script`) and human voice (`ALL_Rules_HumanVoice`). If the episode's factual angle or named actors are missing, list what is missing and stop.
2. **Translate the headline verb into a physical IMAX movie-poster metaphor (`อุปมาอุปไมย`).** Never settle for static portraits staring into empty space. Turn the abstract financial claim into a physical 3D theatrical spectacle that reads in 0.3 seconds on a phone screen:
   - *Hostile acquisition / `"ฮุบบริษัท"`* -> Colossal titan reaching out of storm clouds to pluck the entire glowing `₿`/gold-filled glass corporate headquarters off an obsidian chessboard city block while heavy iron anchor chains strain, or a massive industrial sky-crane pulley hoisting the tilted skyscraper out of the Manhattan skyline, or the entire skyscraper sealed inside a steel-clamped crystal-glass vault cube.
   - *Freeze / rug-pull / insolvencies* -> Entire glass exchange tower flash-frozen in jagged dark ice or sinking into a glowing chasm on Wall Street while founders and regulators face off in the storm sky above.
3. **Generate textless 9:16 theatrical movie-poster key art (`0` API cash spend first).** Use the included zero-cash image generator (`image-generator` subagent on AGY, or the zero-API-spend winbox ChatGPT Plus runner per `ALL_Rules_Approvals` when on Contabo/Claude). Every prompt specifies:
   - **Zero text/logos/numbers** anywhere in the image (`textless key-art plate`).
   - **Focal scale hierarchy (`60 : 28 : 12`)**: Dominant primary titan (`~60%` upper sky apex or upper-left third, seamless double-exposure coat melting into storm clouds) -> Midground action metaphor (`~28%`, glowing warm burnished gold for instant contrast) -> Subordinate rival/defender (`~12%–25%` on lower-right rooftop or opposing profile).
   - **Unified blockbuster lighting & world**: Grounded cityscape/environment (rain-slicked Wall Street canyon, helicopters with volumetric searchlights, sparks, rising storm mist), midnight-teal shadows paired with fiery burnished-gold highlights, 35mm film grain.
   - **Vertical zone discipline**: Concentrate faces, buildings, and action inside `y = 0%..68%`, fading through dark storm fog into solid `#000000` at the bottom, and keep clean dark storm clouds in the upper-right pocket (`x = 78%..95%, y = 12%..18%`) for the `BLACK LIQUIDITY` bug.
4. **Frame onto `1080×1920` and render the locked StockRichter typography locally.** Run:
   ```bash
   python3 .claude/skills/CMO_Procedure_BlackLiquidity_HookCover/scripts/frame_bl_movie_poster_cover.py \
     --plate <raw_textless_poster.jpg> \
     --date "7 DEC 2026" \
     --eyebrow "ข่าวลือใน X - 840,000 BTC" \
     --h1 "Elon ฮุบบริษัท" \
     --h2 "กวาดคลังบิตคอยน์?" \
     --cta "กางตัวเลขจริง... โอกาสแค่ <1%!" \
     --scale-w 885 --top-y -18 \
     --out-pure-bg <episode_pure_bg.jpg> \
     --out-cover <cover.jpg>
   ```
   Tune `--scale-w` (`845–915`) and `--top-y` (`-24..0`) so 100% of the core metaphor (e.g. the glowing vault floors, chessboard base, or crystal cube) and both characters sit cleanly visible above `y = 858px` without hard side borders.
5. **Inspect every rendered cover by eye (`read_file`) before using or sending to `/run`.** Verify zero gibberish AI marks, zero overlap between `BLACK LIQUIDITY` (`top: 248px, right: 110px`) and any character's head, and full visibility of the visual metaphor above the red eyebrow bar (`top: 858px`).

## Rules

1. **HARD — Never call a paid image API without prior CEO spend approval (`ALL_Rules_Approvals`).**
   **Why hard:** money — unapproved API calls spend real cash that cannot be refunded. Use zero-marginal-cost subscription generators (`image-generator` subagent) unless the CEO approves an exact USD cap on `/run`.
2. **HARD — Never place extra text boxes, UI chips, numbers, or AI-drawn words inside the upper background artwork (`y = 0..858px`), and never alter the locked StockRichter cover typography layout (`top: 858px`).**
   **Why hard:** scope — direct CEO ruling on `Q-20261207-1435-208d` (*"ใช้ข้อความไม่ได้ ข้อความใส่แบบเดิม เอาเฉพาะภาพพื้นหลังเท่านั้น"*). The artwork communicates purely through people, action, and visual metaphor; all words live strictly in the locked StockRichter block.
3. **HARD — Never assemble the cover by pasting flat 2D press-photo headshots, disembodied macro hands, or unattached hardware cutouts onto a plain black background.**
   **Why hard:** scope — direct CEO rulings rejecting 2D cutout collages on `Q-20261207-1557-dff4` (*"การจัดวางภาพคุณทำไม่สวยเลยนะ"*) and `Q-20261207-1631-3356` (*"ไม่ผ่าน คุณเคยเห็นปกหนังภาพยนตร์ไหม ทำแนวๆ นั้นแหละ"*). A flat cutout collage lacks shared 3D perspective, unified lighting, and world environment; always render a unified theatrical movie-poster montage with a real environment/skyline, volumetric weather, and double-exposure depth.
4. Keep `scale_w` around `845–905px` when a raw `9:16` generator places foreground rooftops down to `y ≈ 68%–72%`: the script's blurred ambient storm-sky backdrop extends the outer `85–115px` side margins seamlessly with zero crop seams while lifting the entire action stage cleanly above the `top: 858px` eyebrow bar.
5. When generating 3–4 cover options for a CEO pick card on `/run`, vary the **movie-poster visual metaphor and staging** (e.g., Option 1: Giant Hand Chessboard Takeover; Option 2: Sky-Crane Skyscraper Hoist; Option 3: Face-to-Face Rivalry + Steel-Clamped Glass Vault Cube; Option 4: Midnight Noir Chain-Break Takeover) while keeping the typography identical across all 4 so only the poster art is compared.
6. **Canonical Channel Influencer (`Dupe`) & Grid/Date/Compliance Alignment (`CMO_Standard_ChannelVisualKit`):**
   - Whenever an episode cover or channel crossover features BLACK LIQUIDITY's own signature host persona rather than external news figures, use **`Dupe`** (`dupe`, the official AI Character Influencer of `BLACK LIQUIDITY`: Western man in black `RICH` knit beanie, dark Wayfarer sunglasses, black blazer over white polo; verified plates in HQ `Assets/BlackLiquidity/character-refs/`).
   - Keep 100% of the StockRichter title block and top-right `BLACK LIQUIDITY` + `HEADER_DATE` stamp inside TikTok's **`3:4` profile-grid safe band (`y = 240..1680`)**, enforce **zero raw URLs, partner codes, or `%` rebate numbers** (`ALL_Rules_HumanVoice` Rule 7), and ensure `HEADER_DATE` (`DD MMM YY`) matches the actual publish day under the **`03:00 น.` post-midnight cutoff rule** (queued episodes pushed to a later date auto re-render `HEADER_DATE` via `bl-flow-daemon`).

## Verify

1. Confirm dimensions (`1080×1920`) on both `pure_bg.jpg` and `cover.jpg`:
   ```bash
   python3 -c 'import cv2,sys; im=cv2.imread(sys.argv[1]); assert im is not None and im.shape==(1920,1080,3), im.shape if im is not None else None; print("PASS 1080x1920", sys.argv[1])' <cover.jpg>
   ```
2. Visual eye check (`read_file` on `<cover.jpg>`):
   - Looks unmistakably like a **Hollywood theatrical movie poster** (full city/world environment, unified teal-and-burnished-gold cinema lighting, volumetric searchlights/fog, seamless double-exposure scale hierarchy).
   - Both the named protagonists and the physical visual metaphor (`อุปมาอุปไมย`) of the headline verb are 100% visible above `y = 858px`.
   - Zero AI text/watermarks inside the upper artwork; `BLACK LIQUIDITY` top-right bug floats over clean dark storm clouds with zero face collision; bottom `.bl-legal` pill is intact at `bottom: 204px`.

## Failure modes seen

- **2026-12-07 (`Q-20261207-1435-208d`) — Extra text cards inside the collage:** Placing forensic labels/numbers inside the upper artwork competed with the main headline. Stripped to 100% pure visual background above the locked `top: 858px` StockRichter text stack.
- **2026-12-07 (`Q-20261207-1530-4401`) — Generic actors & missing metaphor:** Using generic hooded/stock actors instead of the named protagonist (`Elon Musk`) and omitting a physical visual metaphor for `"ฮุบบริษัท"`. Fixed by requiring named likenesses + an explicit physical metaphor of the core verb.
- **2026-12-07 (`Q-20261207-1557-dff4` & `Q-20261207-1631-3356`) — Flat 2D cutout collage vs real movie poster:** Even with color LUTs and Rule-of-Thirds alignment, flat 2D Wikipedia headshots pasted beside a floating glass cube on black read as cut-and-paste stickers rather than theatrical cinema art. Switching to full-scene IMAX theatrical movie-poster generation (stormy Manhattan skyline, volumetric helicopter god-rays, double-exposure titan coat, physical crane/hand/vault-cube skyscraper action) passed 4-of-4 on `Q-20261207-2049-c2ad`.
- **2026-12-08 (`BL [66]` framing) — Raw 9:16 action extending to `y = 70%`:** Unscaled `9:16` plates put the bottom of the skyscraper/chessboard at `y ≈ 1300px`, under the `y = 858px` title stack. Scaling the active poster to `scale_w = 845..895px` (`top_y = -24..-14px`) over a Gaussian-blurred ambient storm-sky canvas lifted 100% of the action above `y = 855px` with invisible side transitions.

## Worked example — `BL [66]` (`Elon Musk ซื้อ MicroStrategy 840,000 BTC`, 2026-12-08)

- **Headline copy:** Eyebrow `ข่าวลือใน X - 840,000 BTC` · H1 `Elon ฮุบบริษัท` · H2 `กวาดคลังบิตคอยน์?` · CTA `กางตัวเลขจริง... โอกาสแค่ <1%!`
- **4 Approved Movie Poster Concepts (`Q-20261207-2049-c2ad`):**
  1. *The Chessboard Takeover (Golden Storm)* — Colossal Elon emerging from golden-teal storm rain, gripping and plucking the glowing `₿` glass skyscraper off an obsidian chessboard city block while iron chains strain in front of Michael Saylor (`scale_w=895, top_y=-18`).
  2. *The Manhattan Sky Crane* — Colossal Elon in stormy clouds + industrial crane pulley hoisting the tilted `₿` skyscraper above Manhattan (`scale_w=865, top_y=-24`).
  3. *The Glass Vault Rivalry* — Elon (SpaceX launch behind shoulder) facing Saylor above a steel-clamped crystal-glass vault cube caging the `₿` skyscraper (`scale_w=885, top_y=-14, x_shift=-14`).
  4. *Midnight Noir Giant Hand Takeover* — Dark neo-noir storm, giant hand ripping the `₿` skyscraper from breaking anchor chains before Saylor (`scale_w=845, top_y=-20`).

## Reference

- Multi-platform channel covers & LINE/Linktree brand kit: `CMO_Standard_ChannelVisualKit` · episode workflow: `CMO_Workflow_BlackLiquidity` · video cut grammar: `CMO_Procedure_BlackLiquidity_Cut` · script compliance: `CMO_Standard_BlackLiquidity_Script` · social voice check: `ALL_Rules_HumanVoice` · Drive filing: `CXO_Rules_GDrive_Filing`

## Field notes

- 2026-12-18 [MISSING] §Rules — codified official BL AI Character Influencer name `Dupe` (`dupe`), TikTok `3:4` (`y = 240..1680`) profile-grid safe band, `03:00 น.` post-midnight `HEADER_DATE` publish-day auto re-render alignment, zero-public-link/rate compliance, and cross-reference to `CMO_Standard_ChannelVisualKit` · evidence: CEO rulings 2026-12-18 (`Q-20261217-2137-16e7`, `PASAKON/Agents-Core` PR `#948`/`#949`, CEO Dupe & cover skill directive 18:41–18:52 TH), session `project_head-e785343f` (`356efc81`) → §When to invoke, §Rules 6, §Reference · status: promoted
