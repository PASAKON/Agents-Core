# task-b6a79000 report: BL TikTok comment reply (Part A done, Part B built; READ side rebuilt from the real page, iteration 1 + 1b)

Date 2026-12-15. Worker: Developer (Sonnet 5.5). Branch `agent/developer-task-b6a79000` (PR #913).

## Summary

The `desktop_ops` safety kit and `tools/bl_comment_reply.py` pass 369 offline tests (52 kit, 290 tool, 27 in a headless browser
against a fake Studio page). Iteration 1 and 1b rebuilt the comment READ side from the CTO's real capture: data comes from the
page's own `commentsV2` responses (never replayed), selectors come from the real DOM skeleton, a stale-selector guard exits 6,
Delete is an absolute never-click, and the four classification bugs from the real EP72 dry run are fixed and pinned.
Live mode (replies, likes, first DMs behind a separate gate) is built, OFF, never run. This session never touched the real page.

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
3. **"Exness มีคืน space ด้วยหรอครับ" was `general`.** A question about the rebate, the spread or a broker is interest (`question:<topic>`).
4. **Misspellings must keep matching.** Kept and pinned.

All test text and handles are synthetic; the real comments are not in the repo.

## Risky-logic check (guard removed, test must fail, guard restored)

The 17 mutations from the first round stand. This round added 15 more on the new guards, each restored after its run (`git status` clean afterwards). All 15 made a test fail:
stale: zero rows, stale: no capture; Delete regex; more-menu veto; `_click` skips the veto; `click_nav` skips its veto; engine does not stop on `NeverClick`; replies attach without the parent/URL rule; own-cell scope removed; exact window shrunk; near window made huge; keyword argument still DMed; interest ignores arguing; topic question not interest; similarity guard off.
One survived the first time (the near window made huge): the test computed its sleep from the constant it was checking. I changed the test to a literal and it now fails under that mutation.

## Not done / not verified

- **This session did not run against the real page** (the CTO re-runs the real dry run). The READ side matches a fake page built from the skeleton. The real page can still differ.
- **Reply-response shape was never captured.** Replies attach by a parent field or by a request URL that contains the parent's id. If the real reply request does not carry the parent's id and its comments have no parent field, every thread stays `replies_not_loaded` (unsure) and the daily card fills up. That is the safe direction; the capture will show which rule to use.
- **Paging.** It is assumed that scrolling the last comment cell makes the page load the next 20 (the CTO's note says so). If not, the tool returns the first page only and the table says so by its count.
- **The liked heart.** The skeleton has no `aria-pressed`, so `is_liked` returns "unknown" and a live like never fires.
- **Reply box, send button, the DM pages**: unchanged guesses, never on the real page.
- **The model was never called** (no key in this session); the slug is unverified; cost per comment unmeasured.
- Cards were built, never sent. A worker does not raise cards.
- **Live mode is OFF and was not run.** Nothing was clicked, liked, replied or sent, on any real page. No login was opened.
