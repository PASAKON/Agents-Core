# BL TikTok comment reply: design and Part A (task-7900916b evidence, finished in task-b6a79000, 2026-12-15/16)

STATUS: **Part A done, Part B built and tested offline. The READ side and the REPLY ACT have now been
re-proved on the real page; nothing has been posted, liked, DM'd or logged in.**
- Code: `tools/bl_comment_reply.py`, kit `tools/desktop_ops/` (design: `docs/design/desktop-ops.md`).
- Tests: `tests/test_bl_comment_reply.py`, `tests/test_bl_comment_reply_page.py`, `tests/test_desktop_ops.py` (offline).
- Report: `docs/reports/task-bl-comment-reply/REPORT.md`. Sample dry run: `docs/reports/task-bl-comment-reply/dryrun.md`.
- Nothing was posted, liked, DM'd or logged in. Only public doc pages were read for Part A; the reply act was
  probed on the live page read-only (one Reply click to open the editor, cleared again, never Enter, never Send,
  never Delete) — see "How the tool replies".

## Part A recommendation (read this first)

| Job | Route | Why |
|---|---|---|
| Read our comments | Browser Home `tiktok-bl` (read only) now. The Business API "Get Business Comment" later. | The Studio session already exists. The API needs an app, an access form and the owner's authorisation (the CEO's tap). |
| Reply to and like a comment | **Computer use** (this tool), live OFF until the CEO says yes | No scope in the Content Posting app can do it. The Business API has organic comment endpoints, but they were not read in full and need an application. |
| First DM to a commenter | Official route does **not** allow it (customer must message first, per third-party sources). The CEO's 15 Dec addendum asks for a script. It is built, **dry run only, live OFF**, behind its own gate and its own card. | See "DM rules". This reverses his earlier "chat via API only", so it needs his own tap. |
| Conversation after the first DM | SendPulse webhook into the care pipeline, then LINE OA `@mooniex` | See "Inbox to care AI". |

The one real risk of the computer-use route is the account, not the code: TikTok's Integrity and
Authenticity guideline (search summary, not re-read) bans scripts that write comments. The tool
shrinks the exposure (human pace, daily caps, quiet hours, a stop on any warning, one DM per user
ever) but cannot remove it. A ban on @black_liquidity costs more than the comments earn. That is the
CEO's call, and the live gates are built so that nothing runs until he taps.

## How the docs were read
- `business-api.tiktok.com` pages are JS shells. `WebFetch` returns only the page title. A headless Chromium run (no login, no cookies, public pages only) rendered them. Script and text were kept in the scratchpad, not committed.
- `developers.tiktok.com` pages were read through WebFetch by a delegated reader (not re-checked by me).
- Two search-engine summaries and some vendor pages (Sleekflow, Respond.io, Chatwoot, Wati) gave the DM window details. Those are third-party. They are marked below.

## Risk 1: route

### TikTok for Developers (the app behind tools/tiktok_post.py)
Source: https://developers.tiktok.com/docs/en/tiktok-api-scopes (full scope table).
- Scopes listed: `user.info.basic`, `user.info.profile`, `user.info.stats`, `video.list`, `video.upload`, `video.publish`, `video.manage`, `video.collab`, `portability.*`, `research.*`, `discovery.cml.read`, `local.*`, `minis.public.upsert`, `smb.*`.
- **No scope reads, replies to or likes comments. No scope sends DMs.** `portability.directmessages.*` only exports a user's DM data.
- Display API returns `comment_count` only (https://developers.tiktok.com/doc/tiktok-api-v2-video-query). No comment text.
- Unaudited Content Posting clients: private viewing only, 5 users per 24 h (https://developers.tiktok.com/doc/content-sharing-guidelines, https://developers.tiktok.com/doc/content-posting-api-get-started).
- App review: no review time stated; needs a demo video and per-scope text (https://developers.tiktok.com/doc/app-review-guidelines).
- **Conclusion: the existing "MoonieX Poster" app cannot do comments, however its scopes are changed.**

### TikTok API for Business, organic "Account Comment" family (official, rendered)
Source: https://business-api.tiktok.com/portal/docs/get-comments-on-an-owned-video/v1.3
- `GET https://business-api.tiktok.com/open_api/v1.3/business/comment/list/`
- Params: `business_id`, `video_id`, `comment_ids`, `status` filter (ALL / PUBLIC / HIDDEN), `cursor`, `max_count`. The page warns it can return fewer than `max_count` even when `has_more` is true.
- Response fields that matter to us: `comment_id`, `parent_comment_id` (only on replies), `owner`, `liked` ("whether the user who posted the video has liked the comment"), `status`, `text`, a per-app user id.
- Hidden comments are included in the list.
- Other organic endpoints exist (from a search summary of the docs, bodies NOT read by me): `/business/comment/reply/list/`, `/business/comment/create/`, `/business/comment/reply/create/`, `/business/comment/like/`, `/business/comment/hide/`, `/business/comment/delete/`. Scope names "Get Business Comment" and "Manage Business Comment". Verify on the rendered pages before building.
- The permission-scope page (https://business-api.tiktok.com/portal/docs/permission-scope/v1.3) lists a "Business Comment" group and a "Get Business Comment" scope.
- **Trap: do not confuse with Ad Comments.** The page "Reply to a comment" (https://business-api.tiktok.com/portal/docs/reply-to-a-comment/v1.3) is `POST /open_api/v1.3/comment/post/` for ads. It needs `advertiser_id` and `ad_id` and scopes "Read Comments" / "Write Comments". It is not the organic reply endpoint.
- Account and access (search summary of https://business-api.tiktok.com/portal/docs/get-started/v1.3, body NOT read): a TikTok for Business account, a developer registration, an app, and owner authorization. From 2026-03-20 an "Accounts API Access Application Form" is needed before an app that requests "TikTok Accounts" scopes. Rendered text is saved in the scratchpad; re-read before relying on it.

### Browser automation
- TikTok Community Guidelines, Integrity and Authenticity (https://www.tiktok.com/community-guidelines/en/integrity-authenticity, from a search summary): prohibits automation tools or scripts built to bypass its systems, and bots or scripts writing comments. Penalties include banning the account.
- Read-only pull of our own comments already exists as a pattern: `tools/bl_tiktok_watch.py`, and `tools/bl_studio_pull.py` (branch `origin/cgo/bl-studio-pull`, commit 15581d7f). It uses Browser Home `tiktok-bl`, CDP 127.0.0.1:9282 on Contabo, a signed-in @black_liquidity Studio session (verified live 2026-11-26), and a home lock. Reading needs no new login if that session is still signed in.

## Risk 2: DMs, the rules (partly verified)

What TikTok's own pages say:
- "TikTok Business Messaging API is now in Open Beta in APAC, LATAM, METAP, and North America", with webhook events through the Webhooks API (https://business-api.tiktok.com/portal/docs/business-messaging-api/v1.3). Thailand is APAC. This is the only official DM route found.
- The developer-scope table lists no scope that sends a DM. `portability.directmessages.*` only exports a user's own DM data.

What only third parties say (Sleekflow, Respond.io, Chatwoot, Wati, ChatMakky; **NOT verified on a TikTok page**):
- The customer must message first. A business cannot open a thread.
- The window is 48 hours from the customer's last message, with about 10 business messages inside it.
- No video or voice from the business.
- Access needs an application in the TikTok developer portal. The EEA, CH and UK are excluded.
- Pricing note (wiki `research/2026-12-15-tiktok-dm-automation-tools-pricing.md`): the API has no per-call fee. SendPulse is free to 500 subscribers (the CEO chose it, card Q-20261215-1510-c1b9).

Plain answer: **on the official route we cannot message a commenter first.** The CEO's addendum asks
for a script that does it from the Studio inbox. What that means in this tool:

- Built and **off**: `--live-dm` (env `BL_COMMENT_REPLY_DM_LIVE=1`, file `<state>/LIVE_DM_APPROVED` holding his own `Q-...` id). The comment gate does not open it.
- Who gets a DM (decided in the dry run, shown in the "would DM" column): a comment that matches a registered keyword, or clearly shows interest ("สนใจครับ", "ขอรายละเอียด"). Never a general, negative, troll, spam, scam-accusation or political comment. A negated interest ("ไม่สนใจ") never counts.
- One first DM per user, ever: the ledger row `user:<handle>` / `dm` is unique for the life of the account, and a skipped or refused DM is recorded under the same key.
- The live thread is read before anything is typed. An existing thread, DM settings that block us, or an unreadable thread each means skip and log. The dry run only lists the conversation list; it cannot prove a thread is empty (the list shows display names), so "none found" there is not a promise.
- A DM goes only to a user we just replied to in the same run.
- Pace: 3 an hour, 12 a day, gap 75 to 260 s, quiet 00:00 to 07:00 Thai. A capped user is not recorded, so they can get the DM on a later run.
- Any TikTok limit or warning stops the account for the Thai day and builds one card.
- Text: built from the CMO Inbox block plus one fixed question (which broker, roughly how many lots a month). No model writes a DM. At most 2 messages of at most 600 characters (the 600 is our guess, **UNVERIFIED**: no TikTok page states a DM length limit). No %, amount, promise, link or broker name. Four openers rotate so no two DMs are byte-identical.
- The first DM never contains a money word, because the same words make the care pipeline hold the whole conversation (next section).

## Risk 3: Inbox to care AI

What exists (read: `tools/care_runner.py`, `lib/care/pipeline.py`, skill `CARE_Rules_MoonieX`, `docs/design/mooniex-care.md`):
- The care system answers **LINE OA @mooniex only** today. Inbound rows come from the ClaudeFlow `public.care_queue` (`account_slug='mooniex'`). Every outbound text goes 100% through `care_outbox` and the winbox OA Manager script. No LINE Push or Reply API.
- `CareGate` accepts 1 to 5 plain-text bubbles. `HOLD_RE` in `care_runner.py` holds any text with a money word (`รีเบต`, `rebate`, `%`, `บาท`, `$`, `QR`, `เลขบัญชี`, `ถอน`, `ฝาก`, `usd`, `thb`, ...) and escalates it to COO. The BL tool's `MONEY_RE` is the same pattern (a test asserts they are equal).
- The skill's HARD rules that bind anything we say to a BL lead: never state a rebate percentage or an amount; rebates only under the MoonieX IB network; never advise a second account to dodge a broker restriction; escalate money, plans and promises at once.

How a BL Inbox message reaches it (the shortest connection, a proposal, **not built, not tested**):
1. The commenter replies to our first DM (or DMs us after the public reply). SendPulse (or the Business Messaging webhook) receives it.
2. A TikTok conversation is not a LINE conversation, and the care pipeline has no TikTok sender. So the conversation should **move to LINE**: the flow asks the lead for the broker and lots, then invites them to `@mooniex`. The CMO Inbox blocks do **not** do that today (they carry the checklist or table text and no LINE invite), so this step is new copy for the CMO and COO to write, not something already in place. From there the existing pipeline applies unchanged, including `HOLD_RE` and the COO escalation.
3. The alternative, a TikTok platform inside `care_queue` plus a TikTok sender next to `care_outbox`, doubles the number of channels the care bot must obey the CARE rules on. Not recommended before the first 50 real conversations show the volume.

Consequences for this tool: the public comment says only "tap Inbox"; the first DM asks only broker and lots; every word about money happens on LINE under the care rules.

## What the CEO must do (nothing below was done by this task)

In this order. Each line is one tap or one login; none has been raised as a card yet. The C-level or PH that owns the run raises them.

1. **SendPulse login.** The old SendPulse account needs a login (relay request rq-64fec4a7 from card Q-20261215-1510-c1b9). Without it nothing after the first DM can answer.
2. **TikTok Business OAuth** for @black_liquidity (only if the API route is wanted later: comment read, Business Messaging). Not needed for the computer-use route.
3. **Approve the dry run.** Read `docs/reports/task-bl-comment-reply/dryrun.md` (a SAMPLE built from made-up comments; the real one needs step 4) and the daily "unsure" card. Say which keyword intents are live (the registry marks `rebate` live; `checklist` and `explainer` wait for his OK).
4. **Launch the `tiktok-bl` Browser Home** on Contabo (port 9282), signed in as @black_liquidity. It was **stopped** when this task ran, and "stopped" cannot prove "signed in", so the real comments were not read. If a login is needed it goes through relay-login, never typed by an agent.
5. **First-DM enable card** (built by `--dm-card-out`, job `bl-first-dm-enable-black_liquidity`): his own tap, because it reverses "chat via API only". The risk line on the card says so.
6. **Open the live gates**, only after 3 to 5: write `<state>/LIVE_APPROVED` (the `Q-...` of step 3) and set `BL_COMMENT_REPLY_LIVE=1`; for DMs also write `<state>/LIVE_DM_APPROVED` (the `Q-...` of step 5) and set `BL_COMMENT_REPLY_DM_LIVE=1`. `<state>` is `state/bl-comment-reply/` (git-ignored).
7. **First live run is supervised**: `--limit 1` (one comment, so at most one reply, one like and one DM), someone watching. The comment READ was rebuilt from the real page's skeleton and its own responses (see "How the tool reads Studio"); the REPLY ACT's trigger, composer and send control were re-proved on the real page on 2026-12-16 (see "How the tool replies"). What has never touched the real page: the moment after the send click (so the verify step is the first thing a live run really exercises), and the liked heart (the real DOM exposes no `aria-pressed`, so `is_liked` answers "unknown" and a live like will not fire).

## How the tool reads Studio (CTO iteration 1 and 1b, 2026-12-15)

The first real dry run found the old guessed selectors matched nothing. The read side was rebuilt from what the CTO captured.

**Data comes from the page's own responses, not the DOM.** Studio loads comments with `GET /tiktokstudio/api/web/commentsV2`, a **signed** request (`X-Bogus`, `_signature`). The tool never makes that request, never replays it and never touches a signature: no `page.request`, no `fetch`, no route rewriting. A test reads the driver's code (its AST, docstrings removed) and fails if any of those appear. The driver only does `page.on("response")`, keeps the responses whose path starts with `/tiktokstudio/api/web/comment`, and parses them later (a 200 whose JSON has a `comments` list). To get older comments it scrolls the last comment cell into view, as a person does, and waits for the page to ask by itself (20 per page, `hasMore` ends it, `--max-pages` caps it, default 12).

**Fields** (commentsV2): `commentId`, `text`, `createTime`, `hasCreatorLiked`, `likeCount`, `replyCount`, `user{uniqueId, nickname, uid}`, `item{itemId, desc, commentCount}`. The clip is chosen by `item.itemId` (`--item-id`, repeatable) or by its caption (`--clip-title`, matched against `item.desc` after Thai normalisation). This replaces the old click on a clip title. A capture with no clip information passes a title filter, because it cannot be told apart.

**Replies.** For a comment with `replyCount > 0` the tool clicks the page's own "view N replies" control (found by its text, and only a control that starts with view/show/see/ดู/แสดง) and reads the response. A reply attaches to its parent only when it names that parent, or its response answered a request whose URL carries the parent's id; a list page the page fetches meanwhile is dropped, never attached. A thread that cannot be loaded leaves `replies_loaded = False`, and `classify` turns that into `replies_not_loaded` (unsure, on the daily card): the tool never treats "could not read the replies" as "nobody answered".

**Selectors.** `SEL` holds a tuple per key, newest first, built from the skeleton (`components_CommentCell_FlexColumn` that directly holds a `components_MessageCell_FlexColumn` is a row; the empty nested CommentCells are not). `pick()` takes the first that matches; the old guesses stay only as fallbacks. The Reply and Delete containers share one class, so they are told apart by their **text**, and a Reply or a heart is looked up inside the row's own message column so a reply thread opened underneath cannot supply a second "Reply".

**Stale-selector guard (exit code 6).** Zero rows on a signed-in page, rows with no readable @handle, or rows on screen with no response captured raises `SelectorsStale`. `main` prints `SELECTORS STALE: ...`, writes no table, and exits 6. An empty source is `NO COMMENTS` (exit 1), a clip filter that matches nothing is `NO MATCH` and names the clips it did read. Never a silent empty table.

**Delete is an absolute never-click.** Every click the driver makes goes through one method, `StudioDriver._click` (a test counts the raw `.click(` calls in the class: exactly one). It first vetoes any control whose text, aria-label or title says delete / remove / ลบ, and any control inside the comment's more-menu (which holds Delete and Hide). `click_nav` vetoes first too. The `Driver` protocol has no delete method. If any driver call raises `NeverClick`, `run_live` marks the row unsure, stops the whole run (`stopped = never_click_refused`) and acts on nothing else. No flag, mode or gate opens it.

### The four problems found in the first real dry run (27 comments, `--no-model`)

| # | What happened | Fix | Test |
|---|---|---|---|
| 1 | Eight plain "คืนสเปรด" comments were skipped as near-duplicates: the reply pool was too small | The pool is much wider (openers x bodies x endings, public rules checked on every combination) and the writer avoids texts close to the ones already chosen. The duplicate guard now targets copy-paste in a burst: a near-duplicate (similarity >= 0.85) only within 6 h, an identical text within 72 h; texts seen live on the page always count. The kit's own default (14 days) is unchanged for other consumers | `TestEightPlainKeywordComments`, `TestDuplicateWindows` |
| 2 | An argumentative comment ("... จะกินค่าต๋งตรงไหน ...") got `would_dm = True` | A comment that argues or criticises is never DMed, whatever else it says (`is_argumentative`; interest never counts when it argues). A keyword comment that argues still gets the polite public invite, with no DM draft, and the table says `no (argumentative: ...)` | `TestArgumentativeNeverDmed` |
| 3 | "Exness มีคืน space ด้วยหรอครับ" was `general` | A question about the rebate, the spread or a broker is interest (`question:<topic>`). A statement, a bare broker name, an off-topic question, or a critical question is not | `TestQuestionAboutRebateSpreadOrBroker` |
| 4 | Misspellings (คืนสเปรต / คืนเสปรด / คืนสเปด) matched | Kept. Pinned by a test so no later change loses it | `TestMisspellingsStillMatch` |

Every test text and handle is synthetic. The real comments are never copied into the repo.

## How the tool replies (CTO iteration 2, 2026-12-16: probed on the live page)

The first live attempt posted nothing and stopped at `verify_failed TimeoutError`. The read side was fine (18 comments
read in the same run); the ACT side had only ever been guessed. `post_reply` clicked what it believed was Reply, then
looked for a composer and a send button the page does not have under those names. A read-only-plus-Reply pass on the
live page (contabo:9282, the tool's OWN tab over CDP — the CTO's page was never navigated, clicked or closed) proved the
three facts the code now uses. Rules kept throughout: no Enter, no Send/Post, no Delete, no like, no DM, and everything
typed was cleared again. The raw dumps live outside the repo; only selector names and structure are recorded here.

| Step | What the live page really does | Selector tried first now |
|---|---|---|
| Trigger | The row's own message column holds three `components_MessageCell_Container` cells, all `cursor:pointer`: the author, Reply and Delete. Clicking the **Reply cell** mounts an inline editor; clicking it AGAIN closes that editor — it is a **toggle**. Two clicks in a row therefore leave the row looking byte-identical, which is what an earlier probe read as "clicking Reply changes nothing". | `div[data-tt="components_MessageCell_Container"]:text-is("Reply")` |
| Composer | The editor is `components_CommentInputEditor_FlexRow`, mounted **inside the row's own message column** (row → `MessageCell_FlexRow` → `MessageCell_StyleOverwrite` → `CommentInputEditor_FlexRow`), holding a plain **`TEXTAREA`** with `placeholder="Reply to comment"`. It is not a contenteditable, and while the editor is closed the page holds **zero** textareas (its only other input is the SearchBar `<input>`). | `textarea[placeholder="Reply to comment"]` |
| Send | An empty editor holds two icon buttons (emoji, mention) and **no send control at all**. Typing into the box adds a third: `components_CommentInputEditor_TUXButton` (`TUXButton--primary`). It carries **no text and no aria-label**, so every text-based guess (Send / Post / ส่ง / โพสต์) matched nothing — the click then waited out Playwright's 30 s default and threw the bare `TimeoutError` the CTO saw. Clearing the box removes the control again. | `button[data-tt="components_CommentInputEditor_TUXButton"]` |

How each was proved, in the same tab, with a `MutationObserver` on the body plus an editable-element inventory taken
before and after the click:

1. **Trigger.** The row's own column was enumerated: exactly three `components_MessageCell_Container` cells, cursor
   `pointer`, texts author / Reply / Delete. Clicking the Reply cell's span: `row.outerHTML.length` 10217 → 13226 and
   textareas 0 → 1. Clicking it a second time: back to 10217 and 0. Clicking the author cell: no change.
2. **Composer.** With the editor open, the page held exactly 1 visible textarea (2 editable elements in total: that
   textarea and the SearchBar input), `placeholder="Reply to comment"`, measured at the row's own column, with
   `closest('div[data-tt="components_CommentCell_FlexColumn"]')` truthy — so a row-scoped lookup finds it.
3. **Send.** An editable-element list taken with the box empty held 2 buttons inside the editor (both `icon-button`, no
   `data-tt`, no label). After typing a synthetic string it held 3, the new one being
   `button[data-tt="components_CommentInputEditor_TUXButton"]` with class `TUXButton TUXButton--primary`, empty text,
   null `aria-label`, no `disabled` attribute, right of the other two. After `fill("")` the box read empty and the
   button was gone again. Nothing was ever clicked but Reply; the send control was never pressed.

What the code does with that: `SEL` gains `reply_trigger` and `editor`, and `composer` / `send_btn` are rebuilt with
those hooks first (the old text-based guesses stay last, and a bare "any button" is deliberately not a candidate — it
would be a coin flip between the send, emoji and mention buttons). `post_reply` is one **named step** at a time:
use an editor that is already open instead of clicking Reply shut; clear a leftover draft; wait for the composer;
prove the text landed in the box; then wait for the send control that appears *because* the text is there; then click
it. Any step that does not happen raises `StepFailed` — a `RuntimeError` naming the step, the `SEL` key and every
selector tried — including a click that runs out of time. `run_live` puts that message (not just the class name) into
its log line and the ledger row, so the next failed run says which step was missing instead of `verify_failed
TimeoutError`. Nothing in the reply path presses Enter: TikTok posts on the send control only, and a test reads the AST
of `post_reply` to keep `keyboard` out of it.

**The list is virtualised, so a row is found by what it says, never by where it is (iteration 3, 2026-12-16).** Only a
window of the comment rows is in the DOM (12-17 of 18 in the measurements), and opening the reply editor makes the list
re-render: the row's index moved from 9 to 8 while the editor sat in the right row. The first live run stopped at
"nothing on the page matched SEL['composer']" because the code kept a `rows.nth(i)` locator, which Playwright re-resolves
on every call, so after the Reply click it pointed at another row. The rules the code now follows:
- every look re-finds the row by @handle + text (`_row_for`); `post_reply` scrolls an undrawn row into the DOM
  (`_find_row`, down then up, bounded) instead of refusing;
- Reply, composer, send and heart are each turned into ONE element and proved by a DOM walk (`_owns`) to sit in that
  comment's row before they are clicked or typed into, so a click can never reach a neighbour's row;
- the open is idempotent (`_open_reply_editor`): composer already in the row -> no click (Reply is a toggle); else one
  click, up to 5 s for the composer, a fresh look, and only if it is still absent one more click and 5 s; then
  `StepFailed` with a census (textareas on the page, in the row, rows rendered).

**Which tab the driver drives.** `StudioDriver._pick_page` (proved 2026-12-16, when a probe's stray profile tabs left
the Studio page at index 1): the page whose URL is the Studio comment page, else any `tiktok.com` tab, else the first,
else a new one. Never `ctx.pages[0]` blind — a stray tab would otherwise become the page every reply runs against, and
the failure would look like a broken selector.

Still unverified on the act side: what the page does **after** the send click (does the editor close? does the row's
reply count change at once?) — that needs a real post, which only the CTO's supervised first live run may make. The
verify step therefore still reads the thread back (`_our_reply_visible`), and keeps failing closed.

## How the reply editor is opened now (CTO iteration 4, 2026-12-16)

The CTO's tab ignored every click on Reply on `/tiktokstudio/comment`. The cause is not known (static reading of Studio's own bundle
cannot show it), so `post_reply` stopped betting on one click. Full account, selectors and evidence:
`docs/reports/task-bl-comment-reply/REPORT.md`, "Iteration 4". The rules the code keeps:

* **Two surfaces.** `account` = `/tiktokstudio/comment` (new design, one editor at a time, Reply is a toggle) and `video` =
  `/tiktokstudio/comment/<item_id>` (old design, per-comment editors). `--reply-surface auto` tries account first and the video page
  only when no mechanism opened the account editor and nothing was typed; the working surface is remembered. A comment with no usable
  item id (digits only) never leaves the account page. The post-level box on the video page (`components_PostInfo_CommentInput`) is
  a comment on the clip, never a reply: no selector reaches it.
* **One ladder per surface:** real click, then the page's own click handler fired without the mouse (`dispatch_event`, which a cover
  cannot swallow), then both again after a fresh load. Reply is a toggle: before EVERY step the composer is looked for inside this
  comment's row, and nothing is clicked while an editor is open.
* **Every control is proved to belong to the comment** (`_owns`: row found by @handle + text; on the old design by displayed name or
  nickname + text), whatever the mechanism. Delete is vetoed in `_click` for both mechanisms. `_click` is still the only raw `.click(`.
* **The act records what it did:** `driver.reply_trace` holds, per step, the tab's visibility and focus, the cell's size, the element on
  top at its centre, whether React holds an `onClick` there, the editor and textarea counts and the page's own errors. A failure puts
  that census first in the message, and `failure_note` keeps 700 characters so the ledger has it.
* **Never a signed request.** Everything is a click or typing in the page; no `fetch`, `page.request` or route rewriting (the AST test
  covers the driver class and its JS helpers).
* **`--probe-reply`** is the diagnostic: it opens one comment's editor per surface with the same ladder and prints the trace. It types
  nothing, sends nothing; with `--live` it types a throw-away line, looks for the send control, empties the box. Never clicks send,
  never presses Enter.

## What is not verified (so no one trusts it by accident)

- **Read side, verified against the CTO's read-only capture of 2026-12-14** (a DOM skeleton and the commentsV2 JSON, shape only): the `data-tt` hooks that name a row, its author, avatar, text, heart, Reply and Delete; the commentsV2 field names. A fake page built to that shape passes in a headless browser; the real page has not been driven by this code.
- **Reply act, verified against the live page on 2026-12-16** (the CTO's iteration-2 probe, redone by this worker): the
  Reply trigger is a toggle; the composer is a `TEXTAREA` with `placeholder="Reply to comment"` inside
  `components_CommentInputEditor_FlexRow` in the row's own column; the send control only exists while the box holds
  text. See "How the tool replies" for the measurements.
- **Still UNVERIFIED (iteration 4)**: why the CTO's tab ignored the Reply click; the per-video page and its selectors (read from the bundle, driven only on a synthetic page); whether its author name equals the handle or the nickname; the public video page route (not implemented).
- **Still UNVERIFIED**: what the page does after the send click (the editor closing, the row's reply count) — a real
  post is needed; the real page's paging behaviour (does scrolling the last cell load the next 20 on its own?); the
  response to "view replies" (nested or flat, which parent field, whether the request URL holds the parent's id: until
  it is seen a thread that cannot be matched stays `replies_not_loaded`, which is unsure, never "unanswered"); the
  liked-heart DOM (no `aria-pressed` in the skeleton, so `is_liked` returns "unknown" and a live like never fires);
  the conversation list, the profile Message button and a DM thread.
- The DM length limit (600 characters is a guess), the DM rate TikTok tolerates, and the warning texts (`has_limit_marker` matches a short list of English and Thai phrases written from memory).
- The Business Messaging API's real access terms, and the organic comment endpoints' bodies (named from a search summary).
- The model: `deepseek/deepseek-v4.1-flash-1017` is the slug set in the tool (override with `--model`). No key was available in this session, so it was never called. A wrong slug fails closed to the templates.
- Cost per comment with the model: unmeasured. `--max-usd` defaults to 0.05 and the tool stops before crossing it.
- Sub-replies (a reply to a reply) are skipped in v1.

## Inputs this tool reads (never hardcoded)

- Keywords: `/opt/MoonieXHQ/Projects/MoonieX/SomPong/docs/coo/tiktok-keywords.md` (COO's registry; the tool parses it every run). One documented exception: a short list of interest phrases ("สนใจ", "ขอรายละเอียด") lives in code because it is not in the registry. Recommend the COO add an "interest" row there.
- Inbox blocks: `knowledge/brand-knowledge/brands/black-liquidity/inbox-replies.md` (CMO). Only the Inbox column is used. The CMO's staff notes ("Promise: ...") are dropped before anything is shown or sent.
