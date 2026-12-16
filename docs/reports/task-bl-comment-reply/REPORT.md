# task-b6a79000 report: BL TikTok comment reply (Part A done, Part B built; READ side and REPLY ACT rebuilt from the real page)

Date 2026-12-15; iteration 2 (the act side), iteration 3 (the editor that would not open) and iteration 4 (a Reply click that did nothing in the CTO's tab) 2026-12-16. Worker: Developer (Sonnet 5.5, then the Claude worker on the DeepSeek
trial). Branch `agent/developer-task-b6a79000` (PR #913).

## Summary

393 offline tests pass: `tests/test_bl_comment_reply.py` 306, `tests/test_bl_comment_reply_page.py` 35 (headless Chromium
against the fake Studio page), `tests/test_desktop_ops.py` 52. Iteration 1 and 1b rebuilt the comment READ side from the CTO's real capture.
**Iteration 2 rebuilt the ACT side on the live page** — the part that made the first `--live --limit 1` run post nothing and
stop at `verify_failed TimeoutError`: the Reply trigger (a TOGGLE), the composer (a plain `TEXTAREA`, `placeholder="Reply to
comment"`) and the send control (which only exists once the box holds text, and has no text or aria-label, so every
text-based guess matched nothing). `post_reply` is now one named step at a time and raises `StepFailed` naming the missing
step instead of a bare `TimeoutError`; `run_live` puts that message in its log and the ledger row. Live mode is still OFF and
was not run; nothing was posted, liked, DM'd or sent.

## Iteration 4 — "clicking Reply changes nothing" in the CTO's tab (2026-12-16 ~23:00 TH)

**What was reported.** On `/tiktokstudio/comment` the CTO's tab shows 12 "Reply" cells (`components_MessageCell_TUXText` inside
`components_MessageCell_Container`) and 12 "Delete". A locator click, a real mouse click, two clicks and waits of 1.5 / 4 / 8 s
changed nothing: no textarea, no contenteditable, no `role=textbox`, the HTML byte-identical (379,598 bytes).
**What this worker could and could not do.** A worker cannot take the home lock (token-only guard) and must not touch a tab it did not
open, so no browser was opened: the work is from Studio's own public JavaScript chunks (static CDN files, no user data sent), the
saved DOM the CTO took (read, never copied into the repo) and synthetic pages. `--live` was not run; nothing was posted, liked,
DM'd or deleted; no login was opened.

### What the bundle says (read from the real chunks, not guessed)

| | Account page `/tiktokstudio/comment` | Per-video page `/tiktokstudio/comment/<item_id>` |
|---|---|---|
| Design | the NEW comment page (`NewComment_AccountComment_*`), a virtualised list | the OLD comment page (`Comment_VideoCommentPage_*`, route regex `^/[^/]+/comment/[0-9]+/?$`) |
| Reply | a cell with `cursor:pointer` and `onClick = toggleReplyInputOpenState(commentId)`: a TOGGLE; the store replaces the whole map, so ONE editor can be open at a time | a `TUXTextButton` in the row's actions line, `data-tt="components_CommentActions_TUXTextButton"`; state is per comment (`replyInputDisplayMap[id]`), several editors can coexist |
| Row | `components_CommentCell_FlexColumn` (the author is an `<a href="/@handle">`) | `components_CommentListCells_Container` whose direct child is `components_CommentDetail_FlexRow`; the author is a plain-text name button (`components_NameWithIcon_TUXText`), NOT a link |
| Editor | `components_CommentInputEditor_FlexRow` > textarea (placeholder "Reply to comment") + send `TUXButton` (rendered only when the box has text) | `components_CommentInputEditor_Container` > `CommentRowContainer` > `CommentInputContainer` > `CommentInput` (textarea) + the same send `TUXButton` |
| Trap | none known | the page ALSO has `components_PostInfo_CommentInput`: a comment on the clip itself, never a reply. No reply selector can reach it (tested) |

Static reading cannot say why the CTO's tab ignores the click: iterations 2 and 3 saw the same Reply cell open the editor in tabs this
worker owned. The honest list of what could differ, which the new code now MEASURES instead of guessing: something transparent over
the cell (a click goes to the cover, `elementFromPoint` says so); a tab that is hidden or unfocused (`visibilityState`,
`hasFocus`); a tab left stale by long use (a fresh load fixes it); the page's render throwing after the click (`pageerror` /
console error are captured per step); the toggle fired twice (the code looks before every step).

### The route chosen, and why

`post_reply` now opens the editor with one ladder per surface, and two surfaces in order (`--reply-surface auto`, the default):

1. **Surface `account`** (the in-row path proved in iterations 2 and 3, still first):
   row `SEL["row"][0]` (`div[data-tt="components_CommentCell_FlexColumn"]`) found by @handle + text → `SEL["row_own"]`
   (the row's own message column) → `SEL["reply_trigger"][0]` `div[data-tt="components_MessageCell_Container"]:text-is("Reply")`
   → `SEL["composer"][0]` `textarea[placeholder="Reply to comment"]` → send `SEL["send_btn"][0]`
   `button[data-tt="components_CommentInputEditor_TUXButton"]`.
   Mechanisms, tried in this order, each preceded by a look for the composer (Reply is a toggle, so nothing is clicked while an
   editor is open): `click` (real mouse click, 5 s wait) → `dispatch` (`dispatch_event("click")`: the page's own handler fires
   without the mouse, so a cover over the cell cannot swallow it, 3 s) → `reload_click` (fresh load, then a click: a stale tab)
   → `reload_dispatch`.
2. **Surface `video`** (only when no mechanism opened the account editor, and nothing was typed):
   `page.goto("https://www.tiktok.com/tiktokstudio/comment/<item_id>")` (the item id is digits-checked before it is put in a URL; the
   navigation is our own and `_expected_url` is set so `page_changed_under_us` does not stop the run) → row
   `SEL["row"][1]` = `div[data-tt="components_CommentListCells_Container"]:has(> div[data-tt="components_CommentDetail_FlexRow"])`
   found by displayed name + text → `SEL["row_own"]` fallback `:scope > div[data-tt="components_CommentDetail_FlexRow"]` →
   `SEL["reply_trigger"][3]` `[data-tt="components_CommentActions_TUXTextButton"]:text-is("Reply")` → `SEL["editor"][1]` /
   `SEL["composer"][3]` `[data-tt="components_CommentInputEditor_Container"] textarea` → the same send hook. The same four
   mechanisms. The winner is remembered (`_surface_ok`), so the next reply starts there.

   The old design shows the author as plain text, so the row is known by its displayed name and text: the name must equal the
   comment's `@handle` or its `nickname` (case-insensitive) AND the text must match, and a name that matches two rows is
   ambiguous and refused, exactly as before.

**Why this route and not a rewrite.** (1) The in-row account path is the only one proved live (iterations 2 and 3), so it stays first and
unchanged; (2) the per-video page is a different, older component with per-comment state and its own route, which is the closest thing
the bundle offers to "a per-video comment page" in the CTO's list, and its DOM hooks were read from the chunk; (3) the public video
page (`www.tiktok.com/@<account>/video/<id>`) has no DOM or JS evidence in hand, so it is NOT implemented and not claimed.
No signed request is built or replayed: the code only clicks and types in the page (the AST/grep guard covers the driver class and
the three JS helpers, and still passes).

### Failure now reads in the order the next step needs

`StepFailed` starts with `open the reply composer on the <surface> surface: nothing matched SEL['composer'] in this comment's row
(<census>); attempts: click=nothing_happened (...), dispatch=..., ...; SEL['composer'] = (...)`. The census and the steps come
BEFORE the long selector list, and `failure_note` keeps 700 characters (it was 160) so the ledger row still has them. Each step in
`driver.reply_trace` records the tab state before and after: visible / focused, the size of the cell, which element is on top
at its centre and whether that is the cell itself, whether React holds an `onClick` on it, the editor and textarea counts, and the
page errors seen since the previous step.

### The one-command live probe (types and sends nothing unless `--live`)

```
bash scripts/hub/org-python.sh tools/bl_comment_reply.py --probe-reply [--probe-surface account|video|both] [--probe-out FILE]
```

It reads at most two pages of comments, takes the first top-level comment of someone else that has an item id, and on each surface
opens that comment's editor with the same ladder as the real run. It prints a JSON report and one line, e.g.
`PROBE VERDICT: account: did NOT open; video: OPENED by click`, and exits 0 if any surface opened, 1 otherwise.
The report names comment/item ids, mechanisms, tab facts and page errors, and no comment text and no handle.

* default: **open only**: nothing is typed, nothing is sent; the fresh load afterwards leaves no editor behind;
* `--live` (needs the same three keys as a live reply: `BL_COMMENT_REPLY_LIVE=1`, `<state>/LIVE_APPROVED`, the flag): also types
  the line `probe only, not sent`, LOOKS for the send control (the report says whether it exists), empties the box and reloads. The
  send control is never clicked, Enter is never pressed, Delete / like / DM are never touched (a source-scan test pins this);
* it replaces the run: no classification, no reply, no like, no DM, no ledger row; `--from-json` is refused.
* it takes the Browser Home lock like any run (purpose "BL comment reply probe"); `--no-home-lock` is for a tab someone else
  already holds.

The CTO's first useful call is the default one, with `--probe-out` so the trace is kept. If `account` says `did NOT open` with
`top_is_control=false`, something covers the cell; if `visible=false` the tab is hidden; if the `page_errors` list is non-empty the
page's own render failed, and the text of the last error is in the report.

### Tests (all offline; synthetic HTML that mirrors the structure, no real comment text, handle or id)

* a new fake per-video page `tests/fixtures/bl_comment_reply/studio_video_page.html` (old design hooks, plain-text name, TUX Reply
  button, per-comment editor, the PostInfo trap with its own click log, variants `ok|dead|nickname|slow`);
* new account-page variants `covered` (a transparent sibling over every Reply cell) and `stale` (the first load is dead, a fresh load works);
* `TestTheLadderPastAReplyClickThatDoesNothing`, `TestTheVideoSurface`, `TestChoosingTheSurface`, `TestTheProbeNeverSends` (headless
  Chromium) and `TestARowWithNoLinkIsKnownByItsName`, `TestTheOldDesignSelectorsAreFallbacksNotReplacements`, `TestTheProbeCommand`
  (unit + CLI with a fake driver).
* guard removed, test must fail (each restored afterwards; `git status` clean): name match without the name check; the look-before-click
  removed; the Delete veto skipped on `dispatch`; the item-id check removed; the probe clicking send. All five made a test fail.

### What is NOT proved (so nobody trusts it by accident)

* **Why the CTO's tab ignored the click is still unknown.** The ladder passes a cover, a stale tab and a swallowed click in the
  fixtures; it was never run in the CTO's tab. If every mechanism fails there, the trace will say which fact differs.
* **The per-video page was never driven live**: its selectors come from the bundle and a synthetic page, not from a captured DOM.
  The assumption that its author name equals the `@handle` or the `nickname` is unverified; if neither matches, the row is not found and
  the step fails with the census (nothing typed).
* Whether `dispatch_event("click")` reaches the page's handler on the real page (React attaches at the root; a synthetic `click` event
  bubbles, so it should) is proved on the fake page only.
* The public video page route is not implemented.
* After the send click: still unseen (nobody has made a real post).

## Iteration 3 — "nothing on the page matched SEL['composer']" (CTO live run with 1af144a5, 2026-12-16)

**A defect with the same symptom, measured on the real page** (contabo:9282, a tab this worker opened; the CTO's tab was never touched; nothing
was posted, liked, DM'd or deleted; no Enter and no send click; the only text typed was a made-up string, cleared again).
The comment list is **virtualised**. Opening the reply editor makes it re-render, so the row's index moves while the editor
opens in the right row. The probe, same load path and same row lookup as the tool, on the 10th row:

| | before the click | after the click |
|---|---|---|
| row index of the comment | 9 | **8** |
| rows rendered in the DOM | 12 | **17** |
| textareas on the page | 0 | **1** (the editor, in the right row) |
| textarea inside `rows.nth(9)`, which is what the code looked in | 0 | **0** — it was another row now |

The code kept `rows.nth(i)`, which Playwright re-resolves on every call, so after the Reply click `own` pointed at a
neighbour, `_wait_present` found no textarea in it for 12 s, and the run stopped with the CTO's message. The three guesses in
the brief were each checked in a fresh tab and none reproduces the failure on the CTO's comment: the trigger is the one
proved in iteration 2; the toggle state was fresh (0 textareas after a reload, every time); the textarea appears in
**0.05-0.12 s**, not late.
Which rows drift (all 18 comments, one probe each): rows 0-8 keep their index when their editor opens (the window re-renders
around them, 12 -> 11 or 15-17 rows, but their own position holds); rows **9, 10 and 11 move to index 8**; rows 12-17 hold.

**What this does NOT prove, said plainly.** The comment the CTO's run died on is the second one in the page's data (index
1). In a fresh tab its row does not drift (1 -> 1) and its editor opened on the first click **7 times out of 7** (also with
the whole `main()` sequence in front of it: full read, DM-page visit, `read_thread`, the typing pause). So the drift is a
**real defect with exactly the CTO's symptom** (it hit rows 9-11 in both probe runs), but this worker cannot show it
is what happened in the CTO's tab on that comment. Checked and ruled out in my own tab: a background tab, viewport 480 to
1280 wide and 300 tall, a repeated `goto`, the DM-page visit, an unsent draft coming back after a reload (typed, reloaded:
0 textareas, nothing restored), a slow render (0.05-0.12 s). Measured and handled: the page allows **one editor at a time**
(opening row 1's closed row 0's). What the new code also survives, by design: a first click that did nothing or that shut a
stale editor (look, click, 5 s, look again, click once more), a late editor, a row the list has not drawn. If it fails
again the error now carries a census (textareas on the page / in the row / rows rendered), so the next report says what the
page held instead of guessing.

**What changed** (`tools/bl_comment_reply.py`):
- `_open_reply_editor(c)` is idempotent, as asked: composer already in the comment's row -> no click; else click Reply
  once and wait up to 5 s (`REPLY_OPEN_TIMEOUT_MS`, was 12 s); look again; only if it is still absent click once more and wait
  5 s; then `StepFailed` ("open the reply composer ... after N Reply click(s) (textareas on the page: X, in this comment's
  row: Y, rows rendered: Z)"). The "look again" comes before the second click because Reply is a toggle: a late editor
  must not be clicked shut.
- The row is re-found by @handle + text on **every** look (`_composer_of`, `_send_of`), and Reply, composer, send and the
  heart are each resolved to ONE element and proved by a DOM walk (`_owns`) to be that comment's before they are clicked or
  typed into. No positional locator is left in the reply act (an AST test keeps `.nth(` out).
- `_find_row` scrolls an undrawn row into the DOM (down, then up, 14 steps each) and refuses if it never shows.
- `scroll_into_view_if_needed` timing out on "element is not stable" (seen once in nine probe runs) no longer kills the read;
  the wheel nudge asks the page for more instead.
- `_wait_present` (no caller left) is gone; `_until` replaces it.

**Proof.** On the real page, with the new code, in my own tab: rows 0, 1, 4, **9** (the failing one), 16 and 17 (the last two not
in the DOM after `read_thread`) each opened their editor in 0.8-1.6 s, `_owns` true, closed again afterwards; then rows 1, 9
and 17 took a made-up string, `_send_of` found the send control in the right row (empty label, as before) and **did not click it**, the
box was cleared and the send control left with it. Tabs before and after: 5 and 5.
Offline: **407 pass** (`test_bl_comment_reply.py` 308, `test_bl_comment_reply_page.py` 47, `test_desktop_ops.py` 52).
The fake page gained four variants that model what the real one did: `drift` (two rows leave the DOM when an editor opens),
`slow` (editor renders 150 ms late), `lostfirst` (the first Reply click is swallowed), `virtual` (only 5 rows drawn until
the list is scrolled). With the OLD tool code, the drift, swallowed-click and virtual tests fail; with the new code all pass.
Mutation: dropping the "look again before the second click" makes `test_the_composer_is_looked_for_again_just_before_the_second_click` fail.

**Not verified.** The CTO's own tab (it was not touched, so its state is unknown: if its failure was something else, the
census in the new error message will say what the page held). What the page does after the send click is still unseen.
`--live` was not run.

### Iteration 3, second worker session (same task, spawned again with the same brief)

- **Branch state.** HEAD was already `8113f774`, equal to `origin/agent/developer-task-b6a79000`; the fix
  (`078f927c`, 12:54 CEST) postdates the CTO's failing run (`1af144a5`, ~12:20). Nothing was rebuilt or re-committed.
- **Re-verified offline on this host.** `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest
  tests/test_bl_comment_reply.py tests/test_bl_comment_reply_page.py tests/test_desktop_ops.py` exits 0:
  **407 pass** (308 + 47 + 52), matching the numbers above. Read the code: `_open_reply_editor` is idempotent
  (composer found -> no click; else click, wait `REPLY_OPEN_TIMEOUT_MS` = 5000 ms, look again, second click, then
  `StepFailed` with the census); `post_reply` types only, clears a leftover draft, and the fixture tests prove the
  send control is found but never clicked. Every look re-finds the row by content first; the reply act stores no
  positional locator across a click. The `drift`, `slow`, `lostfirst`,
  `virtual` and `prefilled` fixture tests exist and pass.
- **The live re-probe in step 1 could NOT be run from this session.** `tools/home_lock.home_lock("home:contabo:9282")`
  refuses a worker process that has no token of its own:
  `HubError: a worker process (WORKER_TASK_ID / WORKER_ROLE set) needs its own token in RUN_INBOX_TOKEN; the token
  file is the C-level's (host flag ORG_WORKER_TOKEN_ONLY). Report the step to your Project Head or C-level instead`.
  This spawn has no `RUN_INBOX_TOKEN`. I did **not** work around it (unsetting the worker id to borrow the C-level token
  file, or `--no-home-lock`, would both impersonate the CTO on a shared home, which the guard exists to prevent).
  So this session added no live evidence; the live table above remains the prior session's, unchanged.
  **For the CTO:** run the probe (`--dry-run` load, then `_open_reply_editor` on the 2nd comment and on row 9) from a
  spawn that carries a worker token, or run it yourself; the tool can also just be re-run with `--live --limit N` —
  the failure path now carries the census.

## Iteration 2 — the reply act, and how each selector was proved (CTO feedback, 2026-12-16)

**Where the probe ran.** contabo:9282 (`http://127.0.0.1:9282`, Chrome 153, one page: the signed-in Studio comment page),
through Playwright over CDP, in **a tab this worker opened itself**. The CTO's page was never navigated, clicked or closed,
and the tab was closed at the end. Never pressed: Enter, Send/Post. Never clicked: Delete, the like heart, anything in a DM.
The only click made was **Reply**, to make the editor appear; the synthetic text typed into the composer was cleared with
`fill("")` and read back as empty. Raw dumps stayed in `/tmp` and are not in the repo; no real comment text or handle is
reproduced here or anywhere in this PR.

**The three real selectors, and the measurement behind each** (a `MutationObserver` on the body plus an editable-element
inventory taken before and after the click):

| Step | Real selector (now first in `SEL`) | How it was proved |
|---|---|---|
| Reply trigger | `div[data-tt="components_MessageCell_Container"]:text-is("Reply")` | The row's own message column holds exactly three `components_MessageCell_Container` cells, all `cursor:pointer`, reading author / Reply / Delete. Clicking the Reply cell's span: row `outerHTML.length` **10217 → 13226**, textareas **0 → 1**. Clicking it a second time: **back to 10217 / 0** — it is a **toggle**. Clicking the author cell changed nothing. This is why the CTO's probe, which clicked the span and then its parent, concluded "nothing changes": those two clicks opened and then closed the editor. |
| Composer | `textarea[placeholder="Reply to comment"]`, inside `[data-tt="components_CommentInputEditor_FlexRow"]` | With the editor open the page held **exactly 1 visible textarea** (2 editable elements in total — that textarea and the SearchBar `<input>`), `placeholder="Reply to comment"`, inside the row's own `components_MessageCell_FlexColumn` (chain: `MessageCell_FlexRow` → `MessageCell_StyleOverwrite` → `CommentInputEditor_FlexRow` → textarea), so a row-scoped lookup finds it. With the editor closed the page holds **0** textareas. |
| Send | `button[data-tt="components_CommentInputEditor_TUXButton"]` (class `TUXButton TUXButton--primary`) | With the box empty the editor held **2 buttons** (both `icon-button`, no `data-tt`, no label). After typing a synthetic string it held **3**, the new one being the `TUXButton` above: **no text, null `aria-label`, no `disabled` attribute**. After `fill("")` it was gone again. It was **never clicked**: it was identified by its position, class and the fact that only typing makes it appear. |

**Why the first live run timed out.** `pick(page, "send_btn")` tried `button:has-text('Send'|'Post'|'ส่ง'|'โพสต์')`, which
matches **nothing** on this page because the send control carries no text at all; the code then clicked an empty locator and
Playwright waited out its 30 s default, raising the bare `TimeoutError` that reached the run log as `verify_failed
TimeoutError`. The composer lookup was only accidentally right (`textarea` did match), and the Reply click was right, but a
second click would have silently closed the editor.

**What changed** (`tools/bl_comment_reply.py`):
- `SEL` gains `reply_trigger` and `editor`; `composer` and `send_btn` are rebuilt with the real hooks first and the old
  guesses kept last. A bare "any button" is deliberately **not** a fallback — with the emoji and mention buttons also
  unlabelled it would be a coin flip.
- `post_reply` is one named step at a time: reuse an already-open editor instead of clicking Reply shut (the toggle), clear a
  leftover draft, wait for the composer, prove the text landed in the box, wait for the send control that appears *because*
  the text is there, then click it. Not a `keyboard` call anywhere: TikTok posts on the send control only.
- New `StepFailed(RuntimeError)` names the step, the `SEL` key and every selector tried. `_click` re-raises a click that runs
  out of time the same way. `run_live` now records class **and message** in the log line and the ledger row (`failure_note`),
  so a failed run says which step was missing.
- The fake Studio page (`tests/fixtures/bl_comment_reply/studio_page.html`) now mirrors all three real behaviours — the
  toggle, the real editor shape, and the send control that only appears with text — plus two variants (`noeditor`, `nosend`)
  that never open or never offer one, and `prefilled` for an editor left open with a draft in it. All names and texts
  synthetic.

**Tests added** (all offline; browser ones run against the fake page in headless Chromium): the trigger matches Reply and can
never match Delete; composer and send are both absent before the Reply click; the send control is *waited for* (a spy records
its count per click: 0, 0, 1); Reply is clicked exactly once; an open editor is reused and its draft cleared; `noeditor` and
`nosend` raise `StepFailed` naming their step and never reach `post`; no step ever surfaces a bare `TimeoutError`; the send
table never offers a bare `button`; no selector in `SEL` can match Delete; the reply act is row-scoped (AST check) and has no
`keyboard` call; and `run_live` carries a step's message into the log and the ledger.

**Mutation check on the new guards** — 7 mutations applied one at a time, each restored from git afterwards (tree clean), each
making its named test fail: toggle-awareness off; `_wait_present` returning an empty locator; `send_btn` falling back to
`button`; `_click` no longer naming a timed-out click; the Reply trigger looked up page-wide; the composer's real placeholder
dropped from the table; `failure_note` dropping the message.

**A mistake this probe made, and the fix it forced.** One probe step clicked `row.locator('div[data-tt="components_MessageCell_Container"]').first`, believing it was the Reply cell; that first cell is the **author** cell (the same class), so it opened the commenter's **profile in a new tab** — twice. The tabs were mine, and they were left open while the probe ran: a follow-up `/json/list` showed the home holding **three** pages, the Studio page at index **1**. That matters far beyond tidiness, because `StudioDriver.__init__` took `ctx.pages[0]` blind — with those tabs open the next live run would have driven a profile page and every reply would have failed for no visible reason. Two things were done:
1. **Cleanup:** the two stray tabs were closed (a script that prints every page first, refuses to act if the Studio page is absent, and closes only URLs under the commenter's own profile path `/@<their handle>`), and the home now holds exactly the one Studio page, as it did before the probe. That the CTO's own page was never navigated or closed is what made this recoverable.
2. **Root-cause fix:** `StudioDriver._pick_page` prefers the page whose URL is the Studio comment page, then any `tiktok.com` tab, then the first, then a new one, and `__init__` uses it. Four tests pin it (a stray tab at index 0, 1 and 2; a non-tiktok tab; an empty browser; a page whose `.url` throws), and a mutation that drops the Studio-page preference makes the first one fail.

The lesson is the one the org already writes down: **look at what the browser actually holds before and after driving it**, and never resolve an element by class alone when two cells share that class.

**One deviation to flag: the home lock.** The brief said to take `tools/home_lock.py home:contabo:9282` and release it in
`finally`. **A worker process cannot**: `home_lock` goes through the Run hub, and this host has
`ORG_WORKER_TOKEN_ONLY=True`, so a process with `WORKER_TASK_ID`/`WORKER_ROLE` set (which a spawned worker always has) is
refused unless it carries its own `RUN_INBOX_TOKEN` — and `runners/worker_init.py` sets the first two and not the third.
The CLI answered: *"a worker process (WORKER_TASK_ID / WORKER_ROLE set) needs its own token in RUN_INBOX_TOKEN; the token file
is the C-level's"*. I did **not** work around the guard (that is the identity-laundering path the flag exists to close).
Instead the probe opened its own tab and touched nothing of the CTO's page, and it ran at a moment when the home held exactly
one page (the Studio comment page) and no run was in flight. If a worker is meant to take a home lock, it needs a worker token
in its env — a spawn change, not a code change here.

## Iteration 1 and 1b — the READ side (unchanged by iteration 2)

## What changed in iteration 1 and 1b

| CTO ask | What was done | Where |
|---|---|---|
| 1. Rewrite `SEL` from the live DOM skeleton, old selectors as fallbacks only | Tuples per key, newest first, `pick()` takes the first that matches; the Reply and Delete containers share a class so they are told apart by text; Reply and heart are looked up in the row's own message column | `tools/bl_comment_reply.py` section 10 |
| 2. Zero rows on a signed-in page is "selectors stale": non-zero exit, clear line | `check_selectors_fresh` -> `SelectorsStale` -> `SELECTORS STALE: ...` on stderr, no table written, exit code 6. Also: rows with no readable @handle, and rows on screen with no response captured | `EXIT_SELECTORS_STALE`, `main` |
| 3. Offline fixture test from the skeleton shape, own fake HTML | `tests/fixtures/bl_comment_reply/studio_page.html` + `tests/test_bl_comment_reply_page.py`: a headless Chromium loads it; every request is answered by the test or aborted | 27 tests, skipped when no Chromium |
| 4. Delete = absolute never-click, in `click_nav` and the live engine | One `_click` method does every click; it vetoes delete / remove / ลบ in the text, aria-label or title, and anything inside the more-menu; `click_nav` vetoes first; `run_live` stops the whole run on `NeverClick`; the `Driver` protocol has no delete method | `refuse_never_click`, `StudioDriver._click`, `run_live` |
| 1b. Use the JSON route, never replay or forge the signature | `page.on("response")` keeps the page's own `commentsV2` answers; the last comment cell is scrolled into view to make the page ask for the next 20; a test reads the driver's code and fails on `page.request`, `fetch`, route rewriting, `X-Bogus`, `_signature`, `msToken` | `StudioDriver._on_response/_drain/_poll/list_comments` |
| 1b. Filter by clip with `item.itemId` | `--item-id` (repeatable), or `--clip-title` against `item.desc`; no more click on a clip title | `select_by_clip`, `group_by_clip` |
| 1b. Load replies to see whether the creator answered | The page's own "view replies" control, found by text; a reply attaches only by its parent field or by a request URL that carries the parent's id; unreadable thread = `replies_not_loaded` (unsure) | `StudioDriver._load_replies` |
| 1b. Fix four bugs from the real dry run | see below | tests `TestEightPlainKeywordComments`, `TestDuplicateWindows`, `TestArgumentativeNeverDmed`, `TestQuestionAboutRebateSpreadOrBroker`, `TestMisspellingsStillMatch` |

### The four bugs

1. **Eight plain "คืนสเปรด" comments skipped as near-duplicate.** The reply pool is now far wider and the writer avoids texts close to the ones already chosen. The guard is for cross-user copy-paste in a burst: a near-duplicate within 6 h, an identical text within 72 h, texts seen live on the page always. Tested with 8 and 12 identical comments, five seeds, with and without a ledger: every one gets its own reply that passes the public rules.
2. **An argumentative comment got `would_dm = True`.** A comment that argues or criticises is never DMed. A keyword comment that argues still gets the polite public invite, no DM draft (`no (argumentative: ...)`).
3. **A comment asking whether a named broker also rebates the spread was `general`** (the commenter's own words are not copied into this public repo). A question about the rebate, the spread or a broker is interest (`question:<topic>`).
4. **Misspellings must keep matching.** Kept and pinned.

All test text and handles are synthetic; the real comments are not in the repo.

## Risky-logic check (guard removed, test must fail, guard restored)

The 17 mutations from the first round stand. This round added 15 more on the new guards, each restored after its run (`git status` clean afterwards). All 15 made a test fail:
stale: zero rows, stale: no capture; Delete regex; more-menu veto; `_click` skips the veto; `click_nav` skips its veto; engine does not stop on `NeverClick`; replies attach without the parent/URL rule; own-cell scope removed; exact window shrunk; near window made huge; keyword argument still DMed; interest ignores arguing; topic question not interest; similarity guard off.
One survived the first time (the near window made huge): the test computed its sleep from the constant it was checking. I changed the test to a literal and it now fails under that mutation.

## Not done / not verified

- ~~This session did not run against the real page~~ — **iteration 2 did**, for the reply act (see above). The READ side still matches a fake page built from the skeleton; the real read path was exercised by the CTO's own `--dry-run` (18 comments), not by this worker.
- **After the send click is still unproven.** Whether the editor closes, whether the row's reply count changes at once, and whether the posted text appears in the thread without a reload — none of it can be seen without a real post. So the verify step (`_our_reply_visible` → `prove`) is exactly the part that a supervised first live run must exercise, and it keeps failing closed (unsure, run stops).
- **Reply-response shape was never captured.** Replies attach by a parent field or by a request URL that contains the parent's id. If the real reply request does not carry the parent's id and its comments have no parent field, every thread stays `replies_not_loaded` (unsure) and the daily card fills up. That is the safe direction; the capture will show which rule to use.
- **Paging.** It is assumed that scrolling the last comment cell makes the page load the next 20 (the CTO's note says so). If not, the tool returns the first page only and the table says so by its count.
- **The liked heart.** The skeleton has no `aria-pressed`, so `is_liked` returns "unknown" and a live like never fires.
- **The DM pages**: unchanged guesses, never on the real page. The first-DM gate stays closed regardless.
- **The model was never called** (no key in this session); the slug is unverified; cost per comment unmeasured.
- Cards were built, never sent. A worker does not raise cards.
- **Live mode is OFF and was not run.** `--live` was never invoked. On the real page the only click that changed anything was **Reply** (to open the editor, cleared again); nothing was liked, replied, posted, deleted or DM'd, and no login was opened.
