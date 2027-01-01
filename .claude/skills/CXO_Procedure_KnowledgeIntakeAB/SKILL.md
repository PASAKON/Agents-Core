---
name: CXO_Procedure_KnowledgeIntakeAB
kind: procedure
description: PROCEDURE — Turn any #knowledge link, clip, repo, or doc into a $0 transcript, source check, C-level fit table, and CGO A/B test (K-YYYYMMDD-NNN). Trigger on /CXO_Procedure_KnowledgeIntakeAB, "#knowledge", "สรุปความรู้", "ถอดบทเรียนคลิป", "ทดสอบไอเดียนี้". Do NOT use for routine 72h clip scorecards (CGO_Workflow_Experiment).
owner: COS
audience: [all]
created_by: agent
author: {role: cgo, date: "2026-12-29"}
improved_by:
  - {role: cmo, date: "2026-12-29", what: "co-drafted Stage-A $0 15-20s SBS micro-cut -> Stage-B 1-axis evening slot video protocol"}
aka: []
---

# Knowledge Intake to Verified Real-World A/B Test

Input: Any `#knowledge` or raw link (TikTok, YouTube, GitHub, article), document, image, or video dropped in COS or any C-level room · Output: Verified intake note with C-level Fit (`X` fit / `Y` non-fit) and a pre-registered `K-YYYYMMDD-NNN` experiment row (or explicit `SKIP` with evidence) · Tools: `tools/g2_queue.py`, `tools/g2_transcribe.py`, `tools/episode_kit.py`, `tools/pm_pipe.py`, `tools/send_to_cxo.py`, `tools/ask_run.py`, `tools/video_qc.py`

Turns external tips, reference clips, and repos into source-verified facts and real baseline-vs-candidate A/B tests inside CFO budget bounds, preventing unverified internet claims or non-business shares from entering production skills.

## When to invoke / when NOT to

- **Invoke** whenever the CEO or a peer drops a YouTube/TikTok reference link, GitHub repo, research doc, or `#knowledge` item to study or adopt.
- **Do NOT invoke** for routine daily post scorecards (`CGO_Workflow_Experiment`), paid production shoots, or synthetic persona panels (banned org-wide).
- **Refusal condition:** If the source URL is behind a login wall/CAPTCHA, carries a non-commercial license (`CC BY-NC`, `AGPL`) blocking the proposed use, or requires `>$0` cash / paid API credits without an approved CEO Run card, stop before extraction/copying and report the exact blocker or raise one Run card (`tools/ask_run.py`).

## Steps

1. **Canonicalize `source_ref` and enqueue `$0` extraction.**
   Normalize `source_ref` (`tiktok:<video_id>`, `youtube:<video_id>`, `github:<owner>/<repo>`) and check existing transcripts under `/opt/MoonieXHQ/Work/video-breakdown-g2/transcripts/` and active experiments so duplicates attach to the existing `K-YYYYMMDD-NNN` row. For YouTube/TikTok URLs, enqueue `$0` transcription (`platform_subs` first, local CPU Whisper `turbo int8` fallback, Drive MD5 backup, auto-delete `.mp4`):
   `bash scripts/hub/org-python.sh tools/g2_queue.py add --by <c_level_role> --url <https_url> --name <slug>`
   Wait reactively for the `transcript ready: <slug>` letter (never poll in a loop).

2. **Scan visual triggers selectively (`$0` first, with `<= 25s` BGM/Text Fallback).**
   - Read `transcript.md` and `meta.json` first. Inspect video frames where strong deictic phrases fire (`"ดูภาพนี้"`, `"ขึ้นภาพ"`, `"ดูกราฟ"`, `"ในรูป"` — max `2` frames right after the phrase, merged within `10s`, max `6` frames/clip). Weak words (`"อันนี้"`, `"คนนี้"`, `"ตรงนี้"`) mark timestamps only and pull a frame only when surrounding text is ambiguous.
   - **Short/BGM Fallback (`duration_s <= 25` and `platform_subs` absent):** Because Whisper `vad_filter=False` transcribes background song lyrics on BGM-only or lip-sync reels (`0` deictic hits), automatically inspect `3` keyframes (`t = 1.0s`, `50%`, `85%`) to distinguish text-on-screen tips from non-business personal/music clips.

3. **Verify origin, license, and primary sources (zero-trust fact-check).**
   - **Code or tool claim:** locate the upstream GitHub repository, check `LICENSE` and `REUSE.toml` (block `CC BY-NC` prompt prose or `AGPL` code from commercial channels; inspect `MIT`/`Apache-2.0` mechanics only), check model/quota & render-disk footprint, and compare overlap with existing org pipes.
   - **Strategy, market, or science claim:** verify against primary data, official documentation, or saved backend JSON (`state/cgo/`), and sanitize ASR phonetic mistranscriptions before any script reuse.
   - **Stop condition:** If the clip is a non-knowledge personal/music share (`0` business/editing claims), or primary evidence disproves the claim, mark verdict `SKIP` (`0` Fit) with cited proof and open **zero** A/B tasks.

4. **Route C-Level Fit assessment (`X` Fit vs `Y` Non-Fit).**
   Consult owning C-level(s) (`tools/send_to_cxo.py`) and record:
   - **Useful for MoonieX HQ:** `YES` | `PARTIAL` | `NO`
   - **Exact split:** `X` fitting concepts (respecting Brand Firewalls such as `CMO_Standard_GhostChannel_DNA` photorealism and `MPK`/`BL` palettes) vs `Y` rejected points
   - **Owner role & lane** for each fitting point.

5. **Pre-register mandatory real A/B test (`K-YYYYMMDD-NNN`) with CGO.**
   Lock **strictly ONE experimental axis** before testing:
   - **Video / creative claims (`CMO` × `CGO` 2-Stage Protocol):**
     - *Axis lock:* choose either `Axis 1: Editing/Packaging` (script/voice constant) OR `Axis 2: Content/Hook` (`BRAND_LOCK.json` template constant) — never mix both.
     - *Stage A (`$0` `6–20s` Side-by-Side Micro-Cut):* reuse existing voice master + free assets (`< 150–250 MB` Mac scratch, `1` serial render when Mac `< 90%`, `<= 4 min` wall-time, archive via `tools/episode_kit.py` into `owner_only` Drive outside `ALL DRAFT`). Must pass `VIDEO_QC_ENFORCE=1` `tools/video_qc.py` (`v1.2.1`, `on_screen_texts[]`, `0` banned glyphs, `0` internal ID leaks) -> 1 `/run` SBS taste card (`<= 5` lines). Fail = `killed` (or max `1` iterate).
     - *Stage B (1 live evening-slot EP, only if Stage A wins):* schedule into `17:00/21:00 TH` (`BL`) or `17:30/21:30 TH` (`MPK`) with non-null `pass_bar_expr` (`views_d3 >= 1000 AND hold_3s >= 52% AND hold_10s >= 35%`, plus `>= 3.0` comments+unique DMs/1k on sales slots), `rollback_rule`, and `confounder_tag`. Apply `EVERGREEN_WATCH` shield to `D+30` when `views_d7/views_d3 >= 1.4x`, `search_pct >= 20%`, or `saves_per_1k >= 15`.
     - *Promotion (ADR 0026):* `1` Stage-B win -> `status: pending` Field note in channel `SKILL.md`; `>= 2` independent wins on the same axis -> promote to channel standard.
   - **Non-video claims (coding, prompts, Care, tools):**
     - `$0` paired replay on the **same `N >= 10` real historical tasks** first, then `7–14d` live paired run (`N >= 10–20`), scored on **(1) Quality / Pass Rate, (2) Speed `p50/p95`, (3) Non-blended Cost** (`real_cash_usd`, `free_credit_used`, `sub_quota_note`).
   - **14-day kill & TTL hygiene:** Auto-kill on budget cap without win, `0-of-3` floor miss, or `>= 2` wasted redos; auto-archive unstarted `queued` ideas after `14` days.

## Rules

1. **HARD — Never spend `>$0` cash, paid API credits, or outside-routine Flow credits on `#knowledge` intake or trials without a dedicated approved CEO Run card (`<= $5.00/mo` `#knowledge` ceiling).**
   **Why hard:** money — unapproved trial calls drain shared production pools (`ALL_Rules_Approvals`, `CFO_Rules_Finance`).
2. **HARD — Never copy `CC BY-NC` or `AGPL` files into commercial channels/repos, never use synthetic viewer panels, and never promote an untested external claim into an org `SKILL.md`.**
   **Why hard:** safety-and-irreversible-direction — non-commercial licenses create legal exposure on monetized channels, and synthetic LLM raters (`0.814` AI-to-AI vs `0.189` human) corrupt production formulas (`CXO_Gate_NewProduct`, ADR 0026).
3. **Code gate enforced (`Q-20261226-0206-ca69`):** Internal experiment/version tags (`K-YYYYMMDD-NNN`, `EXP-N`, `Arm A/B`, `Grid Cover`, `[INTERNAL]`, `(V2 ...)`, `(Draft/Final/Review/Rev N)`) in public titles, captions, pinned comments, and descriptions are blocked deterministically by `config/creative/script-preflight.yaml` (`caption_banned_internal_patterns`) across `scripts/check-post-text.sh --mode social`, `tools/mooniex_poster.py`, `tools/bl_flow_manager.py` (`/api/v1/poster/enqueue`), and `tools/ask_run.py` (`copy_post` / `post`). Video plates, covers, and hashtags remain reviewed before publish (`BL EP84` `3s=35%`).
4. Keep cost fields non-blended (`real_cash_usd`, `free_credit_used`, `sub_quota_note`) so CFO unit metrics (`cost_per_verified_insight`, `cost_per_winning_ab`) reconcile cleanly with daily spend digests.

## Verify

1. `transcript.md` and `meta.json` exist (for video URLs) with Drive MD5 backup confirmed and local `.mp4` removed.
2. Primary-source URLs and license checks (`MIT` vs `CC BY-NC`/`AGPL`) are cited alongside an explicit `X Fit / Y Non-Fit` table.
3. Active trials carry a unique `K-YYYYMMDD-NNN` ID with single-axis lock, non-null `pass_bar_expr`, `rollback_rule`, `eval_date_th`, and `$0` (or `grant_id`) cost record.

## Output format

```yaml
exp_id: K-20261229-004
source_ref: "github:lemomo-ai/lemo-opuscar"
verdict_fit: PARTIAL # YES | PARTIAL | NO | SKIP
fit_points: ["6/99 clean-room MIT render(t) 3-8s data/forensic hooks for MPK & BL ($0 API)"]
non_fit_points: ["93/99 cartoon/art styles", "0/99 Red Seal (breaks GhostChannel_DNA §3.6)", "CC BY-NC 4.0 .md prompts", "30-60m full-EP renders"]
owner_role: cmo
channel_or_scope: black_liquidity
axis: "Axis 1: Editing/Packaging"
baseline_arm: "#108 finance-diorama-3d HyperFrames 6-8s hook ($0)"
candidate_arm: "Clean-room Gemini Three.js/Canvas render(t) Satellite Offshore Trail 6-8s hook (<250MB, <=4m Mac)"
metric_primary: "Stage A: v1.2.1 PASS + <=4m/<250MB + CEO SBS win -> Stage B: D+3 >=1000 views, 3s >=56%, 10s >=38%"
pass_bar_expr: "views_d3 >= 1000 and hold_3s >= 56 and drop_3s_to_5s >= -8 and hold_10s >= 38"
rollback_rule: "Kill if Mac render >4m, scratch >250MB, Stage-A SBS loss, or Stage-B 3s <52%"
real_cash_usd: 0.00
free_credit_used: "0"
sub_quota_note: "Gemini 7d free pool (0 Claude Opus tokens)"
start_date_th: "2026-12-30"
eval_date_th: "2027-01-03"
status: queued
```

## Failure modes seen

- **2026-12-27 (`#104 doc2`):** External playbook recommended `35–45s` clips across all finance TikToks, contradicting our measured 30d backend (`BL <75s = 0/11` wins vs `105–135s = 89%` of views). Always cross-check external advice against `state/cgo/` before adopting.
- **2026-12-28 (`ZStYvvrq5` `platform_subs`):** Thai VTT transcribed *"Sabatier reaction"* phonetically as *"สบายทีเอ"*. Step 3 primary-source check must sanitize technical proper nouns before TTS reuse.
- **2026-12-29 (`#130 lemo-opuscar` `REUSE.toml`):** Repo mixed `MIT` code with `CC BY-NC 4.0` `.md` style prompts. Always inspect `REUSE.toml` / per-directory licenses, not just the top-level GitHub badge.
- **2026-12-29 (`ZSt6YKLTL` `@angpaoku_b` `14.25s`):** Raw Telegram link share turned out to be a `14s` front-camera Thai pop-song lipsync (`0` cuts, `0` on-screen text), where Whisper `vad_filter=False` transcribed song lyrics and `0` spoken visual triggers fired. Step 2's `<= 25s` 3-keyframe fallback caught it cleanly as `SKIP (0 Fit)` so zero A/B compute was wasted.

## Field notes
