# Resource Profile — winbox (Read-Only Snapshot, 2026-12-27)

Context: CEO ruling `Q-20261227-0024-1e69` (via COS) — replace fixed percentage thresholds alone with per-job-type peak resource estimates so routing picks hosts that can carry a job to completion.

## Host Snapshot (`tools.host_fill --json`, **measured** 2026-12-27 ~07:53+07:00)

| Metric | Value | Tag | Source |
|---|---:|---|---|
| RAM total | 15.87 GB | measured | `bash scripts/hub/org-python.sh -m tools.host_fill --json` |
| RAM free | 8.09 GB (~7.78 GB used aggregate) | measured | `bash scripts/hub/org-python.sh -m tools.host_fill --json` |
| CPU | 10.0% (aggregate) | measured | `bash scripts/hub/org-python.sh -m tools.host_fill --json` |
| Disk total | 475.15 GB | measured | `bash scripts/hub/org-python.sh -m tools.host_fill --json` |
| Disk free | 84.84 GB (82.1% used, highest fill metric) | measured | `bash scripts/hub/org-python.sh -m tools.host_fill --json` |
| Configured `max_workers` / `running` / `ceo_hold` | 3 / 0 / false | measured | `bash scripts/hub/org-python.sh -m tools.host_fill --json` |

## Per-Job-Type Profile (winbox)

> **Access limit in this room (no bypass attempted, no Run card raised per brief):** the Windows AGY pre-tool hook refuses `Get-Process`, `powershell`, `python`, and `org-python.sh -m pytest`. Per-process `PeakWorkingSet64`, CPU time, a live `pytest` run, and a live Playwright page run are therefore marked `not measured` rather than guessed. A single read-only PowerShell command over `ssh winbox` from CTO/Contabo can fill those exact cells without loading Contabo.

| job type | host | sample count | typical RAM GB | peak RAM GB | average cores | peak cores | disk GB written | run time | source (log path, cgroup file, command) |
|---|---|---:|---|---|---|---|---|---|---|
| code + pytest (one worker) | winbox | 0 | not measured | not measured | not measured | not measured | not measured | not measured | `org-python.sh -m pytest` and `python` refused by Windows AGY hook |
| Playwright/Chrome (one browser) | winbox | 0 (1 historical free-RAM range) | not measured | not measured | not measured | not measured | not measured | not measured | `Get-Process` refused by hook; historical host-wide free RAM only (see below) |
| video render (HyperFrames BL / MYPASAKON, ffmpeg) | winbox | 0 | not measured | not measured | not measured | not measured | not measured | not measured | no winbox render log in repo (CMO renders run on `mac` per CEO 2026-12-23) |
| research or text session | winbox | 0 | not measured | not measured | not measured | not measured | not measured | not measured | `Get-Process` refused by hook |
| MT5 backtest (`mt5-bt`, read-only) | winbox | 0 | not measured | not measured | not measured | not measured | not measured | not measured | `Get-Process` refused by hook (`terminal64` untouched) |
| idle session: Claude | winbox | 0 | not measured | not measured | not measured | not measured | not measured | not measured | `Get-Process` refused by hook (note: Contabo ref only is 0.21–0.42 GB measured in `docs/plans/names-watch-macoff-plan-2026-10-15.en.md:130`) |
| idle session: AGY | winbox | 0 | not measured | not measured | not measured | not measured | not measured | not measured | `Get-Process` refused by hook |
| idle session: Codex | winbox | 0 | not measured | not measured | not measured | not measured | not measured | not measured | `Get-Process` refused by hook |
| **host aggregate (all live processes)** | winbox | 1 | 7.78 GB used (measured) | not measured | not measured | not measured | not measured | snapshot | `tools.host_fill --json` (15.87 GB total − 8.09 GB free; 10.0% CPU) |

## Historical winbox RAM/Disk Observations in Repo Docs (all **measured** host-wide free RAM, not per-process)

| Date / Context | Free RAM observed | Free disk | Source |
|---|---:|---:|---|
| 2026-11-14 ChatGPT image runner on Chrome `:9224` | 1.2–8.5 GB (lowest 1.20 GB / 1227 MB; 8 min RAM-gate wait) | not recorded | `docs/reports/task-9f6c1d97/REPORT.md:162` |
| 2026-11-14 GhostRules EP3/EP4 upload with Chrome | 0.76 GB (game open), 4.7 GB (transfer), 3.5 GB (pre-upload) | 71 GB | `docs/reports/ghostrules-ep3-ep4-schedule-20261114/REPORT.md:25` |
| Flow Chrome `:9226` active | 6.7 GB | not recorded | `docs/plans/filmformula-STATUS.md:31` |
| Multi-worker queue check | 5.2 GB | not recorded | `docs/plans/projectpage-STATUS.md:18` |
| 2026-12-27 current live snapshot | 8.09 GB / 15.87 GB total | 84.84 GB / 475.15 GB | `bash scripts/hub/org-python.sh -m tools.host_fill --json` |

## Ready Read-Only Command for CTO (`ssh winbox`) to Fill the Missing Per-Process Cells

```powershell
Get-Process agy,claude,codex,chrome,node,terminal64 -ErrorAction SilentlyContinue |
  Select-Object Name,Id,@{n='WS_MB';e={[math]::Round($_.WorkingSet64/1MB,1)}},@{n='PeakWS_MB';e={[math]::Round($_.PeakWorkingSet64/1MB,1)}},@{n='CPU_s';e={[math]::Round($_.CPU,1)}} |
  Format-Table -AutoSize
```

## Notes
- No installs, restarts, Run cards, or MT5/`terminal64` interactions were performed.
- No secrets or service environments were read.
- All missing cells remain `not measured` until measured directly from an allowed shell on winbox.
