# MYPASAKON editing modules

Use CMO's HyperFrames project as the implementation reference. On Contabo it lives at `/opt/MoonieXHQ/Work/bitunix-ep34/module-demo/`: `PALETTE.md`, `build.py`, `compositions/` and `MODULE-DEMO.mp4`. For shipped Bitunix adaptations use the `ep3/v5` and `ep4/v5` compositions and compare against EP3 v10 and EP4 v11. The demo labels and placements require reconciliation against those later exports before reuse.

| Zone / reference | Choose for | Inputs and checks |
|---|---|---|
| MP-EVIDENCE / post-Hook | First selection before B-roll, Q-20261220-0731-e2b8 | Check the exact action on screen. Source fresh evidence if the archive lacks a match. File and verify originals with search terms, dates and provenance in ALL Assets. |
| MP-COVER / layered artwork | Approved Q-20261220-0100-4563 · Forex EP4 onward | Render a textured warm gold and brown topic background without the host. Keep the brief Thai hook in Google Fonts Sarabun ExtraBold with a gold emphasis frame. Export background + text, separate transparent brand overlay and final composite. |
| MP-SOUND / action cues | Every cut and revision | [Editor SFX](../../CMO_Standard_EditorSFX/SKILL.md), isolated voice, Flow bed and peak-aligned effects. Check the exported audio before Gate 2. |
| MP-DEMO / Forex EP3 V4 | Show what a spoken action changes | Label examples, highlight the control on the verb and hold the numeric result. For comparisons change one variable. Use the same units and price movement. Keep subtitles below the demo on the warm moving background. |
| MP-EVIDENCE / EP4 V3 | A confusing real screen needs a visual explanation | Use a sourced original, time a short reveal to the voice, check the effect in mono, and record the Drive ID and checksum. Check all footage for duplicate imagery across the whole episode. |
| MP-HOOK | Animated version of the approved cover | Layer the lip-synced presenter over the rendered background, with separate animated title and signature. Check the silhouette at the opening and exit. |
| A · Gold Sweep | Brief step change | 10 frames at 30 fps. Align whoosh_arrow_02 to the center. |
| B · Candle Steps | New topic or demonstration | 18 frames. Align whoosh_clean_03 to the center with switch_ui_05 at −4 and +4 frames. Retain the presenter when used with a talking hook. |
| C · Price Break | Occasional reversal or reveal | 24 frames. Lead with whoosh_arrow_02 at −6 frames, then impact_deep_whoosh_02 and stamp_thud_05 at center. |
| Body / MP2 full-frame host | Personal example or explanation | Host take, narration range, headline and caption. Leave the face clear and sync mouth movement to the approved voice. |
| Body / MP3 screen plus presenter | Show the action being discussed while keeping the host in view | Two inputs with independent trims. Place the ring away from the key control, UI rail and subtitles. |
| Body / MP4 action callout | Show a real tap or setting | Source and hit point, timestamp, callout. Anchor motion to the actual control and match the spoken cue. |
| Body / MP5 simulation | Explain an interaction that needs a constructed example | Instrument, sample values, actions and timing. Label it as a simulation and keep it distinct from real app evidence. |
| Body / MP-BROLL | Show the metaphorical situation, discipline, or mood behind a spoken point (strictly separate from Real News/App Evidence & Host Lipsync A-Roll) | `9:16` Warm Brown/Gold Concept Art frame selected first -> `Veo 3` Image-to-Video (`5–6 s`, 1 subtle partial motion per shot, locked camera/light/tone; zero baked text/logos). Avoid looping a shot across beats. |
| Body / MP6–MP7 comparison or number | Explain a contrast or a meaningful quantity | Labels, units, evidence, focus. Show one main idea at a time and keep sample values labelled. |
| Ending / EP3–4 presenter or CTA | Close on the lesson or the client deliverable | Teach-only endings can use a takeaway. Use the approved sponsor badge, CTA and disclosures only where the brief calls for them. |

## EP3/EP4 assembly reference

CMO built the approved look from the HyperFrames module demo and used 41 render windows in EP3 and 55 in EP4. Use the approved masters for the artistic reference and the window logs to identify how the parts were built. A render window may contain one or more distinct visual cues.

- Put live footage edge to edge. Build the hook as a layered composition with the presenter and headline over the background. Alternate a full-frame presenter, a presenter ring, action callouts, and footage that proves the current spoken line.
- Keep text over the imagery and use text-only screens sparingly, at most 15% of runtime per the CMO cut brief. Follow the cue for each headline, caption and action. Cover-fit framing keeps the subject and controls visible.
- Make a footage ledger before composing. Use unique, clean, vertical source ranges. Avoid stretching or looping short B-roll. When supplied desktop footage is landscape, prepare a shot list for vertical captures or flag any alternate treatment for review first.
- Put the approved narration at the center of the mix. Duck the music underneath and spot sound effects at meaningful cuts and timed visual actions. Check the encoded output against the narration and inspect each window.
- For a new episode, validate the hook and a representative body sequence using these rules before committing to the whole cut.

## EP5 organic revisions

- EP5 v5 passed CEO review in Codex on 2026-12-13. Its standalone averaging-down module reveals the three illustrative order lines at 0:17.40–0:22.57. On Contabo, see `/opt/MoonieXHQ/Work/mypasakon/ep5-organic-recut/modules/averaging-down/` for the source overlay and `v5/edit.tsv` in the same project for the final scene order.
- When a mobile screen recording stands on its own, fit the complete original frame into the vertical canvas. Preserve the phone UI proportions. Fill the side margins with mirrored, softly blurred edge pixels from the recording. Keep the original center sharp and the two margins even. Use a crop only for a deliberate detail shot or when the brief calls for it.
- When a clean recording shows the action that makes the hook credible, open on that recording. Give the viewer time to see the action before cutting to the presenter. Introduce standalone motion after the hook and distribute B-roll through later beats. Keep each visual treatment long enough to read before switching. Use relevant photographs from approved shared assets with a restrained push-in or pull-out when the shot benefits from it.
- When motion explains the spoken idea on its own, place it on a quiet Brown/Gold background. Keep real footage for shots that need to show the actual situation or interface. A standalone animated diagram is a motion scene.
- For a standalone presenter ring, center the ring above the headline and align both to the same axis. Aim for 15–25% of the visible frame area. At 1080 × 1920, a 680 px circle covers 17.5%. Check the beanie, cheeks and chin at the start, middle and end of the take and preserve clearance around them.
- Allocate 10–25% of total runtime to contextual B-roll (strictly distinct from Real News/Filing/MT5 Evidence and Host Lipsync A-Roll). Check `Work/_shared_mypasakon/SHARED_ASSETS.json` and Drive `ALL DRAFT/ASSETS/AI Assets/MYPASAKON (9:16)` (`1TYQbXsEduH-gWMtfpwrMZq2r6x0PiU51`) first before generating; exclude Black Liquidity B-roll and broker-branded assets from organic cuts.
- **2-Stage Concept-Art-to-Veo3 B-Roll Standard (CEO ruling 2026-12-19):** every newly generated MYPASAKON B-roll clip starts from a curated `9:16` Warm Brown/Gold Concept Art still (select frame first), then uses Image-to-Video (`Veo 3 / Veo 3.1` direction, `5–6 s`) with **one subtle partial movement per shot** while locking camera angle, lighting, and Warm Brown/Gold tone. File approved `.mp4` videos (VIDEO ONLY, MD5-verified) in `ALL DRAFT/ASSETS/AI Assets/MYPASAKON (9:16)` (`1TYQbXsEduH-gWMtfpwrMZq2r6x0PiU51`) using `{BEAT}_{SUBJECT}_{SCREEN_VIEW}_({action-en})_({คำพูดไทย})_({DD-MM-YYYY})_({Model}).mp4` so editors reuse the 20-shot library across episodes.

## Editor workflow

1. Split into Hook, non-linear Body, and Ending. In the Body choose modules by sentence and use at least five distinct treatments across the episode, avoiding consecutive reuse of the same treatment. Use the [current Brown/Gold standard](../../CMO_Standard_MYPASAKON_BrownGold/SKILL.md) in every episode.
2. For every new episode, propose at least one new reusable module. Keep a stable name, independent composition, inputs, intended beat, render instructions, and a short example. Existing demos and one-off parameter changes alone do not count as a new module.
3. Render only the short example first and attach it to the episode's review card in Run Inbox. For revisions render the changed example again. After approval, add the new module to the palette with its source and example, then render the full episode.
4. Check at 1080×1920 and 30 fps, with captions around 70% of screen height as the EP3/EP4 starting point. Check the first frame, clean cuts, content matching and TikTok safe areas. For client work, prefer a different clean shot over a visible censor patch. Check the GSAP timeline name in each actual window before adding subtitles, and check the assembled video against the approved audio duration.
5. For sponsorships, confirm where the actual tie-in starts and use its badge and contractual close if required. For organic episodes, mentions are optional and the edit can be a self-contained explanation or lesson. Logos, CTA assets and demo UI are optional module inputs only when relevant to the brief.

## Transition selection · Q-20261220-0120-e407

All three treatments are approved options. Use clean cuts for routine changes. Skip any or all effects when they distract from a spoken instruction. EP4 uses three isolated changes over 3:17. This is a reference, not a minimum. Preserve speech timing, compensate for each SFX peak and remove redundant whooshes. Reference files under `Work/mypasakon-forex-ep4-mt5-sl/`: `Hook_Review/transitions.py`, `Gate2_Revision/hook_cut.py` and `Gate2_Revision/sound.py`.
