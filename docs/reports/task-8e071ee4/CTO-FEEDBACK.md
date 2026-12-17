# CTO feedback — task-8e071ee4 (iter 4, 17 Dec)

The branch is restored to your iter 3 tip (9ff426b2). You have no shell: write code + tests; the CTO runs them and every live read.

- Every live read takes `tools/home_lock.py acquire home:contabo:9282` first and releases it in `finally` (the comment replier shares this home).
- Build row-click by `data-conv-id`: open one conversation, read its messages (side, text, time, image yes/no), read the peer handle from the opened chat header/profile link, go back. Opening a chat marks it read: a `--conv-id` flag picks which one; default refuses unread rows.
- `defense-test --inbox`: per row, classify intent from the last peer message and write the draft reply it WOULD send (template, no model) into the report json. Real names/handles/messages go only to the --out path the CTO gives (under /opt/MoonieXHQ/Work), never into the repo.
- Never type in the composer, never send. Offline tests with a fixture of an opened chat. Write REPORT.md §Iteration 4.

## CTO iter 5, 17 Dec — your iter 4 tests: 3 fail, 62 pass (CTO ran them)
```
E       AssertionError: assert [('peer', 'in...09:02', True)] == [('peer', 'in...9:02', False)]
E         
E         At index 0 diff: ('peer', 'in', '', '09:00', True) != ('peer', 'in', 'สวัสดีครับ อยากถามเรื่องรีเบต', '09:00', False)
E         Use -v to get more diff
tests/test_bl_dm.py:1441: AssertionError
E       KeyError: 'intent'
tests/test_bl_dm.py:1542: KeyError
E       KeyError: 'intent'
tests/test_bl_dm.py:1575: KeyError
FAILED tests/test_bl_dm.py::test_row_click_by_conv_id_opens_read_chat_reads_messages_handle_and_goes_back
FAILED tests/test_bl_dm.py::test_cli_defense_test_inbox_conv_id_classifies_last_peer_message_and_writes_out
FAILED tests/test_bl_dm.py::test_cli_defense_test_inbox_open_read_opens_read_and_refuses_unread
```
- Peer bubble with an avatar <img> reads text "" and has_image True: the bubble text is dropped when media is detected, and something in `_media_kind`/`_MEDIA_SEL` (not `_has_non_avatar_image`, which returns False here) flags the avatar. Trace it against tests/fixtures/bl_dm/chat_opened.html with the fake matcher in tests/test_bl_dm.py; never drop text because an image is present.
- The two KeyError intent failures follow from the empty text. Fix, keep everything else. Write REPORT.md §Iteration 5.

## CTO iter 6, 17 Dec — 66/66 tests pass; live read finds 0 rows
CTO live runs (same home, minutes apart, both rc=0, nothing typed or sent):
- `probe --cdp-url http://127.0.0.1:9282` → chat frame `/messages?allow_label=true&lang=en&scene=business` found, `dm-new-conversation-item: 26`, `unread: 2`.
- `defense-test --inbox --open-read --limit 30 --cdp-url http://127.0.0.1:9282 --out …` → `row_count 0, opened_count 0`.
So `defense-test --inbox` does not use the path `probe` uses (frame by URL path + the 30 s pumped wait for the first row). Make both go through ONE function (the probe's), add a test that fails if defense-test's read skips the frame wait, and keep the unread refusal. Write REPORT.md §Iteration 6.

## CTO iter 7, 17 Dec — 68/68 pass; live: rows now read, the row click times out
```
  File "/opt/MoonieXHQ/Agents/Core/worktrees/mooniex-agents__developer__task-8e071ee4/tools/bl_dm/cli.py", line 827, in _defense_test_inbox
    state = browser.read_conversation(row_conv_id, allow_unread=False)
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/opt/MoonieXHQ/Agents/Core/worktrees/mooniex-agents__developer__task-8e071ee4/tools/bl_dm/browser.py", line 1148, in read_conversation
    self._click_conv_row(target_row, conv_id)
  File "/opt/MoonieXHQ/Agents/Core/worktrees/mooniex-agents__developer__task-8e071ee4/tools/bl_dm/browser.py", line 1067, in _click_conv_row
    raise StepFailed(
tools.bl_dm.browser.StepFailed: click on conversation row '0:1:<id>:<id>' did not happen (TimeoutError)
```
- `_click_conv_row` TimeoutError on the first already-read row (live, 9282). Build a click ladder like task-b6a79000 `_submit_reply`: scroll_into_view_if_needed → click the row's nickname element → `dispatch_event("click")` → keyboard Enter on the focused row (tabindex=0). After each rung, success = the chat header/message list for that conv renders; record which rung worked in the report json.
- A failed open of one row must not abort the run: record `open_failed` for that row and continue. Tests for both. REPORT.md §Iteration 7.
