---
name: CMO_Workflow_MYPASAKON
kind: workflow
description: 'WORKFLOW — End-to-end MYPASAKON (@mypasakon) TikTok episode loop with Dual-Voice routing (CEO real voice for client/sponsored work; ElevenLabs eleven_v4_turbo cloned voice or real voice per CEO call for general/scheduled organic work) -> Gate 1 /run audio approval -> selective presenter shots -> optional approved Lipsync and studio restyle -> Viral x BL V7.8 Smart-Zoom cut -> Gate 2 /run video approval -> Drive and TikTok Draft only. Trigger on /CMO_Workflow_MYPASAKON, "ทำคลิป MYPASAKON", "ตัดคลิป MYPASAKON", "ตัด Death Air MYPASAKON", "MYPASAKON workflow", "ทำ EP MYPASAKON". Not for BLACK LIQUIDITY (CMO_Workflow_BlackLiquidity) or ILAG short films (CMO_Workflow_ShortFilm).'
owner: CMO
audience: [cmo, cto, project_head, video_editor, developer]
created_by: agent
author: {role: project_head, date: "2026-11-25"}
improved_by:
  - {role: project_head, date: "2026-11-26", note: "Added mandatory Step 8 (omni12_restyle: Google Flow Omni 1.2 Flash 1080p winter knit sweater + sharp studio upgrade + sync-omni FFT lock) and centered 304x304 Circular PiP per Q-20261126-1038-beb0"}
  - {role: project_head, date: "2026-12-14", note: "Added mandatory Step 13 Edit Kit/ archive + 3-host immediate disk cleanup upon TikTok Draft / client review delivery via tools/episode_kit.py (CEO Q-20261213-1754-0163)"}
  - {role: cmo, date: "2026-12-19", note: "Added Dual-Voice Track routing (CEO Q-20261218-2126-f1e1): Track 1 Real CEO Voice mandatory for client/sponsored episodes; Track 2 ElevenLabs eleven_v4_turbo (0.5x) Instant Voice Clone ('Golf Pasakon - MYPASAKON (Rawcut 48kHz)' via Agents-Core/prod ELEVENLABS_API_KEY_RW) approved for general/scheduled organic episodes per CEO direction, plus 4-hashtag TikTok cap"}
  - {role: cmo, date: "2026-12-19", note: "Wired Spoken PASAKON Voice DNA (16-clip scribe_v2 corpus) + canonical eleven_v4_turbo voice_settings (stability=0.40, similarity_boost=0.85, speed=1.02, <=650 chars/chunk) + mandatory tools/mypasakon_voice_master.py 6-band Studio Mic EQ & Dynamic Volume Envelope mastering (<=1.0 dB error) + Selective Smart Audio Overlap J-Cut (--pace-mode smart-overlap --overlap-ms 135 with 6 Protected Thinking/Countdown/UI-Tap/CTA Hold Zones, Q-20261219-1234-5a11) into Steps 3-4"}
  - {role: cmo, date: "2026-12-19", note: "Updated Step 9 B-roll standard (CEO 2026-12-19 22:12 TH): 9:16 Warm Brown/Gold Concept Art frame selected first -> Veo 3 Image-to-Video (5-6s, 1 subtle partial motion, locked camera/light/tone), strict 3-lane separation from Real News/App Evidence & Host A-Roll, and MD5-verified filing in ALL DRAFT/ASSETS/AI Assets/MYPASAKON (9:16) (<drive-id>)"}
aka: [mypasakon-workflow]
---

# MYPASAKON episode — end to end (`@mypasakon`)

One run turns either **Track 1 — the CEO's real recorded voice** (`.mp4`/`.mov`/`.m4a` dropped into `Audio/` on Drive, **mandatory for all client/sponsored campaigns**) OR **Track 2 — the CEO's approved ElevenLabs AI Cloned Voice** (`eleven_v4_turbo`, `0.5x` credit multiplier, cloned voice `"Golf Pasakon - MYPASAKON (Rawcut 48kHz)"` via Infisical `Agents-Core/prod` `ELEVENLABS_API_KEY_RW`, **approved for general/scheduled organic episodes when designated by the CEO**, `Q-20261218-2126-f1e1`) plus the episode `Script` into a finished `1080×1920 @ 30fps` TikTok episode in **MYPASAKON Warm Brown/Gold (EP3/EP4 reference)**, modeled on `CMO_Workflow_BlackLiquidity`'s full-loop discipline with **two mandatory CEO checkpoints on `terminal.mooniex.com/run`** (`Q-20261125-1010-e3b0`) and **full-content length** (`Q-20261125-1010-88f9`, typically `2:30–4:00` covering the complete tutorial/brief, never truncated to 60s unless requested).

Order, tools, dependencies, cost ceiling, verify checks and node ids live in `flow.yaml` beside this file; visual tokens live in `CMO_Standard_MYPASAKON_BrownGold`; client script handoff rules live in `CMO_Procedure_ClientScript_Handoff`; 4-hashtag TikTok AI cap rules live in `CMO_Rules_TikTok_Hashtags` (Slot #1 `#MYPASAKON`, Slots #2–#4 search keywords, Slot #5 reserved for CEO).

## How an agent joins a run

1. Open or create the episode's `STATUS.md` (template below).
2. Read `node:`, look up that node in `flow.yaml`, read the matching `### Step` below, and read its owner skill.
3. Send all CEO media approvals (`Gate 1` audio and `Gate 2` final video) to `terminal.mooniex.com/run` via `tools/ask_run.py ask --project "MYPASAKON" --lane "cmo" --media ...` (`ALL_Protocol_RunInbox`). Use the Run Inbox result for the audio gate. Every Fal.ai credit-consuming call also requires its own prior Run Command Card identifying the model, operation, quantity and estimated cost.

## Rules that hold on every step

1. **HARD — Dual-Voice Track Rule (`Q-20261218-2126-f1e1`, 2026-12-19):**
   - **Sponsored / Client Work (`งานลูกค้า`):** Always uses **Track 1 (CEO's real recorded voice)**. Never substitute AI cloned voice on a client/broker campaign unless the CEO explicitly overrides it.
   - **General / Scheduled Organic Work (`งานทั่วไป ที่ต้องโพสต์ตามเวลา`):** May use **Track 2 (ElevenLabs `eleven_v4_turbo` AI Cloned Voice `"Golf Pasakon - MYPASAKON (Rawcut 48kHz)"`, `Agents-Core/prod` `ELEVENLABS_API_KEY_RW`)** or Track 1 (Real Voice) as the CEO specifies per task. Never log or expose `ELEVENLABS_API_KEY_RW` (`ALL_Rules_Secrets`).
   - **Why hard:** scope & secrets — CEO ruling `Q-20261218-2126-f1e1` mandates real CEO voice on client/sponsored campaigns (AI clone allowed only for designated organic work), and `ELEVENLABS_API_KEY_RW` must never be logged or exposed (`ALL_Rules_Secrets`).
2. **HARD — Gate 1 before Lipsync (`ALL_Rules_Approvals`, `Q-20261125-1010-e3b0`).** Never fire paid Lipsync API calls until the CEO taps `ใช้ได้` on the trimmed/synthesized master `.mp3` in `gate1_audio` (applies to BOTH Track 1 real voice and Track 2 AI cloned voice). Lock the narration first. Plan only the presenter moments that carry a beat, then obtain the exact spend approval before calling the provider.
   **Why hard:** money & approval — paid Lipsync API calls spend credits before the audio is locked, so `ALL_Rules_Approvals` / `Q-20261125-1010-e3b0` require CEO approval on `gate1_audio` (and exact spend approval) first.
2. **Spoken-meaning fidelity over verbatim reading.** The CEO speaks naturally and does not read the `Script` word-for-word. During `audio_trim`, keep natural conversational phrasing (`นะครับ`, `เนี่ย`, spontaneous examples) while pruning:
   - **Dead Air** (`> 0.25s` pauses tightened to natural `0.06–0.16s` breaths),
   - **False starts & tongue-slips** (`"ใน และ..."`, `"เขาเรา..."`, `"อาจจะมี เอ่อ..."`),
   - **Repeated takes** (when the CEO says the same sentence twice, keep the cleaner, more confident delivery),
   - **Looping tangents** that drift away from the `Script` / client brief.
3. **Zero mid-syllable clips.** Snap every cut to a zero-crossing (`±5ms`) with `10ms` raised-cosine fades (`tools/mypasakon_audio_trim.py render`) and **listen to the rendered seams by ear** (`read_file` on verification `.mp3` halves) before raising `gate1_audio`.
4. **Drive & Disk Hygiene.** Read `CXO_Rules_GDrive_Filing` before touching Google Drive (`ALL DRAFT/MYPASAKON`, folder ID in `CXO_Knowledge_GDrive_FolderMap`). Never commit media to git; delete temporary raw `.mov` downloads and intermediate segment MP4s once the final cut passes QC (`ALL_Rules_DiskHygiene`).

## The steps

For handoff to AGY Mac, open the [editor handoff and verified paths](references/editor-handoff.md).

## Draft and edit standards

Use [CMO_Standard_MYPASAKON_Draft](../CMO_Standard_MYPASAKON_Draft/SKILL.md) for every MYPASAKON script, including organic posts and lessons. Use client handoff and sponsor deliverables when the brief calls for them. For a teaching-only episode, an explanation and demonstration can carry the full clip.

Before cutting, confirm the supplied audio, approved master and transcript status, footage for each beat, presenter material, and any sponsor assets. Use the [editing module palette](../CMO_Procedure_MYPASAKON_Cut/references/modular-palette.md). Each new episode adds at least one module, reviewed as a short sample before full render.

### Step 1 · Script and folder [node: script]

For beginner lessons, use the [CEO-approved Day 1 teaching and editing reference](../CMO_Procedure_MYPASAKON_Cut/references/day1-approved.md) before drafting and again at picture review.

See the [AGY Editor handoff for Day 1 and Day 2](../CMO_Procedure_MYPASAKON_Cut/references/agy-editor-lessons.md) for the approved masters, source kits, chart checks, audio timing and UI examples.

**DAY series only.** Follow the [five-part DAY lesson sequence](../CMO_Procedure_MYPASAKON_Cut/references/day-series.md). Hook → immediately say what this clip teaches and what the viewer can do by the end → demonstrate the whole task → one simple recap → finish with comment homework. Other formats retain their own structure.
Do: prepare the shared Script in the episode Drive folder following `CMO_Standard_MYPASAKON_Draft`. For a sponsored episode use `CMO_Procedure_ClientScript_Handoff` for the copy-ready Topic / Tags / Script block and client review. For other organic episodes outside DAY, choose the closing from the lesson or story.
Gate: shared Script Doc and Drive subfolders exist, and client brief compliance (banned words, required CTAs/tie-ins) is verified.

### Step 2 · Script approval [node: script_ok]
Do: wait for CEO approval (and client/broker sign-off on sponsored campaigns). Any client revision note goes back through `CMO_Procedure_ClientScript_Handoff` (update Google Doc in place + resend all pure blocks to Telegram and chat).
Gate: approved script version recorded in `STATUS.md`.

### Step 3 · Voice source: Raw CEO upload (Track 1) or ElevenLabs `eleven_v4_turbo` synthesis (Track 2) [node: raw_voice]
Do:
- **Track 1 (Client/Sponsored — or Organic when CEO records real voice):** the CEO drops raw voice (`.mp4`/`.mov` + optional pickup `.m4a` + screen recording `.mov`) into the episode's `Audio/` folder on Drive. Download into local scratch (`ilag_sync.py download`).
- **Track 2 (Organic/General when designated for AI Voice, `Q-20261218-2126-f1e1`):** synthesize the approved **Spoken `PASAKON Voice`** script (`CMO_Standard_MYPASAKON_Draft`, encoding `160ms`/`300ms`/`400ms` breath pauses with single space, `, `, and `... `) in `<= 650` spoken-character (`<= 42s`) dramatic chunks using ElevenLabs **`eleven_v4_turbo`** (`0.5x` credit rate) on cloned voice **`"Golf Pasakon - MYPASAKON (Rawcut 48kHz)"`** (`voice_id: JsGBqUZeHzHwzdyan0af`, `voice_settings: {"stability": 0.40, "similarity_boost": 0.85, "speed": 1.02}` — query via `.venv/bin/python tools/mypasakon_voice_master.py voice-settings`) under `tools/infisical_setup.py run Agents-Core prod --as contabo` (`ELEVENLABS_API_KEY_RW`).
Gate: raw voice file or synthesized AI narration chunks verified locally via `ffprobe`.

### Step 4 · Narration edit, Selective Smart J-Cut pacing, and master [node: audio_trim]
Do:
- **Track 1 (Real Voice):** follow [CMO_Procedure_MYPASAKON_AudioTrim](../CMO_Procedure_MYPASAKON_AudioTrim/SKILL.md) to match the raw take, select complete phrases, then run `.venv/bin/python tools/mypasakon_voice_master.py pace --input <clean.wav> --output <MYPASAKON_EP_Trimmed_Clean.mp3> --pace-mode smart-overlap --overlap-ms 135 [--hold-ranges "<t0-t1,...>"]`, re-transcribe, and verify `-14 LUFS`.
- **Track 2 (AI Voice):** run `.venv/bin/python tools/mypasakon_voice_master.py master --chunks <chunk_01.mp3 ...> --pauses-ms "300,400,..." --pace-mode smart-overlap --overlap-ms 135 [--hold-ranges "<t0-t1,...>"] --output <MYPASAKON_EP_Mastered.mp3> --json-report <voice_master_report.json>` (`Q-20261219-1234-5a11`). This applies Golf's Dynamic Volume Envelope + Closed-Loop 6-Band Studio Mic EQ + **Selective 2-Track Checkerboard Audio Overlap J-Cut** (`75–135 ms` sentence-tail overlap on narrative lines, `< 115 ms` Thai stop-consonant guard, and **zero J-Cut overlap** on Protected Hold Zones: `3-2-1` countdowns/thinking beats, shock-number reveals, rhetorical questions, live `MT5`/UI button-tap steps, hook-end transition whoosh, and final closing CTA; use `--pace-mode dead-air` on pure step-by-step UI tutorials). Verify `mean_abs_tonal_error_db <= 1.0` via `.venv/bin/python tools/mypasakon_voice_master.py verify-eq <MYPASAKON_EP_Mastered.mp3> --before <raw.mp3>`, listen by ear (`read_file` on the mastered `.mp3`) to verify zero swallowed Thai compound words, and extract final word/phrase timestamps (`scribe_v2` / `cues-approved.json`) **after** pacing so lipsync & graphics lock to the paced master clock.
Gate: versioned paced clean narration (`mean_abs_tonal_error_db <= 1.0 dB` on Track 2, ear-audited), EDL/cues timed on the final paced track, and audio QC report ready for Gate 1.

### Step 5 · Gate 1 audio approval [node: gate1_audio]
Do: send `MYPASAKON_<EP>_Trimmed_Clean.mp3` to `/run` as a single-media Question Card (`tools/ask_run.py ask --project "MYPASAKON" --lane "cmo" --media <trimmed.mp3> --caption "..."`, single media item without `--pick` so `/run` renders `ใช้ได้ / แก้ / ไม่เอา`). Print Card ID + URL and stop turn.
Gate: CEO taps `ใช้ได้` (`ask_run.py wait <Q-id> --max-wait 1` verified). If `แก้`, apply the CEO's timestamp notes in `edl_spec.json` and re-run Step 4.

### Step 6 · Select presenter ranges [node: chunks_15s]
Mark phrase-aligned presenter moments in the cut. Start with the hook and at most one mid-episode insert when they earn their screen time. A close can use the evidence or a comment prompt. Count only the seconds selected for lipsync and honor the episode budget. EP5 used 3.40 s + 7.15 s. Record final-cut In/Out, source, reason and layout in the face ledger. If a late picture decision is pending, make the review with temporary framing first.

### Step 7 · Avatar lipsync [node: lipsync]
Before lip-sync, select one [approved 4K master](../mypasakon-wardrobe/masters.json) or the approved client look. Record presenter.preset_id, drive_id and md5 in _MANIFEST.json and use it at original speed throughout. Dry-run `tools/fal_lipsync.py`, then create a Run Command Card for the exact invocation. State model, operation, clip count, duration, estimate and cap. Verify an affirmative result before calling Fal.ai. A retry that exceeds scope needs its own approval. **MYPASAKON uses sync lipsync v3** (CEO 2026-12-23: "mypasakon อยากได้ lync v3 fal.ai ... ก่อนหน้านั้นใช้ v2"): set `"model": "lipsync-3"` in the job file (`fal-ai/sync-lipsync/v3`, $8/min = $0.1333/s); confirm the current tool estimate for each job. [SUPERSEDED 2026-12-23] "EP5 used Lipsync 2.0 at $0.05/s for $0.5275". A clean real presenter recording or an existing approved sync can fulfill this step without spend. Verify mouth synchronization and cadence against the narration.

### Step 8 · Optional studio restyle [node: omni12_restyle]
Keep the selected master for every shot. A restyle replaces the whole clip’s presenter source. If the brief asks for a different studio, estimate cost and get the applicable Run approval before generation. Test a short section and verify frame cadence and audio alignment. Normalize or phase-lock a returned shot if it has an audio offset.

### Step 9 · Evidence and B-roll [node: broll_footage]

Follow [MYPASAKON wardrobe](../mypasakon-wardrobe/SKILL.md). Use exactly one presenter preset per clip, including the hook cutout, every lip-sync segment, presenter ring, inserts and CTA. Match each shot to the manifest before Gate 2. Change outfits only between clips. Prefer 01–03. Approved 04 is an alternate with original mirrored embroidery and softer background edges.

First match the post-Hook narration to real evidence. Inspect the shared library, source missing visuals, file reusable originals with searchable descriptions and verify the Drive receipts before Gate 2. Apply the [first editing check](../CMO_Procedure_MYPASAKON_Cut/SKILL.md#channel-specific-rules-mypasakon-vs-black-liquidity) from CEO Q-20261220-0731-e2b8.
Keep the three visual lanes strictly separate (`CMO_Standard_MYPASAKON_BrownGold`, CEO ruling 2026-12-19):
1. **Real Evidence (`>= 40–65%`):** Match real screen recordings (`MT5`, `TradingView`), SEC filings, and financial press captures to each spoken claim in faithful source colors (`100%` full-bleed frameless, `Rule 10`) and log every source range.
2. **Host Presenter `A-Roll` (`~15–20%`):** Synced beats from the selected master (`Step 6–8`) — never mix host likeness into generic AI B-roll.
3. **Concept-Art-to-Veo3 `B-Roll` (`10–25%`):** Reuse existing clips from `Work/_shared_mypasakon/SHARED_ASSETS.json` and Drive `ALL DRAFT/ASSETS/AI Assets/MYPASAKON (9:16)` (`<drive-id>`) first. Whenever generating new MYPASAKON B-roll (such as the 20-shot reusable pack), **always generate and select a `9:16` Warm Brown/Gold Concept Art still frame first**, then animate via **Image-to-Video (`Veo 3 / Veo 3.1` direction, `5–6 s`) with strictly ONE subtle partial movement per shot**, preserving camera angle, lighting, and Warm Brown/Gold tone (obtain prior Run Card spend approval before any credit-consuming API call). File finished `.mp4` B-roll clips (VIDEO ONLY, MD5-verified by ID) into `<drive-id>` under `{BEAT}_{SUBJECT}_{SCREEN_VIEW}_({action-en})_({คำพูดไทย})_({DD-MM-YYYY})_({Model}).mp4` (keep source Concept Art stills in `AI Drafts/` / `Edit Kit/`). A standalone explanation can also use uncluttered minimal motion over Brown/Gold.

### Step 10 · Compose and mix [node: compose_cut]
Use the current cut skill and modular palette. Let each visual treatment read before switching. Give a centered presenter ring 15–25% of frame area with face clearance. Use narration as the lead track, place SFX on meaningful beats and duck licensed Google Flow music beneath speech. Match the voice duration with frame-locked 1080 × 1920 at 30 fps. Select branding, disclosure and closing according to the episode brief.

### Sound and cover review [node: sound_review]

Apply [Editor SFX](../CMO_Standard_EditorSFX/SKILL.md) on every export. Record audible checks and match cues to the rendered master. Use the MP-COVER module for the separate topic artwork, Sarabun title and brand overlay.

### Step 11 · Cut and visual QC [node: qc_check]
Do: run `tools/mypasakon_audio_trim.py verify-cut --video <final.mp4> --audio <trimmed.mp3> --sheet <qc_8frame_sheet.jpg>` AND inspect a `4×2` **iPhone TikTok Viewer UI Simulation Sheet** (`scale = 933/1920`, `54.34px` side crop, right-rail icons blended on top) via `read_file` to verify zero face/beanie overlap, zero ring collision in PiP, true-center Smart-Zoom targets, zero TikTok UI collision, and centered CTA clearance.
Gate: `verify-cut` returns `"ok": true` (`1080×1920`, `30.0 fps`, `-16.5..-11.5 LUFS`) and iPhone UI simulation passes 100%.

### Step 12 · Gate 2 video approval [node: gate2_video]
Do: send `MYPASAKON_<EP>_Full_1080p.mp4` to `/run` (`tools/ask_run.py ask --project "MYPASAKON" --lane "cmo" --media <final.mp4> ...`), print Card ID + URL, and end turn. Note: when reading multi-media card picks back, always verify via `ask_run.py wait <Q-id> --max-wait 1` (`picked:` line) rather than trusting the mailbox wake summary's `choice` fallback.
Gate: CEO taps `ใช้ได้` on `/run`.

### Step 13 · TikTok Draft only, `Edit Kit/` Drive archive, and tool-only local cleanup [node: publish]
CEO Q-20261220-0049-5a9c. Only TikTok Draft is enabled. Leave YouTube and Facebook unscheduled until explicitly enabled. Check the exact approved master and any existing receipt. Run `tools/tiktok_post.py post --account mypasakon --file <master> --draft` once. Record `publish_id` and `SEND_TO_USER_INBOX`. Reconcile ambiguous sends before retrying. Send one Telegram cover photo with the clean description, risk line and four hashtags starting with #MYPASAKON. Resume only incomplete steps.

Do: as soon as the cut is delivered to the TikTok inbox OR sent to a sponsor/client for review (`CEO Q-20261213-1754-0163`):
**HARD (data safety, 2026-12-23): do not run `episode_kit.py archive --clean-local` on any host until the fix (PR #1020) is merged. Run `archive` without it, and `pull` only into an empty folder, because `pull` overwrites local files that differ.** Why hard: irreversible data loss. The flag deleted the whole work folder, including files the pack step never uploaded.
1. Run `python3 Agents/Core/tools/episode_kit.py archive --drive-episode <folder_id> ...` to populate the episode's standard 4 subfolders on Google Drive (`CXO_Rules_GDrive_Filing` §TikTok & Client Episodes):
   - `Audio/` (raw voice, approved trimmed master, `edl_spec.json`, `transcript.json`),
   - `AI Drafts/` (paid lipsync clips, episode-specific screen captures),
   - **`Edit Kit/`** (portable `render.py` / `build.py`, `edit.tsv` / `beats.json`, `cmo-art.mjs`, `styles.css` with zero hardcoded OS paths — using `episode_kit.py env` + relative paths — `Pure-Art.jpg` + `cover.html`, `plates.tar.gz` + `plates.manifest.json`, `SHARED_ASSETS.json`, and `BUILD.md`),
   - `Finals/` (clean `Final.mp4`, `Cover.jpg`, `description.txt` only — never mix code into `Finals/`).
2. Confirm 100% per-file `md5Checksum` read-back by Drive `file_id`. รัน episode_kit.py archive --clean-local บนเครื่องที่มีโฟลเดอร์นั้น ห้ามลบโฟลเดอร์งานด้วยวิธีอื่น ถ้าเครื่องมือปฏิเสธ ให้หยุดและแจ้งเจ้าของงาน. `--clean-local` goes in the same command as the upload; run later on its own it refuses to delete. Never leave renders in Contabo `/tmp/`.
3. If the client or CEO later requests a revision, restore on demand with `python3 Agents/Core/tools/episode_kit.py pull --drive-episode <folder_id> --dest Work/<ep>`, render the targeted fix as `_v2` (Rule 11), and clean local disk again.
Gate: `Audio/`, `AI Drafts/`, `Edit Kit/`, and `Finals/` all MD5-verified on Drive by ID, `publish_id` / client link delivered, and `Work/<ep>` cleaned by the tool on the machine that holds it.

## STATUS.md template

```
flow: mypasakon · run: <YYYY-MM-DD>-<ep-slug>
node: <current node id> · state: running | waiting:CEO | blocked:<blocker code>
done: [<node ids>]
blocker: <code> — <one line>
spent: $<cash> API · <turns> turns
gate1_card: <Q-id or pending>
gate2_card: <Q-id or pending>
```

## Field notes
- 2026-11-25 [MISSING] §Step 9 & §Step 11 OS leak scrub — on the initial `IUX24` full-loop Demo, raw `320.38s` voice + `5.01s` pickup trimmed `-29.4%` (`95.76s` dead air & 18 retakes removed) -> `229.63s` (`3:50`) master passed Gate 1 on first listen, and 8-frame visual QC caught a brief macOS Launchpad transition at `IUX24.mov` `t=157.6s` in `s24_warning_m2` (re-pointed to `t=138.5s` and re-rendered `seg_23` in 4s) · evidence: Q-20261125-1010-88f9, Q-20261125-1010-e3b0, Q-20261125-1018-c6f1, Q-20261125-1059-e579 · status: promoted
- 2026-11-26 [MISSING] §Step 8 `omni12_restyle` + `sync-omni` — CEO approved upgrading all `15s` Lipsync clips through Google Flow `Omni 1.2 Flash` (`องค์ประกอบ` `<VIDEO_REF_0>`) into a smart-casual Western winter charcoal-black ribbed merino sweater + sharp `1080×1920` architectural wood-slat studio (`RUN-20261126-1015-8e87` `12 cr` for `4s` `1080p`, `Q-20261126-1038-beb0`: `"ผ่านเลย! บรรจุเข้า MYPASAKON Workflow ใช้กับคลิปจริงทุกตอน"`); measured a `+292.7ms` silent lead-in (`0.407` raw 16kHz waveform correlation) added by Flow, handled automatically by `tools/mypasakon_audio_trim.py sync-omni` · evidence: Q-20261125-1618-f177, RUN-20261126-1015-8e87, Q-20261126-1038-beb0 · status: promoted

- 2026-12-22 [MISSING] scheduled TikTok Draft jobs: `tiktok_post.py post` does not refresh the token. Check the expiry against the send time and run `tiktok_post.py refresh --account mypasakon` first · evidence: token would expire 19:31 TH before the 19:45 send, 22 Dec, cmo-e785343f · status: pending
- 2026-12-23 [MISSING] lipsync model: fal sync lipsync v2 replaced by v3 (`fal-ai/sync-lipsync/v3`, $8/min) in `tools/fal_lipsync.py` · evidence: CEO 2026-12-23, commit 98266d14 · status: promoted
- 2026-12-23 [MISSING] Day lessons: Days 4-7 each need a real MT5 demo phone screen recording from the CEO; ask for it before production starts · evidence: series.txt Day4-7 visual cues, Q-20261222-1927-0214 · status: pending
- 2026-12-23 [MISSING] §presenter preset before lip-sync: the linked `mypasakon-wardrobe/masters.json` and `looks.json` carry `redacted-public-repo` as drive_id; read real IDs from Agents-Wikis `media-registry/mypasakon-wardrobe/` · evidence: Agents-Wikis 9186a668 (mac-wardrobe-json-diff.patch) · status: pending
