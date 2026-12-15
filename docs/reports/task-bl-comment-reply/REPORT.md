# task-b6a79000 report: BL TikTok comment reply (Part A done, Part B built and tested offline)

Date 2026-12-15. Worker: Developer (Sonnet 5.5). Branch `agent/developer-task-b6a79000`. **Not pushed** (see Issues).

## Summary

The `desktop_ops` safety kit and `tools/bl_comment_reply.py` are built and pass 228 offline tests. A dry run classifies
each comment, drafts a public reply and a first-DM draft, and has a "would DM" column. Live mode (replies, likes, and
first DMs behind a separate gate) is built, OFF, and has never been run. The real comments were **not** read, because the
`tiktok-bl` home was stopped; `dryrun.md` is a labelled sample.

## What was built

| Piece | Where | State |
|---|---|---|
| Kit: pacing, yield, SQLite write-ahead ledger, verify helper, cards | `tools/desktop_ops/` | built, 52 tests |
| Kit design + winbox rules + how to add a consumer | `docs/design/desktop-ops.md` | written |
| Comment tool: registry and Inbox parsing, Thai fuzzy match, classify, public-text rules, writers, proposals, would-DM, dry-run table, live engine, gates, CLI | `tools/bl_comment_reply.py` | built, 176 tests |
| Part A: recommendation, DM rules, Inbox to care connection, CEO list, not-verified list | `docs/design/bl-comment-reply.md` | written |
| Sample dry run, with the daily unsure card and the enable-first-DMs card | `docs/reports/task-bl-comment-reply/dryrun.md` | SAMPLE, see below |

CTO addendum (would DM column): done in the dry run. The guards are built in and OFF: one first DM per user ever (a database
fact, `UNIQUE(account, 'user:<handle>', 'dm')`), the live thread read before typing, DM caps (3 an hour, 12 a day), a stop for the
Thai day plus one card on any TikTok limit or warning, and skip-and-log when the user's DM settings block us. The dry run reads
the thread state only and never types. The separate "enable first DMs" card is built (job `bl-first-dm-enable-black_liquidity`);
this task did not send it.

## What the real-comments step found

- Port 9282 (`tiktok-bl`, our account) was **not listening**. Port 9292 was up, which is MYPASAKON, a different account.
- A stopped home cannot prove a signed-in session, launching it was not authorised, and a worker has no `home_lock` token
  (`home_lock list` refused: it needs `RUN_INBOX_TOKEN`).
- So that step was stopped, as the task says. Nothing was opened, logged in, clicked or typed.
- To get the real table: launch the home (login only through relay-login), then the C-level or PH runs the command written at the top of `dryrun.md`.

## Decisions that are the reviewer's to check

1. **The first-DM reversal.** The CEO's earlier ruling was chat through the API only. The addendum asks for a script. I built it OFF behind its own gate (`--live-dm`, `BL_COMMENT_REPLY_DM_LIVE=1`, file `LIVE_DM_APPROVED` holding his own `Q-...`). The comment gate does not open it.
2. **A documented exception to "keywords from the registry".** A short list of interest phrases ("สนใจ", "ขอรายละเอียด") is in code, because "สนใจครับ" is not in the registry. The COO should add an interest row; then the code list goes.
3. **Fail-closed choices.** Unreadable replies mean unsure. A like is clicked only when the heart is KNOWN off. One verify failure stops the whole run. A `sending` row after a crash is settled only by re-reading the live page. A capped DM is not recorded, so that user can get it later. A skipped, blocked or thread-exists DM is recorded for good.
4. **Public text rules.** No %, amount, promise, link or broker name; ครับ; at most one emoji; only an invite to the Inbox. `MONEY_RE` is asserted equal to `care_runner.HOLD_RE` in a test, so a first DM can never trip the care pipeline's hold.

## Bugs the tests found in my own code (fixed before the commit)

- The Inbox column showed the CMO's internal "Promise:" staff note instead of the block text. Fixed in `propose`; test `test_the_inbox_column_carries_the_block_not_the_staff_note`.
- `STATUS_SKIPPED` was used but not imported: a `DmRefused` from the driver's own deep read would have raised `NameError` in live mode. Found by `test_the_drivers_own_deep_read_can_still_refuse_before_typing`.

## Risky-logic check (guard removed, test must fail, guard restored)

17 mutations were run, each on one guard, restored after every run (`git status` clean afterwards). All 17 made a test fail:
- ledger: `begin` blocks on an existing row (3 variants), DM subject normalisation;
- pacing: DM caps separate from reply caps; the DM cap check in the live loop;
- live loop: DMs only after the separate tap; the live thread read before typing; the stop-for-the-day check; like only when the heart is known off; already-answered skip (at classify and at the live recheck);
- classify and text: negated interest never counts; one first DM per user per run and ever; DM text rules (ครับ); the money-word rule; the separate DM gate.

Two first attempts passed (a mutation no test targeted, and a dummy `-k x`). I rewrote the first to a mutation a test does cover and dropped the dummy, so neither is counted.

## Not done / not run

- **Real comments not read** (above). `dryrun.md` is a sample from 14 made-up comments.
- **The model was never called.** No `OPENROUTER_API_KEY` in this session's env, and I did not fetch one from Infisical. The slug `deepseek/deepseek-v4.1-flash-1017` is unverified (`--model` overrides; a wrong slug fails closed to templates). Cost per comment is unmeasured.
- **`StudioDriver` selectors are guesses.** They have never touched the real Studio page. Expect fixes on the first supervised run.
- Cards were built, never sent. A worker does not raise cards.
- Not pushed. The task text says "push your branch", the standing worker rule says never `git push`. I followed the standing rule; the CTO pushes or tells me otherwise.
