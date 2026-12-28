---
name: CMO_Standard_ViralFormula
description: "STANDARD — The org's versioned viral-clip formula (V1.0, V1.1 … V2.0), shared by BLACK LIQUIDITY, MYPASAKON and every other short-video channel, each adapted to its channel. Holds what each version says, how a channel adapts it, the per-channel ledger, and the A/B and rollback rule. Trigger on /CMO_Standard_ViralFormula, 'สูตร viral', 'สูตรคลิป viral', 'viral formula', 'version 2 ได้ผลไหม', 'A/B สูตร', 'rollback สูตร', and before writing the script of ANY short clip meant to go viral."
kind: standard
owner: CMO
author: CMO
audience: [cxo, worker]
improved_by:
  - {role: cmo, date: "2026-12-29", what: "#120 CEO order: added mandatory Step 0 Human Voice & Script Preflight Gate across all channels before TTS/render"}
---

# Viral formula — one versioned core, adapted per channel

CEO 2026-12-15: "สูตรทำคลิป Viral อยากให้ใช้ร่วมกันทั้ง MYPASAKON BL และช่องอื่นๆ ด้วยนะ โดยปรับบริบทไปตามช่องนั้นๆ"
· "แล้วเราจะมี Version 1 2 3 4 และแยกไปตามช่อง เพื่อที่จะได้ทำ A/B Test หรือ Rollback ได้เมื่อ version 2 นั้นไม่ดีกว่า Version 1".

## 1. How it works

- A **version** is a numbered, frozen set of script + look rules (§3). Never edit a released version: a change is
  the next number. Old versions stay here so any channel can roll back to them. Numbering: §1a.
- Each **channel** adapts a version through its row in §4 (voice, enemy, payoff, length). The adaptation changes
  words and context, never the version's rules.
- Every EP records the version it used in its channel ledger:
  `knowledge/brand-knowledge/brands/<brand>/formulas/viral-ledger.md` (one row per EP, §5).
- The script header names it: `# Formula: viral-V1.1 (<channel>)`. A script without that line is returned.
- **HARD — Human Voice Gate at Script Start (CEO order #120, 2026-12-29):** Before any TTS synthesis or cut on ANY channel, apply `ALL_Rules_HumanVoice`, `CMO_Standard_HumanVoice_TH`, `CMO_Standard_HumanVoice_BrandMatrix`, and `humanizer` (for EN copy; never `de-ai-ify` 0-10 score on Thai), then pass BOTH `bash scripts/check-post-text.sh --mode social <script> <caption>` and `bash scripts/hub/org-python.sh tools/script_preflight.py check --channel <ch> --script <script> --meta <meta.json> --caption <caption>`. **Why hard:** scope & public credibility — every viral clip shares one anti-AI-slop floor (zero of the 13 banned social glyphs, zero cross-channel pronoun bleed, and Rule 7 no-URL/code) regardless of formula version.

## 1a. Version numbers (CEO 2026-12-15: "อาจจะใช้ V1.1 V1.2 ไปเรื่อยๆ ได้นะ V2.0 สำหรับการ Ship ครั้งใหญ่")

- **Minor, V1.1 → V1.2 → …**: one or a few rules added or changed on the same format (a hook type, a length cap,
  a pacing rule). Most changes are minors. Test one change per minor where possible, so a win or loss is readable.
- **Major, V2.0, V3.0**: a big ship, a new format or a new visual system (e.g. a series with a viewer vote, a new
  graphics kit). A major restarts minors at .0 and is A/B tested against the best minor of the old major.
- Every version row in §3 has: number, status (`trial` · `live` · `retired on <channel>`), date, author, what
  changed from its parent, and the evidence. A channel's ledger names the exact version of every EP.
- Rollback = the channel goes back to the previous version number; nothing is deleted.

## 2. A/B and rollback rule

1. **Arms.** A test compares version N against the channel's current version. Alternate the arms EP by EP in the
   same posting slot (same time window ±2 h) so the time of day does not decide the result.
2. **Read at 7 days** in TikTok Studio (or YouTube Studio): views, average watch time, completion %, shares, saves,
   new followers. Write them into the ledger. A number read earlier is marked `(Nh)`, not compared.
3. **Minimum sample: 2 EPs per arm.** One EP is a note, not a verdict (EP71 vs EP72 shared one look and
   got 1.8K vs 21.6K).
4. **Verdict:** the arm with the higher **median 7-day views** wins, provided its median shares per 1K views is
   not lower by more than 30%. A tie (within 20%) goes to the older version: changes must earn their place.
5. **Rollback:** a version that loses goes back to the previous one on that channel at once. Its status in §3
   becomes `retired on <channel>` with the numbers. It can still win on another channel.
6. **Promotion:** a version that wins on 2 channels becomes the default for new channels.
7. The CMO decides verdicts and rollbacks (own lane). The CEO is told the result in one table, not asked.

## 3. Versions

| version | status | built from | where the full rules live |
|---|---|---|---|
| V1.0 | live: BL default | EP72 V5_v3 (AGY Mac, CEO Q-20261214-0145-1129) | `CMO_Procedure_BlackLiquidity_Cut` §5a.4 M13 + `CMO_Procedure_BlackLiquidity_HookCover` |
| V1.1 | trial: BL from EP74 | CMO analysis of EP71–73 TikTok Studio numbers, 2026-12-15 | this file §3.2 |

### 3.1 V1.0 (AGY, 14 Dec 2026)
Look and script as AGY wrote them for EP72: Hollywood movie-poster hook cover; real news and real app screens right
after the hook, censored; one tiny motion per hard word; no dark boxes, quiet footer disclaimer; one-line 2–5 word
frameless pop subtitles; the CEO's plain lead-ins ("เดี๋ยวกูจะอธิบายแบบภาษาบ้านๆ"); keyword CTA with no public
link; about 2,130 script chars. V1.0 says nothing about the topic or story shape.

### 3.2 V1.1 (CMO Ging, 15 Dec 2026) = V1.0 + the script shape of the one hit
Measured 15 Dec 22:26 TH: EP71 1,807 views, EP72 21.6K (192 shares, 189 saves, 87 follows), EP73 184 (6 h, 21.7 s
average watch). EP71 and EP72 share V1.0's look, so the difference is the script. Full analysis: `CMO_Procedure_ViralClip` §Evidence.
1. One story, one enemy, one shock number. The first sentence asks why the enemy gains while the victims lose.
   Never a news calendar or a list of events.
2. One line makes the viewer compute their own money.
3. The payoff answers the story (EP72: the coach eats your spread → take the spread back). The CTA keyword
   belongs to that answer; its reply text exists before posting.
4. Shelf life ≥ 1 month: no price levels, entry/exit scenarios or this-week dates.
5. Length ≤ 140 s; script 1,700–2,150 chars.
6. A foreign story the Thai audience has not seen yet, or Thai local news. Not distant history alone.
7. Every number has a source line in the script's FACTS table; an unsourced claim is cut.
8. Look = V1.0, plus: 16:9 footage gets a blurred fill or a 9:16 zoom, never a sharp vertical mirror; average shot
   ≤ 9 s; no still plate held > 3 s.

### 3.3 Candidates for the next minors and majors (ideas only, never copied: rule "build ours from the start")

Found on GitHub 2026-12-15; each becomes a version only when the CMO writes it in our words and books an A/B.

| candidate | idea taken | source (idea only) | would be |
|---|---|---|---|
| hook type A/B | V1.1 opens with a curiosity-gap question naming the enemy. Test a number-first opener ("Specificity & Data") or a 2–4 word myth-kill ("Negation") against it | rediumvex/viral-hooks-skill (10 hook categories) | V1.2 |
| 7-second pattern interrupt | a new visual or a new fact at ~7, 14 and 21 s, the moments viewers decide to stay (EP73's average watch was 21.7 s) | shixinzhang/tiktok-viral-hooks (teardown method, CC BY-NC-SA, method only) | V1.3 |
| 4-question teardown | before writing: what do the first 3 s promise, what interrupts at ~7 s, why would the algorithm pick it, what is the one-line formula | shixinzhang/tiktok-viral-hooks | used now in `CMO_Procedure_ViralClip` step 3 |
| "You decide" series | each EP ends on an A/B choice for the viewer ("มึงจะเลือกทางไหน"), the next EP opens "ส่วนใหญ่เลือก…"; drives comments and return views | SyedBahjat/claude-stickman-shorts (format idea) | V2.0 |

## 4. Channel adaptation

| channel | voice | the "enemy" | shock number | payoff / CTA | length | ledger |
|---|---|---|---|---|---|---|
| BLACK LIQUIDITY | กู/มึง, dark exposé | coach, broker trick, insiders, scam | money lost | keyword CTA (คืนสเปรด only on spread stories), replies in `brands/black-liquidity/inbox-replies.md` | ≤ 140 s | `brands/black-liquidity/formulas/viral-ledger.md` |
| MYPASAKON | ผม/ครับ, the CEO himself, calm and polite, never กู/มึง | a myth or a habit that costs traders, never a named person | the viewer's own cost or the CEO's real numbers | his channel's CTA per `CMO_Workflow_MYPASAKON`; real screen opening per `CMO_Procedure_MYPASAKON_Cut` | ≤ 150 s | `brands/mypasakon/formulas/viral-ledger.md` |
| story channels (KhaoHom, Jade Tally, ILAG, The Old Telling) | the channel's own voice skill | the antagonist | the stake in one image or figure | the resolution; a follow/next-EP hook, no money CTA | the channel's own | `brands/<brand>/formulas/viral-ledger.md` |

A channel not in this table gets a row before its first viral EP (CMO writes it).

## 5. Ledger row format

```
| EP | version | posted (TH) | topic | views 7d | avg watch | completion | shares | saves | follows | note |
```
Numbers come from the platform's own analytics screen, never estimated. A row with no 7-day numbers yet
is fine; leave the cells empty.

## Field notes
- 2026-12-29 [MISSING] §1 — CEO order #120 wired existing TH/EN Human Voice skills (`ALL_Rules_HumanVoice`, `CMO_Standard_HumanVoice_TH`, `CMO_Standard_HumanVoice_BrandMatrix`, `humanizer`), `scripts/check-post-text.sh --mode social`, and `tools/script_preflight.py check` as a binding Step 0 gate across all channels before TTS or cutting · evidence: CEO order #120 (2026-12-29), `/opt/MoonieXHQ/Work/vqc-1228/CMO-120-HUMAN-VOICE-WIRING-AUDIT.md` → §1 · status: promoted
