# `brand-knowledge/` — CMO knowledge bank

The brand side of the house: what a brand means, who it talks to, what theme
is currently being held, and what the designer is being asked to make.
Symlinked into `cmo` worktrees, and into `web_designer` worktrees alongside
`design-knowledge/` so the theme travels with the execution.

**Ownership: the CMO writes this bank. The designer reads it and does not
redefine it.** A designer who thinks a `BRAND.md` rule is wrong raises it with
the CMO; it does not get quietly overridden inside an artifact.

## Read order (workers MUST follow on every task)

1. **`brands/<brand>/BRAND.md`** — the brand truth: palette, typography, logo
   lockups, layout cues, and any must-pass checklist. Locked values are
   locked; do not recompute or "improve" them. If the brand has no
   `BRAND.md`, stop and ask the CMO to write one before producing anything
   customer-facing.
2. **`brands/<brand>/images/`** — what shipped before. Match the established
   look rather than inventing a new one per task.
3. **`brands/<brand>/PLAYBOOK.md`** — where present, the brand's own
   execution notes (currently only `brandprompt-th`).
4. **`brands/<brand>/formulas/INDEX.md`** — the channel's proven formulas (CEO 2026-10-30).
   Read it BEFORE writing any prompt: a formula that fits is followed as written; with none, search
   MeiGen and rewrite under our rules. Full loop: skill `CMO_Workflow_PromptFormula`. Every prompt
   report carries a `source:` line (formula id, MeiGen ids, or library id), or the CMO returns it.
5. **`.claude/skills/ALL_Rules_HumanVoice/SKILL.md` + `.claude/skills/CMO_Standard_HumanVoice_BrandMatrix/SKILL.md`** — mandatory TH & EN anti-AI-slop rules and the Spoken / On-Screen / Written / Formal Brand Voice Matrix across all MoonieX HQ brands and products (CEO ruling 2026-12-07). Every public text passes `scripts/check-post-text.sh` (`--mode social` or `--mode formal`).

## Brands in this bank

| Brand | `BRAND.md` | Notes |
|---|---|---|
| `mooniex` | ✅ | Palette LOCKED. Carries the **Poster Build Must-Pass Checklist** (CEO rejects, 2026-06-16) — hard-fail gates, run before every render. |
| `tradonix` | ✅ | Dark + orange/copper/gold, XM co-brand, theme "ต้นทุน". |
| `axi` | ✅ | Broker co-brand. |
| `brandprompt-th` | ✅ | Also has `PLAYBOOK.md`, `templates/`, `ads/`, `social/`, and a competitor teardown. |
| `mooniex-indicators` | ❌ | Images only — **gap**, needs a `BRAND.md`. |
| `mooniex-rebate-posters` | ❌ | Images only — **gap**, needs a `BRAND.md`. |
| `khaihet` | ✅ | ไขเหตุ: AI news-reconstruction FB Page (CEO 2026-10-17). Teal/ink/amber LOCKED; "ภาพจำลอง" tag on every AI frame. |
| `mistergraph` | ✅ | Mr. Graph: the CEO's TikTok, free TradingView indicator lessons (CMO 2026-10-26). Orange/peach/slate LOCKED; no broker card; education only. |
| `ilag` | ✅ | ละครสั้นคุณธรรม by ILAG Studio (FB). Gold/white/black LOCKED (CEO 2026-10-26, replaces navy/gold of 2026-09-28); the Page's own logo, never redrawn; channel kit v2 PROPOSED (20 tiles, `templates/`), locks tile by tile on the CEO's answer. |
| `linkreed` | ✅ | New product (not Mooniex). AI link-in-bio builder. Warm ink/watercolor editorial mood, minimal mobile-first product UI. Palette LOCKED. |
| `jade-tally` | ✅ | Jade Tally (@JadeTally): YouTube original donghua channel (`CMO_Rules_JadeTally_Production`, `CMO_Standard_JadeTally_ChannelDNA`). Global Low-Text Emerald-Jade UI, 10-voice 6-language cast dubbing (`TH, VI, EN, ZH-TW, ZH-CN, ES`), 6 localized covers + Viral Story-Hook Topics. |
| `khaohom-survival` | ✅ | ข้าวหอม Survival (working name "Survival project"; PH KhaoHomSurvival #b2f): Thai survival lessons as a hand-coded flat-vector cartoon. No channel name or handle until the CEO names it. Palette LOCKED from the kit. |

## Hard rules

1. **No `BRAND.md`, no customer-facing artifact.** Two brands above are
   image-only; treat a task against them as blocked until the CMO writes one.
2. **Locked is locked.** Palette and rebate figures marked LOCKED in a
   `BRAND.md` are decisions, not defaults. Never re-derive them from a
   database or a screenshot.
3. **Human Voice & Anti-AI-Slop Gate (`ALL_Rules_HumanVoice`, CEO 2026-12-07):**
   - No em dash (`—`) and no non-keyboard AI glyphs (`–`, `…`, `“ ”`, `‘ ’`, `« »`, `·`, `→`, `×`) in public social/web/video/chat copy (`bash scripts/check-post-text.sh <file>`).
   - Formal contracts/quotations/invoices use `bash scripts/check-post-text.sh --mode formal <file>` (curly quotes and numeric/date en-dash ranges allowed; `—` and `« »` remain strictly banned).
   - Isolate Spoken vs On-Screen vs Written vs Formal registers per brand (`CMO_Standard_HumanVoice_BrandMatrix`).
4. **Brand truth lives here, not in the artifact repo.** A brand rule
   discovered while building something gets written back into
   `brands/<brand>/BRAND.md`, not left as a comment in a script.
5. **The live logo wins.** Before any logo, emblem or mark work, open the
   brand's live mark: the site's asset, or the Page's profile picture for a
   brand that lives on a social Page. Use it as it is; never redraw one that
   exists (CEO 2026-10-26: "ILAG เรามี Logo อยู่แลวนะ ไม่ต้องทำใหม่", after kit
   v1 drew a new emblem).
6. **An asset over 1 MB stays out of git** (media_guard pre-commit, ADR 0030).
   Commit its source under 1 MB plus the script that makes it, and write the
   step in the brand's `templates/REBUILD.md` (ILAG: `cut_logo.py` makes
   `logo.png` from `images/ilag-page-logo-1080.jpg`).

## Known fragmentation (2026-08-03 audit)

A fifth `BRAND.md` sits outside this bank at
`mooniex-claudesign/design-templates/chatudo/BRAND.md`. It has not been pulled
in — decide whether Chatudo is an org brand before moving it.

## See also

- `knowledge/design-knowledge/` — the execution side (system, craft, skills)
- `LLMs/playbooks/brand-truth.md`, `mooniex-voice-guide.md`,
  `mooniex-fb-caption-style.md`, `mooniex-quote-poster.md`
- `roles/cmo.md`, `roles/web_designer.md`
