---
name: CMO_Standard_MYPASAKON_Draft
kind: standard
description: "STANDARD — Write and revise MYPASAKON Google Docs scripts in live-camera Spoken PASAKON Voice (measured from 16 viral clips via ElevenLabs scribe_v2) and master Track 2 ElevenLabs audio to match Golf's Studio Mic EQ & Dynamic Volume Envelope. Trigger on /CMO_Standard_MYPASAKON_Draft and on \"เขียนสคริปต์ MYPASAKON\", \"PASAKON Voice\", \"เสียงพูดจริงกอล์ฟ\", \"รีไรท์บท MYPASAKON\", \"MYPASAKON script\". Do NOT use for video cutting (CMO_Procedure_MYPASAKON_Cut) or BLACK LIQUIDITY scripts (CMO_Standard_BlackLiquidity_Script)."
owner: CMO
audience: [cmo, project_head, script_writer, video_editor]
created_by: agent
author: {role: cmo, date: "2026-12-13"}
improved_by:
  - {role: project_head, date: "2026-12-19", what: "Decoded real Spoken PASAKON Voice DNA, millisecond pauses, dynamic volume envelope & 6-Band Studio Mic EQ across 16 viral clips with ElevenLabs scribe_v2 (CEO ruling 2026-12-19)"}
  - {role: cmo, date: "2026-12-19", what: "Added Selective Smart Audio Overlap J-Cut (--pace-mode smart-overlap --overlap-ms 135) + 6 Protected No-J-Cut Thinking/Countdown/Reveal/UI-Tap/CTA Hold Zones (CEO Q-20261219-1234-5a11)"}
  - {role: cmo, date: "2026-12-29", what: "#120 CEO order: added mandatory Step 0 Human Voice & Script Preflight Gate before drafting/TTS (ALL_Rules_HumanVoice, CMO_Standard_HumanVoice_TH, CMO_Standard_HumanVoice_BrandMatrix, humanizer, tools/script_preflight.py, scripts/check-post-text.sh; explicit กู/มึง ban)"}
---

# MYPASAKON Google Docs Draft & Real Spoken PASAKON Voice Standard

Use [the Docs template](references/google-docs-template.md), the full quantitative [Spoken PASAKON Voice DNA & 6-Band EQ Spec](references/spoken-pasakon-voice-dna.md), and the [16 Viral Clips Verbatim `scribe_v2` Corpus & Green-Highlighted Docs Ledger](references/verbatim-16-viral-corpus.md). Use `CMO_Workflow_MYPASAKON` for approvals and `CMO_Procedure_ClientScript_Handoff` for sponsored delivery and filing.

## Step 0 — Mandatory Human Voice & Script Preflight Gate (CEO order #120, 2026-12-29)

**HARD — Load the Human Voice skills BEFORE drafting and pass both preflight gates BEFORE any ElevenLabs synthesis, Google Docs handoff, or review card.**
- Read `ALL_Rules_HumanVoice` (org-wide TH+EN rules & Rule 7 no-link/code), `CMO_Standard_HumanVoice_TH` (10 Thai AI tells & 13 banned social glyphs), `CMO_Standard_HumanVoice_BrandMatrix` (strict register isolation: MYPASAKON uses polite `ผม / เรา / คุณ / นะครับ` — **NEVER `กู / มึง`** in script, subtitles, or captions), and `humanizer` for any English copy (never apply `de-ai-ify` 0-10 scores to Thai text).
- Before voicing or handing off `SCRIPT.txt` / `desc.txt`, run BOTH:
  1. `bash scripts/check-post-text.sh --mode social <SCRIPT.txt> <desc.txt>` (zero of the 13 non-keyboard glyphs: `—`, `–`, `…`, `“`, `”`, `‘`, `’`, `«`, `»`, `·`, `→`, `←`, `×` — including inside `[HOOK ...]` stage headers so banned glyphs never copy-paste onto video overlays).
  2. `bash scripts/hub/org-python.sh tools/script_preflight.py check --channel mypasakon --script <SCRIPT.txt> --meta <meta.json> --caption <desc.txt>` (enforces `config/creative/script-preflight.yaml` AI-slop bans, `กู/มึง` and female-particle pronoun blocks, DBA anchors, compliance, and Rule 7 no-URL/code).
**Why hard:** scope, money & CEO personal brand — MYPASAKON speaks in Golf Pasakon's own voice and face; letting banned glyphs (`·`, `→`, `—`), AI-slop openers, or BL pronouns reach TTS or on-screen graphics wastes ElevenLabs quota and breaks personal-brand trust (CEO order `#120`, 2026-12-29).

## Beginner lessons (CEO Q-20261221-1311-84de)

For beginner lessons, use the [CEO-approved Day 1 teaching and editing reference](../CMO_Procedure_MYPASAKON_Cut/references/day1-approved.md) before drafting and again at picture review.

See the [AGY Editor handoff for Day 1 and Day 2](../CMO_Procedure_MYPASAKON_Cut/references/agy-editor-lessons.md) for the approved masters, source kits, chart checks, audio timing and UI examples.

**DAY series only.** Follow the [five-part DAY lesson sequence](../CMO_Procedure_MYPASAKON_Cut/references/day-series.md). Hook → immediately say what this clip teaches and what the viewer can do by the end → demonstrate the whole task → one simple recap → finish with comment homework. Other formats retain their own structure.

Write for a first-time viewer who has never opened the app. Start with one everyday question, explain each unfamiliar word in plain spoken Thai and walk through one concrete example. Give the viewer time to read the number. Keep the item and quantity fixed while changing one thing, then say what changed and why. For DAY episodes, close with one short recap and an easy question the viewer can answer in the comments. Check that a beginner can point to the right place and explain the answer without replaying. For example, BTC names the asset, USD names the currency and the number gives the price for one BTC. Use the price and time shown in the graph. Distinguish quoted prices from actual costs including fees.

1. **Identify the brief.** Determine whether this is sponsored, an organic commentary, or a lesson. Capture the viewer's takeaway, any required product wording or CTA, source facts, and available footage. Leave any unconfirmed number or first-person claim marked for verification. Identify the source for a market claim or product capability before it goes into the review copy.

2. **Write the way Golf actually speaks live to camera — NEVER stiff AI-printed dialogue (CEO ruling 2026-12-19).**
   Read [references/spoken-pasakon-voice-dna.md](references/spoken-pasakon-voice-dna.md) and inspect 2–3 pale-green (`#D9EAD3`) verbatim `scribe_v2` blocks in [references/verbatim-16-viral-corpus.md](references/verbatim-16-viral-corpus.md) before drafting. Combine BLACK LIQUIDITY's high-retention 6-beat flow (`[HOOK]` 0–5 s -> `[PATTERN]` & `[CONTEXT]` -> `[MAIN]` with 5-second everyday analogies & visceral salary/time number comparisons -> `[CURIOSITY]` at ~65% -> `[SUMMARY]` 1-2-3 checklist) with Golf's **7 measured live-spoken habits**:
   - **Cadence & breath unpacking (`5.02 syl/s`):** Never pack dense written clauses together. Unpack every thought into **`14–20` syllable sub-phrases** separated by single spaces (`~160 ms` short breath), `26–30` syllable full breath units separated by `, ` or line breaks (`~300 ms` clause pivot), and **`... ` pre-emphasis pauses (`~400 ms`)** right before crucial numbers, warnings, or punch words.
   - **`"เนี่ย"` topic pointer (`2.85/min` in real speech vs `0` in old scripts):** Place `"เนี่ย"` naturally after the topic noun or condition 2–3 times per minute (*"ปกติเนี่ย เวลาผมดูกราฟ..."*, *"ทำไมกราฟเนี่ย มันถึงกระโดดเป็นกบเลย"*, *"ในปี 2026 เนี่ย..."*).
   - **Mid-sentence `"นะครับ"` topic-tagging (`91.3%` mid-breath!) & `~62%` naked punch endings:** **HARD:** Never paste `"นะครับ"` at the end of every sentence like an AI period (`Why hard:` in Golf's 16 viral clips, `492/539` `"นะครับ"` tags occur *mid-sentence* right after a noun or topic clause while `62.2%` of breath units end naked on the content punch word, `31.1%` end on `"นะครับ"`, and occasional `"นะฮะ"` softens mid-body transitions).
   - **Authentic viewer addressing (`ทุกคน` -> `เรา` -> `คุณ`, sparse `เพื่อนๆ`):** Open hooks with **`"ทุกคนเชื่อไหมว่า..."` / `"ทุกคนเคยคิดแบบนี้ไหมว่า..."` / `"ทุกคนรู้หรือเปล่าว่า..."`** or a direct stake (*"นี่เป็นเทคนิคที่ผมหากินง่ายที่สุด..."*); use **`"เรา"`** when reasoning together; use **`"คุณ"`** for direct 1-on-1 coaching (*"ให้คุณทำตามแค่นี้"*); use **`"เพื่อนๆ"` at most ONCE per clip** (never every paragraph!). Use `"ผม"` (`~2.3/min`) only for personal proof/honesty (*"ผมพูดตรงๆ นะครับว่า..."*) and drop `"ผม"` during step-by-step instructions.
   - **Thinking-aloud bridges & 1 natural human self-clarification:** Connect thoughts with **`"ก็คือ"`**, **`"เอาจริงๆ แล้ว"`**, **`"เพราะฉะนั้นแล้ว"`**, **`"แน่นอนว่า"`**, and self-confirmations (**`"ใช่ครับ"` / `"ถูกไหมครับ"`**), plus **1 subtle live-human mid-sentence narrow/clarify** per episode (*"คนที่เทรดแพ้มาจำนวนมาก... บางคนนะครับ อาจจะไม่ได้แพ้เพราะกราฟไม่แม่น แต่แพ้ตั้งแต่..."*). Keep everyday trader English loanwords natural (`Time Frame`, `M15`, `Indicator`, `Port`, `Stop Loss`, `Lot`, `Gap`, `TradingView`, `RR หนึ่งต่อสาม`).

3. **Track 2 ElevenLabs `eleven_v4_turbo` Synthesis, Mandatory 6-Band Golf Studio Mic EQ, & Selective Smart Audio Overlap J-Cut (`tools/mypasakon_voice_master.py`).**
   - Synthesize with `voice_id="JsGBqUZeHzHwzdyan0af"`, `model_id="eleven_v4_turbo"`, `voice_settings={"stability": 0.40, "similarity_boost": 0.85, "speed": 1.02}` in **`2–4` beat-aligned chunks (`<= 650` spoken chars / `<= 42 s` per call)** with Thai numbers spelled naturally for speech.
   - **HARD — 6-Band Mic EQ + Selective Smart J-Cut Pacing (`Q-20261219-1234-5a11`):** Never deliver raw un-paced ElevenLabs audio; always master Track 2 narration through `tools/mypasakon_voice_master.py master --pace-mode smart-overlap --overlap-ms 135` (with `--hold-ranges` on any custom UI-tap or quiz window) and confirm `verify-eq` shows `mean_abs_tonal_error_db <= 1.0 dB`.
     **Why hard:** audio consistency & pacing — `Q-20261219-1234-5a11` requires matching Golf's Studio Mic EQ (`mean_abs_tonal_error_db <= 1.0 dB`) and cutting runtime `~12–15%` while protecting Thai stop-consonant closures and the 6 hold zones.
   - **Selective Smart J-Cut vs Thinking-Pause Rule (CEO ruling 2026-12-19):** Use 2-track checkerboard Audio Overlap J-Cut (`75–135 ms` tail overlap across `>= 155 ms` sentence breaks, protecting `< 115 ms` Thai internal stop-consonant closures like `พอร์ตแตก`, `กดออเดอร์`, `ตัดขาดทุน`) on normal explanatory dialogue to cut runtime by `~12–15%`, **EXCEPT on the 6 Protected Hold Zones where J-Cut overlap is FORBIDDEN**:
     1. **Thinking & Countdowns (`3... 2... 1...`, `"ลองทายดู..."`, `"ลองคำนวณตามผมนะ..."`):** Keep full `450–800 ms` thinking pauses so the viewer mentally participates.
     2. **Shock Number / Twist Landings (`"เงินหาย 2 แสนล้าน..."`, `"ห้ามหายเกิน 2% เด็ดขาด"`):** Hold `300–450 ms` right before/after the shock figure (and impact SFX) so the number sinks in.
     3. **Live Screen / App Button Tap Windows (`MT5`, `TradingView`, `XM`, `Exness` UI callouts):** Hold `250–400 ms` so the viewer's eyes locate the callout box and see the click/zoom settle (for pure step-by-step app tutorials, use `--pace-mode dead-air`).
     4. **Rhetorical Viewer Questions (`"ทุกคนเคยเจออาการนี้หรือเปล่า..."`, `"รู้ไหมครับว่าทำไม..."`):** Hold `250–350 ms` after the question so the viewer answers internally before the reveal.
     5. **Hook-to-Body Act Reset (`~3.5–5.5 s` transition slash-wipe / whoosh SFX):** Keep a clean `220–280 ms` breath reset so narration does not clash with transition SFX.
     6. **Final Closing CTA (`5–7 s` ending takeaway / comment prompt):** Keep natural `180–280 ms` human warmth (`"พิมพ์บอกกันหน่อยนะ"`) so the close feels calm and trustworthy, never rushed.

4. **Good vs Bad Spoken PASAKON Script Check.**
   - **BAD (AI-printed dialogue — rejected):**
     > *"เพื่อนๆ ดูตัวเลขบนหน้าจอนี้นะครับ วันนี้ผมจะมาอธิบายว่าทำไมเทรดเดอร์มือใหม่ถึงล้างพอร์ตกันเยอะมากนะครับ เหตุผลข้อแรกคือการไม่ตั้งจุดตัดขาดทุนนะครับ เพื่อนๆ ต้องตั้ง Stop Loss ทุกครั้งนะครับ"*
   - **GOOD (Real live-camera Spoken PASAKON Voice — passes):**
     > *"ทุกคนเคยเจออาการนี้หรือเปล่า... กราฟวิ่งถูกทางมาตั้งนานนะครับ พอเรากดเข้าออเดอร์ปุ๊บเนี่ย... กลับตัวใส่หน้าเราทันที ใช่ครับ สมัยผมเทรดใหม่ๆ ผมก็คิดนะว่าตลาดแกล้งเราหรือเปล่า... แต่ผมพูดตรงๆ นะครับว่า คนที่พอร์ตแตกส่วนใหญ่... บางคนนะครับ ไม่ได้แพ้เพราะดูกราฟไม่แม่น แต่แพ้ตั้งแต่ยังไม่กดออเดอร์ ก็คือ... ขยับ Lot ใหญ่เกินเงินใน Port ของตัวเอง ให้คุณเช็กตามผมแค่นี้..."*

5. **Choose the closing from the content — and never put or speak links/codes in the video or public copy (CEO ruling 2026-12-18).** On a sponsored episode, bridge to the product only after the point it demonstrates. Write the required CTA and approved wording, and mark the first spoken sponsor mention for the editor. **HARD:** Never write any URL, affiliate/partner link, or partner code into spoken dialogue or on-screen editing notes, and never put links in captions or public comments (only `Linktree` is allowed on the public profile Bio; `Why hard:` `ALL_Rules_HumanVoice` Rule 7 & CEO ruling 2026-12-18 keep clips evergreen when links change and prevent direct public attribution). Whenever a viewer needs a signup/partner link or code, say only **`"เดี๋ยวแอดมินส่งให้"`** — links are delivered strictly inside 1-on-1 private Inbox and only when the user asks.

6. **Make the Docs layout readable on a phone & preserve red/green revision conventions.** Build and patch the Doc with `tools/mpk_script_doc.py` (rules in `CMO_Procedure_ClientScript_Handoff` Rule 0, CEO 2026-12-21): 17pt spoken line, small gray labels and editor notes, yellow only for client-mandated wording, no decoration. On client revisions on the same Docs link, keep every old line (`-- old :: reason`, dark-red highlight + small comment) and add the client's recommendation below it (`++ new`, green); voice input (ElevenLabs/recording) uses only the new text (`mpk_script_doc.py spoken`). Archived filmed scripts also carry a clearly labeled pale-green `#D9EAD3` `[พูดจริงหน้ากล้อง - ถอดเสียงคำต่อคำด้วย ElevenLabs Scribe v2]` reference block at the very bottom, never delete either original script or that block.

7. **Check the delivered draft.** Confirm the opening promises what the body teaches, `"นะครับ"` is used mid-phrase rather than glued to every line ending, `"เนี่ย / ก็คือ / เรา / คุณ"` match real spoken cadence, visual instructions line up with narration, required disclosures and CTA are verbatim if supplied, and tags follow `CMO_Rules_TikTok_Hashtags` (4 AI hashtags max on TikTok).

Source examples: [16 Viral Verbatim Green-Highlighted Docs](references/verbatim-16-viral-corpus.md), plus sponsored client format references Bitunix EP1 (private Drive), EP2 (private Drive), EP3 (private Drive), EP3 v2 (private Drive), EP4 (private Drive).

## Field notes
- 2026-12-29 [MISSING] §Step 0 — CEO order #120 wired existing TH/EN Human Voice skills (`ALL_Rules_HumanVoice`, `CMO_Standard_HumanVoice_TH`, `CMO_Standard_HumanVoice_BrandMatrix`, `humanizer`), `scripts/check-post-text.sh --mode social`, and `tools/script_preflight.py check` (including explicit `กู/มึง` ban and zero `·` even in `[HOOK ...]` stage headers, after `12STOCKS` & `RISK1PCT` `SCRIPT.txt` leaked `·` in stage headers) directly into script-writing start · evidence: CEO order #120 (2026-12-29), `/opt/MoonieXHQ/Work/vqc-1228/CMO-120-HUMAN-VOICE-WIRING-AUDIT.md` → §Step 0 · status: promoted
