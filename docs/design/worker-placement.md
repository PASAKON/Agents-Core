# Worker placement: which host runs which work, and who opens and closes it

Status: approved by the CEO 2026-12-25 (Q-20261225-0752-199c, "ใช้แบบนี้"); not built yet. Order O-20261225-1451-3d6d. CEO, 25 Dec: every C-level opens and closes its own workers as it
sees fit; delegation reaches Contabo, the Mac and winbox; code is written on Contabo only; CookieRun runs on winbox only;
editing runs on the Mac or winbox. This file fills the gaps between those sentences.

## 1. Where each kind of work runs

`kind` is one word per task or room. The first host that passes section 2 takes the work.

| kind | Hosts, in order | If none fits |
|---|---|---|
| `clevel` (CTO, CMO, COS, CFO rooms) | contabo | always on, never closed by this policy |
| `code` (write, test, review) | contabo, winbox, mac (CEO 2026-12-27, Q-20261227-0024-5c5f) | wait; comes back by git only |
| `deploy`, `merge` | contabo | wait; never moves |
| `care` (LuNar, LINE bots, webhooks) | contabo | wait |
| `text` (plans, scripts, research without a login) | contabo, winbox, mac | wait |
| `edit` (cut, motion, render) | mac, winbox | wait |
| `game` (CookieRun) | winbox | wait |
| `trade` (MT5 tests) | winbox | wait; MT5 itself stays closed until the CEO orders it |
| `browser` (a site that needs a login) | the host whose Browser Home holds that login | wait for its lock |
| `studio` (H3 studio) | mac | wait |

- [SUPERSEDED 2026-12-27] "Code on Contabo only" is about writing. A program for winbox or the Mac is written on Contabo, comes over by git, and
  is run and checked on its own host.
- Until now a CMO render ran only on the Mac (CEO, 23 Dec). `edit` on winbox starts after one real clip has been rendered
  on both hosts and compared by eye. Until then `edit` means the Mac.
- A Paseo room can open on Contabo and the Mac. winbox has no Paseo, so work there runs as a worker without a room.

## 2. When a host may take new work

All of these, read at the moment of opening:

1. Online and answering.
2. The job fits: RAM and disk left after its measured peak, CPU per core (`router.fit: peak`, `tools/host_fit.py`, CEO
   27 Dec, Q-20261227-0111-438d), and RAM, CPU and disk each under 90 % (CEO, 4 Nov). The Mac's disk exception (two Editor rooms, at least 5 GB free) stays
   until macOS is reinstalled.
3. Under its worker limit: Contabo 3, winbox 3, Mac 2.
4. At most one render per host at a time.
5. winbox, only for work that needs the screen: nobody is using it.
6. Enough free disk for the job itself: an edit needs 5 GB on the Mac and 10 GB on winbox.

If two hosts pass and the order does not decide (`edit`), the one with more free disk wins.

## 3. Life of a worker

| State | When | Who |
|---|---|---|
| open | work is ready and the brief is written | the lane's C-level |
| idle | the work is done and nothing waits | |
| close | after a handover is saved; at once when the work is finished, or after 60 minutes idle | the lane's C-level |
| reopen | new work for the same project: same room if it was saved, else a new one that reads the handover | the lane's C-level |

A close is refused while the room has a running turn, unmerged work, an unsent file, or a card that waits for the CEO.
A C-level closes only workers of its own lane. A room that has gone offline is closed the same way: its handover is
checked first. Nothing closes a C-level.

## 4. How it is built

1. `config/hosts.yaml`: `router.place` holds the table of section 1. `lib/router.pick_host` reads it before its other checks.
   A `kind` comes from the task, else from the project's row in `config/projects.yaml`. No kind: today's behaviour.
2. `tools/lane_worker.py open|close|reopen|list`: one command for every C-level, on any AI. It wraps `spawn_ph`,
   `delegate_task`, `session-kill.sh` and `paseo_names.close`; it adds the checks of section 3 and writes to the hub.
3. Workers belong to a lane, not to a session (PR B of `ctotools-ph-by-lane`). That lands first.
4. Remote close: Contabo and the Mac's Paseo first. winbox needs its own verb over the mesh; until it exists a close there
   stays on a card.

Order: PR B, then 1, then 2, then the winbox render test, then 4.
