---
name: CMO_Workflow_BlackLiquidity
kind: workflow
description: "WORKFLOW — One BLACK LIQUIDITY episode end to end as a Flow: script to publish, through ClaudeFlow stages, Jev, compose, checker and editor. Trigger on /CMO_Workflow_BlackLiquidity, \"ทำ BL EP ใหม่\", \"BL ตอนนี้อยู่ขั้นไหน\". Use instead of CMO_Procedure_BlackLiquidity_Cut for the episode order; not for ILAG short films (CMO_Workflow_ShortFilm)."
owner: CMO
created_by: agent
author: {role: cto, date: "2026-10-02"}
audience: [cmo, cto, video_editor, browser_operator, developer]
improved_by:
  - {role: project_head, date: "2026-11-29", what: "V8.2 3-Zone Non-Linear Modular Cut (9 Zone-2 modules + Titanium iPhone 16 Pro MT5) & MoonieX Poster 1-Card Auto-Queue publish pipe (CEO Q-20261128-1838-47ed, Q-20261128-1943-d2ca)"}
  - {role: project_head, date: "2026-12-13", what: "Fal.ai Run Card spend gate, AGY EP66/EP65/EP64 reference priority, M11 #content hook, and editor-handoff.md"}
  - {role: project_head, date: "2026-12-13", what: "Pointer to CMO_Procedure_BlackLiquidity_Cut §5a.3 Module M12 & tools/bl_evidence_v5.py (CEO EP69 V5 approval)"}
  - {role: project_head, date: "2026-12-18", what: "Pinned Tutorial 01–03 as canonical Customer-Care App Tutorial Reference Set + added Lane B zero-lipsync 2-card App Tutorial workflow (CEO 2026-12-18 '3 คลิปนี้คุณภาพมากๆ ฉันชอบสุดๆ เป็นตัวอย่างให้กับคลิปต่อๆ ไปที่สอนการใช้งานได้ด้วยนะ')"}
  - {role: cmo, date: "2026-12-18", what: "Step 16 & Step 17: Smart Queue 16:00 TH primary anchor, 4-button Final Video Review Card, 03:00 HEADER_DATE grace & $0 auto re-render (--stamped-date / --edit-kit-dir), and automatic YT/FB API publish + TikTok Draft delivery (CEO Q-20261217-2055-46fa, Q-20261217-2137-16e7)"}
  - {role: cmo, date: "2026-12-19", what: "Step 4 & Lane B: Selective Smart Audio Overlap J-Cut (tools/mypasakon_voice_master.py pace --pace-mode smart-overlap --overlap-ms 135 on Viral Exposé; --pace-mode dead-air with 250-400ms UI-tap holds on Lane B Tutorials + 6 Protected Thinking/Countdown/Reveal/CTA Hold Zones, CEO Q-20261219-1234-5a11)"}
---

# BLACK LIQUIDITY episode — end to end

One run turns one approved script into a TikTok episode on @black_liquidity (the AI-avatar channel that
exposes Forex and Ponzi scams), with the cut and its sources filed on Drive. The CEO starts every run by hand;
the BL CMO on Contabo watches it. One run may spend at most the `budget.cash_usd` in `flow.yaml` in API
credit. Order, tools, providers, costs, verify commands and stages live in `flow.yaml` beside this file; this
file says how to work each step and points to the skill that owns its rules. Written 2026-10-02 by the CTO
from the EP57–EP60 runs (task-8ba088ce, task-47ab0231, task-8f940c57, task-c32c40e8) for the CMO, who owns it.

## HARD — Censor every private detail in screen recordings (CEO 2026-12-05 14:41 TH, Q-20261205-0722-124d)
CEO: "คลิปอัดจอ สิ่งต้องห้ามที่ห้ามเอามาในคลิปเลย จะเอามาใส่ได้ก็ต่อเมื่อเราต้องสอนเขาอะไรบางอย่าง เราจะ Censor ไว้เสมอ ... นั่นเป็นมาตรฐานในการทำ video ลงออนไลน์ ... อัปเดตเป็นกฎหลักเลย".
- Default: a screen recording that shows private data does not go into a cut at all.
- Only when the clip must teach a step may it be used, and then EVERY private item is blurred/blocked for its whole time on screen: passwords, 2FA/authenticator keys, QR codes and OTPs, usernames/emails/UIDs, names, ID-card numbers and photos, faces in selfie/KYC screens, phone numbers, addresses, balances tied to a person, transaction/wallet ids.
- Check frame by frame before the review card; a missed frame is a leak once posted. The review card states "privacy censored: <what>".
- Not needed for news or anything already public.
- **Why HARD:** a post cannot be unposted; a 2FA key or ID card on TikTok is an account takeover or an identity theft risk (found 5 Dec in Bitunix Assets/Screen Record, task-94916618).

## HARD — Fix by sample first; one new module every EP (CEO 2026-12-06 22:07 TH, Q-20261206-1451-1942)
CEO: "แนะนำว่า ให้ลองทำมาเป็นตัวอย่างก่อน ทำแยกแบบที่แก้มาสั้นๆ ... เมื่อใช้งานได้แล้ว ก็ update skill ... ค่อยเรนเดอร์ตัวเต็มอีกรอบ" · "ในทุกๆ EP ใหม่ จะต้องมี Module ใหม่ เพิ่มมา 1 อัน ... ก่อนเพิ่ม module จริง ต้องส่งมาให้ตรวจก่อนเรนเดอร์เต็มทั้งคลิป".
- A CEO fix list is answered with one short sample per fix (a still or 3-5 s clip each), on ONE card, before any full re-render. Only after he approves the samples: update the Cut skill, then render the full episode.
- Every new EP adds 1 new module to the palette. Show it as a short sample on the script/sample card; the full render waits for his OK. Reusing old modules is allowed, but never with zero new ones.
- Script cards: one card per script, never a combined card (CEO Q-20261206-0641-fbcb: "แบบนี้ปรับไม่ได้").
- Review card: one media item (the final video) + options; a cover goes as a link (two media turn into pick items).

## One topic, every channel it fits (CEO 2026-12-05 ~13:30 TH)
CEO: "จริงๆ 1 เนื้อหาสามารถแยกลง 2 ช่องได้ ถ้าช่องนั้นเหมาะกับเนื้อหานั้นๆ แค่ต้องปรับโทนและ voice ให้เข้ากับช่องนั้นๆ".
- At #content triage, decide for EACH channel (MYPASAKON, BLACK LIQUIDITY, others) whether the topic fits; the triage note lists every channel it goes to, not one.
- Same facts, rewritten per channel: BL = AI avatar, BL script standard, its own voice; MYPASAKON = CEO voice, guide tone. Never post the same cut twice.
- BL needs no CEO voice, so a BL version can ship while the MYPASAKON version waits for his recording.
- Client work (Bitunix) stays on the channel the client bought.

## How an agent joins a run

1. Open the run's `STATUS.md` (template below). No file means the run is at `script`; create it.
2. Read its `node:`, then that node in `flow.yaml` (tool, owner skill, verify, gate), then the matching step
   below, then the owner skill.
3. Do the step, run its verify, update `STATUS.md` (node, state, done, blocker, spent) and file the outputs.
4. Anything that needs the CEO goes out as one list, each item with a recommended answer.

## Rules that hold on every step

**Fal.ai credits require a Run Card first (CEO, 2026-12-13).** Before any credit-consuming Fal.ai call, state the episode, stage, model, quantity and estimated cost in Run Inbox and wait for an affirmative CEO decision covering that call. Apply this to TTS, lipsync, footage generation, and retries outside an already approved scope. An instruction to start an episode is not spend approval.

1. **HARD — money (`ALL_Rules_Approvals`).** No paid stage runs before `approve` passes, and a run stays
   under its cash cap. A retry of a paid stage needs room under that cap; work out the room before you
   retry, and ask the CEO with the exact amount when there is none. The watcher holds the cap by the fal +
   OpenRouter balance delta: ClaudeFlow's own guard (`EP_BUDGET_USD`, default $3.00, `src/lib/cost-ledger.js`)
   stops only at its own ledger total and does not count the OpenRouter `prompts` call.
   **Why hard:** money. A fired API call cannot be taken back, and a truncated `prompts` call still bills
   (EP59, $0.167 sunk).
2. Compliance on what the episode says belongs to `CMO_Standard_BlackLiquidity_Script` (§Compliance). Every
   step that changes a spoken word or an on-screen claim goes back through it. Official `@black_liquidity` XM & Exness affiliate links and `CodeXM` (`898DY`) live in `CXO_Knowledge_ChannelPartnerLinks`.
3. Drive: read `CXO_Rules_GDrive_Filing` before the first Drive action of the session. md5 is the proof of
   an upload.
4. Media never goes in git: scripts, beats and reports go in the repo, renders and clips go on Drive.
5. A render on Contabo runs one at a time and needs `free -m` checked first: the box has 7.9 GB for every
   session (field note 2026-10-02 in `CXO_Protocol_DevSpawn` §3d).

## Editorial references from AGY Mac

CEO selection on 2026-12-13: use the three numbered Black Liquidity projects immediately before EP67 as the initial reference set. Use EP66 first for overall style, EP65 next, and EP64 as the third reference. EP64 is a Basket project; use its shared layout and editing practices where relevant and keep its Shop CTA specific to Basket episodes.

| Priority | Project | Drive source |
|---|---|---|
| 1 | EP66 · Elon Musk / MicroStrategy rumor | [Episode](https://drive.google.com/drive/folders/1O6SEjRD1F4sdmvzhtZbmfcHogl2Tn6Yt) · [Finals](https://drive.google.com/drive/folders/10whaqZn_SFbrfLt8ItHzWMxnDwpsSbao) |
| 2 | EP65 · Satoshi / 50 BTC rumor | [Episode](https://drive.google.com/drive/folders/1j8b87cB7A9yBGm_2ucceGDLXjur0WEyW) · [Finals](https://drive.google.com/drive/folders/1ob64NLd0ZWOWaU6Lkp94BcBI1tfCkW1v) |
| 3 | EP64 · BL Basket EP3 screen switching | [Episode](https://drive.google.com/drive/folders/1-hyVvPIj7LzZi31v1BPPsdigHd77ZEg6) · [Finals](https://drive.google.com/drive/folders/1JtOcHUJ_U0mVnS6CrBEJmzf03v_TWWfO) |

Pin the exact reference cut or editable project version and the section used before starting an edit. Resolve the exact cut using the AGY handoff or approval record if a Finals folder has multiple exports. An approval to send an episode to TikTok does not add it to this table. Update this list only when the CEO selects a new episode or specifies a section to use. AGY and Codex on Mac and Claude on Contabo use the same list when editing. Winbox receives the pinned edit package for rendering.

### Customer-Care App Tutorial Reference Set (`Module M15`, CEO selection 2026-12-18)

CEO selection on 2026-12-18 (*"3 คลิปนี้ คุณภาพมากๆ แล้วนะ ฉันชอบสุดๆไปเลย เป็นตัวอย่างให้กับ คลิปต่อๆ ไปที่สอนการใช้งานได้ด้วยนะ"*): whenever producing a **Customer-Care Step-by-Step App Tutorial** (`สอนการใช้งานแอปให้ลูกค้าทำตามตอนตอบแชท`, distinct from Viral Exposé episodes), use **Lane B** below and pull these 3 gold-standard reference cuts + `Edit Kit/` tars:

| Priority | Tutorial Project | Drive Episode · Finals · Edit Kit |
|---|---|---|
| 1 | **Tutorial 03** · XM เปิดบัญชีเทรดเพิ่ม + ใส่รหัสพันธมิตรรับรีเบท (`73.7s`, first-try approval `Q-20261217-1755-583f`) | [Episode](https://drive.google.com/drive/folders/1vAmgcs7baOdWBORCVHeItpEbwBGWN4lr) · [Final MP4](https://drive.google.com/file/d/1JucaHvSV-FtoCNzDp-3OcZOpjvAr6sh3/view) · [Edit Kit](https://drive.google.com/file/d/1no4tymUZPeOylOJbB33gInwHF0D7D_75/view) |
| 2 | **Tutorial 02** · Exness ย้ายพาร์ทเนอร์ + หลักฐาน MT5 Auto-Rebate `D-NULL` & ถอนจริง (`95.0s`, `Q-20261217-1727-0361`) | [Episode](https://drive.google.com/drive/folders/1RKEPPZ92VagIWDpoaCDXOo9XLv69-OJz) · [Final MP4](https://drive.google.com/file/d/1zApW7k0JvO6OKQnWi6PJ4r9OFMqucAhi/view) · [Edit Kit](https://drive.google.com/file/d/1melpX9_BMujVzXQs07jBhhfOJSfnwF-V/view) |
| 3 | **Tutorial 01** · XM โอนเงินคืนสเปรด MyWallet เข้าพอร์ตเทรด MT5 (`87.5s`, `Q-20261217-1533-2ce2`) | [Episode](https://drive.google.com/drive/folders/1nRAxsieWAINNhoQ_GiJCYlgOvof_-f5_) · [Final MP4](https://drive.google.com/file/d/1FnJdPoX83uFGpM0ie-KPO8BpG110QY1n/view) · [Edit Kit](https://drive.google.com/file/d/1uolTmzLdCYOcPP6E0gdUEkfwan3pBEn1/view) |

### Lane B · Customer-Care App Tutorial Fast-Track Flow (Zero Lipsync, ~$0.05–$0.07 TTS, 2 Run Cards Total)

Do **NOT** run Sync Labs avatar lipsync, `scene_prompts`, or Jev on App Tutorial clips — the real mobile app screen is 100% of the visual story (`CMO_Procedure_BlackLiquidity_Cut` §5a.6 `Module M15`):
1. **Empirical Raw Recording Probe (`1fps` Contact Sheet First):** Extract `1fps` contact sheets + full-res key frames from the raw phone recording *before* writing a single line of script so every hidden toggle (e.g. `"โปรดป้อนที่นี่"`), validation rule (`"ขั้นต่ำ 5 ตัวอักษร"`), raw interruption (iOS screenshot editor, Keychain popups, push banners, typo loops), and PII/code/promo region is mapped by frame number.
2. **Card 1 — `[STEP-1..N]` Advisor Script + Single-Call `Charon` TTS Spend Card (`~$0.06`):** Write the polite advisor script (`CMO_Standard_BlackLiquidity_Script` §Customer-Care Step-by-Step Tutorial Mode, opening `"วิธี...สำหรับคนที่...อยู่แล้วนะครับ เดี๋ยวผมจะมาสอน step by step เลย"`), price 1 combined call via `tools/fal_tts.py --dry-run` (`fal-ai/gemini-3.8-flash-tts`, `Charon`; no `language_code`/`temperature`) [SUPERSEDED 2026-12-22: `gemini-3.1-flash-tts` answers 422, deprecated 18 Dec, RUN-20261222-1701-a2bb], attach a Kanit preview PNG, and wait for CEO approval on `/run`. (While waiting, pre-build the clean censored CFR cache + pixel-measured callout boxes at `$0`.)
3. **Render + Mandatory Carbon Director Full-Res Eye-QC (`callout_boxes_qc.jpg` + `censor_audit.jpg`):** Tighten intra-step dead air via `tools/mypasakon_voice_master.py pace --pace-mode dead-air --dead-air-gap-ms 25` while preserving `250–400 ms` step-holds at every `[STEP-n]` button tap (never J-Cut overlap across UI taps, `Q-20261219-1234-5a11`; `-14.0 LUFS` with `-24dB` `BL01` BGM + `curated-48k/` SFX), render `1080×1920 @ 30fps`, and inspect **every** `[t_in+0.16s, mid, t_out-0.16s]` `1:1` callout crop + full-res risk frames via `read_file` (`0px` drift, dead-center capsule symmetry, full keyboard mosaic during code typing, opaque dark pills, zero public links/codes). Fix any defect before raising Card 2.
4. **Card 2 — Final Video Review -> TikTok Draft + Telegram -> Drive `Edit Kit/` Archive:** Raise 1 video review card (`ask_run.py ask`); upon approval, push to `@black_liquidity` TikTok Draft (`SEND_TO_USER_INBOX`) + single-bubble Telegram Cover & pure 5-hashtag Description (0 links/codes), then archive `Finals/` + `Audio/` + `Edit Kit/` to `ALL DRAFT/BLACK LIQUIDITY/` with `100%` MD5 verification by Drive ID and clear `Work/`.

## The steps

### Step 1 · Script [node: script]
Do: write the script to `CMO_Standard_BlackLiquidity_Script`, one `[SECTION-n] spoken line` per row in
`prototypes/bl<ep>-script/SCRIPT.tsv`. Forecast the voice length at about 11.4 spoken non-space characters
per second (EP57–EP60 ran 14.2, 12.1, 11.5, 11.4: the rate is falling). TODO(cmo): who picks the topic today
(the CEO hands one over, or the CMO proposes), and whether a topic node belongs before this one.
Gate: the standard's own check passes, and the forecast is inside the episode target.

### Step 2 · Script approval [node: approve]
Do: send the CEO the exact text, plus the forecast length and the forecast cost of the paid stages (lipsync
≈ chars ÷ 11.4 × 0.5 × $0.0117 × 1.028, plus about $0.16 for `prompts`). Commit the approved file and
quote the CEO's words in `STATUS.md`. A later wording change goes back through this step.
Gate: the approval names this text; the sha is in `STATUS.md`.

### Step 3 · Row and Drive folder [node: drive]
Do: `node scripts/run-bl-script.js --title=… --script-file=…` in the ClaudeFlow checkout caches the script
verbatim (status `MANUAL_RUN`, which the automatic crons never pick up). Then run
`node scripts/resume-video.js <row> --stages=drive_setup`. Read `row.script` back and compare it to the
approved file before any paid stage. The `script` stage then reports `skipped`; that is correct, because the
LLM writer must never run on an approved script.
Gate: byte-equal read-back and a Drive folder id, both in `STATUS.md`.

### Step 4 · Voice (TTS + Selective Smart J-Cut Pacing) [node: tts]
**Channel voice (CEO 2026-12-23, `Q-20261222-1921-a699`: a changed voice makes viewers lose the channel).** Exposé and knowledge episodes use `Achird` with the style string in ClaudeFlow `src/video/videotts.js`, sped up to about 1.15x as in EP78 (`prepare_audio.py` in its Edit Kit). `Charon` and the polite advisor register are only for Lane B app tutorials. Before writing or rendering, open the newest approved episode's Edit Kit and match its script register, voice and cut.
Do: synthesize chunked TTS (`<= 750` chars / `<= 45s` per chunk, `CMO_Procedure_BlackLiquidity_Cut` §5a.4 item 8), then run `tools/mypasakon_voice_master.py pace --input <joined.wav> --output <audio-hq-jcut.mp3> --pace-mode smart-overlap --overlap-ms 135 [--hold-ranges "<t0-t1,...>"]` (`Q-20261219-1234-5a11`) **before** Step 6 `transcript` and Step 7 `lipsync` (cuts runtime & paid Lipsync seconds by `~12–15%` while protecting `< 115 ms` Thai stop-consonant closures and preserving `250–800 ms` pauses on `3-2-1` countdowns/thinking prompts, shock-number reveals, rhetorical questions, UI-tap callouts, hook-end transition, and final CTA). Ear-audit via `read_file` and log the ffprobe duration. The cost ledger over-counts TTS and leaves OpenRouter out, so the real spend is the fal and OpenRouter balance delta (numbers only, never a key).
Gate: ear-audited J-Cut paced master (`-14.0 LUFS / -1.5 dBTP`) with zero swallowed Thai compound words and protected thinking/reveal pauses intact before `transcript` and `lipsync`.

### Step 5 · Scene prompts [node: prompts]
Do: `--stages=scene_prompts`. The call uses about 15k of its hard 16,384 output tokens. A truncated reply
fails with "Unterminated string in JSON" and saves nothing, so check the room under the cap before the
single retry (Rule 1).
Gate: one item per script line in `_MANIFEST.json`.

### Step 6 · Transcript [node: transcript]
Do: `--stages=transcript` after `tts`.
Gate: every script line is found in `row.transcript`; lipsync splits its parts on these timings.

### Step 7 · Lipsync [node: lipsync]
Do: `--stages=lipsync`. It needs `row.transcript` and the voice track, and it bills on the real seconds of
the avatar parts (about half the episode). It is the biggest cash item of a run, so spot-check each part.
Gate: every part is on Drive and its mouth is in sync.

### Step 8 · B-roll scenes [node: scenes]
Do: `--stages=scenes`. Clips come from the B-roll catalogue first (EP59 38/40 and EP60 40/40 matched,
none generated). A scene with no clip that is a real-footage beat stays empty on purpose; name it in
`STATUS.md`. A Kling generation costs money, so it needs the CEO's OK on the exact cost first.
Gate: every non-real-footage scene has a clip.

### Step 9 · Editor hand-off [node: handoff]
Do: `--stages=editor_handoff` as soon as Steps 4–8 pass their gates, before any edit work starts. It costs
nothing: it only sets the row to DONE and marks the manifest stage (`runEditorHandoff` in `videogen.js`).
The scripter waits on it, so a run that skips it never reaches the edit. EP58–EP60 briefs stopped before it;
later runs do not. `resume-video.js --dry-run` shows `scenes` as missing after every stage-by-stage run;
that is a gap in the diagnoser, not a failure.
Gate: voice, transcript, lipsync parts and scene clips are all on Drive, and the row reads DONE.

### Step 10 · Real footage [node: footage]
If this episode came from a CEO `#content` attachment, first run `CMO_Procedure_BlackLiquidity_Cut`
§5a.1 (M11). Match the attachment to the script, check the original source, and prepare the redacted
opening or explanatory shot for the storyboard. Credit the public poster when the story explicitly
cites them. Otherwise mask only the identifying details and keep the evidence legible.

Do: capture the pages the script cites with `tools/bl_realfootage.py run --shots <shots.yaml> --episode
bl<ep> --drive-parent <folder>`, which censors by the DOM, never logs in, and writes `REAL_MANIFEST.json`.
`CMO_Procedure_BlackLiquidity_Cut` §5a owns how real footage is used in the cut. TODO(cmo): who writes `shots.yaml`
from the script today, and which machine runs the capture (EP59's 14 stills were uploaded by a helper
script, not by this runner).
Gate: every real-footage line has its clip or still, and each upload's md5 matches.

### Step 11 · Jev editorial calls [node: jev]
Do: follow `CMO_Procedure_BlackLiquidity_JevEditor`: run `plan` on `SCRIPT.tsv` with
`--manifest real/REAL_MANIFEST.json`, then `storyboard`. Check that the decision provider is configured
before trusting the output. On EP58 every one of 127 answers came back null at $0 because no provider was
set, and the tool gave no warning.
Gate: no answered row is null, and every flagged row has been looked at.

### Step 12 · Scripter [node: scripter]
Do: `tools/bl_scripter.py` reads the script, the timings, the Jev decisions and one frame per line, and
writes `beats.json` in one `claude -p` call on the plan (no API key). Alone it does not ship: in the
2026-09-25 A/B its output failed the checker (`docs/ops/bl-ab-2026-09-25/REPORT.md`), so it feeds the editor.
Gate: one beats row per script line.

### Step 13 · Compose and render [node: compose]

For the AGY-style BL opening, render a separate portrait Hook Cover and use its graphic as the first shot in the timeline. Follow the pinned reference episode's title treatments and transition timing. Keep spoken subtitles and evidence cards for the following shot. Export the cover as its own file and check the first actual frame, the transition, and the first evidence frame before review.
Do: `tools/bl_compose.py --beats … --generator-dir … --t-max …` per `CMO_Procedure_BlackLiquidity_Cut`. On
Contabo a window of 9 s or less renders in 5–11 min. Render the windows one at a time (Rule 5).
Gate: a full render; `check_pieces_landed` passed.

### Step 14 · Checker [node: checker]
Do: `tools/bl_checker.py --video … --beats … --composition …`. Add `--face-box` when a face is on screen,
or the text-over-face gate passes without checking anything (Cut skill field note). Hand the editor every
failure by name.
Gate: exit 0, or the failures are listed for Step 15.

### Step 15 · Editor [node: editor]
Do: a `video_editor` works the cut under `CMO_Procedure_BlackLiquidity_Cut` (including §5a.1 `M11` `#content` source
hook, §5a.2 adaptive narrator ring, and §6h's **3-Zone Non-Linear Modular Skill Palette** in
`.claude/skills/CMO_Procedure_BlackLiquidity_Cut/scripts/bl_modular_palette.py` and
`.claude/skills/CMO_Procedure_BlackLiquidity_Cut/references/modular-3zone-palette.md`: Zone 1 real-subject/object
hook cover, Zone 2 non-linear selection across `M1..M11` — real broadcast news, `1:1` -> Smart-Zoom web highlight,
centered Titanium iPhone 16 Pro MT4/MT5 screen, plain-Thai tangible scale grid, adaptive BL narrator ring, BL action
montage, VS Split-Screen Battle, Margin-Call Push Alert, X-Ray Single Candle Anatomy, Rumor-Truth Flip, and `#content`
40–50% primary-source evidence — with `opaqueBg=true` on standalone graphic scenes and fresh plate builds so adjacent
modules never bleed across seams, plus Zone 3 `CMO_Procedure_TikTok_CTAMotion`). Proactively propose new visual modules
whenever a gap appears by rendering a `15–25s` demo clip to `/run` (`Q-20261128-1838-47ed`). It fixes what the checker
and the CEO's taste flag, re-renders from `compose`, and merges with `tools/bl_merge.py` (KIN-entry grace via
`--beats`). It reads 8 spread frames (on an iPhone TikTok viewer safe-zone sheet) and writes `REPORT.md`.
Gate: `validate_nonlinear_plan` passes (>=5 distinct Zone-2 modules, 0 back-to-back repeats), seam check + checker
pass on the final, and the report names every change from `beats.json`.

### Step 16 · CEO review [node: review]
Do (**3-mode publish schedule pick**): ensure the render's top-right date stamp (`#bug` / `id="header-date" data-role="header-date"` and literal `HEADER_DATE = "DD MMM YY"` in `Edit Kit`) is parameterized so it can be re-rendered at `$0` if the publish date shifts (if the CEO pre-noted a target day number in Step 2's script approval comment, stamp that target date upfront). Raise **one** `/run` Final Video Review Card (`role="project_head" --project "BlackLiquidity" --lane "cmo"`, Card #3 of the 3-card episode flow — zero extra cards) via `CMO_Procedure_MoonieXPoster_Queue` (`tools/mooniex_poster.py submit --stamped-date YYYY-MM-DD --edit-kit-dir <path>`) carrying the final cut, standalone cover link, checker result, and 4-hashtag TikTok description (`#BLACKLIQUIDITY` first + 3 search tags reserving Slot `#5` for the CEO, verified with `scripts/check-post-text.sh`) with **4 options** (`CEO Q-20261217-2137-16e7`):
1. `อนุมัติ · ทันที (โพสต์ภายในวันนี้ AI จัดสล็อตไวที่สุดให้)`
2. `อนุมัติ · ตามคิว (เอาไปต่อท้ายสุด เวลาหลัก 16:00 น.)`
3. `อนุมัติ · ระบุวันที่เอง (พิมพ์เฉพาะตัวเลขวันในช่องคอมเมนต์)` *(Smart numeric parser `1..31`: `>= today` = this month, `< today` = next month, missing `31` = rolls to day `1` of next month; if `>31`, mixed text+digits, missing number, or `5/5` full -> never guess, raise a short confirmation `Q-...` card!)*
4. `ขอแก้ไขเนื้อหา / ตัดใหม่` *(sets `NEEDS_REVISION` and wakes the session with text + up to 5 comment images to return to `compose` or `editor`, never to an earlier paid stage unless the CEO asks).*
Gate: the CEO's approval tap + confirmed target publish date & slot on `/run` (`Q-...`), quoted in `STATUS.md`.

### Step 17 · Publish [node: publish]
Do (**Smart-queue multi-platform publish: `16:00 น.` anchor · `Max 5/day` · `03:00 น.` date-stamp sync · `Edit Kit/` archive · tool-only local cleanup**): upon the CEO's approval tap in Step 16, execute `CMO_Procedure_MoonieXPoster_Queue` Step 4 **without raising a post-upload card** (`CEO Q-20261217-2055-46fa` & `Q-20261217-2137-16e7`):
- **Top-Right Date-Stamp Check (`03:00 น.` Grace Rule):** if publishing urgently between `00:00–03:00 น.`, the previous night's top-right date stamp may remain; if `>= 03:01 น.` or scheduled onto any date where `HEADER_DATE != target_publish_date`, automatically update `HEADER_DATE` in `Edit Kit` and **re-render the visual layer at `$0`** before uploading!
- **YouTube (`@blackliquidityth`, `UCOAepnUB9kmEj75ofIrbgjg`) & Facebook Page (`facebook.com/blackliquidity`):** schedule/publish via API at the assigned slot (`16:00 น.` primary anchor, or dynamically spaced `3–4.5h` apart across `1..5` daily clips — never exceeding **5 clips/day** and never canceling already-scheduled clips; `containsSyntheticMedia=True`, custom cover, zero links/codes in descriptions, purposeful moderate tags). *(Exception: TikTok Shop Basket clips and private Customer-Care Tutorials pass `--tiktok-only`.)*
- **TikTok (`@black_liquidity`):** deliver to **TikTok Draft** (`SEND_TO_USER_INBOX`) + single-bubble Telegram Cover & pure 4-hashtag Description (`send_media_to_ceo`, zero queue text in caption) + **`MoonieX Poster` Gmail & `/run` queue row** showing the exact recommended manual TikTok post time.
**HARD (data safety, 2026-12-23): do not run `episode_kit.py archive --clean-local` on any host until the fix (PR #1020) is merged. Run `archive` without it, and `pull` only into an empty folder, because `pull` overwrites local files that differ.** Why hard: irreversible data loss. The flag deleted the whole work folder, including files the pack step never uploaded.
Immediately upon multi-platform delivery/scheduling (or client review link delivery), run `python3 tools/episode_kit.py archive --drive-episode <folder_id> ...` (`CEO Q-20261213-1754-0163`, `CXO_Rules_GDrive_Filing` §TikTok & Client Episodes):
1. Archive `Audio/` (master + `cues-approved.json` + `voice-takes.tar.gz`), `AI Drafts/` (paid lipsyncs), **`Edit Kit/`** (portable `render.py`, `graphics.cjs`, `compose.html`, `styles.css`, `EDIT-HANDOFF.md` with zero OS-hardcoded Chrome/Puppeteer paths, `Pure-Art.jpg` + `cover.html`, `plates.tar.gz` + `plates.manifest.json` folding `real/` captures & `highlights.json`, `SHARED_ASSETS.json`, and `BUILD.md`), and `Finals/` (clean `Final.mp4`, `Cover.jpg`, `description.txt`).
2. Verify 100% per-file `md5Checksum` read-back by Drive `file_id`. รัน episode_kit.py archive --clean-local บนเครื่องที่มีโฟลเดอร์นั้น ห้ามลบโฟลเดอร์งานด้วยวิธีอื่น ถ้าเครื่องมือปฏิเสธ ให้หยุดและแจ้งเจ้าของงาน. `--clean-local` goes in the same command as the upload; run later on its own it refuses to delete. Never leave renders in Contabo `/tmp/`. Use `python3 tools/episode_kit.py pull` if a later revision is requested.
`[SUPERSEDED 2026-11-29, CEO Q-20261122-1706-dd92 & Q-20261128-1943-d2ca]` "no tool in the repo posts to TikTok…
The post is made by hand with the cart link" — `tools/tiktok_post.py` / `tools/mooniex_poster.py` now deliver every
approved episode to TikTok Drafts + single-bubble Telegram.
Gate: TikTok `publish_id` (`v_inbox_file~v2....`), YouTube `video_id`, and Facebook post/video ID recorded, single-bubble Telegram cover+caption delivered, `Edit Kit/` + `Finals/` MD5-verified on Drive, and the episode folder cleaned by the tool on the machine that holds it.

## STATUS.md template

```
flow: bl · run: <YYYY-MM-DD>-ep<NN>
node: <current node id> · state: running | waiting:CEO | blocked:<blocker code>
done: [<node ids>]
blocker: <code> — <one line>
spent: $<cash> API · <turns> turns
```

## Field notes
- 2026-10-13 [WRONG] §Step 1 length forecast — "the rate is falling" (14.2, 12.1, 11.5, 11.4) broke on EP61: 852 spoken characters came out at 68.0 s after the pipeline's 1.15x speed-up, 12.5 chars/s. The series is not monotone; forecast with the 11.4 to 12.5 range and expect 68 to 75 s for 852 characters · evidence: Mac CTO 671f688f report on row 487a79be (voice md5 4e8cd994), EP61 task-d002e35e · status: pending
- 2026-10-13 [MISSING] §Step 4 voice gate — "within 5% of the forecast, a bigger miss goes back to the CEO" stopped EP61 for a CEO question although the voice was SHORTER (68.0 s against 74.7 s), inside the 75 s cap and cheaper (lipsync bills on seconds). A miss that is longer than forecast or over the cap goes to the CEO; a shorter one inside the cap is the CMO's call, logged as decided-for-CEO · evidence: EP61 hold 13 Oct, CMO decision to the Mac CTO · status: pending
- 2026-10-13 [MISSING] §Step 3 to 9 who runs it — every paid stage has `host: mac` in flow.yaml, so a Contabo CMO cannot run them; the hand-off to the live Mac CTO is a message with the origin/main sha of the approved script, the exact approved spend, the stop rule (balance delta passes the approved total) and the voice gate. Say so in the steps · evidence: EP61 hand-off to Mac CTO 671f688f, a16ca562 · status: pending
- 2026-10-13 [MISSING] real-footage step where the raw stills go — `tools/bl_realfootage.py` writes the raw, uncensored captures to the repo-relative `output/bl-realfootage/<ep>/` (DEFAULT_OUT_ROOT), untracked inside the worker's worktree, so they sit in a directory that is removed with the worktree and show as untracked on a merge. Brief the worker with `--out /opt/MoonieXHQ/Work/<task>/out` (Work/RULES: out/ goes to Assets or Drive); after the run copy to `Assets/Agents/Core/bl-realfootage/<ep>/` and md5-check before anything is removed · evidence: task-d002e35e (16 files, 8.7 MB, copied 13 Oct, md5 all match), CTO e106b78b's close-out letter · status: pending
- 2026-10-13 [WRONG] Step 4 voice gate — the forecast in STATUS.md is made from the raw speaking rate (11.4 chars/s, 74.7 s for 852 chars), but the pipeline speeds the joined track up 1.15x with ffmpeg before upload (`[videotts] FFmpeg speed 1.15x`), so the delivered voice ran 68.0 s (raw 78.2 s), -8.9% and outside the ±5% gate. Measured delivered rate: 852 / 68.0 = 12.5 chars/s. Forecast against the delivered track (chars / 12.5), or gate on the raw length the log prints · evidence: EP61 row 487a79be, Drive voice md5 4e8cd994…, session cto-671f688f · status: pending
- 2026-10-14 [MISSING] publish / A-B read — how to read post times and views from TikTok Studio without the CEO: with the BL Chrome logged in (Browser Home `tiktok-bl`, CDP 9282) open `tiktokstudio/content` (the list is virtualised: step the scroll container by ~500 px and collect rows, a single scroll-to-bottom shows only 2023 posts) and `tiktokstudio/analytics/<video id>` (text gives views, watch time, full-watch %, traffic source, search queries; the 7-day chart does not come out as text, so a 48 h split is not readable that way). The Chrome's zone is Europe/Berlin, so the dates shown are CEST (Thai = +5 h). Lifetime views of the 6 posts before EP58 sit at 337–481, the yardstick for "did the cover change anything". The arm a post carries is not in Studio; match the cover to frame 0 of the two finals, or ask the CEO · evidence: CMO c4432bad 14 Oct, EP58 post 7693208243417402645 (365 views after 9 days; EP59 and EP60 not posted) · status: pending
- 2026-10-14 [MISSING] publish / A-B read — which arm a post carries: the Studio analytics page of a post has no `<video>`, no poster and no cover in its DOM (a spinner after 14 s), so a cover cannot be fetched from there. The content list does show every post's thumbnail, but only after ~10 s and not as an `<img>` the script can list: take a viewport screenshot of `tiktokstudio/content` after the rows paint and crop the thumbnail from that. Match it to the finals with a 60x80 grayscale normalised correlation (centre-crop the 9:16 frame to 3:4, drop the bottom strip that holds the duration label), run the same match against every other final as a control, and confirm on one side-by-side sheet. EP58: arm A 0.78 at 46.5 s, arm B 0.42, controls 0.26 to 0.49. It only works when the two arms differ at the cover frame (EP58's do, mean pixel difference 72 at that second); check that before trusting it. A script that wraps each route in its own try returns a partial result; one without it cost a card to a `document.images.forEach` bug (an HTMLCollection has no forEach) · evidence: Run cards RUN-20261013-1959-ad26, -2003-8cb6 (failed), -2026-ff6a; `prototypes/bl-tiktok-ops/AB_POSTS.md` 0c2805a3 · status: pending
- 2026-10-14 [MISSING] §publish — how to fill and schedule a post in TikTok Studio from the `tiktok-bl` Browser Home (CDP 9282) when nobody is at the desk: CDP mouse and keyboard events do nothing in that Chrome (the dialog Cancel, the pencil icon, Backspace and Enter all failed), only DOM clicks (`el.click()`, a MouseEvent sequence on the right element) and `Input.insertText` work. The description is a Draft.js editor prefilled with the file name; Enter is swallowed by a custom `handleReturn` and select-all keys are dead, so set Draft's own selection to the whole document through the React fiber (`editorState.constructor.forceSelection`, then `props.onChange`) and dispatch ONE synthetic paste event: it gives real paragraphs and replaces the file name (check block by block, counter 651/4000). Schedule: click the `schedule` radio input, then the 'Allow your video to be saved' dialog needs 'Allow'; time = click the `.tiktok-timepicker-option-text` SPANS (hours list, minutes list), not the item div; date = click the date input then `.calendar-wrapper .day.valid`. 'AI-generated content' switch opens a 'Turn on' dialog; the content-checks dialog is closed by JS-clicking Cancel. `set_input_files` needs `timeout=240000` when the box is loaded (load 17). A scheduled post shows in the content list with its future date and no 'Scheduled' word; read the list in a NEW tab so an open form survives · evidence: EP61 and EP59 scheduled 14 Oct 04:20 and 04:30 Thai, tools `prototypes/bl-tiktok-ops/studio_post_flow.py` + `studio_post_confirm.py`, list read 14 Oct · status: pending
- 2026-10-14 [MISSING] §publish — the question card before posting has to list every open gate AND every account setting that carries risk: EP59 legal review, EP60 CySEC unverified and the 'AI-generated content' label were each found after a card was already answered and cost a second or third card · evidence: Q-20261013-2041-ae68, Q-20261013-2044-865f, Q-20261013-2114-267a · status: pending
- 2026-10-14 [MISSING] §publish — the auto-mode classifier refused two Studio actions with no reason (turning the AI label on, then the final Schedule click for EP60) although the same script had clicked Schedule for EP61 and EP59 minutes earlier; do not retry or split the call, put the decision on a question card or a Run card with the exact command and leave the filled form tab open · evidence: Q-20261013-2114-267a answered, then RUN-20261013-2136-69c9 raised for the EP60 click · status: pending
- 2026-12-03 [WRONG] approval card raised under a throwaway session name (project_head-1ec-blackl-ep36): CEO approved, wake_ok=false 'no live session reached', clip never shipped; raise every BL card as the live room's own session (project_head-bl-autoqueue) and after raising, the room checks its own answered cards with ask_run_wait before ending a turn · evidence: Q-20261202-1602-06d7 · status: pending
- 2026-12-06 [MISSING] §Step 3–9 who runs it — with the Mac at 97% disk, the CMO ran Steps 3–9 on Contabo itself: `(cd /opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow && python3 /opt/MoonieXHQ/Agents/Core/tools/infisical_setup.py run MoonieX-ClaudeFlow prod --as contabo -- node scripts/resume-video.js <row> --stages=<one>)`. A Codex worker cannot (ClaudeFlow scripts Permission denied, no Drive OAuth): stage the Drive folder into /opt/MoonieXHQ/Work/<ep>/src with md5, then delegate only the cut. Second sighting of the host: mac gap (first 2026-10-13) · evidence: task-003c3d74, row dcd748c7, BL [65] · status: pending
- 2026-12-06 [MISSING] §Step 8 scenes — on Contabo `--stages=scenes` skips every scene ("BROLL_CATALOG_DIR not set") unless run with `BROLL_CATALOG_DIR=/opt/MoonieXHQ/Agents/Core/prototypes/bl-broll-catalog`; with it, 40/40 catalogue clones at $0. Dry-run first · evidence: row dcd748c7 · status: pending
- 2026-12-06 [MISSING] §Step 17 — after the CEO already approved on a review card, `mooniex_poster.py submit` would raise a second card; the route used: `tiktok_post.py refresh --account black_liquidity` (token had expired, 401) then `post --draft`, and Telegram cover+caption via SomPong because org MCP send_media_to_ceo has no bot token on Contabo · evidence: Q-20261206-1544-7e1b, v_inbox_file~v2.7716233800925186054 · status: pending
- 2026-12-18 [MISSING] §Editorial references, §Lane B — CEO selected `Tutorial 01` (`1nRAxsieWAINNhoQ_GiJCYlgOvof_-f5_`), `Tutorial 02` (`1RKEPPZ92VagIWDpoaCDXOo9XLv69-OJz`), and `Tutorial 03` (`1vAmgcs7baOdWBORCVHeItpEbwBGWN4lr`) as the canonical gold-standard reference set for all future BL Customer-Care App Tutorials (*"3 คลิปนี้ คุณภาพมากๆ แล้วนะ ฉันชอบสุดๆไปเลย เป็นตัวอย่างให้กับ คลิปต่อๆ ไปที่สอนการใช้งานได้ด้วยนะ"*) and codified Lane B's zero-lipsync 2-card workflow (`~$0.06` single-call `Charon` TTS + pre-script `1fps` raw recording probe + `callout_boxes_qc.jpg` & `censor_audit.jpg` Director Eye-QC) · evidence: CEO 2026-12-18 01:34 TH, Q-20261217-1533-2ce2, Q-20261217-1727-0361, Q-20261217-1755-583f → §Customer-Care App Tutorial Reference Set, §Lane B · status: promoted
- 2026-12-18 [MISSING] §Step 17 — upgraded Step 17 so every newly approved organic BL episode delivers to TikTok Draft as usual AND publishes immediately via API to YouTube (`@blackliquidityth`) + Facebook Page (`facebook.com/blackliquidity`), while historical backlog drips at `2–3` clips/day (`tools/bl_multi_drip.py`) backfilling missing `Finals/` from watermark-free TikTok Studio downloads · evidence: CEO Q-20261217-2055-46fa → §Step 17 · status: promoted
- 2026-12-18 [MISSING] §Step 16, §Step 17 — added 3-mode schedule selection on Card #3 (`ทันที` / `ตามคิวต่อท้าย 16:00` / `ระบุเลขวัน 1-31` with next-month & 30-day-month rollover + ask-again confirmation on ambiguous input), dynamic anti-spam spacing (`16:00` primary anchor, `Max 5 clips/day`), and `03:00 น.` top-right date-stamp grace rule with `$0` `HEADER_DATE` auto re-render (`--stamped-date YYYY-MM-DD --edit-kit-dir <path>`) · evidence: CEO Q-20261217-2137-16e7 → §Step 16, §Step 17 · status: promoted
- 2026-12-22 [MISSING] §Step 17 / stats — channel stats come from tools/bl_studio_pull.py, which is only on branch origin/cgo/bl-studio-pull, and Studio can answer CAPTCHA_OR_VERIFY_WALL (then: relay request on Browser Home tiktok-bl for the CEO; never solve it by AI). yt-dlp cannot list @black_liquidity (also with tiktokuser:<secUid>, empty entries) · evidence: rq-77d8fee4, cmo-e785343f · status: pending
- 2026-12-22 [WRONG] stats pull — `bl_studio_pull.py` raised CAPTCHA_OR_VERIFY_WALL on a normal content page (likely a marker word inside a caption, not confirmed) and lists 0 videos: the list endpoint is now `/tiktok/creator/manage/item_list/v1/`. Reading the content table's text works. The browser is shared with LunAR's comment sweep: hold it under 3 min per read · evidence: cmo-e785343f, COO letter 22 Dec · status: pending
- 2026-12-22 [WRONG] §Lane B — gemini-3.1-flash-tts answers 422 (deprecated 18 Dec); use gemini-3.8-flash-tts · evidence: RUN-20261222-1701-a2bb · status: promoted
- 2026-12-23 [MISSING] §Edit Kit archive — EP71 render-v5.py uses v5-videos/v01_london, v09_shinkansen and v15b_takeoff, which SHARED_ASSETS.json does not list and a Drive name search does not find; before deleting local work, check that every clip the render script names is in the kit or SHARED_ASSETS · evidence: EP71 Drive Edit Kit check, CMO 2026-12-23 · status: pending
- 2026-12-23 [WRONG] Lane B TTS model — `fal-ai/gemini-3.1-flash-tts` returned 422 on the EP81 run; `fal-ai/gemini-3.8-flash-tts` worked · evidence: bl-ep81 tts-job ledger · status: pending
