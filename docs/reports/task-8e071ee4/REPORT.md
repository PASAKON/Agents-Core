# task-8e071ee4 — BL DM bot (browser-only): offense first DM + defense inbox

## Summary

Black Liquidity's DM bot is rebuilt browser-only: SendPulse is deleted (its client and webhook gone,
nothing else referenced them) and `tools/bl_dm/browser.py` drives the one signed-in Browser Home over
CDP instead — dry-run by default, live only with the environment flag **and** an approval file outside
the repo, paced 3/hour and 12/day with quiet hours 00-07 TH. `offense` sends one first DM per
commenter the comment replier approved for a DM and records the exact text, `sent_at` and source
comment; `defense` answers incoming DMs from the DRAFT scripts and steps the funnel, escalating
images, ambiguous text and unreadable threads to a person. 38 tests pass over synthetic HTML
fixtures; nothing was sent live. Two gaps found and reported: the comment replier's ledger records no
intent and holds no `dm` rows yet, and the inbox selectors are still unverified live.

Scope (CTO, CEO 17 Dec 01:20 TH + two letters + `CTO-FEEDBACK.md`), in the order given:

1. **Reply Comment** — done elsewhere (`tools/bl_comment_reply.py`, task-b6a79000). Not touched here;
   its ledger is read read-only and its intent idea is reused.
2. **Direct Inbox by keyword (OFFENSE)** — one first DM per commenter the replier matched on a
   keyword, through the BL Browser Home, with the first message text, `sent_at` and the source
   comment in the ledger, paced 3/hour and 12/day, quiet 00-07 TH.
3. **Inbox Message bot (DEFENSE)** — read incoming DMs, match intent (synonyms/typos), answer with
   the DRAFT script, walk the funnel, fill `{xm_code}` / `{exness_link}` from `private.yaml` at send
   time only.

SendPulse is dropped (CEO Q-20261216-1544-4588: BL stays a personal account, the plan is refunded).
Everything is browser-only over CDP `http://127.0.0.1:9282`. Dry run is the default; live needs
`--live` **and** `BL_DM_LIVE=1` **and** `<state>/LIVE_APPROVED` holding a `Q-...` id.

## Files Changed

- `tools/bl_dm/browser.py` — **new.** The CDP driver replacing SendPulse: `read_inbox`,
  `read_thread` (DOM text only), `send_dm(handle, text)`, `probe`, `split_message`, pacing, the live
  gate, and one click veto for every click.
- `tools/bl_dm/cli.py` — **rewritten** for the browser: `offense`, `defense`, `defense-test`,
  `report`, `probe`; reads the comment replier's ledger read-only in both of its shapes.
- `tools/bl_dm/ledger.py` — SendPulse columns dropped (`external_id`), `needs_human` state,
  `rows_by_kind`/pacing counters, `sent_offense_handles`, report gains the `needs_human` list.
- `tools/bl_dm/intent.py` — the fuzzy match now runs under an **edit budget** (ported from
  `bl_comment_reply`): "ครับ" can no longer manufacture an intent; added `rank_intents` +
  `specific_intents` so two intents at once is visible.
- `tools/bl_dm/__init__.py` — module list and docstring updated.
- `tools/bl_dm/sendpulse.py`, `tools/bl_dm/webhook.py` — **deleted** (`git rm`; content stays in
  `c12cb6a4`). Nothing else referenced them.
- `config/bl-dm.yaml` — `pacing` (3/hour, 12/day, 90 s gap, 00:00-07:00 TH), `browser`,
  `catch_all_intent: other`; intents and the per-broker closing scripts kept as DRAFT placeholders.
- `tests/test_bl_dm.py` — rewritten: 38 tests, plus a fake of the Playwright slice the driver uses.
- `tests/fixtures/bl_dm/*.html` — **new** synthetic fixtures: inbox, profile, profile with DMs
  closed, empty thread, text thread, media thread, thread that already holds a message.
- `research/2026-12-16-tiktok-personal-dm-limits-and-comment-reply-api.md` — **new** (the sourced
  facts; the wiki's `RESEARCH-INDEX.md` line still needs a C-level, a worker cannot write the wiki).
- `docs/ops/bl-dm.md` — rewritten: §Facts (comment-API answer first), how to run, the two gates,
  what each mode does, state layout, open gaps.

## Commits

- `9b2ffcf3` — bl_dm(intent): gate the fuzzy match on an edit budget, so the polite particle cannot fake an intent
- `c3761ff1` — bl_dm(ledger): generic id columns, needs_human, dry runs excluded from the one-shot rule
- `6964a116` — bl_dm: drive DMs through the BL Browser Home instead of a vendor API
- `1819da59` — bl_dm(tests): 38 tests over synthetic HTML fixtures, no browser and no network
- `afe3aeb0` — bl_dm(docs): the sourced facts, how to run, and the open gaps
- `431fc4b8` — bl_dm(report): add the summary and the commit list to the task report
- `5b04d74a` — bl_dm(cli): a probe that could not read anything exits non-zero (39th test)

## Tests

- ran: `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_bl_dm.py`
- passed: 39
- failed: 0
- skipped: 0

No network, no browser, no real data. Covered: live gate in every half-open state, refusal to type
into a thread that already holds a message, the destructive-control veto (including a control whose
`aria-label` hides `Delete` — that test found the hole), media → `needs_human`, intent conflict,
whole-text matching, ≤300-char splitting (fuzzed at 200 random strings), pacing and quiet hours, dry
runs not spending the one-shot, a probe that read nothing exiting non-zero, and two repo-hygiene rules (no vendor client, synthetic handles only).

## Issues / Blockers

- **The live comment ledger records no intent, and holds no `dm` rows yet.** A read-only dry run
  against `/opt/MoonieXHQ/Work/bl-comment-live-2026-12-16/state/ledger.sqlite3` reports
  `rows_by_kind {reply: 4, skip: 3}`, `planned_count 0`. `offense` targets exactly the rows the
  replier approved for a DM (`kind='dm'`); those do not exist yet, so nothing would be sent. The CLI
  says so in `note` instead of reporting a quiet zero, and `--intent <name>` covers the missing
  intent column meanwhile. Task-b6a79000 adding an `intent` column (or `dm_reason` in `reason`)
  closes this properly.
- **Selectors are unverified live.** One read-only probe (no typing, no click, no send) against the
  real home on 2026-12-17 connected and passed the login/captcha guard, and the conversation list
  returned **0 rows** — so the inbox selectors are the first thing the CTO's live probe should settle.
  I did not repeat it: I cannot take the home lock.
- Nothing else blocks. No live send has happened; no live send is possible while `LIVE_APPROVED` and
  `BL_DM_LIVE` are absent.

## Notes for Reviewer

- **The one-shot rule is why a dry run writes nothing that can block a send.** `messages` rows from a
  dry run are `status='dry_run'` and the unique index excludes them, so a dry run is repeatable and
  the real send still gets its single attempt (a message request to a non-follower is one per person
  for the life of the account — research file §3).
- **What the change reaches.** `tools/bl_dm/*` is imported by nothing else (grepped); the only
  cross-task reads are `tools/bl_comment_reply.py`'s ledger (read-only, SQL `mode=ro`) and
  `tools/desktop_ops/pacing.py` (optional import, falls back to the same rule from config while
  task-b6a79000 is unmerged). `config/bl-dm.yaml`, `docs/ops/bl-dm.md` and the new tests are new or
  mine. `REPO_ROOT` guard: a state dir inside the repo is refused.
- `git rm` was used for the two deleted modules; they are recoverable at `c12cb6a4` (same branch,
  unmerged). Nothing else was deleted or moved.
- The driver's veto now reads **all** of a control's labels (text, `aria-label`, `title`) rather than
  the first — so a button that reads "Send" but is labelled "Delete" stops the run.
- Pacing prefers `tools/desktop_ops/pacing.py` when it is present, so once task-b6a79000 merges there
  is one pacing rule, not two.

## Not checked / risk

- **No live send and no live DM read of a real thread**: the browser paths that touch a real page are
  covered only by the fixture fake, so a stale `SEL` selector or a real DOM that differs from the
  fixture would show up as `unreadable`/`0 rows` on the CTO's probe, not here (the 0-row inbox read
  above is exactly that risk, unresolved).
- The `needs_human`/funnel behaviour is proven against the fixture threads and a synthetic ledger
  only; a real inbox may present states (message requests, group DMs, blocked banners) that these
  fixtures do not model, and those would land in the `needs_human` path rather than being answered.

## Skill learning
- WRONG   [CTO_Knowledge_AGY | no owner] : nothing to report — no skill was followed that proved false.
- MISSING [ALL_Rules_Secrets §values-in-files] : no skill says what to do when a *test* must prove
  that a vendor name is gone, so the test's own needle matched itself; evidence: tests/test_bl_dm.py
  (first run: `assert vendor not in text` failed on the test file itself) · fix: build such needles
  from pieces and say why in the comment.
- COSTLY  [no owner] : the fixture fake needed a descendant-combinator matcher because
  `SEL['dm_composer']` uses `"a b"`; evidence: tests/test_bl_dm.py (AssertionError "does not support
  this selector") · prevented by: a note in the skill on browser-driver tests — teach the fake the
  selector shapes the driver actually uses, not single compounds.
