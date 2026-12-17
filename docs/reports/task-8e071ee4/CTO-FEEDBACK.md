# CTO feedback — task-8e071ee4 (iter 4, 17 Dec)

The branch is restored to your iter 3 tip (9ff426b2). You have no shell: write code + tests; the CTO runs them and every live read.

- Every live read takes `tools/home_lock.py acquire home:contabo:9282` first and releases it in `finally` (the comment replier shares this home).
- Build row-click by `data-conv-id`: open one conversation, read its messages (side, text, time, image yes/no), read the peer handle from the opened chat header/profile link, go back. Opening a chat marks it read: a `--conv-id` flag picks which one; default refuses unread rows.
- `defense-test --inbox`: per row, classify intent from the last peer message and write the draft reply it WOULD send (template, no model) into the report json. Real names/handles/messages go only to the --out path the CTO gives (under /opt/MoonieXHQ/Work), never into the repo.
- Never type in the composer, never send. Offline tests with a fixture of an opened chat. Write REPORT.md §Iteration 4.
