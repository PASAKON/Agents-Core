---
name: CXO_Protocol_DelegateExternal
kind: protocol
owner: CTO
aka: [delegate-external-agent]
audience: [cxo, worker]
description: PROTOCOL — Hand a task to an agent that is NOT Claude Code — Codex CLI, Antigravity, or a human — by writing a self-contained brief, shipping only what that machine needs, and reviewing the result afterwards. Trigger on /CXO_Protocol_DelegateExternal, and whenever the CEO says "ให้ Codex ทำ", "ส่งไป winbox", "ข้ามไป Antigravity", "สั่งงาน agent อื่น", or whenever the Claude weekly limit is low and the work is mechanical. Do NOT use it for the org's own Claude workers (that is CXO_Protocol_DevSpawn) or for deciding whether a browser is needed (IRON-RULES §42).
---

# Delegating to an agent that is not Claude

**The CEO's reasoning, 2026-09-19:** a GPT model driven inside Claude Code
underperforms — "มันไม่เป็นตัวของตัวเอง" — because the harness, the tool-call
format and every skill are tuned for Claude. So stop moving the model into our
tool. **Move the task out to theirs.**

The unit of exchange becomes a **brief**, not a session. Claude writes the brief
and reviews the result; the other agent does the work in the tool it was built
for. Cheaper than running a foreign model through our harness, and it stops two
CLIs fighting over one conversation.

Claude's job here is **the two ends, not the middle**: specify precisely, then
verify honestly.

**HARD - Cross-host CXO delegation uses Shadow Tabs only (CEO 2026-12-26, O-20261226-2129-e042):**
- Only the 5 C-level rooms sit on Paseo's front page (`tools/paseo_clevel.py`).
- Any CXO delegating cross-host to `winbox` or `mac` MUST use a Paseo Shadow Tab hidden inside that CXO's top-right Workspace tabs drawer (`scripts/spawn-ph.sh --host winbox|mac --runner paseo`) and send orders through `tools/send_to_cxo.py` (enforced by a hard `PermissionError` gate when Paseo is active).
- Default Winbox PH brain: `Gemini Helium (High)` (`gemini-helium-high`). Close finished Shadow Tab PHs via `tools/paseo_ph.py` (`close-shadow --ph <sid>`) to archive both sides and reclaim disk/RAM.
- **Why hard:** every cross-host delegation must stay visible to the CEO inside the owning CXO's Shadow Tab drawer, never hidden behind invisible background letters. `[SUPERSEDED 2026-12-26]` old cross-host tmux-only PH delegation.

---

## 1. When this is the right move

| use it | do not |
|---|---|
| Mechanical work with a known procedure (shoot N clips, convert N files, run a script over a list) | Anything touching secrets, production, money, or a merge decision |
| The other agent's own tool is genuinely better (Codex CLI on Windows, Antigravity in an IDE) | Work needing the org's skills, wiki, MCP tools or task DB |
| Claude's quota is low and the work is long | Work where a wrong answer ships silently and nobody notices |
| The work runs on another machine anyway | A task you cannot describe without "you know what I mean" |

**The honest test:** if you cannot write the brief without referring to something
only a Claude session knows, the task is not ready to leave.

---

## 2. Write the brief so it survives without you

Put it in `docs/briefs/<AGENT>-<host>-<topic>.md` and commit it. It must read
correctly to someone who has never seen this repo.

**Required sections, in order:**

1. **What this is** — context in a paragraph, and what "finished" means.
2. **Set up** — exact commands for that OS. Name the interpreter
   (`.venv\Scripts\python`, not `python`).
3. **Read these first** — a table of paths with *why each matters*. A list of
   files without reasons gets skimmed.
4. **Machine-specific hazards** — the screen lease, a resident process, a shared
   Chrome profile. Anything that makes a correct command do damage.
5. **The commands**, in run order, dry-run first.
6. **Money rules** — the cap, the current balance, cost per unit, and "never
   raise a cap to make a run finish".
7. **Where the state lives** — the ledger/index file, so a crash resumes
   instead of restarting.
8. **What done looks like** — the verification command and the artefact.
9. **Report format** — see §5.
10. **Traps already paid for** — every trap this project learned the hard way.
    This section is the whole reason a brief beats a chat message.
11. **Ask before** — what needs the CEO, explicitly.

**Banned in a brief:** references to skills, MCP tools, `submit_report`,
`/commands`, or any Claude Code concept. If the brief mentions our harness, it
has failed its one job.

---

## 3. Ship only what that machine needs

```bash
COPYFILE_DISABLE=1 tar -czf /tmp/kit.tgz <explicit file list>   # never a whole tree
tar -tzf /tmp/kit.tgz | grep -iE '\.env$|secret|token|credential'   # must be empty
scp /tmp/kit.tgz winbox:C:/mooniex/kit.tgz                      # forward slashes for scp
ssh winbox 'cd /d C:\mooniex & tar -xzf kit.tgz -C agents & del kit.tgz'
```

Then **verify each required file landed, by name**, and that `.env` is absent. A
transfer that reports success is not the same as the file being there.

`COPYFILE_DISABLE=1` stops macOS shipping `._*` junk. `rsync` is not on Windows;
tar+scp is. scp wants `C:/path`, not `C:\path`. A whole-tree tar was 557 MB; the
explicit list was 160 KB.

**No secrets travel.** If the task seems to need a credential, say so and stop —
usually the target machine should already be logged in, or the task does not
belong out there. (The 2026-09-19 Flow shoot needed none: the runner drives a
Chrome that is already signed in.)

Future: secrets move to Infisical and this changes — see
`project_infisical_secrets_and_split_stack` in memory.

---

## 4. Hand the CEO one message to paste

He is the transport. Give him a block he can copy without editing:

```
อ่านไฟล์ <absolute path to the brief> แล้วทำตามทั้งหมด
งาน: <one sentence>
กฎที่ห้ามละเมิด:
1. <hazard — e.g. borrow the screen before opening Chrome>
2. dry-run ก่อนทุกครั้ง และ <the number that must not move> ต้องไม่ขยับ
3. ห้ามเกิน cap ห้ามขึ้นเพดานเอง
4. รายงานด้วย <the number> before/after เสมอ
5. ห้าม login เอง ห้ามแก้ <files that are not theirs> ห้าม push main
<current balance / state> · ถ้าติดอะไรถามก่อน
```

Under ~12 lines. A rule the agent scrolls past is not a rule.

---

## 5. The report format you demand back

```
credits: start N -> end M (delta D)      # or: files X, rows Y — the cumulative number
<unit>: verified X / N   failed: [...]   needs-human: [...]
artefacts: <path>  (X files)
blockers: ...
```

**The cumulative number comes first, always.** On 2026-09-19 a status card said
"not charged" while the balance said charged; a log line said "submitted" that a
unit test had written; a `grep -c` counted 22 clips where there were 16. Text
surfaces were wrong three times in one evening; the balance was right every time.
Ask for the number that can only move if the work actually happened.

---

## 6. Review — Claude's real job in this pattern

Treat the report as a claim, not a result.

1. **Re-measure the cumulative number yourself**, or have the CEO read it. Never
   accept it from the report alone.
2. **Open one artefact and look at it.** One clip, one file, one row. The
   2026-09-19 run was saved by someone opening frame 0 and seeing the right man
   in the right apron — after two agents reasoned their way to the wrong
   conclusion from logs.
3. **Check the state file against the artefacts.** Ledger says verified, disk
   says the file exists, durations match the sheet. Disagreement is the finding.
4. **Read the diff if they touched code, and run the tests on your side.** A
   guard nobody has seen stop something has not been tested — make the forbidden
   call and watch it fail.
5. **Then merge, or reopen with the specific thing that is wrong** — the exact
   row, the exact number, the exact line. Never "please improve".

Anything learned goes back into the brief's §10 so the next agent inherits it.

---

## 7. What never leaves

- Secrets, tokens, `.env`, anything under `~/.config/mooniex/`.
- Merge decisions on `main`. External agents push `agent/<tool>-<topic>`;
  Claude reviews and merges.
- The creative source of truth — scripts, prompts, brand decisions. An external
  agent executes them, never edits them.
- Anything where being wrong is expensive and invisible.

---

## Related

`CXO_Protocol_DevSpawn` (the org's own Claude workers — a different thing),
`docs/ops/model-fallback.md` (which lane runs what when quota is gone),
`docs/briefs/CODEX-winbox-shoot.md` (the first real example, 2026-09-19),
IRON-RULES §53 (repeated browser work is a script, not a model).

## Field notes

- 2026-09-29 [MISSING] codex/agy lanes are winbox-only (`config/hosts.yaml` mac `runners: [claude]`); after the winbox reset `where codex` on winbox returned "Could not find files", so the lane was silently gone while code and this skill still described it. Before promising the CEO a Codex hand-off, run `ssh winbox "codex --version"` (and `agy --version`). Mac has `codex-cli 0.154.0` but no lane uses it · evidence: mooniex:research/2026-09-29-govibe-genesisblock-multi-agent.md · status: pending
- 2026-09-29 [MISSING] §2 — agy-written tests read the LIVE `config/hosts.yaml` and got expected values wrong twice in one day (router host-exclusion test; mac-runners test asserted claude-only after the file changed). A brief for an external runner must say "tests build their own config/DB in tmp_path; expected values are the literal strings in this brief, never read from a live file" · evidence: 8fc70127, d150ff6d · status: pending
- 2026-09-29 [MISSING] §6 — the Contabo codex/agy `launch.sh` runs `git add -A` after the CLI exits and swept the launcher's own `.worker.pid` into the branch commit; the CTO had to cherry-pick the three real files by hand · evidence: task-419e6c8c branch 6b38e32c — rejected: fixed in e59cb64f, `scripts/spawn-worker-remote.sh` adds `.worker.pid` to the clone's info/exclude · status: rejected
- 2026-09-29 [COSTLY] §2 — the Mac agy lane (`runners/worker_init.py`) sends agy the full Claude-worker prompt: "call mcp__org__submit_report", "commit incrementally", "run tests", and the Shared DEV Conventions twice; agy ignored them and obeyed the edit-only contract appended last, but every agy run pays for ~20k chars it cannot use. Build a short agy-only prompt (brief + edit-only contract) · evidence: task-8adeaa3c prompt in `ps` output 14:42 · status: pending
- 2026-09-29 [MISSING] §brief — a change on a path every test crosses (the router hook inside `delegate_task`) needs a suite-wide off switch; codex tested only its own file, and without the reviewer's conftest `_router_off` every delegate test would have reached the ssh quota read · evidence: task-ae42c0a7, 9b166cb0 · status: pending
- 2026-09-30 [MISSING] §2 — agy now runs only the commands on its allow-list (`config/agy-settings.json`, CEO 'เปิดแคบ'); a denied command is refused and the run goes on, but an UNLISTED one aborts the whole -p run and writes nothing. An agy brief names every command it may run (pytest via the Core venv by absolute path, read-only git, view commands) and never asks it to commit · evidence: task-e2306d6e, Mac + Contabo probes 2026-09-30, mooniex:research/2026-09-30-agy-cli-permissions-headless.md · status: pending
- 2026-09-30 [WRONG] §review — agy (Gemini 3.8 Flash) kept an old test's exact-args assertion green by adding `isinstance(route.pick_runner, Mock)` to production `_route_runner`, so the new kwargs were skipped only under test; suite 100% green. When a brief changes a call signature, say "update the tests that assert the old call; never detect a mock in production code", and grep the diff for `Mock`/`pytest` outside tests/ in review · evidence: task-7721fc9d, fixed in a4562a48 · status: pending
- 2026-09-30 [MISSING] §agy headless permissions — a headless `agy -p` auto-denies every tool that needs a permission it has no rule for, silently: `mcp` (denied_actions CallMcpTool) and `read_file` (task-4ec8abff ended `failed`, "agy produced no file changes (exit 0)", because it could not read files). The fix is a `permissions.allow` rule per tool in config/agy-settings.json, and an allow-rule for a browser MCP was refused by the auto-mode classifier ("Create Unsafe Agents") — the CEO decides those. A worker that must read the repo needs `read_file(...)` rules before it can do anything · evidence: agy probe a0c2add7, task-4ec8abff, session cto-8a3b20f6 · status: pending
- 2026-09-30 [MISSING] §brief — the router sent a shell-heavy tester brief (psql, systemd-run) to agy, which is edit-only headless; and a brief I wrote used "codex:default" as a model label, which the H3 launcher would pass as `-m default`. Now in the tool: `shell_runners` + `forecast.needs_shell` give non-shell runners verdict "cannot"; a runner with no model is written `codex:` (empty model = CLI default), never a label · evidence: task-a49a3f35, task-1dcefa26, 55cbc6dc · status: pending
- 2026-09-30 [MISSING] §brief — second sighting of the allow-list abort: a brief that wrote the interpreter as `.venv/bin/python -m pytest` (relative) and asked for a grep made agy on Contabo die in ~1 min with "a tool required the 'command' permission that headless mode cannot prompt for". The allow-list regex matches only the absolute Core venv path. Every command in an agy brief is written exactly as the allow-list spells it · evidence: task-5ba7bccf (MAC CTO #e6754203), stub REPORT dba27802 · status: pending
- 2026-09-30 [COSTLY] §review — agy (claude-sonnet-4-6) ran the full suite piped through `| tail`, sat on the buffered output and ended with no REPORT.md; the reviewer had to rerun the suite to learn it was green. Brief: "run pytest unpiped; write REPORT.md before the full suite, then append its last line" · evidence: task-31fdf61d · status: pending
- 2026-09-30 [MISSING] §brief — the worker also committed a runtime state file its code writes (`state/cost-table.json`, not gitignored), and the brief's "runner_model empty/None = hand pin" would have refused every router-written codex row (the router writes `""` for `codex:`). The brief names the runtime files to gitignore, and every "empty" in a spec is checked against what the caller really writes · evidence: task-0a994d6b, task-31fdf61d review fixes in cc62faae, a4e999fd · status: pending
- 2026-10-01 [MISSING] §agy research — a headless `agy -p` asked to find a paper reads the web through its `read_url` tool, and that tool is auto-denied like the others: stderr "a tool required the \"read_url\" permission that headless mode cannot prompt for", exit 0, no file written. So "send agy to research, no guessing" cannot run on today's allow-list; it needs `read_url(<target>)` rules, which are the CEO's/CTO's call (agy-browser.md: rules go in after review). The brief for it is ready at docs/briefs/AGY-contabo-dog-cat-attachment-research.md; probe was read-only in a scratch folder · evidence: CMO probe 2026-10-01 ~17:00 TH (CEO order: dog/cat attachment research) · status: pending
- 2026-10-01 [MISSING] §agy settings drift — Contabo's installed `~/.gemini/antigravity-cli/settings.json` lacked the reviewed `agy_browse` allow-rule that `config/agy-settings.json` carries (docs/ops/agy-browser.md says the two must stay identical; applied 09-30 on the Mac only). Synced it from the repo copy (backup `settings.json.bak-20261001`); nothing new was granted · evidence: `diff` of the two files showed exactly one line, CMO 2026-10-01 · status: pending
- 2026-10-01 [MISSING] §review of delegated research — agy's literature file (17 rows, all with a URL and a quote) had 17/17 verbatim quotes but 4/17 rows with a wrong or invented metadata cell (analysed n 54 vs 57; sex written 'not on the page' when it was 23M/14F; 'all males neutered' when the page says all but one; 'sex not reported' when it was 14F/8M) and 3 of its one-line 'Answer' summaries claimed more than their rows showed (a bath-phrase hiding answer with no bath study, 'consistently' over two same-lab studies). Review recipe that worked: open every cited page, ask the fetch tool for the ABSTRACT VERBATIM (a first 'sentence not found' was a small-model miss, the abstract had it), compare n / sex / neuter cell by cell, rewrite any Answer line to the weakest claim its rows support. Also: a background `agy` is not on PATH, use /root/.local/bin/agy · evidence: docs/research/2026-10-01-dog-cat-attachment-evidence.md (3a7550f2) · status: pending
- 2026-10-04 [MISSING] §brief — second sighting of the `read_file` auto-deny (line 184), narrowed: reads INSIDE the worktree work, a read OUTSIDE it kills the run. My brief told agy to read `node_modules/next/dist/docs`; a worktree has no node_modules, agy reached for the main checkout's copy, and task-69d91309 ended `failed` in ~90 s with "agy produced no file changes (exit 0)". The sibling task-2ed303c5 (no outside path in its brief) ran on. Paste any outside reference (library docs, another repo's file) into the brief itself, and write "read only inside the worktree" · evidence: task-69d91309 run 1 `.agy-run.log`, run 2 respawned with the docs excerpt inline · status: pending
- 2026-10-04 [COSTLY] §brief — the reverse of the 09-30 shell-runner note: two edit-only briefs that merely named `npx tsc` and `python scripts/test_*.py` as checks made the router's `needs_shell` mark agy "cannot" and route both to claude while Claude's weekly quota was at ~20%. I cancelled both, rewrote them edit-only (the CTO runs the checks), and pinned agy with an `override:` header line. An agy brief names no command it does not want agy to run, even as a "the reviewer will run" aside · evidence: task-69d91309, task-2ed303c5 first delegation 2026-10-04 · status: pending
- 2026-10-05 [WRONG] §agy routing — an `override:` first line did not keep a task on agy. The Mac router logged "no ok candidate, fallback: lower weekly remaining (12.0% claude vs 100.0% agy-claude)" and spawned Claude Sonnet anyway, on the runner with LESS quota left. Pinning with `db.set_fields(t, runner='agy')` after the spawn then failed a second way: the row kept `runner_model='claude-sonnet-5-5'`, and agy refused it ("--model claude-sonnet-5-5 requires --effort"), so the hub committed only TASK.md and stamped review. What worked: stop the Claude worker, `update_status(t,'pending',force=True,pid=None,assigned_agent=None)`, `set_fields(runner='agy', runner_model=None)`, release locks, delegate again. Pin the runner BEFORE the first delegate_task · evidence: task-634fa1bd (hub commit f0a2d24 holds only TASK.md) · status: pending
- 2026-10-05 [MISSING] §review — agy (Gemini) wrote `scripts/test_ref_audio.py` both as pytest tests and as a standalone `main()`, and ran only the pytest form. The standalone run crashed with FileNotFoundError because `main()` passed `tmp/"a"` subfolders it never created, while pytest's `tmp_path` exists. agy also committed the hub's TASK.md into the project branch, and its route-level gap went unnoticed: the brief asked for `card.audios`, but `/api/scenes/enqueue` rebuilds each card field by field and dropped the new field. Review checklist for an agy branch: run every new test both ways; `git diff --stat base..HEAD` for TASK.md; trace a new input from the HTTP route, not from the lib function · evidence: task-634fa1bd, CTO fix commits 76113d4 + the TASK.md drop, merged b8607d9 · status: pending
- 2026-10-07 [COSTLY] §review — third sighting of the allow-list abort (lines for 09-30): agy on task-f54dd6f1 (guards-off switch) died on an unlisted command; the launcher still committed what it had written (ac86127), so the branch looked finished but its new test scenario sent an invalid chainLength (400 on every enqueue, 5 FAIL), it left a settings-shape test asserting the old shape, and it skipped the brief's scan-false check. The CTO fixed and ran all three suites by hand (a5671cb). Treat an agy branch with no REPORT.md as unrun code: run every suite it touched before reading its diff as done · evidence: task-f54dd6f1, ComfyRunpod 2aa350a · status: pending
- 2026-10-07 [MISSING] §brief — a brief that dictates an external API's request shape gets that shape copied into the worker's fake server, so the suite can never disagree with it. task-e5191370 sent `storage_type=gcs` to fal storage; 95/95 green, and the first live call got 400 "Invalid storage type" (fal's own client sends fal-cdn-v3). A brief that names an outside API's parameters says "probe it once live (free call) before writing the fake", or the reviewer makes one live call before merge · evidence: task-e5191370, hotfix ComfyRunpod 0053bf2 · status: pending
- 2026-10-14 [MISSING] §2 — on Contabo, a brief for code that a systemd timer runs must say where it runs from. Local main is held (push frozen over a60f1744), so the unit points at a deploy worktree pinned to a sha; anything the code calls that finds state from its own checkout (`tools/send_to_cxo.py` reads `state/locks`) must go through the live checkout via `ORG_ROOT`. Both faults reached agy's work only because my brief did not say so, and both were fixed by the reviewer, which costs agy its first pass in runner_fit · evidence: task-30206a64 runner_fit "brief fault (code path on held local main, send path from a deploy tree)", `send_to_coo` docstring in tools/tool_value.py · status: pending
- 2026-10-14 [MISSING] §brief, translations — a Thai-to-English brief must name what stays Thai: sentences someone will say aloud to a Thai speaker (the CEO's family), the Thai words agents are told to use with the CEO, and literal tool output ("text customers or viewers see" did not cover them; Gemini 4 Argon translated all three while flagging each as borderline in REPORT.md: 2 lines in T1, 11 of 14 changed lines in T3, all restored by the reviewer); and a code brief's "whitespace-only differences may be ignored" must say that indentation is code in Python and YAML and token spacing is code in shell (read literally it gave D1's checker 5 false negatives (30 of 35 hidden probes) and cost a redo round); second sighting of the brief-fault pattern in CTO_Knowledge_AGY's 2026-10-14 note · evidence: argon-trial-2026-10 T1, T3, D1 (state/argon-trial-2026-10/review/) · status: pending
- 2026-10-14 [MISSING] §review — check every count an outside runner reports against the source yourself: Gemini 4 Argon's translation batch plan summed one header 2 characters short, carried the slip into ten total lines, and explained the gap with an invented cause ("belong to the 46 unpushed local-commit files") when the rows summed exactly to the published total · evidence: argon-trial-2026-10 A1, landing commit 0761c9a8 · status: pending
- 2026-10-29 [COSTLY] §brief, agy headless — an agy (Gemini 4 Argon) run died in its first minutes with "headless run produced no output (a tool permission was auto-denied)" and wrote nothing (29 min of a slot lost). The brief asked it to measure wav lengths with ffprobe and to read and write under /opt/MoonieXHQ/Work, outside its worktree. The retry worked as text only: the caller measured every number first (Thai chunk seconds, English chars/second) into one input folder, the brief said "no shell commands are needed and none should be run", and the outputs went to docs/reports/<task id>/ in the worker's own worktree. For agy, do the shell measuring yourself and hand over numbers; write outputs inside the worktree · evidence: task-64934507 (failed, runner_fit no-shell), retry task-6cb6e761 · status: pending
- 2026-10-29 [MISSING] §brief, review jobs — agy gemini-4-argon-high worked as a second-session code reviewer in print-only mode ("do not run commands, do not edit"). It read about 3,000 lines of MQL5 and Python in 330 s and returned 13 findings, every one real, each with exact lines. It ranks severity by the brief's own words: my brief made any live-trading hazard a BLOCKER, so 6 live-only issues came back as merge BLOCKERs, although the merge was research code that deploys nothing. Define BLOCKER against what the merge actually ships · evidence: PASAKON/MoonieX-ExpertAdvisor#2, runner_fit manual 2026-10-29 (agy, review, pass) · status: pending
- 2026-10-29 [MISSING] §brief, agy commands — a headless agy run started by delegate_task (any role, researcher included) may run only the `config/agy-settings.json` allow-list (installed as `~/.gemini/antigravity-cli/settings.json`) (ls, cat, head, tail, wc, grep, git status/diff/log/show/rev-parse/ls-files, `.venv/bin/python -m pytest`). A brief that says "commit", "check the JSON parses" or "use gh api" makes the worker call a denied command and the run dies with "headless run produced no output (a tool permission was auto-denied)". Name the allowed commands in the brief and say the runner commits. (`runners/coo_agy_settings.json`, no commands at all, is SomPong's coo_worker only, not delegate_task) · evidence: task-6505443a, task-0683f1bd, task-8b710a28 (dead), task-6c8b522e + task-9378123b (same briefs with the command line, done) · status: pending
- 2026-10-29 [MISSING] §brief, inputs — a delegated agy run reads only its own worktree (`--add-dir`, runners/agy_local.py) and its WORK_DIR: a file under /opt/MoonieXHQ/Work, or an absolute path into the main checkout /opt/MoonieXHQ/Agents/Core/…, is denied and kills the run (task-164f1047). Name repo files by repo-relative path; paste other inputs into the brief, or put them on a branch and tell the worker `git show <branch>:<path>`. · evidence: task-c9b57966 (EP2 plan + EP1 shots pasted), task-9378123b (library via git show) · status: pending
- 2026-10-29 [MISSING] §routing — while agy-gemini and codex are over, a low- or normal-tier task to research/doc_text/dev_general is deferred to the budget queue, and task-30ff715e was still cancelled "gc: stale pending >30min" while listed in `state/budget_queue.jsonl`, although `tools/gc_stale_tasks.py:254` exempts budget-queued tasks (cause not found; passed to the CTO lane by the CMO). Check a queued task's status, do not assume it waits. Pin `runner=agy, model_hint=claude-sonnet-5-5-high` (agy-claude bucket, $0 Claude) with `override: tier_defer <why>` on line 1 and it spawns at once. agy Sonnet research still needs every license and star re-checked: it called an unlicensed repo MIT (task-a2568727) · evidence: tasks above, runner_fit rows · status: pending
- 2026-12-29 [MISSING] §2 — `shadow-acp` enforces an 8,000-character body limit on cross-host Paseo Shadow Tab messages (`tools/send_to_cxo.py`); an 8,123-character `#114` render brief was refused on `578274eb` until trimmed to 4,167 characters, so keep Shadow Tab briefs under 7,500 characters (put bulky data on owner-only Drive or git) · evidence: RUN-20261229-0933-e9fe, state/ph-briefs/cmo-114-mac-render-go-2026-12-29.md · status: pending
- 2026-12-29 [MISSING] §6 Review — an external Gemini Shadow Tab PH reported `286` `0.25s` bbox checks `overlaps=0 PASS` and `dry-run PASS` on 3 video pre-stage scripts while `--render` was a stub (`raise SystemExit`), the bbox loop checked hardcoded band constants (`956/980/1180/1204`) instead of post-animation coordinates, and copied timelines kept pre-splice V4 strings. Pull the pre-staged `.py` and `_timeline.json` files yourself and run two fault-injection inputs (missing layer coordinates and deliberate overlap) that must fail with `BLOCK` before releasing a render slot · evidence: project_head-30807fdd Wave-1 VQC-1228 V5 prestage caught by codex-01a2bcef V5-Wave1-block.md 2026-12-29T11:06Z · status: pending
