---
name: COO_Standard_LunarChatClosing
kind: standard
description: 'STANDARD — Close 1-on-1 rebate chats on TikTok DM and LINE via the LuNar 3-5 turn friend-first flow, minimal 1-line steps, tutorial video clips, and a standalone copyable code bubble. Trigger on /COO_Standard_LunarChatClosing, "LuNar", "ปิดการขายแชท", "ส่งขั้นตอนให้ลูกค้า", "Bubble Code แยก". Not CARE_Rules_MoonieX back-pay.'
owner: COO
audience: [all]
created_by: agent
author: {role: coo, date: "2026-12-18"}
improved_by:
  - {role: coo, date: "2026-12-18", what: "CEO ruling 2026-12-18 01:55 TH: 24h + 48h max-2 follow-up cadence with hard stop after 2 unanswered follow-ups and instant suppression/reset when customer replies; plus non-mutual-follower Web DM https:// block note"}
  - {role: coo, date: "2026-12-18", what: "CEO ruling 2026-12-18 02:49 TH: expand & reply to nested sub-comments ONLY when matching campaign keywords or near-typos (e.g. คืนสเปรต/คืนสเปด); never interfere in general user-to-user sub-comment discussions"}
  - {role: coo, date: "2026-12-18", what: "CEO rulings Q-20261218-0739-b42a, Q-20261218-0739-9f95 & 14:28 TH + live 14:52 TH TikTok server-block proof: partner-change impact reassurance + value-contrast vs old partner + service hours; Exness 1-step-per-bubble + zero-domain TikTok DM rule (1076642734510546315 / @484hmkqs standalone buffer, raw copyable URL only outside TikTok DM); zero-guessing LuNar -> COO -> CEO /run escalation"}
  - {role: coo, date: "2026-12-18", what: "CEO ruling Q-20261218-0811-b562: pre-partner past trades ('แล้วไม้เก่าได้มั้ยครับ / ก่อนหน้านี้') are not retroactively rebated; nudge trader to submit migration early so new MT5 trades earn rebate on every order"}
  - {role: coo, date: "2026-12-18", what: "CEO rulings 2026-12-18 16:42 TH: (1) all auto-chat systems (BL LINE OA @484hmkqs = 100% clone of @mooniex differing only in links, TikTok DM, comments) run strictly on Google Gemini API primary -> OpenRouter fallback with zero COO session polling, 2-Gear cadence + 20-min Holdtime Active Standby, waking COO ONLY on untaught questions; (2) on LINE OA where clickable URLs work, always attach matching TikTok tutorial video URLs alongside signup instructions"}
  - {role: coo, date: "2026-12-18", what: "CEO ruling 2026-12-18 20:39 TH (0/32 comment-to-DM drop-off fix): proactive Offense DM FIRST strictly on interest-keyword/typo commenters, then outcome-aware public comment reply ('แอดมินติดต่อไปแล้วนะครับ' when DM sent vs 'แอดมินส่งข้อความไม่ได้ รบกวนทักกลับมาด้วยนะครับ' when DM privacy-blocked); offense-only anti-spam backfill on already-replied keyword comments with zero duplicate comment replies"}
  - {role: coo, date: "2026-12-18", what: "CEO ruling Q-20261218-1614-6191 & live @namjatakolo route-switch: 'เลขกระเป๋าเอาจากที่ไหนครับ' asks 1 friendly confirmation whether they mean Exness Partner wallet ID to claim rebate ('หมายถึงโบรกเกอร์ Exness ใช่ไหมครับ จะเอาเลขกระเป๋าไปกรอกสมัครพาร์ทเนอร์เพื่อขอรับรีเบตคืนใช่ไหมครับ'); explicit 'ถ้าเปลี่ยนพาร์ทเนอร์จะมีขั้นตอนยังไงบ้าง' switches route and sends 4-bubble Exness partner migration steps directly"}
  - {role: coo, date: "2026-12-19", what: "CEO ruling 2026-12-19 01:26 TH: switch all automated chat, comment, and 20-min Active Standby responders to 24/7 Always-On operation (no overnight pause), keeping 2-speed anti-ban pacing on cold outbound Offense DMs (Day 07:00-23:59 <=3-4/hr, Night 00:00-06:59 <=1-2/hr with 120-300s jitter, <=20/24h)"}
  - {role: coo, date: "2026-12-19", what: "CEO ruling 2026-12-19 02:34 TH: 75-90s typing-settle quiet debounce before answering multi-bubble bursts + max 1 holding ack per open verification/escalation (stay read-silent on customer follow-up lines until the real verified answer is ready; never send repeated 'ได้รับ... เดี๋ยวตรวจสอบให้' bot-like bubbles)"}
aka: []
---

# MoonieX LuNar 1-on-1 Chat Closing Standard (3–5 Turn Friend-First + Minimal + Video + Standalone Code Bubble)

Defines what a high-converting, human 1-on-1 rebate/partner DM conversation looks like across MoonieX TikTok channels (`@black_liquidity`, `@mypasakon`) and LINE inboxes, based on the CEO's rulings on 2026-12-18 (`00:24–01:18 TH`).

Use this standard whenever drafting, reviewing, or automating 1-on-1 DM onboarding for XM or Exness rebates. Do **not** use it for `@mooniex` back-pay calculations or missing-rebate investigations (those belong to `CARE_Rules_MoonieX`), and do **not** use it for public comments or group broadcasts (`CMO_Standard_GobAndG_LineVoice`, `ALL_Rules_HumanVoice`).

## The spec

0. **Phase 0 — Proactive Keyword Offense DM First + Outcome-Aware Comment Reply (CEO 2026-12-18 `02:49 & 20:39 TH`)**
   - **HARD — Strict Opt-In Interest Gate (`ทำเฉพาะเมื่อเขาสนใจเท่านั้น ห้ามรบกวน หรือทำผิดกฎ platform`).** Trigger proactive outbound DM (`ฝ่ายรุก`) **ONLY** when a top-level comment or sub-comment matches an explicit campaign/interest keyword or near-miss typo (fuzzy edit-distance match, e.g. `คืนสเปรด`, `คืนสเปรต`, `คืนสเปด`, `คืนเสปรด`, `รีเบต`, `รีเบท`, `เช็กเหรียญ`). **Never** send unsolicited cold DMs to general commenters, critics, trolls, or viewer-to-viewer sub-comment debates.
     **Why hard:** platform compliance & brand reputation — unsolicited cold DMs to non-interested viewers trigger spam reports and DM restrictions.
   - **Offense-First Execution Order for New Keyword Comments (`รุกทัก DM ไปก่อนเลย -> ตอบกลับคอมเมนต์ตามผลลัพธ์จริง`):**
     1. **Step 1 — Attempt 1-Bubble Proactive Friend-First DM (`LuNar Phase 1`):**
        - Check `DMLedger` AND the live TikTok DM thread first: if **any** message already exists in either direction (`1 first DM per user, ever`), skip the cold DM.
        - Send **1 short, natural, varied Turn-1 bubble** acknowledging their comment interest and asking Turn 1 (`0 Follow`, zero links/domains, zero `%`, zero code dump; e.g. `"สวัสดีครับ เห็นคอมเมนต์สนใจเรื่องคืนค่าสเปรด ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"` with rotated phrasing so no two outbound DMs look copy-pasted).
     2. **Step 2A — When Outbound DM Succeeds (`DM DELIVERED`):**
        - Reply to their public comment once with a short, natural rotated confirmation (`ALL_Rules_HumanVoice` Rule 7: zero links, codes, broker names, or `%`):
          - `"แอดมินติดต่อไปแล้วนะครับ"` / `"แอดมินติดต่อไปนะครับ"` / `"ส่งข้อความไปหาแล้วครับ"` / `"ทักแชทไปหาแล้วนะครับ"`
     3. **Step 2B — When Outbound DM Cannot Be Sent (`DM PRIVACY BLOCKED / CANNOT MESSAGE`):**
        - Never follow the user to bypass privacy (`0 Follow`). Instead, reply to their public comment once letting them know we could not message them and inviting them to DM us:
          - `"แอดมินส่งข้อความไม่ได้ รบกวนทักกลับมาด้วยนะครับ"` / `"ทักกลับมาด้วยนะครับ แอดมินส่งข้อความหาไม่ได้ครับ"` / `"รบกวนทัก inbox นะครับ แอดมินส่งข้อความไปไม่ได้ครับ"` / `"ทักหาผมส่วนตัวได้เลยนะครับ แอดมินทักไปไม่ได้ครับ"`
   - **Backfill Rule for Already-Answered Keyword Comments (`สำหรับคอมเมนต์ที่ตอบไปแล้วตอนนี้ ไม่ต้องตอบซ้ำ แต่ทำส่วนที่เป็นรุกก็พอ`):**
     - **HARD — Never reply a second time to any comment already answered publicly (`kind='reply', status='sent'`).** For existing keyword commenters who were previously told `"ทักมาได้เลยนะครับ"` and have not messaged us yet, run **proactive DM (`ฝ่ายรุก`) ONLY** (if a backfilled user's DM is closed by privacy, record `dm_privacy_blocked` in `DMLedger` and stop without re-commenting).
       **Why hard:** double-replying under the same public comment looks broken/bot-like and spams the comment section.
   - **Cold-DM 24/7 2-Speed Anti-Spam Pacing & Circuit Breaker (`เดินระบบ 24 ชั่วโมง + ระวังเรื่องแสปมให้ดี` — CEO `2026-12-19 01:26 TH`):**
     - Run `offense` **24/7 without overnight shutdown**, using **2-speed human anti-ban pacing** strictly lower than inbound `defense`: **Day (`07:00–23:59 TH`)** max **`3–4` cold DMs/hour** (`90–240 s` jitter), **Night (`00:00–06:59 TH`)** max **`1–2` cold DMs/hour** (`120–300 s` jitter so TikTok anti-bot never flags unnatural midnight cold-DM bursts), max **`20` cold DMs per rolling 24h**, `0.85` near-duplicate text guard (`Google Gemini API` primary -> `OpenRouter` fallback / rotated human variants), and an **immediate `24h` circuit-breaker pause + COO alert** on any TikTok rate-limit toast, red `(!)` delivery block, or verification challenge.
   - **General Top-Level vs Sub-Comments:** Answer non-keyword top-level comments normally in human channel voice (zero cold DM); **HARD — never reply to general user-to-user conversations inside sub-comments (`ส่วนการพูดคุยทั่วไปของ User เราจะไม่ยุ่ง`).**
     **Why hard:** community naturalness & cost — jumping into viewer-to-viewer debates inside sub-threads feels intrusive and wastes model credits.

1. **Phase 1 — Be a Friend First: 3–5 Short Q&A Turns Before Any Step or Code (Even Across Multiple Days)**
   - Never dump instructions, partner codes, or links on Turn 1 when qualification facts are missing.
   - Ask **one short, natural question per turn** and wait for the trader's reply (even if each turn takes hours or days):
     - **Turn 1 (Broker):** `"สวัสดีครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ"` *(skip if the trader already named `XM` or `Exness`)*
     - **Turn 2 (Rebate History):** `"เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ"` *(skip if already stated)*
     - **Turn 3 (Warm Reassurance + Existing Account Check):** `"ได้ครับ เดี๋ยวผมช่วยดูให้ครับ ตอนนี้มีบัญชี XM อยู่แล้ว หรือยังไม่มีบัญชีครับ"` *(or `Exness`)*
     - **Turn 3B (Exness Existing Account Route Choice & Partner-Change Impact Objection — CEO `Q-20261218-0739-b42a`):**
       - Ask route preference first: `"ของ Exness ทำรับรีเบตได้ 2 แบบครับ สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"`
       - **If the trader asks *"ย้าย Partner มีผลอะไรไหม"* / *"ย้ายพาร์ทเนอมีผลไรมั้ยครับ"* (fear of hurting existing funds, open orders, or spread):** Never treat a question containing `"ย้ายพาร์ทเนอร์"` as a route choice. Reassure their portfolio safety first, then contrast the value against an inactive old partner and state our daily support hours across **2 short bubbles**:
         - **Bubble 1 (Zero Portfolio Impact):** `"ไม่มีผลกระทบกับเงินในพอร์ต ออเดอร์ที่ถืออยู่ หรือค่าสเปรดเลยครับ เงื่อนไขบัญชีเดิมทุกอย่างครับ"`
         - **Bubble 2 (Value Contrast vs Old Partner + 24/7 Support):** `"ปกติแล้วพาร์ทเนอร์ท่านเก่าได้ให้รีเบตคืนบ้างไหมครับ ถ้าไม่ได้ให้คืนเลย การย้ายมาให้ทีมเราดูแล เราช่วยดูแลส่วนเงินคืนตรงนี้ให้ได้ และติดปัญหาอะไรทักสอบถามทีมงานได้ตลอด 24 ชั่วโมงเลยครับ"`
       - **If the trader explicitly asks *how* to change Partner (*"ถ้าเปลี่ยนพาร์ทเนอร์จะมีขั้นตอนยังไงบ้างครับ"* / *"ย้ายพาร์ทเนอร์ทำยังไงครับ"*, even after previously choosing `new_account`):** Switch route to `change_partner` and deliver the 4-bubble Exness Partner Migration steps + standalone `1076642734510546315` directly without escalating.
       - **If a trader asks *"เลขกระเป๋าเอาจากที่ไหนครับ"* / *"ขอเลขกระเป๋าพาร์ทเนอร์หน่อย"* without naming a broker yet (CEO `Q-20261218-1614-6191`):** Exness's partner-change form prompts for the Partner's Wallet Number (`เลขกระเป๋าของพาร์ทเนอร์` = `1076642734510546315`). Confirm in **1 short friendly bubble** first:
         - `"สวัสดีครับ หมายถึงโบรกเกอร์ Exness ใช่ไหมครับ จะเอาเลขกระเป๋าไปกรอกสมัครพาร์ทเนอร์เพื่อขอรับรีเบตคืนใช่ไหมครับ"`
         *(Once confirmed `"ใช่ครับ"`, deliver the Exness Partner Migration steps + standalone `1076642734510546315` bubble.)*
   - If a trader volunteers all three facts in their opening message (e.g. `"มีพอร์ต XM อยู่แล้ว ไม่เคยได้รีเบตเลย ขอวิธีทำครับ"`), proceed straight to Phase 2 without re-asking what they already answered.

2. **Phase 2 — Minimal Action Delivery: Tutorial Video + 1-Step-per-Bubble Minimal Text + Standalone Copyable Code / Buffer Link**
   - Once qualification is complete, never send a multi-paragraph wall of text. Split the delivery into **separate sequential bubbles** (`1 step = 1 bubble`; never rely on `Shift+Enter` inside TikTok Web DraftJS, which submits line 1 early and drops line 2):
     - **XM Flow (`@black_liquidity` = `898DY`, `@mypasakon` = `QPHQ7`):**
       - **Bubble 1 — Pinned/Favorited Tutorial Video Clip (or Pinned Clip Title on Web DM):** Share the matching step-by-step tutorial clip from the channel's own Favorited/Pinned posts (e.g. `@black_liquidity` XM existing-account guide `7720336115638652181`, or MyWallet-to-MT5 transfer guide `7720301193716616468`; on non-mutual Web DM where `https://` is blocked, point to the pinned clip title `"เปิดพอร์ตเพิ่ม รับเงินคืนรีเบต"`).
       - **Bubble 2 — Minimal 1-Line Instruction:** `"ทำตามคลิปนี้ได้เลยครับ ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ"`
       - **Bubble 3 — 100% Standalone Copyable Partner Code Bubble:** Send **ONLY** the raw partner code (`898DY` or `QPHQ7`) with **zero surrounding words, punctuation, or spaces** so the trader can long-press Copy on mobile and paste directly into XM's `"รหัสพันธมิตร"` field.
     - **Exness Flow & Force-Majeure Buffer (`กันชน` — CEO `Q-20261218-0739-9f95` + Measured TikTok Server-Block `14:52 TH`):**
       - **Bubble 1 (Warm Opener):** `"ได้เลยครับ ยินดีครับ สามารถทำตามขั้นตอนนี้ได้เลยนะครับ"`
       - **Bubble 2 (Step 1):** One clear sentence for Step 1 (`"1. กดลิงก์หน้าโปรไฟล์ช่อง เลือก Exness แล้วใช้อีเมลใหม่สมัครได้เลยครับ (ใช้ชื่อ เบอร์ และบัตรเดิมได้ พอร์ตเก่าไม่ต้องปิดครับ)"` for new-email, or `"1. เข้าหน้าสมาชิก Exness กดแชทซัพพอร์ต พิมพ์คำว่า เปลี่ยน Partner แล้วเลือกเหตุผล รีเบท ครับ"` for partner migration).
       - **Bubble 3 (Step 2):** `"2. เปิดพอร์ตจริง MT5 Standard เสร็จแล้วส่งเลข MT5 มาให้ผมเช็กสิทธิ์ในแชทนี้ได้เลยครับ"` (or for migration: `"2. ช่องพาร์ทเนอร์ใหม่คัดลอกเลขด้านล่างไปวาง พออนุมัติใน 1 ถึง 3 วัน กดเปิดพอร์ต MT5 เพิ่มแล้วส่งเลขมาให้ผมเช็กครับ"` followed by Bubble 4 standalone numeric Exness Partner ID `1076642734510546315`).
       - **Force-Majeure Link Buffer (`กันชน`) & LINE OA Clickable TikTok Clip Rule (CEO `2026-12-18 16:42 TH`):** TikTok DM's backend blocks **even `https://`-stripped `.com/...` strings** server-side with a red `(!)` Community Guidelines violation (`14:52 TH` proof). Therefore, inside **TikTok DM**, never send any `.com/.net/.ee/.me` domain string: when the Bio landing page is temporarily unreachable or the trader needs the direct clickable Exness link, hand off via the channel's isolated LINE OA ID (`@484hmkqs` for `@black_liquidity`) in a **standalone copyable bubble** so they receive the full clickable link safely on LINE; reserve raw copyable URLs solely for channels that permit text domains (LINE / Telegram). **On LINE OA (`@484hmkqs` and `@mooniex`), clickable `https://www.tiktok.com/...` links work natively — always include the matching TikTok tutorial video URL alongside signup/onboarding steps whenever a tutorial clip exists (`ถ้ามีลิงก์ TikTok สามารถส่งได้นะ ให้เขาทำตามคลิปจะง่ายกว่ากันมากๆ`).**

3. **Phase 3 — Post-Setup Verification, Payout Guide & Pre-Partner Past-Trades Question**
   - When the trader sends back their 6–10 digit `MT5` / `MT4` ID, acknowledge warmly (`"ได้รับเลขบัญชี MT5 <id> แล้วครับ เดี๋ยวแอดมินตรวจสอบการผูกพาร์ทเนอร์แล้วแจ้งผลกลับในแชทนี้ครับ"`) and queue partner verification.
   - **If the trader asks whether past orders traded *before* binding/migrating Partner get retroactive rebate (*"แล้วไม้เก่าได้มั้ยครับ ก่อนหน้านี้"* / *"ย้อนหลังไม้เก่าได้ไหม"* — CEO `Q-20261218-0811-b562`):** Explain clearly in 1 friendly line that orders placed before linking Partner are not retroactively counted by the broker, and nudge them to submit the Partner migration right away so every new trade on the new `MT5` account earns rebate:
     - `"ไม้เก่าก่อนผูกพาร์ทเนอร์จะไม่ได้ย้อนหลังครับ รีบส่งเรื่องย้ายไว้ก่อนได้เลย พอพอร์ตใหม่เปิดเทรดก็ได้คืนทุกไม้เลยครับ"`
   - When asked how/when XM rebate arrives or transfers into `MT5`, pair the 1-line explanation with the MyWallet transfer clip (`https://www.tiktok.com/@black_liquidity/video/7720301193716616468` on `@black_liquidity`).

4. **Phase 4 — 24h & 48h Auto Follow-Up (Max 2 Attempts, Instant Reset on Customer Reply — CEO 2026-12-18 `01:55 TH`)**
   - When an active lead conversation (`Phase 1` qualifying or `Phase 2` awaiting `MT5` ID) ends on an outbound message from us and the trader goes silent:
     - **Follow-Up #1 (`+24 h`, `followup_count: 0 -> 1`):** Send **1 short, friendly 1-line check-in** matching the current stage (e.g. `"สะดวกเทรดโบรกไหน หรือมีพอร์ตอยู่แล้วแจ้งผมทิ้งไว้ได้เลยนะครับ เดี๋ยวช่วยเช็กสิทธิ์ให้ครับ"` or `"ลองทำตามขั้นตอนติดตรงไหนไหมครับ เปิดพอร์ตเสร็จส่งเลข MT5 ทิ้งไว้ให้ผมเช็กได้เลยนะครับ"`).
     - **Follow-Up #2 (`+48 h` target — fire at `+47 h` on TikTok DM so it lands before TikTok's 48-hour reply window closes, `followup_count: 1 -> 2`):** Send **1 polite final 1-line check-in** (`"ถ้าช่วงนี้ยังไม่สะดวกไม่เป็นไรเลยนะครับ ไว้พร้อมเมื่อไหร่ทักมาแจ้งเลข MT5 ให้ผมเช็กได้ตลอดครับ"`).
     - **Hard Stop at 2 (`followup_count >= 2`):** **HARD — Never send a 3rd follow-up if the trader still has not replied (`ครบ 2 ครั้งเขาไม่ตอบ ไม่ต้องทักซ้ำ`).**
       **Why hard:** anti-spam & account safety — pestering silent leads beyond 2 follow-ups triggers user blocks/reports and wastes DM quota.
     - **Instant Suppression & Reset on Reply:** **HARD — Re-read the live thread right before every follow-up; if the trader has sent ANY reply (`direction == 'in'`), do NOT trigger the follow-up and immediately reset `followup_count = 0`.**
       **Why hard:** customer trust — firing a canned `"ยังสนใจอยู่ไหมครับ"` follow-up after the customer already answered breaks human trust immediately.

5. **Platform, Quota & Brand-Isolation Rules**
   - **HARD — Zero Follow (`0 Follow`) when messaging or sharing tutorial videos on TikTok (CEO 2026-12-18).** Never follow customers to unlock DM features; discover clip IDs via authenticated `/tiktokstudio/content` and send within the active customer-initiated DM thread. *(Measured fact on TikTok Web DM `?scene=business`: typing a `https://...` URL into DraftJS for a non-mutual follower leaves the Send button disabled and keeps the URL inside the editor — always clear the composer on failed send so later text bubbles do not concatenate onto an unsent URL, and reference the pinned clip title on profile whenever native post-share is unavailable.)*
     **Why hard:** irreversible account footprint & rate-limit safety — mass-following customers ruins the channel's curated `Following` count and triggers TikTok follow/spam blocks.
   - **HARD — Respect TikTok DM's pre-reply 3-message / 48-hour quota.** Before a customer replies (or after 48 hours of silence), TikTok allows at most 3 outbound bubbles; keep Phase 1 to **1 single bubble** so quota is never exhausted before the customer answers.
     **Why hard:** platform hard cap — burning all 3 bubbles locks the thread permanently until the user replies.
   - **HARD — Strict brand & persona isolation per channel (`CXO_Knowledge_ChannelPartnerLinks`, CEO 2026-12-18 `00:43 TH`).**
     - `@black_liquidity` speaks strictly as the mysterious insider admin of Black Liquidity (`ผม` / `แอดมิน`), uses `CodeXM = 898DY`, and **never** mentions Golf Pasakon, `MYPASAKON`, or `@mooniex`.
     - `@mypasakon` uses `CodeXM = QPHQ7` and routes community/support into `MoonieX` (`@mooniex` / `MoonieX VIP`).
     **Why hard:** irreversible brand & attribution boundary — cross-mentioning exposes the anonymous channel persona and permanently misroutes IB campaign attribution.
   - **HARD — Never state rebate percentages (`%`) or send ANY `.com` / `.net` / `.ee` / `.me` URL string (even stripped of `https://`) inside TikTok DM (`CXO_Knowledge_ChannelPartnerLinks` §3, live proof `2026-12-18 14:52 TH`).** Default to the channel's Bio Link (`mooniex.com/c/...`) + plain `CodeXM` (`898DY` / `QPHQ7`) or numeric Exness Partner ID (`1076642734510546315`) + internal TikTok tutorial video clip; when Bio link is unreachable or a direct clickable link is requested (`Q-20261218-0739-9f95`), use the channel's isolated LINE OA ID (`@484hmkqs`) in a standalone copyable bubble inside TikTok DM and deliver the full URL on LINE.
     **Why hard:** compliance & anti-ban — TikTok blocks `https://` client-side AND rejects `https://`-stripped `.com/...` domains server-side with a red `(!)` Community Guidelines violation, risking DM restriction/ban, while quoting `%` breaks org compliance rules.

6. **Auto-Chat Engine, 2-Gear `20-Min Holdtime` Standby & Zero-Guessing `LuNar -> COO -> CEO /run` Escalation Loop (CEO `2026-12-18 14:28 & 16:42 TH`)**
   - **HARD — Every automated responder (`@mooniex` LINE OA, `@484hmkqs` `BLACK LIQUIDITY` LINE OA, TikTok DM, comments, and OpenChat `@Gob.`/`@G.` tags) MUST run 100% on `Google Gemini API` (`GEMINI_API_KEY`) primary with `OpenRouter API` fallback — NEVER through a live COO session (`ไม่ผ่าน Session COO`).**
     **Why hard:** cost & reliability — normal auto-chat must run 24/7 on API credits without burning or blocking C-level interactive sessions; **`BLACK LIQUIDITY` LINE OA (`@484hmkqs`) shares the exact same inbound Webhook + 2-Gear `20-min Holdtime (Active Standby)` Winbox engine as `@mooniex` 100%, differing only in channel brand/links (`898DY`, `campaign=45776`, `mooniex.com/c/@blackliquidity`).**
   - **24/7 Always-On 2-Gear Cadence + `20-Min Holdtime (Active Standby)` + `75–90 s` Typing-Settle Debounce & Single-Holding-Ack Silence (CEO `2026-12-19 01:26 & 02:34 TH`):** `[SUPERSEDED 2026-12-19: old 08:00–22:00 TH overnight pause removed]` All automated responders (`@mooniex` LINE OA, `@484hmkqs` `BLACK LIQUIDITY` LINE OA, TikTok DM `defense` + `followup`, TikTok comments, and OpenChat `@Gob.`/`@G.`/`@BL Insider` tags) run **24 hours a day, 7 days a week (`00:00–23:59 TH`) without overnight shutdown**. Routine patrol runs every `30–60 min` around the clock with Instant Ack on quiet threads; every outbound reply sets `standby_until = now + 20 min` (`Holdtime`). **Wait `75–90 s` of quiet time after the customer's latest message before replying so multi-bubble bursts finish landing first, and send at most ONE holding acknowledgment per open check/escalation — if a customer adds trailing lines while an escalation is pending, stay read-silent (`skip` outbound, append to escalation) until returning once with the real answer (`อย่าตอบข้อความซ้ำเดิม อ่านแล้วไม่ตอบยังง่ายกว่า รอให้เขาพิมพ์จบทั้งหมดแล้วกลับมาตอบดูดีกว่าเยอะ`).**
   - **HARD — Never guess or invent an answer, never loop-repeat the previous prompt, and never let a keyword inside a customer's question trigger a blind step dump when the question is not explicitly taught in this skill (`ไม่อยากให้เดาคำตอบเอง ถ้าไม่มีข้อมูลที่เคยสอนไว้ ทักมาถามที่ Run Box ได้ตลอดเลย`).**
     **Why hard:** customer trust & institutional learning — guessing on real trader objections loses high-intent leads and bypasses the CEO's domain reasoning that turns one answer into a permanent skill rule.
   - **Mandatory Escalation Flow (`LuNar -> COO -> CEO /run -> SKILL.md`):**
     1. **LuNar Holds & Captures:** When `LuNar` (`tools/bl_dm`) encounters an untaught customer question, it holds the thread (`stage = escalate_coo_unknown_question`), captures a clean cropped PNG screenshot of the right-hand chat pane so every sentence of the conversation is legible, and sends 1 deduplicated mailbox alert to **COO**.
     2. **COO Evaluates & Raises Card:** **COO** reviews the full chat screenshot, drafts 2–3 candidate reply options + COO's recommendation + confidence percentage (`ความมั่นใจกี่ %`), and raises a **Question Card on `terminal.mooniex.com/run`** (`tools/ask_run.py ask --project "SomPong" --lane "coo" --media <cropped_chat.png> ...`) attaching the screenshot.
     3. **Deliver & Codify:** As soon as the CEO answers with the approved reply and reasoning, **COO** sends the reply to the customer AND records the new pattern + reasoning into `COO_Standard_LunarChatClosing/SKILL.md` (and `tools/bl_dm/lunar.py`) in the same turn.

## The check

Run a 60-second read-through check before shipping any DM prompt, template, or live batch:
1. If running the channel DM bot, verify its LuNar unit test suite passes cleanly.
2. Does Phase 1 ask **at most 1 question in 1 bubble** when broker, rebate history, or existing-account status is unknown?
3. In Phase 2 (XM), is the `CodeXM` (`898DY` or `QPHQ7`) in its **own standalone bubble with zero other characters**?
4. Is the matching channel tutorial video included as Bubble 1 without following the user (`Following` count unchanged)?
5. Zero `%`, zero raw `pipaffiliates.com` / `exnessonelink.com` links in TikTok DM, and zero `MoonieX` / Golf leakage on `@black_liquidity`.

## Good vs bad

**Bad (Turn-1 wall of text + embedded uncopyable code + no video):**
> Bubble 1: `ไม่ต้องสมัครใหม่หรือใช้อีเมลใหม่ครับ แค่ล็อกอิน XM เดิม กดเปิดบัญชีจริงเพิ่ม เลือก MT5 Standard ช่องรหัสพันธมิตรกรอก 898DY เปิดเสร็จส่งเลข MT5 ID มาให้แอดมินตรวจครับ รีเบตจะเข้าบัญชีใหม่นี้ครับ`
*(Fails: dense multi-clause bubble, no tutorial video, and the user cannot tap-copy `898DY` without copying the whole Thai paragraph.)*

**Good (3–5 Turn Friend-First → Minimal 3-Bubble Closing on `@black_liquidity`):**
- *Customer:* `สนใจรับเงินคืนสเปรดครับ`
- *Admin (Turn 1):* `สวัสดีครับ ตอนนี้เทรดใช้โบรกไหนอยู่ครับ XM หรือ Exness ครับ`
- *Customer:* `XM ครับ`
- *Admin (Turn 2):* `เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ`
- *Customer:* `ยังครับไม่เคยขอ`
- *Admin (Turn 3):* `ได้ครับ เดี๋ยวผมช่วยดูให้ครับ ตอนนี้มีบัญชี XM อยู่แล้ว หรือยังไม่มีบัญชีครับ`
- *Customer:* `มีอยู่แล้วครับ`
- *Admin (Turn 4 — 3 separate bubbles):*
  - **Bubble 1 (Tutorial Clip):** `https://www.tiktok.com/@black_liquidity/video/7720336115638652181`
  - **Bubble 2 (Minimal Step):** `ทำตามคลิปนี้ได้เลยครับ ช่องรหัสพันธมิตรคัดลอกรหัสด้านล่างไปวาง เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ`
  - **Bubble 3 (Standalone Code):** `898DY`

## Field notes

- 2026-12-18 [WRONG] Live send on `@ai_home33` (`01:04 TH`) sent 2 dense text bubbles without the favorited tutorial video clip and embedded `898DY` inside a Thai sentence (plus TikTok DraftJS `Shift+Enter` submitted line 1 early and dropped line 2) · evidence: CEO screenshots `01:08–01:09 TH`, commits `335df560` & `833143c6` → Spec §1, §2, §5 · status: promoted
- 2026-12-18 [WRONG] Typing a `https://www.tiktok.com/@black_liquidity/video/...` URL into TikTok Web DM DraftJS for a non-mutual follower (`@ai_home33`, `0 Follow`) left `dm-new-send-btn` inert and kept the URL in the editor so subsequent bubbles concatenated onto it · evidence: live run `task-2854` (`2026-12-18 01:44 TH`) → Spec §5 · status: promoted
- 2026-12-18 [MISSING] Added 24h + 48h (`+47h` pre-window lock) max-2 follow-up cadence with hard stop at 2 and instant suppression + `followup_count = 0` reset whenever the customer replies · evidence: CEO ruling `2026-12-18 01:55 TH` → Spec §4 · status: promoted
- 2026-12-18 [MISSING] Viewer typed typo keyword `คืนสเปรต` inside another commenter's sub-thread (`tanakilt` thread) and went unanswered for 2 days because only top-level comments were walked; added sub-comment keyword + fuzzy-typo replier while strictly ignoring general user-to-user sub-comments · evidence: CEO screenshot `2026-12-18 02:49 TH` → Spec §0 · status: promoted
- 2026-12-18 [MISSING] Live Exness regular trader `@mmhawat` asked `"ย้ายพาร์ทเนอมีผลไรมั้ยครับ"` (untaught objection); escalated via `LuNar -> COO -> CEO /run` with cropped chat screenshot (`Q-20261218-0739-b42a`, COO confidence `65%`) and codified the 2-bubble reassurance + old-partner value-contrast + `08:00 ถึง 22:00 น.` support hours rule + zero-guessing escalation protocol · evidence: CEO ruling `Q-20261218-0739-b42a` (`2026-12-18 14:42 TH`) → Spec §1 Turn 3B, §6 · status: promoted
- 2026-12-18 [WRONG] Live Exness lead `@namjatakolo` replied `"เปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"` within seconds of Turn 3B (clearing TikTok's unread dot) while `mooniex.com/c/@black_liquidity` returned Vercel `HTTP 402`; sending `one.exnessonelink.com/a/111155019/?campaign=45776` (stripped of `https://`) passed DraftJS client-side but was immediately blocked server-side by TikTok with red `(!)` `"This message may be in violation of our Community Guidelines"` · evidence: `Q-20261218-0739-9f95` & `namjatakolo_sent_proof.png` (`2026-12-18 14:52 TH`) → Spec §2, §5 (zero-domain TikTok DM rule: `1076642734510546315` / `@484hmkqs` standalone buffer) · status: promoted
- 2026-12-18 [MISSING] Live Exness lead `@mmhawat` (previously self-trading with no Partner) received migration steps + `1076642734510546315` and asked `"แล้วไม้เก่าได้มั้ยครับ / ก่อนหน้านี้"`; escalated via `LuNar -> COO -> CEO /run` (`Q-20261218-0811-b562`, COO confidence `85%`) and codified the no-retroactive-pre-partner rule + early-migration nudge · evidence: CEO ruling `Q-20261218-0811-b562` (`2026-12-18 15:21 TH`) → Spec §3 · status: promoted
- 2026-12-18 [MISSING] Codified CEO architecture mandate (`16:42 TH`): clone `@mooniex` LINE OA Webhook + 2-Gear `20-min Holdtime` Active Standby 100% onto `BLACK LIQUIDITY` LINE OA (`@484hmkqs`, differing only in links), attach clickable TikTok tutorial video URLs when onboarding on LINE OA, and run all automated chat/tag loops strictly on `Google Gemini API` primary -> `OpenRouter` fallback (waking COO only on untaught questions) · evidence: CEO rulings `2026-12-18 16:42:29 & 16:42:52 TH` → Spec §2, §6 · status: promoted
- 2026-12-18 [MISSING] Live funnel audit on `@black_liquidity` (`state/bl-comment-reply/ledger.sqlite3` vs `Work/bl-dm/state/`) showed **32 unique keyword commenters** received `"ทัก inbox มาได้เลยครับ"` comment replies (`0` `kind='dm'` rows emitted in `--live`) and **0/32 (100% drop-off)** initiated a DM themselves; codified CEO `20:39 TH` Offense-First Keyword DM + Outcome-Aware Comment Reply (`"แอดมินติดต่อไปแล้วนะครับ"` vs `"แอดมินส่งข้อความไม่ได้ รบกวนทักกลับมาด้วยนะครับ"`) + offense-only anti-spam backfill on already-answered keyword comments · evidence: CEO ruling `2026-12-18 20:39 TH`, ledger audit `32/32` uncontacted leads → Spec §0 · status: promoted
- 2026-12-18 [MISSING] Live Message Request `@nang10551` (`Boss NanX`) asked `"เลขกระเป๋าเอาจากที่ไหนครับ"` with no prior context (`Q-20261218-1614-6191`), and `@namjatakolo` asked `"ถ้าเปลี่ยนพาร์ทเนอร์จะมีขั้นตอนยังไงบ้างครับ"` after initially choosing `new_account`; codified CEO's Exness Partner-wallet confirmation prompt (`"หมายถึงโบรกเกอร์ Exness ใช่ไหมครับ จะเอาเลขกระเป๋าไปกรอกสมัครพาร์ทเนอร์เพื่อขอรับรีเบตคืนใช่ไหมครับ"`) and explicit `change_partner` route-switch delivery · evidence: CEO ruling `Q-20261218-1614-6191` (`2026-12-18 23:16 TH`) → Spec §1 Turn 3B · status: promoted
- 2026-12-19 [SUPERSEDED] Removed `08:00–22:00 TH` / `07:00–23:45 TH` overnight shutdown across all auto-chat, comment, and `20-min Active Standby` loops per CEO ruling (`"อยากให้เดินระบบตลอดทั้งคืนไม่มีหยุดพัก เพราะเราเป็น AI เราทำงาน 24 ชั่วโมงอยู่แล้ว ปรับกฎการทำงานใหม่ได้เลย"`), moving all inbound defense & comment delta timers to **24/7 Always-On** and cold outbound Offense DM to **2-speed 24/7 anti-ban pacing** (Day `<=3–4/hr`, Night `00:00–06:59 <=1–2/hr` with `120–300 s` jitter) · evidence: CEO ruling `2026-12-19 01:26 TH` → Spec §0, §1 Turn 3B, §6 · status: promoted
