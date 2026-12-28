# Mac Lid-Closed AC-Only Watcher + Apple Silicon Thermal Guard (#113 Option C)

Pure Python 3 stdlib daemon (`tools/mac_clamshell_guard.py`) with thresholds in
`config/mac-clamshell-guard.yaml`. No extra packages required (safe for low-disk Mac).

## What Works With the Lid Closed (AC Power, Safe Temp)
- Works 100%: CLI commands, `ffmpeg`, HyperFrames headless renders, Paseo, AGY localhost HTTP, git, background jobs.
- Pauses while display is detached: non-headless Desktop GUI automation and `osascript` UI clicks.

## Install & Dry-Run Check
1. Check current state and simulate all 4 scenarios (zero `pmset` writes):
   ```bash
   bash scripts/macos/install-mac-clamshell-ac.sh --check
   ```
2. Install LaunchDaemon (requires `sudo` on macOS):
   ```bash
   sudo bash scripts/macos/install-mac-clamshell-ac.sh --apply
   ```

## CEO 4-Step Test Checklist
1. **AC + lid closed:** Plug in power, run `--check`, close lid for 60s. Verify Mac stays reachable over SSH/Paseo and `/var/log/org-mac-clamshell.log` records `AC_LID_CLOSED_AWAKE`.
2. **Unplug on battery:** With lid closed, unplug AC adapter. Within 10s the daemon sets `disablesleep 0`, calls `pmset sleepnow` once, and the Mac sleeps safely. Re-plug to wake.
3. **Reboot reset:** Reboot Mac. The LaunchDaemon pre-step runs `pmset -a disablesleep 0` before starting the watcher (`pmset -g | grep SleepDisabled` shows `0` when lid is open).
4. **Thermal protection check:** Run `python3 tools/mac_clamshell_guard.py simulate` and confirm `THERMAL_TRIP:SERIOUS` (3 ticks = 30s, 15m cooldown) and `THERMAL_TRIP:CRITICAL` (1 tick, 30m cooldown) both force `disablesleep 0` and sleep the Mac until `Nominal` holds for 3 ticks after cooldown.

## Emergency 1-Line Rollback
```bash
sudo bash scripts/macos/install-mac-clamshell-ac.sh --rollback
```
This unloads and deletes `/Library/LaunchDaemons/com.mooniex.mac-clamshell-guard.plist`, forces `pmset -a disablesleep 0`, and prints `SleepDisabled` to confirm normal macOS sleep is restored.
