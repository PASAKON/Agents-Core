---
name: CMO_Procedure_JadeTally_ViralShorts
kind: procedure
description: "PROCEDURE — Re-edit raw uncut 16:9 1080p24 Jade Tally All Scene clips and original 1.0x Thai audio into 0-CU / $0 standalone 9:16 viral YouTube Shorts (30s–3 min, Style A full-screen) with mandatory per-shot eye-audited Smart-Crop/Pan-Scan, exact 1:1 per-beat lip-sync lock, Duanju 3-second hook banner, and BL-style top-right circular [JT] logo. Trigger on /CMO_Procedure_JadeTally_ViralShorts, 'ตัด Short Jade Tally', 'ทำ Shorts จากฟุตเทจดิบ', 'Jade Tally viral short'. Do NOT use for full 16:9 episodes (CMO_Rules_JadeTally_Production) or Black Liquidity (CMO_Procedure_BlackLiquidity_Cut)."
owner: CMO
audience: [cmo, project_head, video_editor]
created_by: agent
author: {role: project_head, date: "2026-12-17"}
improved_by: []
aka: []
---

# Jade Tally Viral Shorts (`30s – 3 min`, `9:16` Style A — `0 CU / $0`)

Locked by CEO approval on **`Q-20261216-1812-9393`** (`2026-12-17`, after iterating V1 -> V2 -> V3 on `S2 EP01` Climax `B82–B85`). Turns existing raw `1080p24` `All Scene/` footage and original `1.0x` Thai multi-voice audio into standalone, high-retention Chinese micro-drama (*Duanju* / 短剧) YouTube Shorts at **zero extra Colab CU and zero extra Fal.ai TTS cost**.

## Non-Negotiable Rules (CEO-Locked)

1. **HARD — Re-edit from RAW `All Scene/` clips ONLY (never slice the finished 16:9 long-form cut).**
   - **Why hard:** CEO ruling `Q-20261216-1619-af01` — finished long-form cuts carry slow pacing, baked 16:9 UI/watermarks, and rigid center-crop that chops off subjects in wide shots. Always pull clean raw `.mp4` clips from Drive `EP<nn>/All Scene/` + original `1.0x` Thai audio from `EP<nn>/Soundtrack/s2_ep<nn>_1x_th.m4a`.
2. **HARD — Style A Full-Screen `9:16` (`1080×1920 @ 24fps`) + Mandatory Per-Shot Eye-Audit (`Smart-Crop / Smooth Pan-Scan`).**
   - **Why hard:** CEO ruling `Q-20261216-1619-af01` — dumb center-crop (`(iw-1080)/2`) slices faces and wide-shot subjects in half.
   - Before rendering, generate a `16:9` Framing Audit Sheet with green `9:16` center guides over every candidate raw clip and inspect it by eye (`read_file`).
   - Assign explicit `(x0, x1)` normalized horizontal crop coordinates (`0.0` = far left, `0.5` = center, `1.0` = far right) per shot:
     - Off-center subject -> lock `x0..x1` directly onto the subject (`0.24..0.34` left or `0.66..0.76` right).
     - Wide two-shot / action reveal -> apply smooth linear Pan-Scan (`x_expr = (iw-1080)*(x0+(x1-x0)*min(t/dur,1))`).
   - After rendering, eye-verify the post-crop vertical QC contact sheet (`0` cut-off faces/subjects) before sending to CEO or publishing.
3. **HARD — Exact `1:1` Per-Beat Lip-Sync Lock (`0.000s` Drift).**
   - **Why hard:** CEO ruling `Q-20261216-1812-9393` (V2 rejected for `"เสียงไม่ตรงกับปาก"`).
   - Every beat's raw video clip group MUST sum to that beat's **exact audio duration** from `unified_6lang_1x_timeline.json` (`0.000s` cumulative drift across beat transitions).
   - Place the speaker's on-mouth close-up raw clip **FIRST at `t = 0.00`** of that beat so mouth movement starts in sync with the voice; follow with reaction/OTS/action/pan shots (`100%` Native `1.0x`, `0` Slow, `0` Freeze).
4. **HARD — Brand & Duanju Hook Overlay Kit (Style A V3 Approved Layout).**
   - **Why hard:** CEO ruling `Q-20261216-1812-9393` (V2 rejected for missing top-right logo; V3 locked the brand layout so muted scrollers grasp the conflict in `1.5s` and bottom text stays above YouTube Shorts' UI zone `y > 1580`).
   - **Top-Right Circular `[JT]` Logo (BL Style):** `/opt/MoonieXHQ/Work/cn-series/publish/endframe/jade_tally_real_logo_circle.png`, `104×104px` at `(x=928, y=72)` with emerald `#00E085` + gold `#FFE082` rim and soft drop shadow.
   - **Top Pill Badge:** `พากย์ไทย 10 เสียง · <ชื่อซีรีส์>` (`Kanit-Bold 32px`, emerald pill `#00A86B`, `y=196..248`).
   - **2-Line Duanju 3-Second Viral Hook Headline:** `Kanit-Black` (`74px` white top line at `y=262` + `72px` gold `#FFD740` punchline at `y=346`, `10px` black stroke + drop shadow) so muted scrollers grasp the conflict in `1.5s`.
   - **Bottom Safe-Zone Tag:** `Kanit-Bold 36px` at `y=1475` (strictly above YouTube Shorts' bottom UI zone `y > 1580`).
5. **Standalone Micro-Drama Pacing (`30s – 3:00` min) & Audio Master:**
   - Pick a self-contained conflict -> confrontation -> twist/climax beat block (`>= 70%` character dialogue). Do NOT beg viewers to watch the full video; let the Short stand on its own as pure entertainment.
   - Audio master: original `1.0x` Thai audio (`0.15s` fade-in, `0.45s` fade-out, `loudnorm=I=-14:TP=-1.0:LRA=11`, AAC `192k`).

## Procedure

1. **Select Beat Window (`45s – 2:30` min):** Read `unified_6lang_1x_timeline.json` for the target episode and pick 3–6 consecutive high-conflict dialogue beats (e.g., `S2 EP01 B82–B85` = `77.83s`). Record exact `AUD_START`, `AUD_END`, and each beat's exact duration.
2. **Fetch Raw Clips & Eye-Audit `16:9` Framing:** Download only the raw `.mp4` clips for those beats from Drive `All Scene/` + `s2_ep<nn>_1x_th.m4a` from `Soundtrack/`. Generate the `16:9` audit sheet with green `9:16` guides and inspect by eye (`read_file`) to assign per-shot `(dur, x0, x1)` summing to each beat's exact duration.
3. **Render `1080×1920 @ 24fps` Master + `4-Spot` Post-Crop QC Sheet:** Run the per-shot `scale=-2:1920:flags=lanczos,crop=1080:1920:'<x_expr>':0` pipeline, concat cleanly, apply the Style A V3 overlay (top-right `[JT]` logo + Hook Banner + bottom safe-zone tag), and mix the exact `[AUD_START..AUD_END]` Thai audio slice.
4. **Eye-QC & Publish:** Inspect the post-crop 4-spot/contact sheet by eye (`0` cropped faces, `[JT]` logo clean, text crisp). Before uploading, send the final Short to the CEO on a review card (one media item) and upload only after approval. Then upload to `@JadeTally` (`UCR_-P9I4Cyp5iDCltw7fk5w`) with `#Shorts #JadeTally #อนิเมะจีน3D #พากย์ไทย`, and delete temporary Contabo build files once published.

## Field Notes
- **2026-12-17 (CEO `Q-20261216-1812-9393`):** V1 (sliced from `arc1_TH_v3.mp4`) rejected in favor of raw `All Scene/` re-edit; V2 (`S2 EP01 B82–B85` raw clips) approved for Style A Smart-Crop/Pan-Scan visual quality but flagged for beat-drift lip-sync and missing top-right logo; V3 locked exact `1:1` per-beat sync (`0.000s` drift) + circular `[JT]` top-right logo (`x=928, y=72`) and was approved by CEO to save as this Skill and publish live.
