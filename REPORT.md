# REPORT task-b6a79000

## Summary
Iteration 4. On the CTO's tab, clicking Reply on `/tiktokstudio/comment` changed nothing. Studio's own bundle cannot explain that (it shows an `onClick` toggle on the cell), so the reply act no longer relies on one click: per surface it runs a ladder (real click, the page's own handler fired without the mouse, both again after a fresh load), looking for the composer before every step because Reply is a toggle. A second surface is added, the per-video page `/tiktokstudio/comment/<item_id>` (the OLD design, selectors read from the bundle), and `--probe-reply` is a one-command live probe that types and sends nothing unless `--live`. The CTO's DM-list fix is committed with tests. Nothing was run live and no browser tab was opened: this worker cannot take the home lock.

## Files Changed
- tools/bl_comment_reply.py — `dm_probe_for` (a `--live` run without `--live-dm` never reads the DM list: it navigated the shared tab away); `_open_reply_editor` = ladder over `REPLY_MECHANISMS` (`click`, `dispatch`, `reload_click`, `reload_dispatch`) with a look-before-each-step; `_reply_attempt`, `_reply_state`, `reply_trace` (tab visibility/focus, element on top, React onClick, editor/textarea counts, page errors per step); surfaces `account`/`video` (`_open_composer`, `_goto_video`, `_surface_order`, `--reply-surface`); old-design selectors added as FALLBACKS in `SEL` (`row`, `row_own`, `row_name`, `row_action`, `reply_trigger`, `editor`, `composer`); a row with no `/@handle` link is matched by displayed name or nickname + text (`Comment.author_name`, `_row_is`); `_click(how="dispatch")` keeps the Delete veto; `probe_reply` + `run_probe` + `--probe-reply/--probe-surface/--probe-out`; `failure_note` keeps 700 chars; the census and steps now come before the selector list in a `StepFailed`.
- tests/test_bl_comment_reply.py — DM-probe tests (4), name-matching, selector-order, failure_note and `--probe-reply` CLI tests; source scans moved to `_reply_attempt`; the no-replay guard also scans `_ROWS_JS`, `_OWNER_JS`, `_STATE_JS`.
- tests/test_bl_comment_reply_page.py — fake-server routes for the video page and a publish log; 26 new headless-Chromium tests (ladder, video surface, surface choice, probe); three outdated tests rewritten.
- tests/fixtures/bl_comment_reply/studio_page.html — variants `covered` and `stale`.
- tests/fixtures/bl_comment_reply/studio_video_page.html — NEW, synthetic old-design per-video page (incl. the post-level-box trap).
- docs/reports/task-bl-comment-reply/REPORT.md — "Iteration 4": exact selector path per surface, why, the probe command, what is not proved.
- docs/design/bl-comment-reply.md — how the editor is opened now; unverified list extended.

## Commits
- 9f390fe8 — bl_comment_reply: --live without --live-dm never reads the DM list (it navigated the shared tab away before the first reply)
- 2d1047a2 — bl_comment_reply: reply act tries mechanisms and two surfaces, records what each did, adds --probe-reply
- (the docs + this REPORT.md are in the final commit on the branch)

## Tests
- ran: `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_bl_comment_reply.py tests/test_bl_comment_reply_page.py tests/test_desktop_ops.py -p no:cacheprovider`
- passed: 454 (329 + 73 + 52); exit 0
- failed: 0
- skipped: 0
- Guard removed, test must fail, guard restored (5 of 5 failed as they must; tree clean afterwards): name match without the name check; no look-before-click (toggle); Delete veto skipped on `dispatch`; item-id check removed; probe clicking send. Earlier: always-probe the DM list made 2 tests fail.

## Issues / Blockers
- **The cause of the dead click on the CTO's tab is not proven.** Worker cannot take the home lock and must not touch a tab it did not open, so nothing was driven on the real page. The ladder passes a cover, a stale tab and a swallowed first click on fixtures; it has not met the CTO's tab.
- **Selector path chosen (details and evidence in docs/reports/task-bl-comment-reply/REPORT.md, "Iteration 4").** `account` first: row `components_CommentCell_FlexColumn` (found by @handle + text) → `div[data-tt="components_MessageCell_Container"]:text-is("Reply")` → `textarea[placeholder="Reply to comment"]` → `button[data-tt="components_CommentInputEditor_TUXButton"]`. Then `video`: `/tiktokstudio/comment/<item_id>` → `components_CommentListCells_Container:has(> components_CommentDetail_FlexRow)` (found by displayed name + text) → `components_CommentActions_TUXTextButton:text-is("Reply")` → `components_CommentInputEditor_Container textarea` → the same send hook. Why: the account path is the only one proved live; the video page is the OLD design in the bundle with per-comment editors; the public video page has no evidence and is NOT implemented.
- **One-command live probe for the CTO:** `bash scripts/hub/org-python.sh tools/bl_comment_reply.py --probe-reply --probe-out <file>` (add `--clip-title`/`--item-id` to choose a clip; `--probe-surface account|video|both`). It types and sends nothing, prints a JSON trace and `PROBE VERDICT: account: ...; video: ...`. Only with `--live` (and the same three gate keys) does it type `probe only, not sent`, look for the send control, empty the box; it never clicks send, never presses Enter, never touches Delete/like/DM.

## Notes for Reviewer
- Reach list: `post_reply` and `Driver` protocol signature unchanged; callers `run_live`, `main`; `_click` (only raw `.click(`; Delete veto before either mechanism); `_row_is`/`_owns`/`_OWNER_JS`/`_ROWS_JS` now also return a displayed name; `SEL` keys extended (new design first, old design last); `StudioDriver.__init__` gained `reply_surface`; `Comment` gained `author_name`; `failure_note` limit 160 → 700 (ledger notes get longer); tests `test_bl_comment_reply*.py`; fixtures `studio_page.html`, `studio_video_page.html`.
- Reading the probe: `top_is_control=false` → something covers the Reply cell; `visible=false`/`focus=false` → hidden or unfocused tab; non-empty `page_errors` → the page's render failed after the click; `reload_click=opened` → the tab was stale.
- `--reply-surface auto` goes to the video page only after every mechanism failed on the account page and nothing was typed, so a failed account attempt cannot cause a double reply.
- Navigation to the video page is our own: `_expected_url` is set, so `page_changed_under_us` does not stop the run; `_back_to_comments()` returns to the list.
- No real comment text, handle or id is in the repo (grepped the diff against the 18 handles of the saved real captures: 0 hits; test data is synthetic). The real DOM files stayed in `/opt/MoonieXHQ/Work/bl-comment-live-2026-12-16/`.
- A suite-wide note: this repo's pytest config prints no summary line; read the exit code and the `FAILED` lines.

## Not checked / risk
- Not run against the real page at all this iteration. Biggest risk: the CTO's tab has a state none of the fixtures reproduces; then every rung fails and the `StepFailed` text carries the facts (cover, visibility, errors) for the next step. Second risk: the per-video page's real DOM may differ from the bundle reading (the author name may equal neither handle nor nickname → row not found, nothing typed). Third: `dispatch_event("click")` reaching the page's React handler is proved on the fake page only.

## Skill learning
- COSTLY [no owner] : reading Studio's bundle (about 40 minified chunks) found the exact DOM hooks but could not explain a live click that does nothing; a live failure that will not reproduce needs measurements taken IN the failing tab (what is on top at the click point, visibility, page errors), not more reading · evidence: task-b6a79000 iteration 4, `reply_trace` · prevented by: when static analysis and a fresh tab disagree with the CTO's tab, ship a probe that records tab facts per step instead of a fourth guess
- MISSING [BROWSER_OPERATOR_Protocol_Playbook §clicking a toggle] : a Reply-style control is a toggle, so any retry ladder must look for the opened state before every click and never click while it is open; and a `dispatch_event("click")` rung passes a transparent cover that a real click cannot · evidence: task-b6a79000 iteration 4, `_open_reply_editor`, tests `TestTheLadderPastAReplyClickThatDoesNothing`
- COSTLY [no owner] : source-scan tests tied to method names (which method holds `_owns`, which holds `.click(`) broke on a refactor of the same behaviour; scan the set of methods that make up the act, not one name · evidence: task-b6a79000 iteration 4, three tests rewritten after the ladder refactor · prevented by: scan a named tuple of methods in one helper
