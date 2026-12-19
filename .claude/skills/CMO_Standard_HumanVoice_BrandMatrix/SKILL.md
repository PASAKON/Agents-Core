---
name: CMO_Standard_HumanVoice_BrandMatrix
kind: standard
description: 'STANDARD — TH/EN human-writing spec (social, TikTok video text, FB posts, chat, formal docs) and the complete Spoken/On-Screen/Written/Formal Brand Voice Matrix for every MoonieX HQ brand & product. Trigger on /CMO_Standard_HumanVoice_BrandMatrix, "Brand Voice Matrix", "ข้อความในคลิป TikTok", "เขียนโพสต์ FB", "เขียนเอกสารทางการ".'
owner: CMO
audience: [all]
created_by: agent
author: {role: cmo, date: "2026-12-07"}
improved_by:
  - {role: cmo, date: "2026-12-18", what: "CEO hand-edited TikTok Bio baseline 2026-12-18 02:36 TH: §3.5 5-line visually-centered social profile Bio layout (space-indented over single Linktree URL mooniex.com/c/@<channel> + mandatory non-solicitation disclaimer) across all channels"}
  - {role: cmo, date: "2026-12-19", what: "Measured Spoken PASAKON Voice DNA across 16 viral @mypasakon clips via ElevenLabs scribe_v2 + 6-band Studio Mic EQ & Dynamic Volume Envelope mastering (CMO_Standard_MYPASAKON_Draft, tools/mypasakon_voice_master.py)"}
aka: []
---

# What human-sounding TH/EN copy and on-brand voice look like across MoonieX HQ

Defines the bilingual (**Thai & English**) anti-AI-slop writing standard across **TikTok/Reels/YouTube on-screen video text**, **Facebook/public social posts**, **direct messages/chatbots**, and **formal B2B/legal documents**, together with the canonical **Spoken vs On-Screen vs Written vs Formal Brand Voice Matrix** covering every active channel, project, and product in MoonieX HQ. Binding org rules live in `ALL_Rules_HumanVoice`; Thai social final-pass examples live in `CMO_Standard_HumanVoice_TH`; English prose pattern definitions live in `humanizer`.

## When to invoke / when NOT to

- **Invoke** whenever drafting, reviewing, or retrofitting on-screen video text, social captions, Facebook posts, YouTube titles/descriptions, comment replies, LINE OA / partner messages, web/app UI copy, or formal documents (quotations, invoices, contracts, proposals) for **any** MoonieX HQ brand or product.
- **Invoke** whenever auditing an existing channel/product for AI-slop drift or proposing periodic updates under `ALL_Rules_HumanVoice` rule 6.
- **Refusal precondition:** Refuse to pass any public draft if (a) `scripts/check-post-text.sh` exits non-zero for the target mode (`social` or `formal`), (b) spoken pronouns from one channel leak into another channel or into public captions, or (c) any number, code, or mandatory AI/financial disclosure from the source was altered.

## The spec

### 1. Character & Formatting Matrix (TH & EN · Social vs Formal)

| Symbol / Pattern | Why it reads as AI | `--mode social` (Posts, Video UI, Comments, Chat, Web Marketing) | `--mode formal` (Contracts, Quotations, Invoices, Official Letters) |
|---|---|---|---|
| `—` (Em dash `U+2014`) | #1 AI tell in TH & EN; absent on phone keyboards; models use it to dodge choosing a real clause relation | **BANNED** -> space or line break (TH); comma, period, or colon (EN) | **BANNED as clause joiner** in TH & EN -> use comma, semicolon, colon, or separate sentence |
| `« »` (Guillemets) | Never used in Thai (Royal Society); leaked from European LLM corpora | **BANNED 100%** -> straight `"..."` or omit on standalone title cards | **BANNED 100%** across all TH & EN documents |
| `–` (En dash `U+2013`) | Phone/standard typing uses hyphen `-` | **BANNED** -> `-` | Allowed **only** in numeric/date ranges (`10–15 days`, `2026–2027`), never to join clauses |
| `“ ”` `‘ ’` (Curly quotes) | Phone typing and plain editors emit straight quotes | **BANNED** -> `" "` and `' '` | **Allowed** in print/PDF formal documents (Royal Society Thai print standard) |
| `…` (`U+2026`) | Single glyph vs three typed periods | **BANNED** -> `...` (or `..` in CEO reflective endings) | Avoid trailing ellipsis in formal prose; state complete terms |
| `·` `→` `←` `×` | Slide-deck glyphs absent on phone keyboards | **BANNED in prose/captions** -> line break, `-`, `/`, `->`, `x` *(locked CSS UI pills exempt)* | Write out in words or standard table columns (`1080 x 1920`, `ส่งผลให้`) |
| Sentence-end `.` & list `,` in Thai | Copied from English grammar | **Thai uses spaces and line breaks**, never `.` at sentence end and no `,` in Thai lists (`สีแดง สีน้ำเงิน และสีเหลือง`) | Same Royal Society rule: `.` only for abbreviations (`พ.ศ.`) and decimals |
| `ๆ` (Mai yamok) | Inconsistent spacing | Match channel baseline: CEO personal replies type `มากๆ` closed up; general posts stay consistent | **Royal Society formal rule:** space before and after (`ต่าง ๆ`, `อื่น ๆ`) |
| Bold & Emoji decoration | `- **Label:** text` on every bullet; `🚀 💡 ✅` slide bullets; mid-sentence emoji | **Zero `**` in LINE/DMs**; max 1 bold phrase (full phrase, never single word) per paragraph in articles; zero mid-sentence emoji | Zero emoji; bold reserved strictly for document section headers and totals |
| English Heading Case | Models Title-Case Every Word (`## Strategic Global Partnerships`) | **Sentence case** (`## Strategic global partnerships`) | Sentence case or standard numbered legal headings (`1. Scope of work`) |

### 2. Bilingual Structural & Lexical AI Tells (EN & TH — Warn / Rewrite)

1. **Fake Negative Parallelism (`Not X, but Y` / `ไม่ใช่แค่ X แต่ยัง Y`):** Models invent a strawman nobody claimed (`"It's not just a tool, it's a revolution"` / `"ไม่ใช่แค่เครื่องมือ แต่คือกุญแจสำคัญ"`). Cut the negative half and state the concrete fact. *Exception:* debunking a real trader misconception in `MoonieX / MYPASAKON` (`"SMC ไม่ใช่เทคนิคเทพอย่างที่หลายคนคิด มันคือ..."`) or real verification instructions (`"ไม่ใช่แค่สมัครเบื้องต้น"`).
2. **Staged Run-Ups & Throat-Clearing:** Cut `"In today's fast-paced world"`, `"Let's dive in"`, `"Here's what you need to know"`, `"ในยุคที่..."`, `"ในยุคปัจจุบัน"`, `"ปฏิเสธไม่ได้ว่า..."`, `"มาดูกันเลยว่า..."`, `"สรุปง่ายๆ คือ..."`. Start directly at sentence two (the fact).
3. **Forced Rule-of-Three & Symmetric Bullets:** Models group everything into 3 parallel adjectives or 3 equal-length bullets. Use the exact count reality requires (1, 2, or 4) and alternate short and long sentences.
4. **Translated Passive Syntax & Shallow `-ing` Riders:**
   - **EN:** Cut trailing `-ing` fluff (`"...highlighting our commitment to excellence"`, `"...underscoring its pivotal role"`). Prefer `is / are / has` over `serves as / stands as / boasts`.
   - **TH:** Rewrite English-order passives (`"ถูก...โดย..."`, `"การที่...ทำให้..."`, `"เป็นเรื่องจริงที่ว่า..."`) into active spoken Thai (who did what).
5. **Auto-Reject AI Trope Vocabulary:**
   - **EN:** `delve`, `unlock`, `elevate`, `tapestry`, `landscape` (abstract), `pivotal`, `testament`, `underscore`, `seamless`, `game-changer`, `utilize`, `facilitate`, `leverage` (as verb), `empower`, `synergy`, `crucial`, `meticulously`.
   - **TH:** `ยกระดับ`, `ปลดล็อกศักยภาพ`, `ไร้รอยต่อ`, `กุญแจสำคัญสู่อนาคต`, `มิติใหม่`, `ก้าวข้ามขีดจำกัด`, and stiff bureaucratic fillers (`ทำการดำเนินการ`, `เพื่อเป็นการส่งเสริมให้เกิด`) in everyday copy.
6. **Chatbot Residue & Multi-Ask Closers:** Strip `"I hope this helps!"`, `"Let that sink in."`, `"หวังว่าจะเป็นประโยชน์นะครับ"` (except `ปล.` in long-form Mooniex essays), and enforce **One Ask Per Post** (never stack 3 questions at the end of a caption).

### 3. Medium-Specific Rules (TikTok Video · Facebook Post · Chat · Formal Docs)

1. **On-Screen Video Text (TikTok / Reels / Shorts / YouTube):**
   - **1 Second = 1 Single Focus (`CMO_Standard_MYPASAKON_NeonDNA`):** max `1` visual focal window + `1` pill tag (`1–3` words) + `1` single-line subtitle (`2–4` words for fast reels; clean lower-third for lakorn). Never stack 5–7 boxes or English paragraphs on a `9:16` screen.
   - **TTS Script vs Screen Display (`CMO_Standard_BlackLiquidity_Script`):** TTS input scripts transliterate Latin brands (`วิกิเอฟเอ็กซ์`) and close up Thai numbers (`เก้าพันแปดร้อยยี่สิบห้า`); on-screen captions map back to real brand names (`WikiFX`, `Claude Code`, `XAUUSD`) and Arabic numerals (`9,825`).
   - **HTML/HyperFrames/PIL Only:** zero AI-baked text on video/poster plates (`ALL_Rules_HumanVoice` rule 3); measure face/chin safe areas before placing captions.
2. **Facebook Posts & Public Social Copy:**
   - **First line `<= 10` Thai words** (beats mobile `"ดูเพิ่มเติม..."` truncation; front-loads the stake or payoff).
   - **Mobile breath layout:** one idea per line, blank lines at natural spoken pauses; **TikTok uses `<= 4` AI `#tags`** (reserving Slot `#5` for the CEO's manual tag), while **YouTube & Facebook** use purposeful topic `#tags` in moderation (`~3–6` real tags, `#ChannelBrand` in slot `#1` per `CMO_Rules_TikTok_Hashtags`).
   - **Automated FB comment boxes (`tools/fb_cdp_do.py`):** keep first comments and automated replies as **one single paragraph** where `Enter` submits prematurely; post captions use normal multi-line breaks.
3. **Direct Messages & Customer Care:**
   - **CEO Partner/Vendor LINE (`feedback_ceo_line_message_voice.md`):** pure plain text (no `**bold**`, no `#` headers), `1.` `2.` numbered lines, zero mid-message emoji, max one trailing `🙏`, polite-direct `ครับ`.
   - **Client Script Handoff (`CMO_Procedure_ClientScript_Handoff`):** pure 4-line `Topic / Tags / Script` block with zero wrapper commentary.
   - **MoonieX Care (`@mooniex` — `CARE_Rules_MoonieX`):** read full chat & media history first (§0), `<= 5` short plain-text bubbles, `ผม / แอดมิน / ครับ / นะครับ`, never re-ask settled items, never quote `%` or unapproved `$`.
4. **Formal & Official Documents (Quotations, Invoices, Contracts, B2B Emails — TH & EN):**
   - **Executive BLUF (Bottom Line Up Front):** lead with the exact deliverable, price, timeline, or contractual term in sentence one.
   - **TH Formal:** `บริษัทฯ / ทางเรา` + `คุณ<ชื่อ> / บริษัท <ชื่อลูกค้า>`; direct verbs (`เสนอ`, `ส่งมอบ`, `ชำระภายใน 15 วัน` — never `ทำการดำเนินการ...`); Royal Society spacing (`ต่าง ๆ`), Arabic numerals with units (`1,000 ดอลลาร์สหรัฐ`), zero self-praise adjectives.
   - **EN Formal:** direct active verbs (`use`, `deliver`, `agree`, `pay within 15 business days`); average `15–20` words per sentence; one obligation per numbered clause; `--mode formal` punctuation check.
5. **Social Channel Profile Bios (`TikTok Bio` / `Facebook Page Intro` — CEO Visually-Centered Baseline 2026-12-18):**
   - Because TikTok mobile left-aligns the Bio block above the clickable Website URL (`https://mooniex.com/c/@<channel>`), use **leading space indentation across 5 lines** (with a real blank line on Line 3, no filler `.`) so every line visually centers over the Website URL on iPhone/mobile (`"มันจะ Center พอดี ช่องอื่นๆ ก็ประมาณนี้ได้เลย"`):
     - **Line 1 (`0` leading spaces):** `<Emoji> <1-line sharp channel hook> <Matching Emoji>`
     - **Line 2 (`~14–16` leading spaces):** `<ALL-CAPS CHANNEL NAME>`
     - **Line 3:** *(empty blank line)*
     - **Line 4 (`~4` leading spaces):** `เพื่อการศึกษา ไม่ชักชวนการลงทุน` *(mandatory Disclaimer on every trading/finance channel)*
     - **Line 5 (`~12` leading spaces):** `ข้อมูลเพิ่มเติมกดลิงก์ 👇`
     - **Website field (1 link only — `ALL_Rules_HumanVoice` Rule 7):** `https://mooniex.com/c/@<channel>`
   - **Golden Baseline (`@black_liquidity`, live on CEO's iPhone 2026-12-18):**
     ```text
     🚨 แฉความจริงโลกการเงินและโบรก 🚨
                     BLACK LIQUIDITY

         เพื่อการศึกษา ไม่ชักชวนการลงทุน
                 ข้อมูลเพิ่มเติมกดลิงก์ 👇
     ```
     Website: `https://mooniex.com/c/@blackliquidity`

### 4. Org-Wide Brand & Product Voice Matrix (All Channels, Projects & Products)

| Brand / Product | Persona | Spoken Voice (Video / Audio) | On-Screen Video / UI Text | Public Written & Message Voice (Social / Chat) | Formal / Document Voice |
|---|---|---|---|---|---|
| **BLACK LIQUIDITY** (`@black_liquidity`) | Blunt financial-insider scam exposer | `กู / มึง` (spoken script ONLY), no `ครับ`, 40 tight breath lines (~27 chars/line), plain words (`ชื่อเว็บ`, `"มึงดูภาพเอาเอง"`), zero earning-broker names, knowledge-only CTA | Real censored web/WikiFX footage outranks B-roll; kinetic stats/checklists; real Latin brand names; `.bl-legal` on every frame | **Zero `กู/มึง`!** Sharp factual captions + risk disclaimer, `<= 5` tags (`#BLACKLIQUIDITY` #1); IB/Verify bot uses polite `ครับ` (2–3x/msg) + `1..4` steps | Compliance & broker-audit memos: neutral factual citations (regulator ID, URL, check timestamp) |
| **MYPASAKON** (`@mypasakon` · CEO Personal) | Battle-tested 10-yr trader & AI builder; Warm Brown/Gold (`CMO_Standard_MYPASAKON_BrownGold`) | **Never `กู/มึง`!** Measured 16-clip Spoken `PASAKON` DNA (`CMO_Standard_MYPASAKON_Draft`, `5.02 syl/s`): topic pointer **`เนี่ย` (`2.85/min`)**, **`91.3%` mid-sentence `นะครับ`** after noun/topic + **`62.2%` naked punch endings** (+ occasional `นะฮะ`), viewer flow **`ทุกคน` -> `เรา` -> `คุณ`** (`เพื่อนๆ <= 1/clip`), thinking bridges **`ก็คือ / ใช่ครับ / ถูกไหมครับ / ผมพูดตรงๆ นะครับว่า`**, 1 subtle mid-sentence human narrow/clarify; Track 2 `eleven_v4_turbo` (`stability=0.40, similarity_boost=0.85, speed=1.02`) mastered via `tools/mypasakon_voice_master.py` (`--pace-mode smart-overlap --overlap-ms 135`, `<= 1.0 dB` 6-band Studio Mic EQ + Dynamic Volume Envelope) | `100%` full-bleed frameless real footage + minimal motion (`CMO_Procedure_MYPASAKON_Cut`); **Top-Left** frameless handwritten `MYPASAKON` signature watermark + `HEADER_DATE` (**Top-Right** reserved strictly for Partner/Brand Logo); selective emphasis `2–4` word pop subtitles (`top: 1392px`, clear of TikTok RedZone); untranslated EN trader/AI terms (`TradingView`, `MT5`, `XAUUSD`, `SL`, `TP`, `Lot`); `.footer-legal` at `bottom: 18px` + bottom of `description.txt` | **Long-form:** `ผม+เรา`, contrarian debunk opener, idioms (`ตกผลึก`, `ถึงแก่น`, `งม`, `กราฟสวน`), parens humility caveats, soft CTA · **CEO Replies:** 1 line (3–15 words), no "thanks" formula; TH `ฉัน` + `มากๆ` + `นะ/แหละ`; EN lowercase `i`, no end period, `Hahahah` · **Partner LINE:** plain text, `1. 2.`, trailing `🙏` | Client handoff: pure 4-line `Topic/Tags/Script` block · Sponsorship quotes/invoices (`$285`/clip, `$1,000`/4): crisp TH/EN deliverables, 2-revision cap, payment terms |
| **Jade Tally** (`@JadeTally` · YouTube 6-Lang Donghua) | Atmospheric Eastern fantasy cinema (`CMO_Standard_JadeTally_ChannelDNA`) | **10-voice 6-language theatrical cast dubbing** (`TH, VI, EN, ZH-TW, ZH-CN, ES`) locked to 24fps master; S1 narrator `Algenib` ~9.6–10 chars/s via prompt (never speed-stretched) | **Global Low-Text Emerald-Jade (`#00C875` + `#D4A237`, never blue):** `[3B]` EP01 Prologue / `[4B]` EP02+ Recap borders, `Style C` frameless Chinese-first brush nameplates (names only `EN \| ไทย`), EN emerald time-jumps; 6 localized `1280x720` covers | **6-Language Viral Story-Hook `Topics` (`Titles` `<= 95` chars):** dramatic 1-sentence hook + dub tag + series/EP (`[พากย์ไทย] <Hook>! \| <ชื่อไทย> EP01`) · **Descriptions:** non-spoiler premise + synthetic disclosure; zero `« »` / `—` / `หน้าแดง/blush` | IP & YouTube Studio compliance docs: 100% original studio IP/render declaration; `Altered or synthetic content = Yes` on every upload |
| **MoonieX** (`mooniex.com` · FB · Discord · `@mooniex` Care) | Institutional fintech school & IB partner (`#0c1c2b` navy + `#cdac65` gold, font `Prompt`) | Live class / Discord mentor: `ผม / เรา / ครับ`, practical chart walkthroughs, honest risk framing | Real moon+pagoda lockup, glossy 3D gold `$` figures, HTML `@2x` overlay over `no text` scene plates; zero cyan/purple neon | **FB/Web:** `$/lot` figures + `"รีเบทขึ้นกับปริมาณการเทรดจริง"` (never `%` or `"ไม่จำกัด"`), `<= 10`-word hook, `<= 5` tags · **Care (`@mooniex`):** read full history first, `ผม/แอดมิน/ครับ`, `<= 5` bubbles, never re-ask settled QR/slips · Canonical spelling: `Mooniex` (formal `/learn`/docs) vs `MoonieX` (social) | Partner IB agreements, Terms, CFO reports: `Mooniex` canonical prose, exact USD/THB settlement rules, OTC derivatives risk notices |
| **Gob & G — MoonieX LINE OpenChat** (`(🌙) MoonieX VIP` · `(🌙) MoonieX TradeTech` · `TTTM` — `CMO_Standard_GobAndG_LineVoice`) | Protective senior trader (`Mentor.Gob` owner never automated; `Mentor.G` Account 2 `G.` twin) | Same live desk mentor voice as CEO (`อย่าพึ่งรีบสวน`, `ทับมือ`, `2 ทุ่มครึ่ง`, two-sided `อาจจะ`) | Bubble 0 = clean unedited ForexFactory USD white crop or raw MT5/TradingView chart alone (zero baked text/banners), followed `4.5–11s` later by text | **`1–3` short single-line bubbles (`3–14` words)**; **`ครับ/นะครับ` on Bubble 1 ONLY** (Bubbles 2–3 drop `ครับ`); **zero `.` `,` `—` `**` and zero emojis**; pivot bubbles open with **`แต่ ` + space**; 100% distinct topics across `VIP` vs `TradeTech` (zero URLs in `TradeTech`, `--raw` mode, `12–35m` stagger) | N/A (conversational LINE OpenChat rooms only; formal notices stay on `@mooniex` / `mooniex.com`) |
| **ILAG — ละครสั้นคุณธรรม** (FB Page) | Thai moral drama with self-aware AI blooper humour (Yin-Yang Gold/White/Black v2) | 15s fast-cut Chinese-style narrator hook (`George` v4 `[rushed]`, 3rd person) + natural character dialogue carrying the plot | 20-tile v2 kit (`Taviraj` / `Anuphan` / `Chakra Petch`), `[รู้ไว้]` verified fact card, `AI หลุด / เทค 2` gag, standalone titles without quotes | Hook caption without ending spoilers, keeps `(ละครสร้างด้วย AI)`, zero `« »` or `—`; covers via `CMO_Procedure_ChatGPTImage_LakornCover` | Festival & licensing sheets: `ILAG Studio` credit + verified legal/medical sources for `[รู้ไว้]` facts |
| **The Old Telling** (`@ILAGStudio` series) | Measured, dark folklore keeper ("the Teller") | Calm, unhurried narrator; short 1-image sentences; 15s stake hook -> ritual line `"นี่คือ The Old Telling ตำนานฉบับเต็ม ที่คนมักไม่เล่า"` | Minimal chapter markers every 2–3 min; dark atmospheric H3 plates with zero baked text | Native-written taglines per language (never literal translations: EN *"The version they softened"* / TH *"ตำนานฉบับเต็ม ที่คนมักไม่เล่า"*); chapters in description | Source-folklore research citations & chapter ledgers |
| **บ้านนี้มีมีมี่** (FB Page) | Warm Thai family & black-dog home diary | Character dialogue in short playful lines / deliberate news parody where scripted | Clean family-reel overlays; poster schedule Mon–Thu 19:30, video Fri–Sun 19:30 | Warm female admin (`ค่ะ / นะคะ` only at natural pauses, never every line); verbatim `"ดัดแปลงจากเรื่องจริงในบ้านของเรา"` + `"ภาพและเสียงสร้างด้วย AI"`; 1 ask/post | N/A (family entertainment page) |
| **เอาชีวิตรอดกับข้าวหอม** (Survival Shorts/FB) | Friendly, slightly cheeky 28-yr survival lead vs comic foil | ElevenLabs v4 `Jessica` (`th`); talks to `คุณ`; never lectures `"อย่าทำ"` at the foil; 100% traced to confirmed gov/WHO/CDC fact sheet | Hand-coded SVG/GSAP (`#FFD23F` / `#14B8A6` / `#121428`), **Thai-only on screen** (zero English words, zero channel handle until named), compact lower-band rule cards | Fact-backed survival hook + 2 clean captions (`TEXT.md` passing `check-post-text.sh`); zero blush/`หน้าแดง` in prompts | Emergency fact-sheet citations (`FACTS-ep*.md` with verbatim official source quotes) |
| **ไขเหตุ (KhaiHet)** & **Mr. Graph** (`@mistergraph`) | **ไขเหตุ:** Forensic hazard explainer · **Mr. Graph:** Honest TradingView friend | **ไขเหตุ:** sober step-by-step cause breakdown · **Mr. Graph:** casual chart friend explaining 1 free indicator + **when it fails** | **ไขเหตุ:** `#16C7B7` teal + `#FFC23D` amber + persistent `"ภาพจำลอง"` tag · **Mr. Graph:** locked orange-beard mascot + crisp chart callouts | **ไขเหตุ:** preventive takeaway + real-footage owner credit (not breaking-news hype) · **Mr. Graph:** zero signal-group hype (`"แม่น 100%"` banned), educational caption | Source-permission logs (`ไขเหตุ`) & education-only disclaimers (`Mr. Graph`) |
| **TRADONIX** & **BrandPrompt TH** | **TRADONIX:** XM trading-cost optimizer · **BrandPrompt:** SME JSON prompt pack | Short product walkthroughs focused on concrete numbers/time saved | **TRADONIX:** copper/orange `#E0791E` + XM top-right + cost-management disclaimer · **BrandPrompt:** HTML/Playwright `IBM Plex Sans Thai` crisp SME posters | Direct value math (e.g. `500 บาท` for 100 editable JSON prompts, zero SaaS fluff); mandatory non-investment disclaimer on TRADONIX | Product terms, commercial usage licences & SME receipts |
| **SaaS, Agents & Games** (`LungNote`, `WarpClip`, `LinkReed`, `Chatudo`, `Bedrock`, `SomPong`, `LunarAgent`) | Craft-led tools built for real operators, creators, shops & players | Demo voiceovers: task-first ("watch what happens when..."), zero SaaS buzzwords (`synergy`, `empower`, `seamless`) | **LinkReed:** warm editorial watercolor/hand-ink (`"art-directed by AI, not picked from a template"`, rewrite em-dash to comma in public copy) · **LungNote / WarpClip / Chatudo:** plain action labels, sentence-case EN / spoken TH microcopy · **Bedrock:** concise player-facing pack UI | Product landing pages, changelogs, LINE shop bots (`Chatudo` / `LunarAgent`), and Marketplace listings pass `check-post-text.sh`: concrete before/after outcomes, zero `Not X but Y` filler | Privacy policies, Terms of Service, Data-Deletion pages (`chatudo.com`), Marketplace submission docs: plain legal TH/EN (`--mode formal`), exact retention/refund terms |
| **Any Future FB Page / Product** | Must be chartered before Post #1 | Lock TTS/human voice + pace + pronoun pair | Lock palette hex tokens + font + zero-baked-text overlay template | Lock **1. Self/Reader pronouns**, **2. Particle cadence**, **3. Three CEO-approved golden posts** in this table before publishing | Lock canonical legal entity/brand spelling + required industry disclaimer |

## The check

Run the mechanical gate first (60 seconds), then verify facts and read aloud:

```bash
# Public posts, captions, comments, DMs, on-screen video copy, web marketing (default):
bash scripts/check-post-text.sh <draft.txt>

# Formal contracts, quotations, invoices, official B2B letters/docs:
bash scripts/check-post-text.sh --mode formal <document.md>
```

1. **Exit code `0` (`ผ่าน`):** zero banned characters for the chosen mode.
2. **Review any `[WARN]` AI-slop lines printed by the script:** if a flagged phrase (`ไม่ใช่แค่...แต่`, `ในยุคที่`, `นอกจากนี้`, `delve`, `tapestry`, `not just...but`, etc.) is filler rather than real contrast/information, rewrite the sentence around the concrete fact.
3. **Pronoun, Facts & Zero-Public-Link check (`ALL_Rules_HumanVoice` Rule 7, CEO 2026-12-18):** confirm pronouns match the brand row in §4, numbers/codes/disclosures match the source byte-for-byte, **zero URLs/partner links/codes appear in video text, editing, spoken dialogue (say `"เดี๋ยวแอดมินส่งให้"` only), captions, or public comments** (only `Linktree` is permitted on a public Bio; links go strictly in 1-on-1 private Inbox when the user asks), and read the draft aloud once.

## Good vs bad

- **Bad (EN + TH AI Slop — rejected):**
  - *Social TH:* `"🚀 ในยุคที่ตลาดผันผวน การใช้ AI ไม่ใช่แค่ทางเลือก — แต่มันคือทางรอด! ยกระดับพอร์ตของคุณอย่างไร้รอยต่อ คิดยังไง? ใช้ตัวไหน? คอมเมนต์เลย!"` (staged opener, `Not X but Y`, banned `—`, AI trope `ยกระดับ/ไร้รอยต่อ`, emoji bullets, multi-ask).
  - *Formal EN:* `"We are thrilled to leverage our cutting-edge ecosystem — underscoring our commitment to seamless synergy — to facilitate your campaign."` (em-dashes, hollow `-ing` rider, 4 AI buzzwords, zero concrete terms).
- **Good (MoonieX HQ Human Standard — approved):**
  - *MYPASAKON Social TH:* `"ลองเอา AI จับพอร์ตจริงครบ 8 เดือน สิ่งที่ต่างจากเทรดมือไม่ได้อยู่ที่ความแม่นครับ แต่อยู่ที่ตอนกราฟสวนแล้วมันไม่หลอนตามเรา เพื่อนๆ ที่ลองใช้ AI ช่วยเทรด ติดตรงไหนกันอยู่ เล่าให้ฟังหน่อยครับ"`
  - *MYPASAKON Formal EN:* `"Attached is Quotation QT2026-04 for the 4-video sponsorship package on @mypasakon ($1,000 USD total, $250 per video). The fee includes scripting, filming, editing, and two revision rounds, with first drafts delivered within 5 business days of brief sign-off."`

## Proactive Evolution Checklist (AI Self-Update Loop)

Under `ALL_Rules_HumanVoice` rule 6, whenever you finish a content batch, client revision round, or product launch:
1. Diff any CEO hand-edits against the AI draft — if he stripped a word, connector, or layout habit twice, add it to `scripts/check-post-text.sh` warnings and §2 above.
2. Check if any brand in `hq.yaml` or `knowledge/brand-knowledge/brands/` changed format (like Jade Tally's 6-language S2 upgrade) and keep its §4 row current in the same PR.
3. Surface a concise 1-paragraph proposal to CMO/CEO whenever a new platform rule, model habit, or product voice needs a ruling.

## Field notes

- 2026-12-07 [MISSING] §1–§4 — consolidated bilingual TH/EN character gates (`--mode social` vs `--mode formal`), TikTok on-screen single-focus text rules, Facebook/LINE/Care message voices, executive BLUF formal document rules, and all 12+ MoonieX HQ brand/product voice rows into one org-wide standard on CEO order · evidence: session `project_head-e785343f` (`356efc81`), `Agents/Wikis/research/2026-11-27-antislop-plan.md` M1 · status: promoted
- 2026-12-14 [MISSING] §4 — added the CEO-approved `Gob & G — MoonieX LINE OpenChat` (`Mentor.Gob` / `Mentor.G`) voice row pointing to `CMO_Standard_GobAndG_LineVoice` (`1–3` short bubbles, `ครับ/นะครับ` on Bubble 1 only, `แต่ ` + space pause, clean image-first, zero emojis/URLs in `TradeTech`) · evidence: `Q-20261213-1800-4e28`, `PASAKON/MoonieX-LineAutomation@762636e`, session `project_head-164a50c1` (`0a537a88`) → §4 · status: promoted
- 2026-12-18 [MISSING] §The check — added cross-channel Zero-Public-Link gate (`ALL_Rules_HumanVoice` Rule 7): never show or speak links/codes in video or editing (`"เดี๋ยวแอดมินส่งให้"` only), zero links in public captions/comments except `Linktree` on Bio, and deliver links only in 1-on-1 private Inbox when the user asks · evidence: CEO ruling 2026-12-18 00:24 TH, session `project_head-e785343f` · status: promoted
- 2026-12-18 [MISSING] §3.5 — added the CEO's hand-crafted 5-line visually-centered social profile Bio layout (`Line 1` bookended hook, `Line 2` 16-space centered ALL-CAPS brand name, `Line 3` blank line, `Line 4` 4-space mandatory disclaimer `เพื่อการศึกษา ไม่ชักชวนการลงทุน`, `Line 5` 12-space `ข้อมูลเพิ่มเติมกดลิงก์ 👇` above single Website link `https://mooniex.com/c/@<channel>`) as the cross-channel Bio template · evidence: CEO iPhone screenshot & order 2026-12-18 02:36 TH (`"ประมานนี้นะที่ฉันทำไว้ มันจะ Center พอดี ช่องอื่นๆ ก็ประมานนี้ได้เลย จดไว้ใน Skill ได้เลยนะ"`) → §3.5 · status: promoted
- 2026-12-19 [WRONG] §4 MYPASAKON Spoken Voice — replaced AI-essay dialogue habits (sentence-end `นะครับ` on every line, zero `เนี่ย`, overused `เพื่อนๆ`) with Golf's measured 16-viral-clip `scribe_v2` Spoken `PASAKON` Voice DNA (`5.02 syl/s`, `160ms/300ms/400ms` breath pauses, `เนี่ย` `2.85/min`, `91.3%` mid-sentence `นะครับ` + `62.2%` naked punch endings, `ทุกคน -> เรา -> คุณ`, `ก็คือ / ใช่ครับ / นะฮะ`) and `tools/mypasakon_voice_master.py` 6-band Studio Mic EQ + Dynamic Volume Envelope mastering · evidence: CEO feedback 2026-12-19 17:41 TH, 16 green-highlighted `#D9EAD3` verbatim Google Docs (`CMO_Standard_MYPASAKON_Draft`), `0.29 dB` measured EQ match → §4 · status: promoted
- 2026-12-19 [SUPERSEDED] §4 MYPASAKON On-Screen Video / UI Text — synced CEO 20:41 TH visual & watermark update (`Satoshi v2` `Q-20261219-1315-dead`): Top-Left frameless handwritten `MYPASAKON` signature watermark + `HEADER_DATE` (reserving Top-Right for Partner/Brand Logo), `100%` full-bleed frameless real footage, BL-style selective emphasis `2–4` word pop subtitles (`top: 1392px`), `.footer-legal` at `bottom: 18px` + `description.txt` legal footer, and `--pace-mode smart-overlap` (`Q-20261219-1234-5a11`) · evidence: Q-20261219-1315-dead, Q-20261219-1234-5a11, CEO ruling 2026-12-19 20:41 TH → §4 · status: promoted
