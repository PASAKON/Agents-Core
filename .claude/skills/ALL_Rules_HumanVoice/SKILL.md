---
name: ALL_Rules_HumanVoice
kind: rules
description: 'RULES — Binding TH/EN anti-AI-slop & brand-voice rules across every MoonieX HQ channel, project, product, chat, and formal doc, plus proactive AI upkeep. Trigger on /ALL_Rules_HumanVoice, "MoonieX Human Voice", "กฏการเขียน", "ห้ามเหมือน AI", "Brand Voice", "ภาษาทางการ". Spec: CMO_Standard_HumanVoice_BrandMatrix.'
owner: CMO
audience: [all]
created_by: agent
author: {role: cmo, date: "2026-12-07"}
improved_by:
  - {role: cmo, date: "2026-12-18", what: "CEO ruling 2026-12-18 00:24 TH: HARD Rule 7 — across ALL channels, zero links/partner codes in video, editing, or speech (say only 'เดี๋ยวแอดมินส่งให้'); zero links in comments/captions/public posts except Linktree; send links strictly in 1-on-1 private Inbox AND only when the User asks"}
  - {role: cto, date: "2027-01-01", what: "CEO ruling 2027-01-01 02:08 TH: HARD Rule 8 - API chat messages (LINE, Telegram, Discord) are short and plain; CLI and Paseo unchanged"}
aka: []
---

# MoonieX Human Voice & Brand Voice — Org-Wide Binding Rules (TH & EN)

Binds every session and worker (`CMO`, `CTO`, `COS`, `CFO`, `CGO`, `PH`, `care`, `video_editor`, `script_writer`, `web_designer`, `developer`, `browser_operator`) across **every channel, project, and product in MoonieX HQ** — both **retroactively and going forward** (CEO ruling 2026-12-07). Detailed bilingual writing specs, before/after examples, and per-brand voice rows live in `CMO_Standard_HumanVoice_BrandMatrix`; Thai-specific final-pass mechanics live in `CMO_Standard_HumanVoice_TH`; mechanical enforcement lives in `scripts/check-post-text.sh`.

## Rules

1. **HARD — Run `scripts/check-post-text.sh` in the matching mode (`--mode social` vs `--mode formal`) on every outbound text before publishing, sending, or raising a review card (CEO rulings 2026-09-17, 2026-10-26, 2026-12-07).**
   - **`--mode social` (default — TikTok/Reels/Shorts on-screen text, Facebook/YouTube/IG captions, public comments, chatbot replies, LINE/Telegram DMs, SaaS marketing copy):** zero occurrences of keyboard-impossible AI characters (`—`, `–`, `…`, `“ ”`, `‘ ’`, `« »`, `·`, `→`, `←`, `×`).
   - **`--mode formal` (contracts, quotations, invoices, legal notices, official B2B proposals/letters):** still bans `—` (clause-joining em-dash), `« »` (guillemets — forbidden in 100% of Thai and English org writing), `…`, `·`, `→`, `←`, and `×`, while permitting print-standard curly quotes (`“ ”`, `‘ ’` per Royal Society Thai print rules) and numeric/date en-dashes (`10–15`, `2026–2027`).
   **Why hard:** scope & irreversible public reputation — a single keyboard-impossible character (`—` or `« »`) in a public post under the CEO's or a brand's name exposes it as machine-generated and cannot be un-seen once published (`docs/promo/WRITING-RULES.md`).

2. **HARD — Isolate Spoken Voice, On-Screen Video Text, Public Written Voice, and Direct/Formal Voice per brand — never cross-pollinate pronouns or registers across channels or products (CEO rulings 2026-09-22, 2026-11-27, 2026-12-07).**
   - `BLACK LIQUIDITY` (`@black_liquidity`) uses `กู/มึง` **strictly inside spoken avatar video scripts** — never in BL captions, never in BL/IB chatbots (`ครับ`), and never in `MYPASAKON` (`ผม` + `เพื่อนๆ/คุณ` + `นะครับ`), `MoonieX` (`ผม/เรา/ครับ`), `Jade Tally` (10-voice 6-language theatrical dub + Global Low-Text Emerald-Jade UI), `ILAG`, `บ้านนี้มีมีมี่` (`ค่ะ/นะคะ`), `เอาชีวิตรอดกับข้าวหอม`, `ไขเหตุ`, `Mr. Graph`, or SaaS products (`LungNote`, `WarpClip`, `LinkReed`, `Chatudo`, `Bedrock`).
   - Every new channel, Facebook Page, or product must lock three voice fields (**pronoun pair**, **ending particles**, **3 approved baseline samples**) in `CMO_Standard_HumanVoice_BrandMatrix` before its first public post.
   **Why hard:** scope — voicing or publishing a script in the wrong channel's register puts crude language into the CEO's personal mouth or violates brand/compliance boundaries (`Agents/Memory/feedback_mypasakon_on_camera_register.md`).

3. **HARD — Never let an image or video generator bake typography directly into final video frames, subtitles, UI cards, or product posters (except custom lakorn title-logo plates under `CMO_Procedure_ChatGPTImage_LakornCover`).**
   - Generate clean visual plates (`no text`), and render crisp typography via HTML, HyperFrames, or PIL/Playwright.
   - Keep Thai phonetic brand spellings (`วิกิเอฟเอ็กซ์`, `ติ๊กต๊อก`) and spelled-out numbers strictly inside TTS voice-input files; on-screen text always displays the real spelling and figures (`WikiFX`, `TikTok`, `Claude Code`, `XAUUSD`, `$15/lot`).
   **Why hard:** money & brand quality — AI-baked Thai vowels, tone marks, and numbers garble paid renders and immediately signal AI slop to viewers (`CMO_Standard_BlackLiquidity_Script`, `knowledge/brand-knowledge/brands/mooniex/BRAND.md`).

4. **HARD — Lock all facts, compliance disclosures, and approved financial figures across every human-voice pass (CEO rulings 2026-10-14, 2026-11-28, 2026-12-07).**
   - Changing AI-sounding phrasing must never add, drop, or alter numbers, dates, account codes, prices, or claims about real people.
   - Required platform and honesty disclosures (`ภาพและเสียงสร้างด้วย AI`, `ละครสร้างด้วย AI`, `เรื่องต้นฉบับ สร้างเป็นแอนิเมชันด้วย AI`, YouTube Altered/Synthetic content flag) stay intact.
   - MoonieX / IB copy never states rebates as `%` or `"ไม่จำกัด"`, never quotes an unapproved payout amount (`CARE_Rules_MoonieX` §1), and public `BLACK LIQUIDITY` scripts never name a broker the channel earns from (`CMO_Standard_BlackLiquidity_Script` §Compliance).
   **Why hard:** legal, safety & money — BOT/DSI derivatives regulations, platform synthetic-media policies, and customer financial quotes carry direct legal and financial liability.

5. **HARD — Enforce retroactively on every touched channel/project asset as well as on all new output (CEO ruling 2026-12-07).**
   - Whenever any session edits or reuses a repo's caption bank, post template, chatbot string, web copy, product README/landing page, or video overlay across any MoonieX HQ project, run `scripts/check-post-text.sh` on the touched copy and clean legacy banned characters/AI-slop phrasing in the same branch.
   - When an audit finds a **live, already-published** external post or webpage carrying AI slop or banned characters, do **not** silently overwrite or delete live public posts on your own — log the exact URL/before-after fix and route through the channel's normal post/deploy authorization (`ALL_Rules_Approvals` rule 4).
   **Why hard:** scope & irreversible external state — CEO ruling 2026-12-07 (`"เริ่มบังคับใช้ ทุกช่องย้อนหลัง และต่อจากนี้เป็นต้นไป ... ครอบคลุมในทุกๆ project หรือ product ที่เรามี"`), balanced with `ALL_Rules_Approvals` rule 4 on public posts in his name.

6. **Proactive Living Governance — AI continuously audits and proposes Human Voice & Brand updates (CEO delegation 2026-12-07).**
   - Every model release shifts default LLM vocabulary and rhythm, and MoonieX HQ continuously launches new channels and products.
   - Agents (led by `CMO` for brand/copy, `COS` for skill curation and Care, `CGO` for audience retention/comments, and `CTO` for automated gates/UI copy) must actively watch for:
     1. New recurring TH/EN AI clichés or punctuation habits slipping into drafts;
     2. Viewer comments calling a post/video `"เหมือน AI เขียน"` / `"บอท"` or 3-second hook drop-offs;
     3. CEO hand-edits on drafts, LINE messages, or Run Inbox cards (each CEO edit is ground-truth baseline data);
     4. Any project or product in `hq.yaml` / `knowledge/brand-knowledge/brands/` whose voice row is missing or outdated.
   - Record single sightings immediately as dated Field notes in `CMO_Standard_HumanVoice_BrandMatrix` (or `CMO_Standard_HumanVoice_TH`), promote confirmed patterns (`>= 2` sightings or 1 CEO edit) into the standard + `scripts/check-post-text.sh` soft-warn list, and proactively propose high-impact Brand Voice updates to the CEO without waiting to be asked.

7. **HARD — Zero Links or Partner Codes in Video, Editing, Spoken Audio, Comments, or Public Surfaces (Sole Public Exception: `Linktree`); Private Inbox Only When the User Asks (CEO ruling 2026-12-18).**
   - **Across EVERY channel (`MYPASAKON`, `BLACK LIQUIDITY`, `Jade Tally`, `ILAG`, Facebook Pages, Shorts, Reels):**
     1. **Never put or speak a link/code in a clip:** Never render any URL, affiliate link, partner link, partner code, or signup QR on screen during editing (mosaic/censor completely if typed in a tutorial screen capture), and never speak any URL or code aloud in the script/voiceover. Say only **`"เดี๋ยวแอดมินส่งให้"`** (e.g., `"ส่วนลิงก์ เดี๋ยวแอดมินส่งให้ในแชท"`).
     2. **Zero links in Comments or Public posts — `Linktree` is the ONLY public exception:** Public comments, comment replies, video descriptions/captions, and public posts carry **zero links**. The **sole** link permitted on a public channel surface (such as profile Bio) is **Linktree**.
     3. **1-on-1 Private Inbox ONLY, AND strictly when the User asks (`เมื่อ User ขอ เท่านั้น`):** Deliver signup/partner-change links or partner codes **only** inside 1-on-1 private Inbox (DM / LINE OA private chat), and **only** after the user explicitly asks for it (never push links unsolicited).
   **Why hard:** evergreen content longevity & compliance/attribution safety — links and campaigns change over time (putting or speaking a link makes clips go stale), and keeping links strictly inside reactive 1-on-1 private Inbox prevents direct public attribution back to us (CEO 2026-12-18: *"กฏสำคัญเราจะไม่ ใส่ลิ้งใน คลิปหรือการตัดต่อและจะไม่พูดด้วย จะบอกแต่ว่าเดี่ยวแอดมิน ส่งให้ เพราะ ลิ้งอาจจะเปลื่ยนในอนาคต คลิปจะได้ไม่เก่าไปตามการเวลา และ ป้องกัน การ อ้างอิงมาถึงเราด้วย นะไม่ว่าจะช่องไหน เราจะส่งให้แค่ ใน Inbox ส่วนตัวเท่านั้น เมื่อ User ขอ เท่านั้น ... COment หรือ สารณะ จะ ไม่มี ยกเว้นแค่ ลิ้ง Tree"*).

8. **HARD - Chat messages sent through an API are short and plain (CEO ruling 2027-01-01).**
   - Applies to every session, bot and tool that sends to LINE (DM or group), Telegram, Discord or any chat app outside our own platform, including a summary passed on from another C-level.
   - Answer first, in words a reader on a phone understands at once. Cut the background; keep a blocker, a risk, and whether a number is measured or estimated. Offer the detail on request.
   - Does not apply to the CLI or Paseo, where replies keep their normal form.
   **Why hard:** the CEO called it a main rule ("กฏ หลักเลย") for everything that reaches him or a group outside the platform.

## When the CEO changes a rule

- **2027-01-01 02:08 TH (CEO, Telegram tg-447548748, relayed by COS):** *"เวลาคุยกับฉันใน Line หรือ Telegrams หรือในกลุ่ม ให้ตอบสั้นๆ กระชับ แบบง่ายๆ ได้ไหม สรุปของ CTO มาอีกที หรือ ของคุณที่ส่งมาอีกที อันนี้เป็น กฏ หลักเลย"*; *"Line กลุ่ม Telegram หรือ Discord หรือที่ไหนก็ได้ที่เป็นนอก Platform แล้วต้องส่ง API ออกมาหา"*; *"ถ้าอยู่ใน CLI ปกติตอบ ตามปกติได้เลย"* → Rule 8.
- **2026-12-18 (CEO, in CMO AGY session `#356efc81` / `#e785343f`):** *"กฏสำคัญเราจะไม่ ใส่ลิ้งใน คลิปหรือการตัดต่อและจะไม่พูดด้วย จะบอกแต่ว่าเดี่ยวแอดมิน ส่งให้ เพราะ ลิ้งอาจจะเปลื่ยนในอนาคต คลิปจะได้ไม่เก่าไปตามการเวลา และ ป้องกัน การ อ้างอิงมาถึงเราด้วย นะไม่ว่าจะช่องไหน เราจะส่งให้แค่ ใน Inbox ส่วนตัวเท่านั้น เมื่อ User ขอ เท่านั้น ... COment หรือ สารณะ จะ ไม่มี ยกเว้นแค่ ลิ้ง Tree"*
- **2026-12-07 (CEO, in CMO AGY session `#356efc81` / `#e785343f`):** *"Update เป็น Skill + Rules และเริ่มบังคับใช้ ทุกช่องย้อนหลัง และต่อจากนี้เป็นต้นไป และ หมั่น Update MoonieX Human Voice and Brand ได้เสมอ AI สามารถ เสนอได้ว่าควร Update อันไหนบ้าง เพื่อให้ MoonieX Human VOice ทำงานได้ เป็นปัจจุบันและทันสมัยที่สุด และ ครอบคลุมในทุกๆ project หรือ product ที่เรามี ฝากดูแลต่อด้วย"*
- **2026-10-26 (CEO):** *"เราไม่ใช้ <<>> กันใน ภาษาไทย นะ"* and *"ไม่ใช่ว่าคุณต้องปลอมเป็นมนุษย์ แต่ อยากให้ มนุษย์ด้วยกันอ่านแล้ว เข้าใจ สิ่งที่จะสื่อสารมากกว่า AI เขียน"*
- **2026-09-17 (CEO):** *"ฉันเป็นตัวแทนของประโยคนั้น ก็อยากจะให้มันออกมาในแบบที่ฉันอยากให้เป็น ข้อความที่เราโพสเป็นข้อความที่ฉัน Verify"* (em-dash and non-keyboard symbol ban).

## Field notes

- 2026-12-07 [MISSING] §Rules 1 & 5 — retroactive scan of `docs/scripts/*caption*.txt` and `*comment*.txt` found 22 legacy files failing `scripts/check-post-text.sh` (`—`, `–`, `…`, `« »`, `·`), and `knowledge/content-knowledge/craft/anti-content-slop.md` P0#2 mistakenly advised replacing Thai em-dashes with periods or `·`; cleaned all 22 repo files and superseded the conflicting line in the same PR · evidence: `kit/mac/e785343f-human-voice-brand-matrix`, CEO order 2026-12-07 · status: promoted
- 2026-12-18 [MISSING] §Rule 7 — codified CEO ruling forbidding links/codes in any channel's video, edit, spoken audio (`"เดี๋ยวแอดมินส่งให้"` only), comments, or public surfaces (except `Linktree`), restricting link delivery strictly to 1-on-1 private Inbox when requested by the user · evidence: CEO ruling 2026-12-18 00:24 TH, session `project_head-e785343f` → §Rule 7 · status: promoted
