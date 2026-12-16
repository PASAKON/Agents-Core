# REPORT task-b6a79000

## Summary
Iteration 3: `_open_reply_editor` is now idempotent and the reply act no longer depends on a row's position. On the real page (contabo:9282, a tab of my own) I measured the defect behind "nothing on the page matched SEL['composer']": the comment list is virtualised, so opening the editor moves the row's index (9 -> 8, rows rendered 12 -> 17) and the old `rows.nth(i)` pointed at another row. The comment the CTO's run died on (data index 1) did NOT reproduce in a fresh tab (7/7 opened first click), so I cannot prove the drift is what hit the CTO's tab; the fix also covers a swallowed first click, a late editor and an undrawn row, and a failure now carries a census of what the page held. `--live` was not run; nothing was posted, liked, DM'd or deleted.

## Files Changed
- tools/bl_comment_reply.py — `_open_reply_editor(c)` idempotent (composer there -> no click; click once + 5 s; look again; click once more; `StepFailed` with a census); row re-found by @handle+text on every look (`_composer_of`, `_send_of`, `_row_is`); Reply/composer/send/heart resolved to one element and proved to be that comment's (`_owns`, `_OWNER_JS`); `_find_row` scrolls an undrawn row into the DOM; `_until` replaces the unused `_wait_present`; `REPLY_OPEN_TIMEOUT_MS` 12000 -> 5000; `_scroll_for_more` survives a row that never settles.
- tests/fixtures/bl_comment_reply/studio_page.html — fake Studio page gains variants `drift`, `slow`, `lostfirst`, `virtual`, plus `__postedFor` / `__drifted` recorders.
- tests/test_bl_comment_reply_page.py — 12 new tests (`TestTheEditorOpensWhateverTheListDoes`, `TestPagingSurvivesAnUnstableRow`); the no-editor test now expects two Reply clicks.
- tests/test_bl_comment_reply.py — AST test rewritten (no `.nth(` in the reply act, `_owns` before every handle); `_wait_present` tests replaced by `_until` tests.
- docs/design/bl-comment-reply.md — "the list is virtualised, so a row is found by what it says" rules.
- docs/reports/task-bl-comment-reply/REPORT.md — Iteration 3 section: measurements, what is and is not proved.

## Commits
- 078f927c — bl_comment_reply: the reply editor opens idempotently and is found by content, not by row index
- 859a8438 — docs: iteration 3 - the virtualised list, the measurement and the proof
- 23e0023f — docs: iteration 3 report says what the probe proves and what it does not
- ffb20f60 — merge: origin/agent/developer-task-b6a79000 (iter 2 work) into iter 3 worktree (this worktree started on main; the only conflict was two `.gitignore` lines, both kept)

## Tests
- ran: `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_bl_comment_reply.py tests/test_bl_comment_reply_page.py tests/test_desktop_ops.py`
- passed: 407 (308 + 47 + 52)
- failed: 0
- skipped: 0
- Against the OLD tool code the new drift, swallowed-click and virtual-list tests fail; dropping the "look again before the second click" makes its test fail (mutation, restored, tree clean).

## Issues / Blockers
- Not reproduced on the CTO's comment. Probe, same load path/row lookup/trigger as the tool, own tab: comment data-index 1 opened its editor on the first click in 7/7 runs, textarea present at +0.05-0.12 s, including with the whole `main()` sequence in front of it. The drift measured is real but only shows on rows 9-11 (index -> 8). Ruled out in my tab: background tab, viewport 480-1280 wide / 300 tall, repeated `goto`, the DM-page visit, a draft restored after reload (typed, reloaded: nothing came back). Page allows ONE editor at a time (opening row 1 closed row 0's); handled.
- Home lock: a worker process cannot take `tools/home_lock.py home:contabo:9282` (token-only guard, same as iteration 2); I did not work around it. Nobody held a lock (`home_lock list`: none) and the CTO's tab was never touched. Tabs on the home before/after every probe: unchanged (5 -> 5).
- Second gap found and fixed, same root: `read_thread` stops when the comment is LOADED, not drawn, so with 18 comments rows 16-17 were not in the DOM and `post_reply` refused.

## Notes for Reviewer
- Reaches: callers of `post_reply` (`run_live`, the `Driver` protocol: signature unchanged), `_heart` (`is_liked`, `click_like`), `_row_index` (now via `_row_is`), tests `test_bl_comment_reply*.py`, the fixture page. `_wait_present` had no other caller.
- Real-page proof (own tab, never Enter, never send, never Delete/like/DM; one made-up string typed and cleared): new `_open_reply_editor` opened rows 0, 1, 4, 9, 16, 17 (16/17 were not in the DOM after `read_thread`); on rows 1, 9, 17 `_send_of` found the send control in the right row and it was NOT clicked; box cleared, control gone, editor closed.
- Typed text and `box.fill("")`/`box.type()` now go through an ElementHandle, not a locator, so a re-render cannot redirect them; `_click` accepts either.
- Probe scripts live in the scratchpad, not in the repo; no real handle or comment text is in the diff (grepped).
- If the CTO's next live run fails again, the `StepFailed` text ends with `(textareas on the page: X, in this comment's row: Y, rows rendered: Z, row found: ...)` after `N Reply click(s)`; that line decides the next step.

## Not checked / risk
- The CTO's own tab (not touched, so its state is unknown): if its failure had another cause, the new code may fail again, now with a census in the message. What the page does after the send click is still unseen (nobody has made a real post); the first live reply is the first time `_our_reply_visible` meets the real page.
- A second Reply click after a first one that DID open a very late (>5 s) editor would close it; the code looks again right before that click, but a render later than 5 s still loses.

## Skill learning
- MISSING [BROWSER_OPERATOR_Protocol_Playbook §locators on virtualised lists] : a Playwright `rows.nth(i)` locator is re-resolved on every call, and a virtualised list re-renders when a row opens an editor, so the index moves under you; resolve ONCE to an element handle and prove identity (here @handle + text) before clicking or typing · evidence: task-b6a79000 iter 3, `tools/bl_comment_reply.py` `_owns`/`_composer_of`, real-page index 9 -> 8
- COSTLY [no owner] : eight probe runs on the one comment that failed found nothing; sampling EVERY row and logging index + rendered-row count before/after the click found the drift in one run · prevented by: when a live failure will not reproduce, probe all rows of the list, not the failing one
