# CTO feedback — task-b6a79000 (iter 8, 17 Dec)

The branch now holds iter 7 (merged from origin/agent/developer-task-b6a79000). You have no shell: write code + tests; the CTO runs them and the live reads.

- CEO confirmed in the app (Q-20261216-2101-b03f): accepted replies ARE visible; commentsV2 replyCount stays 0 for hours. Never treat "not visible" as "not posted". Keep iter 7 behaviour.
- A run without --clip-title read only the newest clip's 6 comments. Needed: walk BL's clips newest first, up to `--max-clips N` (default 10) and younger than `--max-age-days` (default 14), running the same classify/reply per clip and sharing the run's limit and pacing. Ledger key stays the comment id.
- How to reach a clip: the Studio comment page has a clip picker; read its DOM in tests/fixtures/bl_comment_reply/studio_page.html and the existing `open_comments(clip_title)`; reuse that per clip.
- Add offline tests (a fixture with 2 clips). Do not run --live. Write REPORT.md §Iteration 8.
