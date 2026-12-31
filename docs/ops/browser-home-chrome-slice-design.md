# Contabo CPU Contention Hardening & Browser Home Chrome Slice Design

Status: design + persistent drop-ins PR only. Nothing installed, restarted, or changed live.
Source: CTO request (2026-12-31) following `PH#af348bcd` and `RUN-20261231-2224-974f`.

## 1. Persistent Priority Drop-Ins (Reboot-Safe)

`systemctl` and `/etc/systemd` are not readable from the boxed `CtoDesk` room, so we could not
verify live whether `RUN-20261231-2224-974f` wrote runtime drop-ins (`/run/systemd/`) or persistent
ones (`/etc/systemd/system.control/`). This PR commits persistent drop-ins under `deploy/systemd/`:

| Unit | `CPUWeight` | Reason |
|---|---:|---|
| `tailscaled.service` | `2000` | tailnet transport responsiveness |
| `mooniex-paseo.service` | `1500` | Paseo UI and agent responsiveness |
| `mooniex-console.service` | `1500` | Console `/run` API responsiveness |
| `bl-flow-daemon.service` | `30` | background BL flow worker |

`scripts/install-cpu-weights.sh --check` inspects `DropInPaths` and `FragmentPath` on the host and
reports `persistent:repo`, `persistent:control`, `runtime-only`, or `none` before `--apply` runs.

## 2. Batch Timer Drop-Ins (`Nice=15`, `CPUWeight=25`)

All 30 units below are internal batch, report, snapshot, sweep, or check timers (none answer a
customer):

- `care-counts.service` (read-only LINE counts for COO)
- `ceo-deadline-feed.service` (LungNote 24h deadline feed)
- `contabo-invoice-reminder.service` (internal invoice mail to CEO)
- `escalation-watch.service` (session/blocker stall sweep)
- `exness-group-check.service` (daily read-only Exness group check)
- `lunar-watch.service` (read-only LuNar error/silence/token report)
- `node-probe.service` (node health probe sweep)
- `org-bl-multi-drip.service` (scheduled YT/FB drip upload batch, not chat reply)
- `org-care-drive-drain.service` (background Drive filing queue drain, not customer reply)
- `org-cfo-reports.service` (CFO 5-cadence report batch)
- `org-cgo-daily.service` (CGO daily analytics pull)
- `org-cgo-daily-wake.service` (CGO daily wake check)
- `org-cmo-daily-grant.service` (CMO daily standing grant batch)
- `org-cmo-daily-grant-cfo.service` (CMO daily CFO digest)
- `org-cmo-festival-wake.service` (2027 festival calendar wake check)
- `org-coo-gmail-billing-harvest.service` (monthly Gmail billing harvest trigger)
- `org-coo-reports.service` (COS 5-cadence ops report batch)
- `org-cos-checkpoint.service` (COS non-family checkpoint dispatcher)
- `org-cto-friction-audit.service` (CTO daily `/run` friction audit)
- `org-disk-steward.service` (disk hygiene sweep)
- `org-g2-queue.service` (G2 clip breakdown/transcript batch queue)
- `org-lunar-daily-audit-card.service` (daily random chat audit `/run` card)
- `org-pm-watch.service` (PM dynamic watcher sweep)
- `org-room-lifecycle-map.service` (Paseo room-lifecycle map refresh; already `Nice=15`)
- `org-snapshot.service` (hub ledger snapshot export)
- `org-worktree-reap.service` (stale worktree sweep)
- `quota-snapshot.service` (AI provider quota snapshot)
- `spend-guard.service` (OpenRouter + fal spend check)
- `tool-value-collect.service` (weekly tool-value collect)
- `tool-value-report.service` (weekly tool-value report)

### Explicitly Excluded (Customer-Facing, Realtime, Messaging, or Core/tmux)

- **Answers customers (MUST NOT be throttled):**
  - `org-mpk-comment-delta.service` (MYPASAKON TikTok comment auto-reply — excluded despite `org-mpk-*` prefix)
  - `org-mpk-dm.service` (MYPASAKON TikTok DM 2-Gear LuNar defense — excluded despite `org-mpk-*` prefix)
  - `org-bl-comment-delta.service` (BL TikTok comment auto-reply)
  - `org-bl-dm.service` (BL TikTok DM 2-Gear LuNar defense)
  - `org-bl-line-oa.service` (BL LINE OA Care runner)
  - `org-care-mooniex.service` (`@mooniex` LINE OA Care runner)
  - `org-ea-line-staging-proxy.service` (LINE webhook proxy)
  - `org-line-group-post-scheduled.service` (LINE OpenChat outbound post)
  - `household-reminders.service` (LINE reminders)
  - `org-discord-voice.service` (realtime voice room)
- **COS / Advisor messaging:** `mooniex-sompong.service`, `sompong-inbox.service`,
  `sompong-paseo-bridge.service`, `sompong-coo-cred.service`, `sompong-reminders.service`,
  `org-sompong-agy-fallback.service`, `org-advisor-bridge-poll.service`,
  `org-advisor-bridge-outbox.service`.
- **Core / tmux / DB / relays:** `org-tmux.scope`, `mooniex-tmux-anchor.service`,
  `org-postgres-tailnet.service`, `org-resume.service`, `mooniex-watchdog.service`,
  `relay-keepalive.service`, `run-watch-driver.service`, `rename-service.service`,
  `content-intake-wake.service`.

## 3. Design Only — Browser Home Chromes in Their Own Slice (`src/relay/homes.js`)

No Console code is changed in this PR.

### Problem Observed in `MoonieX-Console/src/relay/homes.js`

- `launchHome()` (`homes.js:187-200`) calls `spawnFn(bin, args, { detached: true, stdio: 'ignore' })`
  and `child.unref()`, recording `child.pid` in `<homesDir>/<id>/pid`.
- On Linux under systemd, `detached: true` only creates a new POSIX session (`setsid`); it does **not**
  leave `mooniex-console.service`'s cgroup. Consequences:
  1. Every Browser Home Chrome inherits `mooniex-console.service`'s `nice -8` and shares its
     `CPUWeight=1500` bucket, starving the Console event loop and Paseo.
  2. Restarting `mooniex-console.service` (default `KillMode=control-group`) kills every signed-in
     Browser Home Chrome.

### Proposed Design

1. **Dedicated slice unit:** `mooniex-browser-homes.slice` (`CPUWeight=80`, optional `MemoryHigh=3G`,
   `TasksMax=1024`), positioned below `tailscaled` (`2000`), `mooniex-paseo` (`1500`), and
   `mooniex-console` (`1500`), and above batch timers (`25`) and `bl-flow-daemon` (`30`).
2. **Important `nice -8` trap — `--scope` vs transient `--service`:**
   - `systemd-run --scope --slice=mooniex-browser-homes.slice` moves Chrome out of
     `mooniex-console.service`'s cgroup (so restarts stop killing Chrome) and keeps `child.pid`
     equal to Chrome's PID, **but it inherits the caller's `nice -8`** (only `nice` relative delta
     or `renice -n 0 $$` resets it).
   - **Recommended:** either run Chrome as a transient **service** unit (no `--scope`, e.g.
     `systemd-run --unit=mooniex-browser-home-<id> --slice=mooniex-browser-homes.slice --property=Nice=0 --property=CPUWeight=80 --property=CollectMode=inactive-or-failed -- <bin> ...`),
     which spawns cleanly from PID 1 at `Nice=0` inside `mooniex-browser-homes.slice` and survives
     `systemctl restart mooniex-console`, **or** keep `--scope` wrapped with a tiny `renice` to `0`
     before `exec` if `launchHome()` must keep `spawnFn` returning Chrome's PID synchronously.
   - If using transient service units, read `MainPID` via `systemctl show -p MainPID --value <unit>`
     after `waitForCdp(port)` and save both `pid` and `unit` (or `scope`) under `<homesDir>/<id>/`.
3. **Feature flag & rollback:** gate behind `RELAY_HOMES_SLICE=mooniex-browser-homes.slice` (default
   off). Unsetting it returns immediately to direct `spawn(bin, args)`.
4. **`quitHome(id)` & `listHomes()`:** keep CDP `Browser.close` first, then `SIGTERM` the verified
   Chrome PID (verifying `/proc/<pid>/cgroup` matches `mooniex-browser-home-<id>` before signaling),
   and `systemctl stop` the unit only if still active after CDP close.
5. **Pre-conditions & host checks before writing Console code:**
   - Confirm `mooniex-console.service` runs as `root` (or add a polkit rule for transient units).
   - Confirm why `mooniex-console.service` runs at `nice -8` (`systemctl cat mooniex-console.service`).
   - Test sequence on a throwaway home: launch -> check `/proc/<pid>/cgroup` is inside
     `mooniex-browser-homes.slice` and `nice == 0` -> `systemctl restart mooniex-console` -> confirm
     same PID and `/json/version` responds -> `quitHome()` leaves no lingering unit.

## 4. Rollout & Rollback (CTO Run Card)

```bash
# 1. Read-only check (flags runtime-only vs persistent drop-ins and prints current CPUWeight/Nice)
bash scripts/install-cpu-weights.sh --check

# 2. Apply persistent drop-ins (daemon-reload only; ZERO services restarted; skips absent units)
bash scripts/install-cpu-weights.sh --apply

# 3. Rollback (removes/restores only files written by that --apply run; daemon-reload only)
bash scripts/install-cpu-weights.sh --rollback /opt/MoonieXHQ/Work/cpu-weights-backup-<UTC_TS>
```
