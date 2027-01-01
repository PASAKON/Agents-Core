# COO gate — SomPong delegates its own research workers

CEO card **Q-20261013-1948-4a33** (option 1, 2026-10-13): SomPong (the COO, unix user `sompong`) may
create and delegate `researcher`, `data_analyst` and `browser_operator` workers itself, never a code
role. Workers run as root like the CTO's (card Q-20261013-2010-091c); `data_analyst` and
`browser_operator` stay held until they have a box like the researcher's (card Q-20261013-2111-5ff5).

```
SomPong session (uid sompong)
  └ "org" MCP = runners/coo_mcp_server.py      no credential; one JSON line per call
        │  /run/org-coo-gate/gate.sock          SO_PEERCRED: only sompong's uid and root
        ▼
  org-coo-gate.service → runners/coo_gate.py   user org-coo-gate, hub role org_coo
        │  writes: pending coo tasks, two request events, its own charter
        ▼
  hub (Postgres) ◄── org-coo-dispatch.service → runners/coo_dispatch.py   root, hub owner
                         │  one worker at a time, only with ≥ 1 GB free
                         ▼  tmux coo-<id8> in the shared server
                      runners/coo_worker.py → bwrap box → codex | agy Argon | Claude Sonnet
```

## The role allowlist is enforced three times (CTO_Gate_MergeChecklist §4b)

| entry point | guard |
|---|---|
| `runners/coo_gate.py` `op_create_task`, `op_delegate_task`, `op_respawn_clevel` | `lib/coo_policy.check_role` for worker tasks (`check_respawn` + strict key set `{op, session_id, role, host}` + rate limits for `respawn_clevel`) before any hub write; the dispatcher checks again before starting a worker or C-level |
| `runners/coo_gate.py` `op_clevel_letter`, `op_letter_status` (`#1074`) | `lib/coo_policy.check_letter` (`role` in `{cto, cmo, cgo, cfo, cawo, project_manager}`, `kind` in `{question, blocker, report, fyi}`), strict key set `{op, session_id, role, kind, subject, message}`, length caps (`120` / `2000`, refused, never cut), redaction, and `10`/hour per-session rate limit before writing `coo_letter_request` (`org_coo_guard` checks the exact 5-key shape and caps again; `coo_letter_events` security-barrier view for reading back; `runners/coo_dispatch.py` `letter_once` claims `coo_letter_claim` before sending at most once via `tools.send_to_cxo.send`, or for `project_manager` directly to the live `state/locks/project_manager-*.paseo` claim without spawning, and records `coo_letter_done`) |
| `lib/db.create_task` (every Python path that inserts a task) | `coo_policy.check_role(owner_role, role)` right after the owner is resolved |
| the hub, for anything `org_coo` writes | trigger `org_coo_guard` (`org_coo_role.sql` §5): only pending coo tasks for the three worker roles, three task-bound event kinds (`task_created`, `coo_delegate_request`, `coo_close_request`), taskless `coo_respawn_request` (`task_id IS NULL`, JSON payload keys `role` in `{cto, cmo, cgo, cfo}`, `host = 'contabo'`, non-empty `by_session`), taskless `coo_audit` and `coo_field_note` (`actor = 'coo_gate'`, exact payload keys and types, see below), and its own charter |

`org_coo` holds INSERT on the create columns of `tasks`, INSERT on `events`, SELECT on the
owner-owned security-barrier view `coo_respawn_events` (only respawn request/done events),
SELECT on `tasks`, five `c_level_sessions` columns plus UPDATE of
`charter`, and SELECT on the `live_hosts` / `live_sessions` columns the live list needs. Nothing
else: no UPDATE of a task, no DELETE, no other table than the one in the next line. The SQL proves it at the end of every run (§6).

CEO-order mirror (CEO 2026-10-27): SELECT on `orders`, INSERT of its 8 `order_take` columns and UPDATE of `closed_at`, `outcome`, and INSERT of the 5 `project_events` columns `order_close` writes; the triggers `org_coo_orders_guard` / `org_coo_project_events_guard` (§5) hold that to `CO-<n>` rows taken by `sompong` with no project, closed once, and a close event written as `COO#<8 hex>` for a closed order of that project.

Project Monitor read (CEO 2026-10-27, the gate's `portfolio` op): SELECT only, on `projects`, `milestones`, `session_heartbeats` (`project_id`, `at`) and `project_events` (all six columns), added to the `tasks` and `orders` SELECT above. These are exactly the tables `lib.portfolio.monitor_payload(version=2)` reads, the call that feeds Console `/portfolio` (`tests/test_coo_gate.py` re-derives the list from `lib/portfolio.py`, so a new read there fails the test before it fails on the hub). Nothing was added that can write: no INSERT, UPDATE, DELETE or row lock on any of them (the INSERT on `project_events` is the `order_close` grant above, unchanged). `ceo_gos` and `resource_locks` are not read by the monitor and stay closed. `project_events.body` is readable now, because the monitor reads it for the `decided_for_ceo` text and the parked stage and a column grant cannot limit rows; `events` (the audit log) stays write-only. §6's `$portfolio_proof$` runs the monitor's own SELECTs as `org_coo` on each table and tries the writes.

## C-level respawn

The dispatcher selects the role's most recently started Contabo session from
`c_level_sessions` (including legacy rows with an empty host; ties use session ID)
and resolves its session ID with `scripts/resolve-resume-id.sh`
as root. A resolved UUID supplies the resume source and its last eight hex digits
supply the short ID. The launcher forks into a new UUID ending in that short ID
and records the destination UUID in the lock file. Without a resolved UUID, the
dispatcher starts a fresh session. Live rows, the role flock, tmux sessions, and
rate limits must all permit the launch. A successful Contabo `live_hosts` publication
no older than three minutes and a readable local process scan (`/proc/<pid>/cmdline`
and `comm` only, never environ) are required. Any non-tmux process whose argv holds
`cxo-claude.sh` followed by `--role <role>`, or `--session-id <uuid>` for a UUID in a
`state/locks/<role>-*.uuid` file (a claude that outlived its launcher), refuses the
launch. The dispatcher holds `state/locks/coo-respawn-<role>.lock` and a global lock
through the completion event; manual launchers do not take them. Actual starts
(`coo_respawn_done.started = true`) and requests with no completion event yet enforce
one launch per role per ten minutes and three globally per Bangkok day. A request
refused before launch (`started = false`) uses no budget; invalid or future
timestamps count as recent.
The SQL guard requires string role/host/by_session values, rejects null roles,
and its self-proof attempts forbidden done and null-role inserts in rolled-back
subtransactions. Backend exceptions expose only fixed reason codes and class names.

## Audit log and field notes (#38, #24b)

Two more taskless event kinds, both written by the gate as actor `coo_gate`, both append-only for
`org_coo` (INSERT; it holds no SELECT on them, so the COO cannot read them back either).

**Audit.** `scripts/coo-audit-hook.py` is a Claude Code PostToolUse hook. After a tool call it sends
`audit_append {session_id, tool, input, ok}` to the gate and exits 0 with no output, whatever happens:
2 s in total, then it gives up (fail open, it never blocks the COO). The gate checks the session is a
coo session, redacts the input by shape (token formats, `key=value` for secret-named keys, URL
passwords, private keys, long key-like runs), cuts it to 2000 characters and writes `coo_audit
{session_id, tool, input, ok}`. At most 600 rows per session per hour; past that the gate refuses with a
fixed reason and the row is not written. The session id is `CXO_SESSION_ID`, else the hook's own
`session_id` (which is not a hub session, so the gate refuses it: the launcher must export
`CXO_SESSION_ID`). Read it as the hub owner:
`SELECT ts, payload FROM events WHERE kind = 'coo_audit' ORDER BY id DESC LIMIT 50`.

The repo does not register the hook. The PH adds `python3 <root>/scripts/coo-audit-hook.py` under
`hooks.PostToolUse` in SomPong's settings (and under `PostToolUseFailure` if failed calls should show
`ok: false`).

Limits, stated plainly:
- **The hook is fed from SomPong's own settings.** The COO can stop feeding it: edit those settings,
  start a Claude with other ones, or unset the socket path. Nothing is logged that does not pass
  through the hook, and a gate that is down or full costs rows silently (the gate's journal shows
  `refused op=audit_append`). A run of missing rows against the transcript is the signal.
- **What was written, the COO cannot change or delete:** `org_coo` has INSERT only on `events`, no
  UPDATE, no DELETE, no SELECT of these rows. That holds for `org_coo`, not for root on the box.
- Redaction is by shape, not a guarantee: a secret in a shape none of the rules match (a bare
  password, `curl -u user:pass`) is stored. A git SHA is masked like a key. Inputs are cut at 2000
  characters, so a long command is partial. `ok` is only what the hook saw in the event.
- The hourly counter lives in the gate's memory: a gate restart starts it again from zero, and the hub
  trigger cannot count rows it may not read.

**Field notes.** The MCP tool `field_note(skill, tag, text)` (gate op `field_note`) files `coo_field_note
{session_id, skill, tag, text}`. `skill` must be a directory under `.claude/skills/` of the checkout the
gate runs from; `tag` is MISSING, WRONG, COSTLY or CONFIRMED; `text` is one line of at most 600
characters, redacted the same way (a note ends up in a skill file in a public repo); at most 30 per
session per hour. The COO never changes a skill. A CTO or PH reads the notes and folds them in by
hand, under the skill learning loop's rule that one sighting is a note, not a rule:

    bash scripts/hub/org-python.sh tools/coo_field_notes.py list [--since ISO]

prints `skill · tag · ts · text`, oldest first, as root. A note has no folded flag (events are
append-only): keep the `ts` of the last one you folded and pass it as `--since` next time.

Roll-out order after the merge: the grants step (1) first, because it installs the trigger that lets
`org_coo` write these two kinds and runs section 6's proof of both; then restart `org-coo-gate` (read the
tmux warning in CLAUDE.md first); until then the running gate answers `unknown op`. Then the PH wires the
hook.

## The research box (`runners/coo_worker.py`)

bwrap, root mapped to uid 1000 in a new user namespace, all capabilities dropped, environment cleared.
Read-only: `/usr`, an allowlist of `/etc`, Agents/Wikis, Agents/Rules, Agents/Core and Projects/.
Hidden in those trees: every `.git`, untracked and ignored files (`.env`, `state/`, `worktrees/`,
`.venv`), and Core's changes not yet on `origin/main`, except research notes. Writable: `/work` only
(the task's folder). `/root` is empty except the one runner's own auth file. Network is on (the web is
the job). Findings 2026-10-14, same two-part question in the box:

| runner | web | result |
|---|---|---|
| codex `--search exec -s read-only` | built-in web search | correct, 2.6 min (the live test) |
| agy `gemini-4-argon-high --mode plan` | `read_url` only with `runners/coo_agy_settings.json` (headless agy denies every read without a rule; root's own rules allow pytest and the browser tool, so the box binds its own) | correct version, wrong file count (67 of 71), 7 min; once returned a 95-character "waiting for subagent" line, which `is_report` now rejects |
| claude Sonnet, Read/Grep/Glob/WebSearch/WebFetch only, no MCP | WebSearch + WebFetch | correct, 1 min |

Order (`config/plans.yaml` class `research`): codex, Argon, Sonnet. A run with no report falls through.

## Install, rotate, remove (each a Run card, red risk)

1. Grants (applied 2026-10-14, re-run after any change to the SQL; the `portfolio` op needs this re-run, then a restart of `org-coo-gate.service` to load the op):
   `python3 tools/infisical_setup.py run Agents-Core prod --as contabo -- .venv/bin/python deploy/coo-gate/org_coo_role.py --grants-only`
2. Rotation (the old org_coo password leaked: `/run/sompong-coo/org-db.url` is readable by `sompong`,
   and commit a60f1744 holds a literal). Needs contabo write on Infisical Org-Coo (card
   Q-20261013-2053-bf0f). Folder `/gate`, so nothing that reads Org-Coo's root path receives the new value.
   **Probe first, on the same card:** `org_coo_role.py` changes the Postgres password BEFORE `put` stores
   the URL, so a 403 on `put` would lose the new password and the running gate would fail on its next
   reconnect. `python3 tools/infisical_setup.py mkdir Org-Coo prod gate --as contabo` makes the folder if
   missing, then always creates and deletes a nested `probe-<hex>` folder (fail-closed: an existing
   `/gate` cannot skip the write): chain it with `&&` in front of the rotation so a missing grant stops the
   card before anything changes. If `put` still fails after the rotation, run the same card again (mkdir
   is idempotent; the rotation mints a fresh password). Then:
   `python3 tools/infisical_setup.py run Agents-Core prod --as contabo -- .venv/bin/python deploy/coo-gate/org_coo_role.py | python3 tools/infisical_setup.py put Org-Coo prod ORG_DB_URL --stdin --path /gate --as contabo --comment "COO gate hub URL (role org_coo)" --meta provider_name=org-postgres-org_coo --meta console_url=- --meta scope=org_coo --meta expires=never --meta owner=cto`
3. Install or re-point: `bash deploy/coo-gate/install.sh install /opt/MoonieXHQ/Agents/Core /gate`
   Rollback: `bash deploy/coo-gate/install.sh uninstall`. Status: `install.sh status`.
4. SomPong's next session start loads the new "org" server (`scripts/lib/cxo_mcp_config.py`, role coo).
5. Then, with SomPong's owner: drop the `coo-org-db-cred` ExecStartPre from `mooniex-sompong.service`
   and the dead `ORG_DB_URL` at Org-Coo's root path.

## Residual risks

- The box shares the host network: a runner can reach services on localhost (CDP ports, the hub's
  tailnet port without a password). It holds no secret but its own runner login.
- A runner can read its own auth file (codex `auth.json`, Claude `.credentials.json`; agy's rules do
  not allow `/root`). A page that talks it into sending that file out is the main injection risk;
  `secret_hits` stops it in the report, not in a fetch.
- Files under a directory closed to "other" (Projects/MoonieX/ClaudeFlow, mode 700, another owner)
  are unreadable in the box; the researcher says it cannot read them.
- A masked file still shows in a listing; reading it fails (EACCES).
