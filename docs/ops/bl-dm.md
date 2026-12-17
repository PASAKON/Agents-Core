# BL DM — direct messages after a comment (browser-only)

Task `task-8e071ee4`. Owner: CTO lane, project BLACK LIQUIDITY. Code: `tools/bl_dm/`
(`intent.py`, `ledger.py`, `browser.py`, `cli.py`), config `config/bl-dm.yaml`, tests
`tests/test_bl_dm.py` + `tests/fixtures/bl_dm/*.html` (synthetic), research
`research/2026-12-16-tiktok-personal-dm-limits-and-comment-reply-api.md`.

**Nothing here sends unless `--live` AND `BL_DM_LIVE=1` AND `<state>/LIVE_APPROVED` holds a `Q-...` id.**

---

## §Facts — what is actually possible (read this first)

### 1. Can a comment be answered by API? No. (CTO add-on, 2026-12-16 22:45 TH)

- **SendPulse has no comment endpoint at all.** Its published TikTok surface is DMs, contacts and
  bots only — `/contacts/send`, `/contacts/get`, `/bots`, `/chats`, `/flows`, `/triggers`; the send
  body is `{"contact_id": ..., "messages": [{"type": "text", "text": {...}, "reply_to":
  {"message_id": ...}}]}` and `"text"` is the only supported `type`. The single mention of comments
  is in the **trigger** schema (`media_ids`, `is_public_reply`, `replies`): SendPulse can *start a
  flow* when someone replies publicly, and the flow can answer **only in DM**. So it cannot reply to
  a comment, and it never could have fixed the broken Studio Reply button.
  Source: `https://sendpulse.com/swagger/tiktok/?lang=en` (OpenAPI, fetched 2026-12-16).
- **TikTok itself can reply to a comment — but not for a personal account.** Business Account API:
  `POST /open_api/v1.3/business/comment/reply/create/`, scope *TikTok Accounts > Account Comment >
  Manage Account Comment*, body `business_id`, `video_id`, `comment_id`, plus `text` or `image_uri`;
  siblings `/business/comment/list/`, `/business/comment/reply/list/`, `/business/comment/create/`.
  All need a **TikTok Business account** with an approved app. BL is **personal**
  (CEO Q-20261216-1544-4588), so this route is closed.
- **Therefore no `comments.py` was built**, and comment replies stay on the browser surface in
  `tools/bl_comment_reply.py` (task-b6a79000) — which this task reads but never edits.

### 2. SendPulse is out; DMs go through the Browser Home (CTO change, 23:00 TH)

`tools/bl_dm/sendpulse.py` and `tools/bl_dm/webhook.py` are **deleted** (they live on in commit
`c12cb6a4` if anyone needs the OAuth client back). `tools/bl_dm/browser.py` replaces them: Playwright
over CDP at `http://127.0.0.1:9282`, the one already-signed-in BL home, **never a new login**.

### 3. What TikTok allows a personal account to do (sourced)

- **A first DM to a non-follower is a message request, and there is exactly ONE per person, ever.**
  If they do not accept or reply — or they delete it — you can never message them again. This is why
  the ledger's one-shot rule is a database constraint, and why the pacing is 3/hour and 12/day.
- Friends (mutual follow) and accounts you follow reach the inbox directly; everyone else needs a
  request. A request is refused when they blocked you or set DMs to "Don't receive".
- **TikTok publishes no daily DM cap.** Community figures (10-20/day new, 40-60 established) are
  secondhand and unverified — the caps here are ours, chosen to be slow.
- The 48-hour / 10-message window belongs to TikTok's **Business** Messaging API and does not bind a
  personal account's web DMs. The ledger still counts it as a safety rail only.
- Detail, confidence and refresh date: `research/2026-12-16-tiktok-personal-dm-limits-and-comment-reply-api.md`.

### 4. The messages page is the Business Suite, and the chat lives in an IFRAME (CTO live probe, 2026-12-17 ~02:45 TH)

Measured on the real page, not read in a doc:

- `https://www.tiktok.com/messages` **redirects** to `https://www.tiktok.com/business-suite/messages?lang=en`.
- The chat UI is **inside an iframe** whose url starts
  `https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business...`. A driver that queries
  the top document reads **0 conversation rows** — which is exactly what the first probe did.
- The frame is slow: **12 s was not enough.** While it loads it holds only three header hooks —
  `top-dm-icon`, `inbox-icon`, `search-box`. Seeing only those three means *still loading*, never
  *empty inbox*, and the driver now treats it that way.
- The same Business Suite page carries a **Comments tab** (`data-e2e` values
  `social-switch-index-*-/comments`, `video-list-index-*-<video_id>`, `comment-index-*`). That is a
  possible comment-reply surface for the replier task one day — **recorded here, not built**, and
  `tools/bl_comment_reply.py` stays the only thing that answers comments.
- How the driver handles it: every `dm_*` selector is resolved through `page.frame_locator(...)`
  first (falling back to a `page.frames` scan matching the frame url) and only through the page when
  there is no such frame; `read_inbox`, `read_thread` and `send_dm` all go through that root.
  A frame that never finishes loading is reported as **unread** (`exists: None`, a refused read),
  never as "no messages", because a false "empty" would spend the one-shot message request.
- Typing (the CTO's own fix on this branch, from the comment replier's live lesson): each line goes
  in with **`page.keyboard.insert_text`**, not per-key `type()` — per-key typing drops Thai marks in
  TikTok's composers.

### 5. The live hooks, measured (read-only probe, 2026-12-17 ~07:20 TH, iter 3)

Re-probed with the pump fix. **The frame does render rows.** The numbers, and the three reasons the
first probe read 0 of them:

| What | Measured live |
|---|---|
| Frames on the Business Suite page | top (`/business-suite/messages`), the chat frame, and a video frame for the post that was open |
| Chat frame url | `https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business` |
| Chat frame **element** `src` | `/messages?allow_label=true&lang=en&scene=business` — **relative** |
| Conversation rows rendered | 26 `dm-new-conversation-item` in one read, 9 in another (the list renders a window, so the count moves) |
| Unread rows | 2 (`dm-new-conversation-unread`) |
| Frame appears | ~7 s after the redirect; rows ~9.5 s |
| Iframe count on the page | 2 |

Three causes found for the 0-row read, each now fixed and each covered by a test:

1. **The iframe's `src` is relative.** A selector demanding `tiktok.com/messages` matches nothing on
   the element; the frame is found by path (`/messages`), which covers both the relative `src` and the
   absolute `frame.url`. (`is_chat_frame_url`.)
2. **The frame is created late (~7 s).** A root resolved while it was still missing memoised as "the
   page itself" and never expired, so the driver read the top document for the rest of the run. A
   memoised *frame* is still kept; a memoised *page* is re-resolved on every call.
3. **The live row hooks are `dm-new-*`, not the guessed names.** `chat-list-item` / `ConversationItem`
   match nothing at all. The measured row:

```
div[data-e2e='dm-new-conversation-item']          # identity: data-conv-id="0:1:<uid>:<uid>", NO href
  div[data-e2e='dm-new-conversation-avatar'] > img
  p[data-e2e='dm-new-conversation-nickname']      # a DISPLAY NAME — no @handle anywhere in the row
  p[class*='SpanInfoExtract']                     # the last-message preview
  span[class*='SpanInfoTime']                     # the time
  div[data-e2e='dm-new-conversation-unread']      # badge, present only when unread
  svg[data-e2e='conversation-more-action']        # menu — never clicked
div[data-e2e='dm-new-chatbox']                    # the thread pane; empty until a row is opened
```

   So `read_inbox_rows` reports `conv_id`, `display_name`, `preview` and `unread`, and **`handle` is
   empty on real rows** — a display name is not a handle and the row has no href.
   Two traps in this list: three row elements carry `InfoExtract` in their class and the *first* match
   is an EMPTY time placeholder (the reader now takes the first non-empty match), and
   `dm-new-chatbox` exists but holds **no composer** until a conversation is opened.

**The chat XHRs, as shape only** (path + status + method + JSON top-level keys; no body, no value).
The probe matched 9 responses, all `GET 200`, and only two distinct endpoints:

| Path | JSON top-level keys |
|---|---|
| `/tiktok/v1/im/user/profile/` (×7) | `extra`, `log_pb`, `self_biz_info`, `status_code`, `status_msg`, `users` |
| `/api/im/spotlight/relation/` (×2) | `block_results`, `followings`, `has_more`, `max_time`, `min_time`, `next_req_count`, `status_code`, `status_msg` |

**No response whose path holds `im/` or `conversation` carried the conversation list** — the whole
point of the census. Either the list arrives over the WebSocket, or it arrives on a path outside that
filter. The census was therefore widened: it also keeps any `/api/…` or `/tiktok/v1/…` response whose
JSON top-level keys look like a conversation list (`conversation_list`, `conversations`, `chat_list`,
`message_list`, `messages`, `unread_count`), marked `matched_by: "json_keys"`, with a bounded body peek
(60 responses). The next probe run will name the call.

**Read-only, and how it was run.** The probe opens its **own tab** (`--reuse-tab` is the opt-out) so it
never navigates the page another session is working in — two TikTok Studio tabs were open on the home.
It types nothing and clicks no Send. Opening a conversation is deliberately **not** done: that marks
its messages read on the account, which is a write. `defense-test --inbox` matches on the row preview
for the same reason and says `match_is_preview: true`.

---

## How to run

```bash
P=/opt/MoonieXHQ/Agents/Core/.venv/bin/python
S=/opt/MoonieXHQ/Work/bl-dm/state            # ledger + private.yaml live here, never in the repo

$P -m tools.bl_dm probe                      # ONE command: reads the inbox, prints the selector
$P -m tools.bl_dm probe --handle <handle>    # census per frame, sends nothing. Exit != 0 if the
                                             # chat frame never finished loading.
$P -m tools.bl_dm defense-test "<text>"      # what would we answer, and why (offline, no browser)
$P -m tools.bl_dm defense-test --inbox --limit 5   # read the LIVE rows (read-only, own tab) and say
                                                   # what each preview would be answered with
$P -m tools.bl_dm offense --from-comment-ledger <bl_comment_reply ledger.sqlite3>
$P -m tools.bl_dm defense --handle <handle>  # plan an answer to one incoming thread
$P -m tools.bl_dm defense --inbox --limit 10 # ... or every unread thread
$P -m tools.bl_dm report                     # funnel by stage, first messages, needs_human list
```

Add `--live` to `offense` / `defense` to actually send; without it nothing is typed and nothing is
sent. `--state-dir` moves the ledger (default `/opt/MoonieXHQ/Work/bl-dm/state`; the code refuses a
state dir inside the repo).

**`offense` also needs `--intent <name>` today.** The comment replier's live ledger (`actions`) does
not record which intent a comment matched, so a `dm` row without an intent is reported as
`intent_unknown` rather than guessed at. See §Open gaps.

### The two gates on a live run

| Gate | What it needs |
|---|---|
| Live | `--live` **and** `BL_DM_LIVE=1` **and** `<state>/LIVE_APPROVED` holding a `Q-...` id |
| Pacing | ≤3 DMs/hour, ≤12/day, ≥90 s apart, nothing 00:00-07:00 TH (`config/bl-dm.yaml` → `pacing`) |

Both are enforced inside `browser.send_dm`, so no caller can skip them. `tools/desktop_ops/pacing.py`
is used when it is in the tree (task-b6a79000); until then `browser.check_pace` applies the same rule
from `config/bl-dm.yaml`. Quiet hours are Thai time.

---

## What each mode does

**OFFENSE** — one first DM per commenter the comment replier approved for a DM (`kind='dm'` rows).
It reuses the replier's own draft text when the row stores one (the approved wording), else the
intent's `offense_first_message` from the config. Every part is written to the ledger with the source
comment id, the intent, the exact text and `sent_at`.

**DEFENSE** — reads an incoming thread and either answers it or escalates it:

| Situation | Action |
|---|---|
| Image / sticker / video bubble | `needs_human` reason `image` — nothing is replied |
| No intent match at all | `needs_human` reason `no_intent` |
| Two specific intents at once | `needs_human` reason `intent_conflict:<a>,<b>` |
| One intent, no broker known | the intent's `defense_reply` |
| One intent + a broker named | that broker's `closing_scripts` step, with `{xm_code}` / `{exness_link}` filled from `<state>/private.yaml` at send time |
| Thread unreadable / DMs closed | `needs_human` — never a guess, never a retry loop |

A long incoming message is matched on the **whole** text, and a long outgoing script is split into
**≤300-char** messages, sent in order, 3-8 s apart, each part ledgered — the CEO's rules of
2026-12-17 (`CTO-FEEDBACK.md`).

**The funnel** (`ledger.conversations.stage`, monotonic — it never regresses):
`commented → dm_first_sent → replied → intent_matched → closing_sent → done`. `report` prints every
conversation with its stage, so nobody is dropped, plus the `needs_human` list with the reason.

---

## Files and state

| Path | What |
|---|---|
| `tools/bl_dm/intent.py` | Thai/English matching: exact, synonyms, misspellings, Thai tone/vowel tolerance, edit-budget fuzzy match, broker detection |
| `tools/bl_dm/ledger.py` | SQLite: `conversations`, `messages`; one-shot offense rule; funnel; `needs_human`; `private.yaml` placeholder rendering |
| `tools/bl_dm/browser.py` | the CDP driver: `read_inbox`, `read_thread`, `send_dm`, `probe`, pacing, live gate, the one click veto |
| `tools/bl_dm/cli.py` | `offense` / `defense` / `defense-test` / `report` / `probe` |
| `/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3` | the ledger (never in git) |
| `/opt/MoonieXHQ/Work/bl-dm/state/private.yaml` | `xm_code`, `exness_link` — filled in at send time only |
| `/opt/MoonieXHQ/Work/bl-dm/state/LIVE_APPROVED` | the CEO's `Q-...` id for live runs |

No customer name, handle, amount or code is in this repo. Scripts in `config/bl-dm.yaml` are marked
`[DRAFT]` and the CEO approves the wording before any live run.

### Selectors: the one surface that must be pinned live

`SEL` in `browser.py` holds each selector as a tuple (newest first, `pick()` takes the first that
matches), with TikTok's own `data-e2e` hooks first and class/aria fallbacks after. A selector that
matches nothing is reported `unreadable` — never guessed past, and never past a frame that was still
loading (see §Facts 4).

**`probe` is the one run that pins them.** Besides the inbox and an optional thread it prints, per
frame: the frame url, whether it is the chat frame, and a **census of every `data-e2e` value with its
count** (`chat_frame_census` for the frame it drove, `frames` for all of them, plus the top page's
`iframes` with their `src`/`title`). A census is attribute values and counts only — no message text,
no handle — so it is safe to paste into a chat or an issue. Exit code: `0` read, `1` could not read,
`4` signed out, `5` live gate refused.

```bash
# Acquire home:contabo:9282 automatically, read inbox + open ONE already-read conversation, go back:
$P -m tools.bl_dm probe --conv-id <data-conv-id> --out /opt/MoonieXHQ/Work/bl-dm/probe-conv.json

# Classify from the last peer message and write template draft replies ONLY to --out (outside repo):
$P -m tools.bl_dm defense-test --inbox --conv-id <data-conv-id> --out /opt/MoonieXHQ/Work/bl-dm/defense-test.json
$P -m tools.bl_dm defense-test --inbox --open-read --limit 5 --out /opt/MoonieXHQ/Work/bl-dm/defense-open-read.json
```

**Iteration 4 safety rules (CTO 2026-12-17):**
- Every live read (`probe`, `defense-test --inbox`, `offense --live`, `defense`) acquires `home:contabo:9282` via `tools/home_lock.py` before connecting to CDP and releases it in `finally` (exit code `2` if another owner holds the lock; pass `--lock-wait <sec>` to queue).
- Opening a conversation by `--conv-id` marks it read on the account, so **unread rows are refused by default** (`DmRefused: unread_refused`, zero clicks). Pass `--allow-unread` only when explicitly intended.
- `--out <path>` refuses any path inside the repository (`REPO_ROOT`): real names, handles and messages go only to the `--out` file (under `/opt/MoonieXHQ/Work`), while stdout prints a PII-free summary.
- `probe` and `defense-test` never type in the composer and never click Send (`typed: 0`, `sent: 0`).

---

## Open gaps (for the CTO)

1. **The comment ledger records no intent.** `actions` has no intent column, and a sent reply's
   `reason` is just `verified`, so `offense` cannot tell rebate from open-account by itself
   (`intent_unknown`, or pass `--intent`). A one-column change in task-b6a79000 (`intent`, or
   `dm_reason` in `reason`) closes this. Nothing sends without a resolved intent.
2. **No `dm` rows in the live ledger yet**, so offense currently has nobody to message: its 7 rows are
   `reply`×4 + `skip`×3. The replier writes a `dm` row only for a user it approved for a first DM.
   Keyword hits it deliberately did NOT approve (its `skip` rows read `matched '...'`) are counted in
   `keyword_matched_not_dmed` and left alone — DMing them is a policy decision, not mine: they were
   skipped for reasons (argumentative, unsure, already answered), and the DM is one-shot.
3. **The INBOX hooks are now pinned live (§Facts 5); the THREAD hooks are not.**
   `dm-new-conversation-item` / `-unread` / `-nickname`, `SpanInfoExtract` and `data-conv-id` are
   measured, so `probe` and `defense-test --inbox` read real rows. What is still unverified is
   everything inside an open conversation — the bubbles (`dm_bubble`), the composer (`dm_composer`)
   and the send control (`dm_send`) — because opening a conversation **marks its messages read on the
   account**, which is a write, and this iteration is read-only. `dm_send` in particular is a control
   that must never be clicked to find out what it is called: the CTO's next live run should open ONE
   conversation (ideally one already read) and re-run `probe --handle`, whose census then names the
   thread hooks.
   Related and unverified for the same reason: `read_thread` / `send_dm` still reach a conversation
   through `www.tiktok.com/@{handle}` + a Message button, which is the **profile** route. Live, the
   inbox row is a `div` that is *clicked* to open a conversation, and no row carries a handle — so the
   profile route is probably the wrong door for a conversation we already have, and the row click is
   the one to build next (by `data-conv-id`, so no handle is needed).
4. `{xm_code}` and `{exness_link}` are not in `private.yaml` yet (only the file exists), so a closing
   script renders with the braces still in it; the defence path says so in `report` rather than
   inventing a code.

---

## Tests

```bash
/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_bl_dm.py
```

55 tests, no network, no browser, no real data: the driver is exercised against
`tests/fixtures/bl_dm/*.html` through a fake of the Playwright slice it uses (the fake records every
`insert_text` and `click()`, so "nothing was typed" is an assertion, not a claim; it also queues
responses that are delivered only while a Playwright call pumps, so the sync-API trap is modelled).
They cover the live gate in every half-open state, the refusal to type into a thread that already
holds a message, the destructive-control veto (including a control whose `aria-label` hides `Delete`),
media → `needs_human`, intent conflicts, the ≤300-char split (fuzzed), pacing, and the dry run not
spending the one-shot. The Business Suite frame path has its own group: the redirect, reading through
the frame, waiting for a slow frame, a frame that appears only after the first look (the root-memo
trap), refusing a frame that never finishes loading (in the driver and in the CLI's exit code), typing
inside the frame, the probe census being text-free and shape-only (a body value never appears in it,
even when its key is kept), the response handler running only while a call pumps, the row count the
frame renders, the widened census catching a list on a path the documented filter misses, and
`defense-test --inbox` reading rows without printing the private partner code.

The fixtures model the shape **measured live on 2026-12-17** (`dm-new-conversation-item` rows with
`data-conv-id`, a relative iframe `src`, a display name instead of a handle) rather than an invented
one: the previous fixtures passed against `chat-list-item`, a hook the live page does not have.
