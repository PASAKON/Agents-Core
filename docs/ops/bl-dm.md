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

---

## How to run

```bash
P=/opt/MoonieXHQ/Agents/Core/.venv/bin/python
S=/opt/MoonieXHQ/Work/bl-dm/state            # ledger + private.yaml live here, never in the repo

$P -m tools.bl_dm probe                      # ONE command, reads the inbox, sends nothing
$P -m tools.bl_dm probe --handle <handle>    # ... and reads that one thread, still sends nothing
$P -m tools.bl_dm defense-test "<text>"      # what would we answer, and why (offline, no browser)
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

### Browser selectors are the one unverified surface

`SEL` in `browser.py` holds each selector as a tuple (newest first, `pick()` takes the first that
matches), with TikTok's own `data-e2e` hooks first and class/aria fallbacks after. A selector that
matches nothing is reported `unreadable` — never guessed past. `probe` is the command that tells you
which one is stale; on 2026-12-17 a read-only probe against the live home connected fine (no login
wall, no captcha) and the conversation list returned **0 rows**, so the inbox selectors are the first
thing a live probe should settle (see §Open gaps).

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
3. **The inbox/DM selectors need a live probe** — `probe` on 2026-12-17 read 0 conversation rows.
4. `{xm_code}` and `{exness_link}` are not in `private.yaml` yet (only the file exists), so a closing
   script renders with the braces still in it; the defence path says so in `report` rather than
   inventing a code.

---

## Tests

```bash
/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_bl_dm.py
```

39 tests, no network, no browser, no real data: the driver is exercised against
`tests/fixtures/bl_dm/*.html` through a fake of the Playwright slice it uses (the fake records every
`type()` and `click()`, so "nothing was typed" is an assertion, not a claim). They cover the live
gate in every half-open state, the refusal to type into a thread that already holds a message, the
destructive-control veto (including a control whose `aria-label` hides `Delete`), media →
`needs_human`, intent conflicts, the ≤300-char split (fuzzed), pacing, and the dry run not spending
the one-shot.
