---
name: CXO_Gate_NewProduct
kind: gate
description: 'GATE — Shared multi-role pre-launch gate for ANY new MoonieX product, channel/show, pricing tier, broker offer, pipe, bot, EA, or SaaS before spending money or heavy build time. Every C-level acts as Founder/Product Owner of its own lane (no 6th CPO). Trigger on /CXO_Gate_NewProduct and on "เปิดโปรดักต์ใหม่", "ทำโปรเจกต์ใหม่", "เปิดตัวใหม่", "new product gate", "pre-launch".'
owner: COS
audience: [cxo]
created_by: agent
author: {role: coo, date: "2026-12-28"}
improved_by: []
aka: []
---

# New-Product / Pre-Launch Gate (`CXO_Gate_NewProduct`)

Approved by CEO ruling `Q-20261228-0136-83f3` (2026-12-28). Every C-level owns product decisions in its own lane — **no 6th CPO**. Before committing build hours or cash to a new product, offer, channel, or recurring system, open **one** shared launch file in the **private wiki**:

```
Agents/Wikis/launches/<YYYY-MM-DD>-<slug>.md
```
*(Private wiki ONLY — never put real budgets, margins, rebate rates, sponsor quotes, or partner splits in public `Agents-Core`. Put any media previews under `Work/launches/<slug>/`, never in git.)*

## Header (mandatory)
```markdown
Status: draft | pilot | live | killed
Product: <name>
Owner: <COS|CTO|CMO|CGO|CFO>
Lanes involved: <only the C-levels touched by this launch>
PM Task: <PM-YYYYMMDD-nnn>
```

## Hard Bans (consensus across all 5 C-levels, 2026-12-28, `Q-20261228-0136-83f3`)
- **HARD — NO synthetic buyer/viewer panels** (banned: `03-consumer` 100-agent simulations — conflicts with `#104` doc1 and `O-20261226-0824-263b`). Why hard: simulated personas fabricate demand without real audience evidence.
- **HARD — NO multi-persona roleplay boards** (banned: `01-board` theater — Hormozi/Thiel/Jobs simulation). Why hard: burns context tokens with zero measured truth.
- **HARD — NO real spend or full build** before completing the cheapest real-world falsification test (`10-launch` principle) + writing the pre-committed kill trigger. Why hard: prevents sunk-cost builds on unvalidated ideas.

## Per-Lane Gate Blocks (fill ONLY participating lanes — 3 concise checks each)

### 1. COS (`SomPong`) — *Scope: cross-lane launches, partner/rebate campaigns, customer-facing ops, org OS*
- [ ] **Single owner & PM tracking:** one owning C-level named, logged via PM pipe (`PM-...`), zero orphan tasks.
- [ ] **Cross-lane context complete:** every dependency on another C-level resolved up front (no silent assumptions).
- [ ] **Customer/policy safety:** all-platform support path, escalation SLA, and CEO approval boundaries (`/run` card for money/secrets/deletes/public promises) mapped.

### 2. CTO (`Kavin`) — *Scope: recurring pipes (`config/org-pipes.yaml`), customer bot/gateway, live EA, SaaS/internal app*
- [ ] **Reuse & Low-Token first:** zero-model script/pipe before LLM; stdlib/existing repo code before new dependency.
- [ ] **Fail-loud & `>=95%` uptime contract:** explicit exit codes, regression test, rollback switch, zero silent drops.
- [ ] **Security & spend boundary:** Infisical-only secrets, MIT/Apache-2 licence verified, hard `--max-usd` / `--max-credits` cap wired to `lib/spend_ledger.py`.

### 3. CMO (`Ging`) — *Scope: new channel/recurring series, reusable Editor Module/All-Surface UI/UX redesign, sponsor/rebate offer*
- [ ] **Offer & JTBD (`05-offer`):** what job does the viewer/buyer hire this for, who is the non-obvious rival (incl. doing nothing), and why do we win in `<=3s`?
- [ ] **Brand Firewall & Zero-Blind-Ship:** 100% isolated voice/theme per channel, `0` ban/PII/link risk, auto-checker + eye/ear QC (targeting `>=75%` First-Pass Approval & `>=2.0x` reuse).
- [ ] **Cheapest real `<=7d` validation (`10-launch`):** low/zero-dollar real-audience test (Studio curve / Rebate keyword / CEO preview) paired with CGO's kill/promote bar.

### 4. CGO (`Hoo Lee Sheet`) — *Scope: new funnel/CTA flow, channel/format experiment, pricing/offer/rebate-tier test, cross-lane tool/API/model A/B*
- [ ] **Pre-registered test (`10-launch` + `04/05`):** single variable, pass line, sample/duration (`7-14d+` for cost/perf), and rollback rule written BEFORE spending/shipping.
- [ ] **Real proof pipe:** exact `$0` measurement pipe + saved JSON/DB proof path named (zero memory claims).
- [ ] **Channel/delta floor:** TikTok `3d >=1,000` views (`3s >=52%`, `10s >=35-40%`) or cross-lane cost/quality delta `>=` pre-set bar. *(Pair `02-competitors` only with real scraped metrics.)*

### 5. CFO (`Luca`) — *Scope: new monetization/pricing tier, sponsor rate card, broker rebate/payout change, new recurring vendor/budget pool*
- [ ] **Unit economics & funding (`06-unit-econ`):** break-even volume/runs, Free Credit vs Real Cash split, fits monthly base/hard envelope, and whether it touches the XM partner split.
- [ ] **Outcome per baht:** exact measurable accepted outcome (`cost/clip`, `/1k views`, `/verified MT5`, `/PR`) targeting `>=90%` accepted-outcome spend.
- [ ] **Pre-committed kill trigger:** fixed spend cap + deadline + floor metric that auto-pauses or cuts if missed.

## Launch Verdict (append at the bottom when closing `pilot`)
```markdown
## Verdict — <YYYY-MM-DD>
Decision: LIVE | ITERATE | KILLED
Proof: <JSON/DB path + N + actual cash/credits/tokens>
Next: <one line>
```

## Field notes
