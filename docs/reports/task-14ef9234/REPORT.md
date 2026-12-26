# task-14ef9234: gen_week.py fixes from the COO dry-run review (2026-12-16)

Branch `agent/developer-task-14ef9234`, three commits on top of `e25626c1` (PR #911 merged).
No OpenRouter call, no post, no spend: every test runs on a fake network. The posts below are counted, never quoted. The one exception: the two stock phrases the COO's review named (a spread word and a 29-character closing line) appear in `gen_week.py`'s prompt and in `replay_checks.py`; no other line of an approved or dry-run post is in the diff (checked line by line against the pulled folder and `week.jsonl`).

## Before / after, replaying the COO's own `week.jsonl` (24 posts, 16 to 21 Dec)

Command: `python3 docs/reports/task-14ef9234/replay_checks.py [--examples-dir /opt/MoonieXHQ/Work/line-autopost-examples]`
("before" = gen_week.py and check-post-text.sh at `e25626c1`, "after" = this branch; counts and ratios only).

| # | Item | Before (replayed through the old checks) | After (same 24 posts through the new checks) |
|---|---|---|---|
| 1 | Voice examples | `examples_used` 0 for both rooms (queue.db stale) | pulled 12 text files / 10 posts (2 days exist on the box: 14 and 15 Dec); 4 examples per room reach the prompt, 10 posts feed the repeat check; `summary.json` says which source each room used |
| 2 | Bubble opens with `แต่ ` + space | 12 bubbles in 12 posts, 0 refused | 12 of 12 flagged `pivot_space`, written again once; the sentences in the skill text that taught it are rewritten before they reach the prompt |
| 3 | Repeated phrases | no check | 9 of 24 posts hold a 4-word phrase already used twice (12 of 24 with last week's 10 approved posts seeded); each is written again once with a do-not-reuse list; counts go to `summary.json` `rewrite` |
| 4 | อย่าพึ่ง, ทับมือ | 3 + 2 bubbles, 0 refused (flags and shell script) | 5 of 5 refused by `policy_flags` and by `check-post-text.sh`; both also named in the prompt |
| 5 | VIP / TradeTech near copies | 12 same-slot pairs; ratios 0.74, 0.71, 0.71, 0.70, 0.68, 0.60 and six below; none over 0.85, so none rejected | 6 of 12 pairs over 0.6, each room-2 post written again once; per-room angle in the prompt |
| 6 | Calendar feed | only `thisweek` read; 19, 20, 21 Dec silently empty | feeds picked by week: 16 to 21 Dec reads `thisweek` and `nextweek`; 21 Dec with no feed stops the run (exit 2) before any call; weekend days need none |

## What changed, item by item

1. **Voice examples.** The real format on the posting box is `state/scheduled/<date>/assets/<vip|tt>_<n>_<kind>.txt`, one file per slot, one line per bubble (`vip_xm` / `tt_xm` are ad-hoc promos and are skipped). `scripts/line_autopost/pull_examples.py` (new, stand-alone) lists the date folders with one `ssh` and copies each day's `assets/*.txt` with `scp`: read-only on the box, nothing written or deleted there. Default destination `/opt/MoonieXHQ/Work/line-autopost-examples/`, mode 0700; it refuses a destination that git would track (the repo is public) and keeps `--host` / `--remote-dir` to a safe character set. `gen_week.py --examples-dir` (default the same folder) reads it, repairs the two known defects in the examples only, and feeds up to N per room; queue.db still fills a room the folder gave nothing for. A warning says "run pull_examples.py first" when a room has none. Real pull done: `2 day folders since 2026-11-18 on winbox, 12 text files`. The box holds only 14 and 15 Dec, so the 28-day pull is 2 days for now.
2. **Template artifact.** Cause: the skill text injected into the prompt teaches it (9 places say a pivot bubble starts with `แต่ ` and a space) and the examples copy it. `sanitize_voice` rewrites those sentences and the code blocks before the prompt is built, a spelling block in the system prompt says the opposite, and the user message repeats it. Gate: `policy_flags` marks `pivot_space`; one rewrite; a post that still has it is `rejected`.
3. **Repetition.** `repeated_phrases(history, post)`: runs of Thai letters with spaces removed (digits, Latin letters and punctuation end a run, so a fixed opener like a time never counts); a phrase of 16 or more Thai characters (about 4 words; there is no Thai tokenizer here) that earlier posts already hold twice makes the slot's rewrite fire with the phrases listed. History = approved posts of the 7 days before `--start` plus the run's earlier posts. Counts: `summary.json` `rewrite.by_reason.repeat_phrase`, `left_after`, and `repeated_phrases` per row.
4. **Misspellings.** `check-post-text.sh` refuses `อย่าพึ่ง` and `ทับมือ` in every mode with the fix printed (look-arounds keep `อย่าพึ่งพา` and `มือทับมือ`); test in `tests/test_check_post_text.py`. `gen_week.py` keeps its own copy of the two rules (it stages the shell checker from `origin/main`, so the new rule only reaches a run after merge); one test feeds both the same strings.
5. **Near copies.** `ROOM_ANGLE` per room (VIP: the desk view of the market; TradeTech: one habit of a newer trader), plus a stronger "do not echo the other room" line. After both rooms finish a slot, character-level ratio over `0.6` means the second room's post is written again once. The 0.85 duplicate rejection is unchanged.
6. **Calendar.** `feed_weeks(days, today)` picks `thisweek` / `nextweek` from the Monday to Sunday week of Bangkok today; the other feed is read only if a weekday is still uncovered (ForexFactory's roll-over moment is not verified). Any weekday with no event range raises `SetupError`, exit 2, before any paid call, naming both feeds. `--calendar-file` goes through the same coverage rule.

A slot is written again **at most once**, whatever the number of reasons. Hard reasons (pivot, misspelling, gate) still reject if they survive; soft reasons (repeat, similar) accept the rewrite and only log what is left. If the rewrite breaks a hard rule the first draft kept, the first draft wins. The worst-case cost line now counts the rewrite call, and the cap test shows a rewrite that does not fit the cap is skipped and the first post kept.

## Tests

`python -m pytest tests/test_line_autopost.py tests/test_check_post_text.py` : 130 passed, 0 failed, 0 skipped: 125 in `test_line_autopost.py` (87 before, 38 new) and 5 in `test_check_post_text.py` (4 before, 1 new). Every new rule was mutated away once (pivot pattern, repeat limit, similarity limit, coverage check, misspelling list) and its tests failed each time.

## Things the reviewer should decide or know

- **The COO ruling conflicts with the CEO-voice skill.** `CMO_Standard_GobAndG_LineVoice` names `แต่ ` + space as the CEO's signature and `อย่าพึ่ง` / `ทับมือ` as his spellings, and 4 of the 10 real approved posts open that way. I implemented the COO order as given and did not touch the skill. Someone with the authority to rule (CMO / CEO) should fold the new spelling into the skill, or the prompt carries a sanitized copy forever.
- **`check-post-text.sh` is shared.** The two misspellings are a hard fail for every caller in every mode, not a `[WARN]`. Any approved text that has them now fails the gate; the replay shows 5 of 24 dry-run posts, and 2 of the real approved posts.
- "สเปรดถ่าง in 14 of 24" in the review counts 12 of 24 by substring here (the review probably also counted a variant). The check does not depend on the number.
- Run order for the next real run: `python3 scripts/line_autopost/pull_examples.py`, then the spend card for `gen_week.py`. `config/spend-tools.txt` pins no hash; the card runs the file at origin/main's tip, so nothing is live until this is merged.
- Not done by me (DEV rules): `git push`, the PR, the letter to CTO Main. The branch is ready.
