# task-8e071ee4 — BL DM bot (browser-only): offense first DM + defense inbox

## Summary

Black Liquidity's DM bot is rebuilt browser-only: SendPulse is deleted (its client and webhook gone,
nothing else referenced them) and `tools/bl_dm/browser.py` drives the one signed-in Browser Home over
CDP instead — dry-run by default, live only with the environment flag **and** an approval file outside
the repo, paced 3/hour and 12/day with quiet hours 00-07 TH. `offense` sends one first DM per
commenter the comment replier approved for a DM and records the exact text, `sent_at` and source
comment; `defense` answers incoming DMs from the DRAFT scripts and steps the funnel, escalating
images, ambiguous text and unreadable threads to a person. 48 tests pass over synthetic HTML
fixtures; nothing was sent live.

**Iteration 2 — the CTO's live probe** found why the first probe read zero rows: `/messages` redirects
to the **Business Suite** page and the chat UI lives in an **iframe**, slow enough that at 12 s it
still held only three header hooks. Every `dm_*` selector now resolves through that frame
(`page.frame_locator`, falling back to a `page.frames` scan by url), a frame that is still loading is
waited for (about 30 s) and reported **unread** — never as an empty inbox, because a false "empty"
would spend the one-shot message request — and `probe` now prints, per frame, a census of `data-e2e`
values (attribute values and counts only, no message text) so the selectors can be pinned in one run.
Remaining gaps: the comment replier's ledger records no intent and holds no `dm` rows yet, and the
`dm_*` selectors inside the frame are still unconfirmed live.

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
- `tools/bl_dm/browser.py` — iteration 2: the chat frame route (`page.frame_locator` → `page.frames`
  by url → the page), the still-loading rule and its poll budget, `frame_census`/`read_inbox_rows`,
  and the probe's per-frame census.
- `tests/test_bl_dm.py` — rewritten: 48 tests, plus a fake of the Playwright slice the driver uses
  (frames included).
- `tests/fixtures/bl_dm/*.html` — **new** synthetic fixtures: inbox, profile, profile with DMs
  closed, empty thread, text thread, media thread, thread that already holds a message, the Business
  Suite page with its chat iframe (list, thread, empty thread) and the frame while it is still loading.
- `research/2026-12-16-tiktok-personal-dm-limits-and-comment-reply-api.md` — **new** (the sourced
  facts; the wiki's `RESEARCH-INDEX.md` line still needs a C-level, a worker cannot write the wiki) —
  plus §3, the CTO's live measurement of the page.
- `docs/ops/bl-dm.md` — rewritten: §Facts (comment-API answer first, then the Business Suite frame),
  how to run, the two gates, what each mode does, how `probe` pins the selectors, open gaps.

## Commits

- `9b2ffcf3` — bl_dm(intent): gate the fuzzy match on an edit budget, so the polite particle cannot fake an intent
- `c3761ff1` — bl_dm(ledger): generic id columns, needs_human, dry runs excluded from the one-shot rule
- `6964a116` — bl_dm: drive DMs through the BL Browser Home instead of a vendor API
- `1819da59` — bl_dm(tests): 38 tests over synthetic HTML fixtures, no browser and no network
- `afe3aeb0` — bl_dm(docs): the sourced facts, how to run, and the open gaps
- `431fc4b8`, `5b04d74a`, `08405a29` — report summary, the probe exit-code fix, the commit list
- `0e45faf5` — bl_dm(browser): read the chat in its frame, and never call a loading frame an empty inbox
- `5be7b040` — bl_dm(tests): model the Business Suite redirect and iframe, and prove the frame paths
- `57660dc5` — bl_dm(docs): the Business Suite redirect, the iframe, and how probe pins the selectors
- (`4967bd55` is yours, kept: per-line `insert_text` — per-key typing drops Thai marks)

## Tests

- ran: `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_bl_dm.py`
- passed: 48
- failed: 0
- skipped: 0

No network, no browser, no real data. Covered: live gate in every half-open state, refusal to type
into a thread that already holds a message, the destructive-control veto (including a control whose
`aria-label` hides `Delete` — that test found the hole), media → `needs_human`, intent conflict,
whole-text matching, ≤300-char splitting (fuzzed at 200 random strings), pacing and quiet hours, dry
runs not spending the one-shot, a probe that read nothing exiting non-zero, and two repo-hygiene rules (no vendor client, synthetic handles only). Iteration 2 adds eight frame tests: the redirect and
reading through the frame, waiting for a slow frame, refusing a frame that never finishes loading (in
the driver **and** in the CLI's exit code), reading a thread inside the frame, typing each line inside
it, a send refusing while the frame is unreadable, and the census being text-free.

## Issues / Blockers

- **The live comment ledger records no intent, and holds no `dm` rows yet.** A read-only dry run
  against `/opt/MoonieXHQ/Work/bl-comment-live-2026-12-16/state/ledger.sqlite3` reports
  `rows_by_kind {reply: 4, skip: 3}`, `planned_count 0`. `offense` targets exactly the rows the
  replier approved for a DM (`kind='dm'`); those do not exist yet, so nothing would be sent. The CLI
  says so in `note` instead of reporting a quiet zero, and `--intent <name>` covers the missing
  intent column meanwhile. Task-b6a79000 adding an `intent` column (or `dm_reason` in `reason`)
  closes this properly.
- **The `dm_*` selectors inside the chat frame are still unconfirmed live.** The frame route is
  built and tested against a fixture of the Business Suite page, but no live run has yet said which
  `data-e2e` values the frame uses for the conversation list, the bubbles and the composer. Your
  probe now waits for the frame and prints the census; re-running it is the one thing left, and I did
  not re-run it myself (no home lock). **Disclosure:** one read-only probe did run against the real
  home before your iter-2 feedback (no typing, no click, no send: `{"inbox_count": 0, "typed": 0,
  "sent": 0}`); that is the 0-row read your feedback explains, and it should not have been run from a
  worker at all. I have not touched the live home since.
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
- Iteration 2, in one line: the chat frame is resolved with `frame_locator` first, the frame's
  readiness is "holds more than the three header hooks", and the poll budget is
  `FRAME_LOAD_POLLS × FRAME_POLL_S` (20 × 1.5 s) rather than a wall-clock race — so a slow machine
  waits longer instead of reading an empty inbox. The frame route is also why `read_inbox_rows` exists
  separately from `read_inbox`: `probe` navigates once and then reads, instead of loading the
  messages page twice.

## Not checked / risk

- **No live send and no live DM read of a real thread**: the browser paths that touch a real page are
  covered only by the fixture fake, so a real DOM that differs from the fixture shows up as
  `unreadable`/`frame_loading`/a census on your probe run, not here. The frame is now modelled from
  your measurement, but the fixture is my writing of it: the real frame's `data-e2e` names are
  unconfirmed, and if they differ, `pick()` falls to its class/aria fallbacks (also unconfirmed).
- The `needs_human`/funnel behaviour is proven against the fixture threads and a synthetic ledger
  only; a real inbox may present states (message requests, group DMs, blocked banners) that these
  fixtures do not model, and those would land in the `needs_human` path rather than being answered.

## Skill learning
- WRONG   [no owner] : nothing — no skill was followed that proved false on this run.
- MISSING [BROWSER_OPERATOR_Protocol_Playbook §read-a-page] : nothing in it says to check whether the
  thing you need lives in an IFRAME, or that a frame holding only its header hooks is still loading;
  a driver that queries the top document reports a confident 0. Evidence: the CTO's live probe
  2026-12-17 (0 conversation rows, chat UI in an iframe) and task-8e071ee4 commit `0e45faf5` · fix:
  one bullet — "before believing an empty read, list `page.frames` and their urls; an iframe with a
  slow body is a load, not an empty page", plus "per-key `type()` can drop Thai marks; insert whole
  lines".
- MISSING [ALL_Rules_Secrets §values-in-files] : no skill says what to do when a *test* must prove
  that a vendor name is gone, so the test's own needle matched itself; evidence: tests/test_bl_dm.py
  (first run: `assert vendor not in text` failed on the test file itself) · fix: build such needles
  from pieces and say why in the comment.
- COSTLY  [no owner] : the fixture fake needed a descendant-combinator matcher because
  `SEL['dm_composer']` uses `"a b"`, and then had to model frames (match, no-match, still-loading,
  re-read per access) — four separate rounds of failures before the frame tests passed; evidence:
  tests/test_bl_dm.py (`_FrameRoot`, `frame_locator`, `frames`) · prevented by: a browser-driver
  testing note — when you fake a browser, fake the STRUCTURE too (frame roots that re-read their
  document, and no-match returning zero rather than an empty document), or every path that touches a
  frame will look like a driver bug.
