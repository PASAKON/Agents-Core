---
question: "Can a TikTok comment be answered by API (SendPulse or TikTok itself), and what are the DM limits for a PERSONAL TikTok account?"
date: 2026-12-16
asked_by: cto-af348bcd (task-8e071ee4; CTO add-on 16 Dec 22:45 TH, CTO change 23:00 TH)
refresh_after: 2027-01-15
confidence: MEDIUM
sources:
  - https://sendpulse.com/swagger/tiktok/?lang=en
  - https://sendpulse.com/integrations/api/chatbot/tiktok
  - https://business-api.tiktok.com/open_api/v1.3/business/comment/reply/create/
  - https://support.tiktok.com/en/using-tiktok/messaging-and-notifications/direct-messages
---

# Answer, in the order the CTO asked

## 1. Can SendPulse's TikTok API reply to a COMMENT? (CTO add-on, 22:45 TH)

**No. SendPulse has no comment endpoint of any kind — not read, not reply.**

The whole published TikTok surface of its chatbot API is DMs, contacts and bots
(`/contacts/send`, `/contacts/get`, `/bots`, `/chats`, `/flows`, `/triggers`). The
send body is `{"contact_id": ..., "messages": [{"type": "text", "text": {...},
"reply_to": {"message_id": ...}}]}` and `"text"` is the **only** supported `type`.

The single mention of comments is in the **trigger** schema, which covers public
replies on a post: `"media_ids"`, `"is_public_reply"`, `"replies"`. That means
SendPulse can *start a flow* when somebody replies publicly, and the flow can only
answer **in DM** — there is no "post a comment" call to answer with. So it cannot
fix the broken Studio Reply button either.

**TikTok's own API can reply to a comment — but not for us.** The Business Account
API has `POST /open_api/v1.3/business/comment/reply/create/` (scope *TikTok
Accounts > Account Comment > Manage Account Comment*; body `business_id`,
`video_id`, `comment_id`, plus `text` or `image_uri`) and sibling endpoints
`/business/comment/list/`, `/business/comment/reply/list/`, `/business/comment/create/`.
All of them need a **TikTok Business account** with an approved app. Black
Liquidity is a **personal** account (CEO, Q-20261216-1544-4588), so this route is
closed, and no `comments.py` was built. Comment replies stay on the browser surface
handled by `tools/bl_comment_reply.py` (task-b6a79000).

## 2. DM limits for a personal account (CTO change, 23:00 TH)

| Fact | Value | How it is known |
|---|---|---|
| Daily DM cap | **Not published by TikTok.** Community figures: ~10-20/day new accounts, ~40-60 established, up to ~100 for aged high-trust accounts | secondhand (operator blogs) — treat as a guess |
| Message request to a non-follower | **One per person, ever.** If they do not accept or reply — or they delete it — you cannot message them again | official rule, repeated by every source |
| Who lands straight in the inbox | friends (mutual follow) and accounts you follow | official |
| Who needs a request | followers you do not follow back, "people you may know", everyone else | official |
| Requests refused when | they blocked you, DMs set to "Don't receive", or you are banned from DMs | official |
| DM age | 16+; the 18+ setting is what decides whose DMs reach your inbox | official |
| Private account | someone you follow can message you only after they follow back | official |

**What this means for offense.** The people we DM after a comment are **not
followers**, so every first DM is a **message request** — and there is exactly one
attempt per person for the life of the account. A wrong first message is not
retryable, which is why the ledger's "one first DM per user per intent" is a
database constraint and why the pacing is 3/hour and 12/day rather than a burst.

**Not verified / open:** the 48-hour-and-10-message window belongs to TikTok's
*Business* Messaging API (see `2026-12-15-tiktok-dm-automation-tools-pricing.md`),
and does **not** bind a personal account's web DMs; no official personal-account
figure exists for outbound-per-conversation, so the ledger keeps that counter as a
safety rail only. The support page for DMs redirects to `tiktok.com/support` from
outside, so the "one request" rule above is secondhand-but-consistent, not a quote
we read ourselves.

---

## 3. The messages page, as measured on the live home (CTO probe, 2026-12-17 ~02:45 TH)

First-hand measurement by the CTO on the signed-in BL Browser Home, not a published
source — recorded here because no doc states it and it decides how the driver must read
the page:

| What | Measured |
|---|---|
| `https://www.tiktok.com/messages` | redirects to `https://www.tiktok.com/business-suite/messages?lang=en` |
| the chat UI | inside an **iframe**, url starts `https://www.tiktok.com/messages?allow_label=true&lang=en&scene=business...` |
| querying the top document | 0 conversation rows (the rows are in the frame) |
| the frame at 12 s | only the header hooks `top-dm-icon`, `inbox-icon`, `search-box` — i.e. still loading |
| the same page | a **Comments** tab: `social-switch-index-*-/comments`, `video-list-index-*-<video_id>`, `comment-index-*` |
| typing | per-key `type()` drops Thai marks in TikTok composers; `page.keyboard.insert_text` per line works |

So: an empty conversation list read before the frame finishes is a **load**, never an empty
inbox, and any comment-reply surface that might exist later on this page is a browser surface
(`tools/bl_comment_reply.py`), not an API — §1 above still holds.
