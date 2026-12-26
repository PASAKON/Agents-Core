# desktop_ops: the safety kit for scripts that act like a person at a screen

STATUS: built and tested offline (task-b6a79000, 2026-12-15). The kit itself has driven no real page. Its first consumer's READ side was rebuilt from the real Studio DOM skeleton and tested on a fake page in a headless browser (iteration 1b).
Code: `tools/desktop_ops/`. Tests: `tests/test_desktop_ops.py` (52). First consumer: `tools/bl_comment_reply.py`
(design: `docs/design/bl-comment-reply.md`).

## What it is for

Some work has no API: the TikTok Studio comment page, the LINE OA Manager, a desktop app. A script
drives the screen instead. That is the one kind of automation where a bug is public (a reply nobody
should see, twice) and where the platform can ban the account. This kit is a port of the safety
pattern in MoonieX-LineAutomation (`agent/antiban.py`, `user_activity.py`, `blocking_procs.py`,
`pixel_verify.py`, the lock and the write-ahead outbox). Ported, not imported: the projects stay
independent and talk only through APIs (HQ rule).

The seven rules every consumer keeps:

1. **No model at run time for the action.** A model may write text before the run. The click path is code.
2. **Prove every action** with a read-back. A click that returned is not proof.
3. **Human pace.** Caps per hour and per day, a wide random gap, quiet hours, no burst.
4. **Yield.** A human at the keyboard, or a blocking process (Dota2.exe), means "not now". Exit; never fight for the screen.
5. **Crash-safe, never twice.** One run at a time per account. The row is written as `sending` BEFORE the click. After a crash a `sending` row is settled only by reading the live page.
6. **Unsure is a skip, never a guess.** Unsure items go on ONE card a day.
7. **Stop on a platform warning.** Any limit or warning notice stops the account for the Thai day and raises one card.

## Modules

| Module | What it gives you |
|---|---|
| `pacing.py` | `PaceConfig` (defaults: 8 replies/h, 40/day; 20 likes/h, 120/day; **3 first DMs/h, 12/day**; gap 75 to 260 s; quiet 00:00 to 07:00 Thai). `check_caps(kind=reply/like/dm)`, `in_quiet_hours`, `next_active_time`, `inter_action_gap_sec` (never two similar gaps in a row), `typing_pause_sec`, `keystroke_delay_ms`. Pure: the clock and the random source are parameters. |
| `yield_guard.py` | `ensure_human_absent` (idle time of the desktop), `ensure_clear` (also checks the blocking-process list). Raises `HumanActiveError` (exit 12) or `BlockingProcessError` (exit 10). The list is data: env `BLOCKING_PROCESSES`, else `<state_dir>/blocking_processes.json`, else `Dota2.exe`. It never kills a process and never touches a screen. |
| `ledger.py` | SQLite (WAL) `actions` table, `UNIQUE(account, subject, kind)`, plus a `meta` table. `begin()` returns False if a row already exists, so a second attempt cannot start. `mark`, `record_skip`, `recover(live_check)`, `stop_for_day`, `assert_text_unique` (exact and near-duplicate guard; optional `window_h` / `near_window_h`, default 14 days for both), `recent_texts(account, kind, since_h)`, `account_lock` (flock: one run per account), `dm_subject(handle)`. |
| `verify.py` | `prove(read_back, what=...)` polls a read-back; raises `VerifyFailed`. `changed_pixels` / `require_pixel_change` for desktop apps with no DOM (Pillow, imported lazily). |
| `daily_card.py` | Builds, never sends: the once-a-day unsure card, the TikTok limit card, the "enable first DMs" question card. Stable `--job` keys per account and Thai day, so a double send replaces a card instead of adding one. `card_argv()` gives the `tools/ask_run.py ask` line for the C-level or PH to run. A worker never raises a card. |

### The ledger, in one picture

```
begin(account, subject, kind)            -> False if any row exists  (never twice)
   |  row = "sending"   <- written BEFORE the click, survives a crash
   v
click / type
   |
prove(read_back)  ---- fails ---->  mark "unsure"   (the run stops; nothing re-sends it blind)
   |
   v
mark "sent"
```

After a crash, `recover(live_check)` calls the consumer's check for every `sending` row:
`True` (it is on the page) becomes `sent`; `False` (the page was read in full and it is absent)
becomes `retry_ok`; `None` (could not read, or the thread is only partly loaded) becomes `unsure`.
`retry_ok` is the only status a later run may try again, and only after the live read.

Statuses: `sending`, `sent`, `skipped`, `unsure`, `retry_ok`. A skip is recorded permanently, so a
comment skipped for a reason is not re-judged every run.

## How to add a consumer

1. Pick `account` (a stable name), `subject` (the thing acted on: a comment id, `user:<handle>`) and `kind` (`reply`, `like`, `dm`, or your own).
2. Take `account_lock(state_dir, account)` for the whole run. Take the Browser Home lock too (`tools/home_lock.py`, key `home:<host>:<port>`).
3. Per action, in this order: yield check, stopped-for-day check, caps check, live re-read of the target (is it still unanswered?), `ledger.begin`, act, `prove`, `ledger.mark`.
4. Run `ledger.recover` with your own `live_check` at the start of every run. Write that function first: it is the part that decides whether a crash can double-send.
5. Gate live mode behind an env flag AND an approval file holding a card id (`Q-...`). Default is dry-run, which reads and writes nothing public.
6. Test with a fake driver and a fake clock (see `tests/test_bl_comment_reply.py`, class `FakeDriver`). Then undo one guard at a time and confirm a test fails.

## winbox rules (any consumer that drives the winbox desktop)

These are the caller's job; the kit only says "not now".

- Hold the PC lease first: skill `ALL_Rules_Winbox_PCLease`. Respect `CEO_HOLD.json` and "PC: CEO". Never fight a running workload for the foreground.
- Interactive Session 1 only, through the Scheduled Task route (`CTO_Knowledge_Winbox_DesktopGUI`). An ssh session cannot see the desktop.
- **Never kill, restart or focus `terminal64.exe` (MT5).** A live EA runs there. Never run the MT5 Strategy Tester on the live install. `yield_guard` has no kill path by design.
- A browser-only consumer (the BL comment tool) runs on Contabo against a Browser Home over CDP and needs none of this.

## What was not verified

- No consumer has been run on a real screen by this code. `StudioDriver`'s READ selectors now come from the real Studio skeleton (the CTO's capture) and its data from the page's own `commentsV2` responses; the ACT side (reply box, send, liked heart, DM pages) is still UNVERIFIED.
- Two rules this kit's consumers now keep that were learned on the first real read: (1) a consumer that finds zero targets on a signed-in page stops with its own exit code (stale selectors), never an empty table; (2) every click goes through one method that vetoes destructive controls (Delete, a more-menu) for every purpose and mode, and a veto stops the whole run. See `docs/design/bl-comment-reply.md`, "How the tool reads Studio".
- `idle_seconds()` reads `GetLastInputInfo` on Windows (winbox) and `xprintidle` on Linux with a display. With no display (Contabo) it returns infinity, meaning "no human can be at this keyboard". That is right for a Browser Home on Contabo, but it means the human check protects nothing there: a Browser Home is guarded by `home_lock` and the driver's "page changed under me" check instead. Neither path has a live test.
- The ledger's flock lock is advisory: two hosts with two copies of the DB are not covered. One host owns one account's ledger.
