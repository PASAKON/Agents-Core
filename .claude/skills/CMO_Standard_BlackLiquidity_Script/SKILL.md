---
name: CMO_Standard_BlackLiquidity_Script
kind: standard
owner: CMO
aka: [blackliquidity-script]
description: >-
  STANDARD — Write the Thai script for a BLACK LIQUIDITY episode — the AI-avatar TikTok
  channel that exposes Forex and Ponzi scams. Use this whenever you are writing,
  rewriting or reviewing a BL script or a topic for one: the section structure
  the channel's episodes actually use, the compliance rules that govern how a
  broker may be named in a public post, and the rules for writing Thai that a
  TTS can read. Use it before touching `videoscript.js`'s prompt too, which must
  mirror these rules. Do NOT use it for cutting or editing a finished episode —
  that is `CMO_Procedure_BlackLiquidity_Cut` — and not for MYPASAKON, LUNGNOTE, TRADER UNCUT
  or ILAG, which are different channels.
audience: [cmo, cto, script_writer, developer]
created_by: agent
improved_by:
  - {role: project_head, date: "2026-12-18", what: "CEO Iron Rule 2026-12-18 00:24 TH + Tutorial 01–03 gold-standard opening formula ('วิธี...สำหรับคนที่...อยู่แล้วนะครับ เดี๋ยวผมจะมาสอน step by step เลย'), pre-script 1fps screen probe, and single-call Charon TTS batching"}
  - {role: cmo, date: "2026-12-29", what: "#120 CEO order: added mandatory Step 0 Human Voice & Script Preflight Gate before drafting/TTS (ALL_Rules_HumanVoice, CMO_Standard_HumanVoice_TH, CMO_Standard_HumanVoice_BrandMatrix, humanizer, tools/script_preflight.py, scripts/check-post-text.sh)"}
---

# Writing a BLACK LIQUIDITY script

The channel's voice is a blunt insider warning people about financial scams. The
episodes that worked are structured, not freeform, and the structure below is
measured from BL50 — not invented.

## Step 0 — Mandatory Human Voice & Script Preflight Gate (CEO order #120, 2026-12-29)

**HARD — Load the Human Voice skills BEFORE drafting and pass both preflight gates BEFORE any TTS synthesis or review card.** **Why hard:** scope, money & brand credibility — catching banned glyphs, AI phrasing, or leaked internal labels/URLs before paid TTS prevents re-voicing waste and keeps public posts indistinguishable from real human writing (CEO order `#120`, 2026-12-29).
- Read `ALL_Rules_HumanVoice` (org-wide TH+EN rules & Rule 7 no-link/code), `CMO_Standard_HumanVoice_TH` (10 Thai AI tells & 13 banned social glyphs), `CMO_Standard_HumanVoice_BrandMatrix` (per-channel register isolation: `กู/มึง` is allowed ONLY in spoken BL avatar scripts — NEVER in public BL captions, descriptions, comments, or chatbots), and `humanizer` for any English copy (never apply `de-ai-ify` 0-10 scores to Thai text).
- Before voicing or handing off `SCRIPT.tsv` / `desc.txt`, run BOTH:
  1. `bash scripts/check-post-text.sh --mode social <SCRIPT.tsv> <desc.txt>` (zero of the 13 non-keyboard glyphs: `—`, `–`, `…`, `“`, `”`, `‘`, `’`, `«`, `»`, `·`, `→`, `←`, `×`, including inside stage headers so none leak onto screen).
  2. `bash scripts/hub/org-python.sh tools/script_preflight.py check --channel black_liquidity --script <SCRIPT.tsv> --meta <meta.json> --caption <desc.txt>` (enforces `config/creative/script-preflight.yaml` AI-slop bans, BL caption pronoun isolation, DBA anchors, compliance, and Rule 7 no-URL/code).

## The section structure

40 spoken lines, each one tagged, each one a single breath the avatar delivers:

| section | lines | job |
|---|---|---|
| `[HOOK-1..4]` | 4 | the claim that stops the scroll, in the first 3 seconds |
| `[PATTERN-1..4]` | 4 | the mechanics of the scam, stated flatly |
| `[CONTEXT-1..5]` | 5 | why now — an event, a court ruling, a number |
| `[MAIN-1..13]` | 13 | the body: the factors, the evidence, the named cases |
| `[CURIOSITY-1..5]` | 5 | the turn — what the audience does not know yet |
| `[SUMMARY-1..9]` | 9 | the checklist they can act on, then the close |

One line per tag, one idea per line. The editor cuts on these boundaries and the
lipsync parts are seated against them, so a line that carries two ideas becomes
a cut that lands in the middle of a sentence.

**How long it will run.** Forecast the TTS track from the whole-track rate. With
the 40-line scripts of 2026-10 (about 27 characters a line) that rate is
**11.4-12.1 spoken chars/s** (EP58 12.1, EP59 11.5, EP60 11.4; 1,028-1,130
characters → 90-96 s), so 1,000 characters means about 85-88 s, not 70 s.
[SUPERSEDED 2026-10-01, for scripts of about 27 characters a line] the earlier
forecast of **13.2-14.7 spoken chars/s** holds only for about 54 characters a line
(the EP55/EP57 scripts): short lines carry a pause each, so the rate falls as lines
get shorter. Evidence: three TTS tracks (ffprobe), Drive folders of EP58/59/60,
CMO c4432bad. The old measurement, on the channel's Gemini voice: EP55 v1 2,470 chars →
167.66 s, v2 1,750 chars → 133.1 s (the shorter script sat at the low end). The
speech-only rate is 16.6 chars/s (EP54 16.64, EP55 16.62, silencedetect on the
real TTS files); the gap is the breath between the 40 lines. Forecasting from
16.6 put v2 at 105 s against 133 s, and dividing a finished cut's length by the
script's characters gave 22 chars/s, 52 % off (task-77a2e043).

## Compliance — the part that is not style

Thailand's regulators aim at the **marketing layer**, and they describe conduct,
not vocabulary. BOT's statement of 25 Jun 2026 puts anyone who
**"โฆษณา ประกาศ หรือชักชวนประชาชน"** to trade FOREX under
**พ.ร.ก. การกู้ยืมเงินที่เป็นการฉ้อโกงประชาชน พ.ศ. 2527**, and writes no
carve-out for people who promise no returns. "โฆษณา" and "ประกาศ" sit on their
own, separate from "ชักชวน" — so not inviting anyone is not by itself enough.
DSI's June 2026 operation named **IBs**, not only brokers.

None of this is legal advice. It is why the following are rules rather than
preferences. Full background: memory `project-forex-thai-legal-exposure`, and
the CEO's ruling in `project-ceo-business-direction-2026-09`.

### The three that actually move risk

**1. Never name a broker the channel earns from, in a public post.**
The moment a rebate or IB relationship exists, "just mentioning it" stops being
credible, and it meets a second statute — พ.ร.บ.สัญญาซื้อขายล่วงหน้า 2546, acting
as agent for an unlicensed derivatives business, which needs no victim. The CEO's
own standing rule from 2026-09-17: affiliate links live in closed channels —
LINE OA, closed groups — never in a public post. A broker the channel earns
nothing from may be named as a factual example.

**2. Teach the check, do not rank the brokers.**
This is also the channel's strongest material. Write the criteria:

> "ก่อนเลือกโบรกเจ้าไหนก็ตาม เช็กสามอย่าง หนึ่ง ใบอนุญาตจากหน่วยกำกับจริง
> เข้าเว็บหน่วยงานนั้นแล้วค้นเลขใบอนุญาตเอง อย่าเชื่อโลโก้บนหน้าเว็บโบรก
> สอง จดทะเบียนที่ไหน ถ้าเป็นเกาะเล็ก แปลว่าไม่มีใครกำกับจริง
> สาม ลองถอนก้อนเล็กก่อนเสมอ"

**3. The CTA points at knowledge, never at an account.**
This is where "telling" turns into "soliciting". A content CTA is fine —
"คอมเมนต์คำว่า เช็กลิสต์ ถ้าอยากได้ตารางตรวจโบรก". An account CTA is not.

### Words

| never, in a public script | write instead |
|---|---|
| เปิดผ่านลิงก์ผม · ลิงก์ใต้คลิป | nothing — no link at all |
| รีเบท $x ต่อ Lot · deal ตรง | never mention what the channel earns |
| ทักมาเปิดบัญชี · ทักมาสมัคร · ทักใต้คลิป | "ทักแชทพิมพ์คำว่า …" for a piece of content: messaging to get content is fine, messaging to open an account is not |
| ใช้เจ้านี้ · แนะนำเจ้านี้ | "เกณฑ์ที่ควรดูคือ…" |
| สมัคร · เปิดบัญชี | "ก่อนตัดสินใจ ให้ตรวจ…" |

If a named broker appears at all, the line that follows it says the channel is
not recommending anyone:

> "ผมไม่ได้แนะนำให้ใช้เจ้าไหน แค่ชี้วิธีดูให้เป็น"

### What the on-screen label does and does not do

Every episode carries `.bl-legal` on every frame — "เนื้อหาเพื่อการศึกษา ไม่ใช่
คำแนะนำหรือการชักชวนลงทุน · การลงทุนมีความเสี่ยง" (`CMO_Procedure_BlackLiquidity_Cut` §6b).
It states intent. It does not change conduct: a script that offers an affiliate
link is still offering one with a label underneath it.

### The licensed route, when it is wanted

Recommending a broker in public, lawfully, has a door: **TFEX Selling Agent**
(ผู้แนะนำการลงทุนตราสารอนุพันธ์) is the licensed Thai equivalent of an IB —
sit the licence, affiliate with a licensed broker. **Bitkub's referral** (20% of
referred users' trading fees) sits under SEC supervision. Neither is urgent;
both are worth knowing exist before writing a script that wishes they did.

## Say it the way the viewer says it (CEO ruling 2026-09-23)

"อย่าใช้ศัพท์เทคนิคเยอะ เอาง่ายๆ ให้คนดูเข้าใจ". Write what the viewer would
say to a friend, not what an engineer would log:

| instead of | write |
|---|---|
| โดเมน · ทะเบียนโดเมน · WHOIS · DNS | ชื่อเว็บ · ที่จดชื่อเว็บ · "ไม่มีใครเป็นเจ้าของชื่อเว็บนี้แล้ว" |
| หน้าเออเรอร์ · เซิร์ฟเวอร์ล่ม | หน้าเว็บขึ้นว่าเข้าไม่ได้ |
| หน่วยงานกำกับ (on its own) | name it once ("หน่วยงานการเงินของอังกฤษ"), then plain words |

**Show the attempt, not just the result.** When the episode's point is something
we checked ourselves, the viewer follows the steps with us: "นี่คือหลักฐานตอนที่
กูพยายามเข้าเว็บ": each try is its own line with its own screen. The EP57 hook
the CEO wrote is the model: "ใครใช้โบรกนี้รีบเข้าเว็บเช็กด่วนเลย ตอนนี้แม่งปิดเว็บ
เข้าไม่ได้แล้ว นี่คือหลักฐานที่กูพยายามเข้าเว็บ", followed by what was tried.

**Tell the viewer WHAT it is, early, and let the picture carry it** (CEO 2026-09-23, EP57 review:
"เราสอนเขาก็จริง เราต้องบอกเขาด้วยว่าคืออะไร แต่ถ้าภาพบอกอยู่แล้วอาจจะให้ภาพเป็นตัวเล่าเรื่องได้ เราใช้คำว่า
มึงดูภาพเอาเอง"). Name the subject within the hook with its name/logo on screen from the first
line, then one line on what it is (from a source, e.g. WikiFX's company profile). When the
picture already shows it, say less and point at it ("มึงดูภาพเอาเอง"). Never describe its selling
points (leverage, spreads, bonuses): that reads as promotion.

**Explain hard financial terms with a 5-second everyday analogy for beginners** (CEO ruling 2026-11-24:
"การที่เราอธิบาย สิ่งยาก ศัพท์ อยากให้อธิบายด้วยแบบง่ายๆ สั้นๆ ว่าคำๆ นั้นมันหมายถึงอะไร เปรียบเทียบง่ายๆ
ให้กับมือใหม่ให้เข้าใจง่าย"). Whenever a script introduces technical trading/market jargon (`Short Sell`,
`Short Squeeze`, `Futures`, `Total Return Swap`, `Spoofing`, `Margin Call`), follow it immediately in
the next breath with one concrete everyday comparison any non-trader grasps at once (e.g. `Short Sell` =
ยืมไอโฟนเพื่อนไปขายร้านตู้สี่หมื่น รอราคาร่วงเหลือสองหมื่นค่อยซื้อคืนกินส่วนต่าง; `Futures` = วางเงินมัดจำก้อนเล็ก
เพื่อพนันผลขึ้นลงก้อนใหญ่หลายสิบเท่า).

**Translate massive numbers into tangible everyday comparisons + visual motion** (CEO ruling 2026-11-24:
"สำหรับตัวเลขเยอะๆ แล้วคนไม่รู้ว่ามันเยอะแค่ไหน ก็ให้เปรียบเทียบกับสิ่งที่ทุกคนรู้อยู่แล้วว่ามันเยอะแค่ไหน
หรือทำเป็น Motion เปรียบเทียบเป็นจำนวนให้คนเห็นภาพแทนก็ได้"). Never leave a billion/trillion figure as an
abstract number: pair it in the script AND on screen (via animated GSAP scale bars, rolling counters, or
quantity visualizers) with something the audience feels viscerally — years of a 25,000-baht monthly salary,
tonnes of gold / elephants, Mount Everest stacks of 1,000-baht notes, or an iconic everyday item price
(e.g. a 233-year bank sold for 1 pound = 45 baht, cheaper than one plate of กะเพราไข่ดาว).

## Writing Thai that a TTS can read

The script is read aloud by `fal-ai/gemini-3.1-flash-tts`, so it is an input to a
machine before it is prose.

**A space is a pause instruction.** Thai is written with no spaces between words;
the Royal Society keeps the small space for separating phrases and the large one
for ending a sentence. Spacing a phrase out word by word orders the model to stop
inside it — measured 2026-09-18, the same lines ran 47.8s spaced out against
38.2s written properly, and the CEO heard every stop. Write phrases closed up.
Spend a space only where a person draws breath.

**Transliterate Latin brand words**: ติ๊กต๊อก, เฟซบุ๊ก, ไลน์, เซนต์วินเซนต์,
วิกิเอฟเอ็กซ์. The Thai spelling is **for the voice only** (CEO 2026-09-23: "ตอนเรียกชื่อหรือใน
Script เขียนไทยได้เพราะโมเดลจะได้ออกเสียงถูก"). On screen the brand keeps its real spelling
(`WikiFX`, never `วิกิเอฟเอ็กซ์`). Every transliterated brand in a script must have a row
in `.claude/skills/CMO_Procedure_BlackLiquidity_Cut/brand-display.yaml`, the map the editor applies to captions. **But leave short letter+digit names alone** — V2, V3, 3D came
back worse transliterated ("วีทู" was read as "วิทูล").

**Write numbers as closed-up Thai words**: เก้าพันแปดร้อยยี่สิบห้า, not 9825 and
not spaced into pieces, or the model is free to read them digit by digit.

`prototypes/bl-model-bakeoff/tts/thai_tts_prep.py` applies all three
automatically and carries the reasoning; a script that goes through it does not
need to be hand-formatted, but a writer who knows the rules writes cleaner input.

**A long script is voiced in several calls, not one.** The per-call limit, the RMS match
and the joining are in one place: `CMO_Procedure_BlackLiquidity_Cut` §5a.4 item 8. When
writing `SCRIPT.tsv`, put section boundaries where one call can end and the next begin.

## Before handing a script on

- every line carries its tag, one idea per line
- no broker the channel earns from is named *(exception: Customer-Care Step-by-Step Tutorial Mode below)*
- no link, no account CTA, no mention of the channel's own rebate rate (`$`/`%` per lot)
- claims that name a person, company or number are checkable, and the script
  says where they came from
- the caption carries the long disclaimer (`CMO_Procedure_BlackLiquidity_Cut` §6b)

## Customer-Care Step-by-Step Tutorial Mode (`กรณีสอนการใช้งานให้ลูกค้าทำตามตอนตอบแชท` — CEO ruling 2026-12-17)

When the CEO or Care team commissions a **how-to app tutorial** on `@black_liquidity` (e.g. how to transfer `XM` MyWallet rebates to `MT5`, or how to submit an `Exness` Partner Change request — CEO 2026-12-17: *"อันนี้เป็นกรณีการสอนการใช้งาน จะต่างกับ Viral คลิปที่เราทำทั่วไป พวกนี้จะไม่เน้นยอดวิวเท่าไหร่ จะเอาไว้สอนขั้นตอนแบบละเอียดไว้ให้ลูกค้าทำตามตอนตอบแชท"*):

1. **Probe Raw Screen Footage First, Open with the Direct Step-by-Step Hook Formula, & Voice with `Charon` TTS (`[STEP-1..N]`, Polite `ครับ` Register):**
   - **Read `1fps` contact sheets of the raw recording BEFORE writing:** Verify every exact Thai button label, hidden toggle link (e.g. `"หากท่านมีรหัสพันธมิตรอยู่แล้ว โปรดป้อนที่นี่"` that must be tapped before the box appears), and live form validation rule (`"ขั้นต่ำ 5 ตัวอักษร"`, uppercase alphanumeric) from the real app frames — never guess UI labels from memory.
   - **Mandatory Direct Opening Line (`CEO ruling 2026-12-18`, `Q-20261217-1623-d850` / `Q-20261217-1721-a78f`):** Open immediately on who the clip is for + what it achieves + `"เดี๋ยวผมจะมาสอน step by step เลย"` (e.g. `"วิธีเปิดบัญชีเพื่อรับรีเบทสำหรับคนที่มีบัญชี XM อยู่แล้วนะครับ เดี๋ยวผมจะมาสอน step by step เลย..."`).
   - Write 7–10 chronological `[STEP-k]` paragraphs in a warm, brisk advisor register (`Charon` on `fal-ai/gemini-3.1-flash-tts`, `CMO_Procedure_BlackLiquidity_Cut` §5a.6 Module M15), and submit the paragraphs together, in as few `fal_tts.py` calls as `CMO_Procedure_BlackLiquidity_Cut` §5a.4 item 8 allows (fewer calls mean less repeated `style_instructions` billing). Compact inter-paragraph pauses `>0.45s` down to `0.30s` at `1.10×` in audio post.
2. **Pre-Answer Every Customer Edge Case & Daily Schedule (`ลูกค้าจะได้ไม่มีคำถามเยอะ`):**
   - State when rebates arrive: **every next day `08:00–12:00 น.`** (e.g. trade Monday → enters Tuesday morning; trade Friday → enters Saturday morning; transferable/withdrawable daily).
   - State manual vs automatic flow: `XM` = tap transfer from MyWallet to MT5; `Exness` = after partner change completes (`~3 วันทำการ`), open `+1` new `MT5` account and USD rebates deposit into that new MT5 account automatically every next morning without manual claiming (trade further or withdraw cash).
   - State error/`$0` remedies: if `XM` MyWallet shows `$0.00` (port not linked yet) → comment `"XM"` below; if `Exness` shows `"ไม่สามารถย้ายพาร์ทเนอร์ได้"` → existing account is restricted, open a new account via admin's chat link; if all steps are done and rebate still hasn't arrived → message chat for admin check.
3. **HARD — Partner Link & Code Iron Rule (CEO ruling 2026-12-18 00:24 TH, binding across all channels) & Compliance Guardrails:**
   - **Zero links or partner codes in spoken narration or on screen:** Never pronounce any partner link or partner code name in the voiceover — say **only** `"เดี๋ยวแอดมินส่งให้"` / `"ตามที่แอดมินส่งให้ในแชท"` so the video never goes stale when links/codes rotate and leaves zero public attribution trail. If a link or code is typed in tutorial footage, blur/mosaic it 100%.
   - **Zero links in public Captions, Descriptions, or Comments:** Never place any URL in video descriptions, captions, or public comment replies (the sole public link allowed on a profile Bio is **Linktree**).
   - **Private 1-on-1 Inbox on user request only:** Partner links and codes may be sent **strictly inside 1-on-1 private chat (TikTok DM / LINE OA)** and **only after the user initiates contact to ask**.
   - Never quote `$` or `%` per-lot rebate amounts (`CARE_Rules_MoonieX`), and close with `"คลิปนี้สอนการใช้งานแอป ไม่ใช่คำแนะนำการลงทุน การเทรดมีความเสี่ยงสูง"`.
   - **Why hard:** evergreen shelf life & compliance — public partner links/codes break whenever campaigns rotate and risk platform/broker strikes (CEO Iron Rule `2026-12-18 00:24 TH`).

## Field notes
- 2026-09-23 [MISSING] §structure — how long a script will run: measured speech-only rate on the channel's Gemini voice is **16.6 chars/s** (EP54 16.64, EP55 16.62, silencedetect on the real TTS files). EP55: 2,470 spoken chars → a 167.66 s TTS track. Estimate from that, never from a finished cut's length divided by the script's characters. That shortcut gave the CTO 22 chars/s and a 110 s forecast that was 52 % off · evidence: task-77a2e043 RUNLOG.md → §The section structure, How long it will run (merged with the correction below: 16.6 kept as the speech-only rate) · status: promoted
- 2026-09-23 [WRONG] §structure — correction to the note above: 16.6 chars/s is SPEECH-ONLY. The full TTS track also carries the breath gaps between the 40 lines, so the whole-track rate is lower. It is ~13.2–14.7 chars/s: EP55 v1 2,470 chars → 167.66 s, v2 1,750 chars → 133.1 s. Forecast track length from the whole-track rate. The CTO used 16.6 and forecast v2 at 105 s against 133 s · evidence: task-77a2e043 RUNLOG.md (tts v2 line); v2's 1,750 chars re-counted from prototypes/bl55-script/SCRIPT-v2.tsv → §The section structure, How long it will run · status: promoted
- 2026-09-23 [MISSING] §Writing Thai for TTS — a transliterated brand was also shown on screen in Thai; the CEO ruled the Thai spelling is for the voice only and the screen shows the real brand spelling · evidence: CEO ruling 2026-09-23 (WikiFX) · status: promoted
- 2026-09-23 [MISSING] §plain words — the EP57 v1 script used โดเมน / ระบบทะเบียนโดเมนสาธารณะ / เออเรอร์; the CEO ruled plain words only and asked for the attempt to be shown step by step · evidence: CEO ruling 2026-09-23 on EP57 v1 · status: promoted
- 2026-09-23 [MISSING] §name it early — EP57 v2 named the broker once, with no picture and no line on what it is; the CEO asked to reveal it with the picture carrying it · evidence: CEO review 2026-09-23 23:25, bl57-script v2.1 fdb44267 · status: promoted
- 2026-10-01 [MISSING] §length — the standard gives the 13.2 to 14.7 chars/s forecast but no target length; the EP58 brief asked for 90-100 s and the 365-day Studio export (28 public posts) showed median lifetime views of 1,805 for posts up to 70 s, 1,132 for 71-90 s, 963 for 91-120 s and 381 above 120 s, and the posts that took off kept 34-50% of their length watched against 8-14% for the 128-160 s September posts; one run, a correlation mixed with age and topic, EP58 is cut at 70-85 s as the test · evidence: task-cc4df7f0, docs/research/2026-10-01-bl-tiktokshop-basket-first-checks.md §2d · status: pending
- 2026-10-01 [WRONG] §length forecast — 13.2-14.7 chars/s is the whole-track rate measured on EP57 (about 54 characters per line); EP58 with 28-character lines read at 12.1 chars/s (1,130 characters, 95.7 s, against a 77-86 s forecast); short lines carry a pause each, so the rate falls as lines get shorter (my reading, one run) · evidence: Drive folder 1usilCA-lYRs_XinTh11yjvwxSCjK0fp8 (audio-hq 95.7 s), prototypes/bl58-script/SCRIPT.tsv, Mac CTO report 2026-10-01 · status: pending
- 2026-10-01 [MISSING] §compliance — the standard names WikiFX as the only source and has no rule for a CEO-supplied topic whose source is an anonymous or AI-labelled social post accusing a named company (here: a Facebook post alleging a rating site takes about $10,000 from brokers); CEO ruled for that case: tell it in first person as someone who found a post, every claim as "เขาอ้างว่า" (never in the channel own voice, never as fact), the post author and page censored, the AI label left visible, and the sharpest sentence of the post (retaliation by score cuts) left out by the CMO · evidence: CEO order 2026-10-01 (EP59), prototypes/bl59-script/RUNLOG.md · status: pending
- 2026-10-01 [promoted] §length forecast — the pending note above is confirmed by two more independent scripts: EP59 1,086 chars → 94.08 s (11.54 chars/s) and EP60 1,028 chars → 90.23 s (11.39 chars/s), both estimated at 73-82 s from the old 13.2-14.7 range; with EP58 (12.1) that is three runs; the rule body now carries 11.4-12.1 chars/s for ~27-character lines and keeps the old range as [SUPERSEDED] for ~54-character lines · evidence: Mac CTO #671f688f report on task-47ab0231 (ffprobe), Drive 1gkEN_ot34e1Gfto8y-3thB4rX8qzM29O and 1NI696i5XzNPgLLV2AMYiptjzglV7onIN · status: promoted
- 2026-10-13 [MISSING] §compliance — no rule for an episode whose numbers come from a broker's OWN pages (EP61: Tickmill account pages) rather than WikiFX, and none for hashtags: `#Tickmill` in the caption would have read as promotion of a named broker; CMO dropped it. Rule 1 allows naming a broker the channel earns nothing from, and the CEO's answer to "does the channel earn from it" must be on record before the script is approved · evidence: EP61 CAPTION.md, CEO Q1 13 Oct (STATUS.md in a16ca562) · status: pending
- 2026-12-17 [MISSING] §Tutorial Mode — added Customer-Care Step-by-Step Tutorial Mode (`[STEP-1..N]`, polite `Charon` `ครับ` register, pre-answering `08:00–12:00` next-day payout schedule, `$0`/ineligible edge cases, zero public links/rate promises) for detailed self-service guides sent to customers in Care chat (`CMO_Procedure_BlackLiquidity_Cut` §5a.5 Module M14) · evidence: CEO ruling 2026-12-17, Q-20261217-1533-2ce2, Q-20261217-1548-5478 → §Customer-Care Step-by-Step Tutorial Mode · status: promoted
- 2026-12-18 [MISSING] §Partner Link & Code Iron Rule — banned speaking or displaying any partner link/code in video (`"เดี๋ยวแอดมินส่งให้"` only; 100% mosaic if typed in footage), banned all links in public captions/descriptions/comments (Linktree on Bio is the sole public exception), and restricted link/code delivery strictly to 1-on-1 private Inbox when the user messages first · evidence: CEO ruling 2026-12-18 00:24 TH → §Customer-Care Step-by-Step Tutorial Mode item 3 · status: promoted
- 2026-12-18 [MISSING] §Tutorial Mode item 1 — codified the CEO's direct opening hook formula (`"วิธี<สิ่งที่ทำ>สำหรับคนที่มี<เงื่อนไข>อยู่แล้วนะครับ เดี๋ยวผมจะมาสอน step by step เลย"`, `Q-20261217-1623-d850`), mandatory pre-script `1fps` raw screen probe to verify exact hidden UI toggles/validation rules, and single-call `Charon` TTS batching across the CEO-approved Tutorial 01–03 gold-standard set · evidence: Q-20261217-1623-d850, Q-20261217-1721-a78f, CEO 2026-12-18 01:34 TH → §Customer-Care Step-by-Step Tutorial Mode item 1 · status: promoted
- 2026-12-18 [WRONG] §Tutorial Mode item 1 — one combined TTS call for a long script lost clarity late in the clip; calls now follow the per-call limit in `CMO_Procedure_BlackLiquidity_Cut` §5a.4 item 8, which this skill points to · evidence: Q-20261218-0954-f8b9 → §Writing Thai that a TTS can read · status: promoted
- 2026-12-29 [MISSING] §Step 0 — CEO order #120 wired existing TH/EN Human Voice skills (`ALL_Rules_HumanVoice`, `CMO_Standard_HumanVoice_TH`, `CMO_Standard_HumanVoice_BrandMatrix`, `humanizer`), `scripts/check-post-text.sh --mode social`, and `tools/script_preflight.py check` directly into script-writing start before TTS · evidence: CEO order #120 (2026-12-29), `/opt/MoonieXHQ/Work/vqc-1228/CMO-120-HUMAN-VOICE-WIRING-AUDIT.md` → §Step 0 · status: promoted
- 2026-12-30 [MISSING] §Writing Thai that a TTS can read — opening a line with clipped slang `"โบรกโชว์ใบอนุญาตหราหน้าเว็บ"` caused `fal-ai/gemini-3.8-flash-tts` (`Achird`, Thai-American voice) to slur initial `"โบรก"` toward `"โปร"` and roll `"หรา"` with a micro-pause before `"หน้าเว็บ"` so it sounded like an unintelligible `"หร๋า?"` on phone speakers; spell `"โบรกเกอร์"` in full at sentence start and replace `"หรา"` with plain `"เด่นชัดอยู่หน้าเว็บ"` or `"เต็มหน้าเว็บ"` · evidence: BL EP87V3 CEO audio review (`Q-20261230-0322-9d58`), `/opt/MoonieXHQ/Work/bl-ep87-tts/takes/bl_ep87_v1_p1.wav` · status: pending
