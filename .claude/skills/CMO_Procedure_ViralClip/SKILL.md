---
name: CMO_Procedure_ViralClip
description: "PROCEDURE — Make one short clip aimed at going viral, on any channel (BLACK LIQUIDITY, MYPASAKON, others): pick the topic, write the script on the current formula version, fact-check, cut, post, then read the numbers into the ledger for the A/B. Holds the CMO's EP71–73 analysis as the evidence behind the rules. Trigger on /CMO_Procedure_ViralClip, 'ทำคลิป viral', 'คลิปให้ viral', 'หาเรื่อง viral', 'viral clip', 'ทำตามสูตร viral', and before briefing a worker on any clip meant to go viral."
kind: procedure
owner: CMO
author: CMO
audience: [cxo, worker]
---

# Make a viral clip, any channel

The rules live in `CMO_Standard_ViralFormula` (versions, channel adaptation, A/B and rollback). This file is the
order of work. The channel's own cut skill does the edit (BL: `CMO_Procedure_BlackLiquidity_Cut`; MYPASAKON:
`CMO_Procedure_MYPASAKON_Cut`).

## Steps

1. **Version.** Open the channel's ledger (`brands/<brand>/formulas/viral-ledger.md`). Use the version the A/B
   schedule says is next (`CMO_Standard_ViralFormula` §2: alternate arms EP by EP). Write it in the script header.
2. **Topic.** Search the research cache first (`research/`), then the web. Pick a story that is:
   (a) trending abroad and not yet told in Thai, or Thai local news; (b) has one enemy and one shock number;
   (c) touches the viewer's own money or life; (d) still true in a month. Write the pick and the rejected
   options as one research file. Example: `research/2026-12-15-bl-viral-topic-trump-memecoin-losses.md`.
3. **Teardown before writing.** Answer four questions in the script file: what do the first 3 s promise, what
   new thing arrives at ~7 s, why would the platform push it, what is the one-line formula of this EP.
4. **Script** in the channel's voice (`CMO_Standard_ViralFormula` §4): hook question naming the enemy, evidence
   right after, the hard word explained once in plain words, the viewer computes their own money, the payoff
   answers the story, keyword CTA. Within the version's length cap. A FACTS table at the end gives every number
   a source.
5. **Keyword reply first.** The CTA keyword's reply text goes into the brand's `inbox-replies.md` before posting.
   Register the keyword and intent with COO at post time.
6. **Brief the worker** with the fixed script; the worker fact-checks first and cuts any unsourced line, then
   cuts on the channel's cut skill. Spend is capped on one card.
7. **Gate 2**: the CEO reviews the MP4 on a card. Then TikTok API Draft only.
8. **Read the numbers at 7 days** from the platform's analytics screen (or the CEO's screenshot) into the ledger.
   After 2 EPs per arm, give the verdict per `CMO_Standard_ViralFormula` §2: keep, roll back, or promote.
9. **Report** to the CEO as one table: EP, version, views, average watch, shares; then the verdict.

## Evidence: the analysis behind V1.1 (CMO Ging, 15 Dec 2026)

TikTok Studio, 15 Dec 22:26 TH, @black_liquidity:

| EP | topic | length | views | avg watch | completion | shares | saves | follows |
|---|---|---|---|---|---|---|---|---|
| 71 | Barings bank, account 88888 (1995) | 137.4 s | 1,807 | 37.4 s | 4.56% | 2 | 5 | 1 |
| 72 | free-signal coach gets rich on your spread | 135.4 s | 21.6K | 34.3 s | 5.32% | 192 | 189 | 87 |
| 73 | new Fed chair + 4 news of the week | 153.8 s | 184 (6 h) | 21.7 s | 4.76% | 3 | 4 | 1 |

What the cuts measured (Drive finals EP71-Review-V5-Ready, EP72-Review-V5_v3, EP73-Review-V5-Ready):
- Hard cuts: 14 / 14 / 10; average shot 9.2 / 9.0 / 14.0 s.
- Script characters: 2,248 / 2,385 / 2,424.
- EP73's 16:9 Fed footage filled top and bottom with a sharp vertical mirror: people upside down, name plate
  reversed. EP73's news screenshot held still ~5 s.

What it means:
1. EP71 and EP72 share the same look (V1.0) and differ 12×, so the look is not the lever; the script is.
2. EP72's script, and only EP72's, has: Thai local real news (DSI raid), an enemy the viewer knows and resents,
   the viewer's own money computed on screen, and a payoff that answers the story (take the spread back).
   It is shareable: 192 shares, people send it to friends in signal rooms.
3. EP71 holds attention (37.4 s) but nobody shares a 1995 story: watch time without relevance.
4. EP73 is a news calendar with price levels (signal content, dated in days), a bolted-on rebate CTA at ~100 s,
   a generic hook ("ห้ามกะพริบตา"), 154 s, and a broken-looking mirror fill: lowest average watch (21.7 s).
5. n=1 hit. V1.1 is a trial until 2 more EPs beat 5K views.

## Field notes
