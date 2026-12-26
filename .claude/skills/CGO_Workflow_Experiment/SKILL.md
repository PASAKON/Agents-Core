---
name: CGO_Workflow_Experiment
kind: workflow
description: WORKFLOW — Pre-registered single-variable video A/B experiment loop from backend pull to CMO formula decision. Trigger on /CGO_Workflow_Experiment, "ออกแบบ A/B", "วัดผลคลิป 72 ชม.", "experiment workflow", "สรุปผล A/B", or when testing a new hook, edit pace, length, or title. Do NOT use for cutting videos (CMO).
owner: CGO
audience: [cgo, cmo, data_analyst, browser_operator]
created_by: agent
author: {role: cgo, date: "2026-12-26"}
improved_by: []
aka: []
---

# CGO Growth Experiment — end to end

Turns posted short-video volume (`@black_liquidity`, `@mypasakon`, YouTube Shorts) into statistically backed learning. Every run starts from fresh platform backend JSON, tests one variable at a time with pre-registered metrics, waits 72 hours, and ends by briefing the CMO with a winner, a stop line, or a request for more sample (`Q-20261126-1832-ac72`). Order, dependencies, tools, verification, blockers, and watcher live only in `flow.yaml`.

## How an agent joins

1. Read `STATUS.md` (or the active PM row via `tools/pm_pipe.py list --lane cgo`).
2. Match its `node:` to `flow.yaml` for the exact tool, blocker codes, and gate.
3. Read the matching `### Step` below and follow its owner skill.
4. Never skip a gate or read numbers from memory (`O-20261226-0824-263b`).

## Rules that hold on every step

- **HARD — Never call a winner, lose an arm, or edit `CMO_Standard_ViralFormula` from model memory.**
  **Why hard:** irreversible-bad-direction — hallucinated metrics send the entire CMO lane to cut worse videos. Every number in a readout cites its saved JSON/CSV file path from `state/cgo/` (or DB row) and sample size `N` (`O-20261226-0824-263b`).
- **HARD — Do not log in to a second Chrome profile for the same TikTok account.**
  **Why hard:** platform revocation — TikTok drops active sessions on multi-profile sign-in (`relay-login` §HARD rule). Reuse the canonical Browser Home lock (`home:contabo:9282` for BL, `home:contabo:9292` for MPK).
- **HARD — Zero spend without a CEO Run card.**
  **Why hard:** money — CGO experiments default to `$0` organic runs (`ALL_Rules_Approvals`).
- **Code Gates promotion (`Q-20261226-0206-ca69`):** If a worker/subagent misreports a metric or drops a citation twice (`>= 2` independent misses), convert the check into a deterministic CLI validator instead of adding prose here.
- Keep `CMO_Standard_ViralFormula` and `CMO_Procedure_ViralClip` as the single owners of formula versions and script rules; this skill owns only the experiment loop.

## The steps

### Step 1 · Pull TikTok Studio [node: pull_tiktok]

Do: Run the zero-model pull (`--account black_liquidity` or `--account mypasakon`) through a read-only Run Inbox card (`--delivery quiet` for routine snapshots, `--delivery wake` when a CMO/CEO handoff is actively waiting). Check `exit 0`; if `exit 3` (captcha) or `exit 4` (signed out), stop and raise a `relay-login` request in that canonical home.
Gate: Fresh `pull-<date>.json` exists under `state/cgo/<channel>/` containing `1s/3s/5s/10s hold`, `3s→5s drop`, traffic sources, and FYP flags.

### Step 2 · Pull YouTube Analytics [node: pull_youtube]

Do: Read per-video views, engaged views, AVD, APV, shares, and subs via `tools/yt_jadetally.py` (read-only Run card). Compare channel daily curves to catch velocity throttles early (e.g. consecutive `0`-view Shorts).
Gate: Saved `yt-per-video-<date>.json` covers the target date range with zero quota or auth errors.

### Step 3 · Pre-register A/B test [node: preregister]

Do: Pick **one** variable only (e.g. `0-4s` hook style, `3s→5s` bridge cut pace, length bracket, YT title keyword, or voice register). Write the hypothesis, baseline JSON path, exact primary metrics (default: **`10s hold`** — measured #1 predictor `r=+0.657` on BL 30d — plus **`3s hold`** and **`3s→5s drop <= 8 pts`**, North Star **`follows/1k`**), secondary metrics (`shares/1k`, `saves/1k`, `avg_s`), and minimum sample `N` (matched pairs preferred because `SD(log_views) ≈ 1.34`, `SD(3s) ≈ 13.3 pts`).
Gate: Pre-registration markdown written before either clip is posted.

### Step 4 · CEO or CMO go-ahead [node: approve_test]

Do: Raise a concise CEO `ask`/`pick` question card (`ALL_Protocol_RunInbox`, `<=5` lines of `<=90` chars) only when the test changes brand voice, broker compliance, posting cadence, or budget; otherwise confirm arm assignment directly with CMO.
Gate: Approval id (`Q-...`) or CMO confirmation recorded in the experiment file.

### Step 5 · Record live post IDs [node: wait_post_72h]

Do: Collect one line per live arm from CMO/PH: `EP | channel | formula/arm | video_id | post_time TH`. Do not poll inside a model loop — wait until at least 72 hours have passed from the later post before reading out.
Gate: Both arms have valid `video_id`, `post_time TH`, and `>= 72h` elapsed.

### Step 6 · Pull 72h scorecard [node: readout_72h]

Do: Re-run the Studio pull (and YT pull if cross-posted) to capture fresh 72h retention curves, shares, saves, follows, and FYP eligibility flags. Verify both `video_id`s are present and sample size meets the pre-registered minimum `N` (flag ineligibility or YT throttle separately so it does not poison the test).
Gate: Both arms verified inside fresh saved JSON with zero missing retention fields.

### Step 7 · Decide and brief CMO [node: decide_and_handoff]

Do: Compare arms strictly against the pre-registered primary metric — never shop for a secondary metric after seeing the result:
- **Winner** (meets min `N` and clear delta beyond noise): write finding with raw JSON paths + `video_id`s in `research/` and send a `report` brief to CMO recommending promotion in `CMO_Standard_ViralFormula`.
- **Loser**: record a stop line so the team stops cutting that pattern.
- **Unclear** (under-sampled or noisy): declare `unclear — need N more pairs`, never guess a winner.
Update the PM task with `tools/pm_pipe.py done` (or `update`) citing the output file path.
Gate: Decision note written with cited JSON paths and delivered to CMO.

## STATUS.md template

```yaml
flow: cgo_experiment
run: <YYYY-MM-DD>-<channel>-<slug>
node: <current node id>
state: running | blocked | done
done: []
blocker: none | <red/orange code>
spent_usd: 0.00
```

## Field notes
