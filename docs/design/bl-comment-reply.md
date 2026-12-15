# BL TikTok comment reply: Part A evidence (PARTIAL, task-7900916b, 2026-12-15)

STATUS: **partial**. The usage limit stopped the task. Part A evidence is captured here. The Part A recommendation, Part B (`tools/bl_comment_reply.py`, tests) and `docs/reports/task-bl-comment-reply/REPORT.md` are NOT done.
Nothing posted, liked, DM'd or logged in. Only public doc pages were read.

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

## Risk 2: DMs (partly verified)
- Official: "TikTok Business Messaging API is now in Open Beta in APAC, LATAM, METAP, and North America", with webhook events through the Webhooks API (https://business-api.tiktok.com/portal/docs/business-messaging-api/v1.3). Thailand is in APAC.
- Third-party only (NOT verified on a TikTok page): a business can only reply to a user who messaged first; the window is 48 h from the user's last message; about 10 consecutive messages inside it. Sources: Sleekflow, Respond.io, Chatwoot, Wati help pages. Chatwoot says access needs an application in the TikTok developer portal.
- **Plain answer, unconfirmed on a TikTok page: we cannot message a commenter first.** The comment reply is the pull; the commenter DMs us, which opens the 48 h window.

## Risk 3: Inbox to care AI (not done)
- Read so far: `docs/design/mooniex-care.md` and `tools/care_runner.py`. The care system is LINE-only: inbound rows come from the ClaudeFlow `care_queue` (`account_slug`, `sender_id`, `message_type`, `payload.text`), the sender is the OA Manager browser script, and `HOLD_RE` holds any money word.
- Shortest connection (proposal, not tested): a TikTok Business Messaging webhook writes rows into `care_queue` with a new `platform`/`account_slug`. Sending would need a TikTok sender next to `care_outbox`. Not designed further.

## Still to do
1. Part A recommendation (draft: Business API organic comments, one authorised account; browser automation only as the read-only fallback).
2. Part B tool and tests. Inputs already settled: keywords load from `/opt/MoonieXHQ/Projects/MoonieX/SomPong/docs/coo/tiktok-keywords.md`; Inbox blocks load from `knowledge/brand-knowledge/brands/black-liquidity/inbox-replies.md` (main 236b1334); the public comment only invites the commenter to the Inbox. Fixture fields follow the organic list response above.
3. Add `state/bl-comment-reply/` to `.gitignore`.
4. `docs/reports/task-bl-comment-reply/REPORT.md`.
