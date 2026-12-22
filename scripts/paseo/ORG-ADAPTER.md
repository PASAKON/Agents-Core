# Design note: org sessions inside Paseo (next step, no code yet)

Paseo source read at commit 74b33f8 (newer than the pinned 0.22.1; re-check line numbers there).

## 1. Keep the gates, change only the last launch step

All checks stay where they are. Only the call that opens the terminal becomes a Paseo call.

| Path today | Stays | Replaced |
|---|---|---|
| `tools/spawn_ph.py` `spawn` → `launch_command` | claim lock, one PH per project, owner record, brief | running the command in tmux / a Windows task |
| `tools/node_dispatch.py` `_launch_ph_tmux`, `_launch_ph_schtask` | mesh verb, claim, refusals | these two functions |
| `tools/delegate.py` `_spawn_local`, `_spawn_remote` | ledger row, path locks, PH worker cap (2), claim watchdog, worktree | the `spawn-worker*.sh/.ps1` final exec |

The new step: `paseo run --home <home> --no-wait --cwd <dir> --provider <p> --label org=<role>-<sid>
--env K=V … "<prompt>"`. `--home` uses the daemon's owner socket, so no password is needed locally.
The returned agent id goes into the ledger row or PH claim.

Must change with it, or the gates break:

- **Liveness.** Reapers and caps that ask tmux whether a session lives will see a Paseo session as
  dead and free its claim or slot. They need a `paseo ls` / `paseo inspect` check.
- **Launcher work.** `scripts/cxo-claude.sh` / `cto-claude.sh` do more than start claude: session id
  and uuid file, lock file, MCP config, hook settings, handover prompt, host flags. Paseo starts the
  CLI itself and skips all of it. Split the launchers into "prepare" (still run by the spawner) and
  "exec" (Paseo). `resume_uuid` then comes from the agent's `runtimeInfo.sessionId`.

## 2. Identity variables and a mid-chat switch

Pass with `--env`: `CXO_ROLE`, `CXO_SESSION`, `CXO_SESSION_ID`, `ORG_PH_ROLES`, `ORG_PH_LANE`,
`ORG_PH_PROJECT`, `ORG_PH_OWNER`, `ORG_PH_SHELL` when set; `CTO_SESSION`/`CTO_SESSION_ID` only for
a CTO; `WORKER_TASK_ID`, `WORKER_ROLE` for workers. A PH must not get `CTO_SESSION_ID`, so the
daemon's own environment must hold none of these (a systemd or launchd start gives that).

Claude to AGY: verified on 0.22.1 (23 Dec). `paseo run --env PASEO_KIT_PROBE=…` on Claude, then
`switchAgentProvider` to AGY (`agy acp`, API key mode): AGY's shell printed the same value.
Codex: not verified (no quota until 27 Dec). The source agrees: `switchAgentProviderUnlocked`
passes `source.launchEnv` to the config (`agent-manager.ts:3852`), to `buildLaunchContext` (3869)
and to the new session (3962). Paseo adds `PASEO_AGENT_ID`, `PASEO_AGENT_CWD`,
`PASEO_WORKSPACE_ID` itself (1290-1305).

In an AGY conversation `tools/ask_run.py` `resolve_requester` already keeps role cto/cmo when
`CXO_SESSION_ID` or `CTO_SESSION_ID` is set. Only wording says otherwise: `AGENTS.md` item 1,
`scripts/hook-inbox.py` `_build_agy_notice` and the docstring rule of `tools/agy_card_run.py`
`resolve_identity`. That change is a separate PR waiting for the CEO.

## 3. Secrets must not be in the per-agent env

`--env` values are written to disk in Paseo's agent record (`agent-storage.ts:115`
`launchEnv: z.record(...)`; seen in `home/agents/<cwd>/<id>.json` in the test) and follow the chat
to every provider, including a paid or third-party one. So `--env` carries identity only. Never `ORG_DB_URL`, tokens or keys.

Instead: org providers in `config.json` (`org-claude`, `org-codex`, `org-agy`) whose command is a
wrapper that fetches at process start and then execs the CLI, e.g.
`scripts/hub/with-org-db-env.sh claude "$@"`. Nothing secret is saved, and each new provider process
fetches again after a switch. The daemon's own env stays free of secrets too, because every agent
and terminal inherits it (`provider-launch-config.ts:356-358`).
Not verified: that the Claude SDK accepts a shell wrapper as its executable.

Also: an agent with `ORG_DB_URL` can still read it from its own shell, as today.

## 4. Waking a session held by Paseo

Today a letter or card answer lands in the mailbox and `tools/agent_transport.py` types a marker into
tmux; a Paseo session has no pane.

- Keep `lib/mailbox.py` as the store. Nothing changes for the sender.
- In the wake path, if the recipient has a Paseo agent id:
  `paseo send --home <home> --no-wait --behavior queue <agent-id> "<wake marker>"`.
  `queue` does not cut off a running turn. A `<role>-<sid>` → agent id map comes from the label above.
- `tools/mail_wake_sweep.py` uses the same branch. Keep the debounce.
- `scripts/hook-inbox.py` needs no change: it finds the box from `CXO_ROLE` + `CXO_SESSION_ID`
  (or `WORKER_TASK_ID`), which section 2 provides.
- Cross-machine: the dispatcher already runs a verb on the target host; that verb does the send.
- Not verified: whether `send` to a closed (idle-cleaned) agent reopens it.

## 5. Which org hooks run under each CLI

| Hooks | Claude under Paseo | Codex | AGY |
|---|---|---|---|
| `.claude/settings.json` (inbox, guards, log, heartbeat, stop rules) | run when cwd is Agents-Core: Paseo sets `settingSources` user, project, local (`claude/agent.ts:205`) | no | no |
| `.agents/hooks.json` (`org-agy-inbox`, `org-agy-card-run-guard`) | no | no | not verified under `agy acp` |

- Outside Agents-Core (project repos) Claude needs the file from `scripts/lib/cxo_hooks_settings.py`
  through `--settings`; the wrapper in section 3 is the place to add it. Not verified.
- The repo has no Codex hook file. After a switch to Codex there is no secret-env guard, no
  self-repo guard, no inbox drain, no phone-only-command check. Decide before allowing it for
  C-level or PH chats: allow Codex and AGY for workers with a sandbox only, until ported.
- Codex and AGY do not read `CLAUDE.md`; Codex reads `AGENTS.md`. The rules they miss must be in it.
- MCP: a switch keeps `config.mcpServers` (`agent-manager.ts:1510`), but servers Claude got from
  its own files (`--mcp-config`, `.mcp.json`) do not move. Org tools must be given in
  `mcpServers`, without secrets in their env.

## 6. State file, for when an AI stops suddenly

Paseo hands the next provider only the last `HANDOFF_TAIL_LIMIT = 80` timeline rows
(`provider-switch/handoff-context.ts:15`), capped at 100,000 characters, and only user and assistant
messages, tool calls and switch markers. The start of the task is often gone.

Each session keeps `state/handoff/<role>-<sid>.md`, rewritten (not appended) after each step:

1. Goal and definition of done, and who asked (`<role>-<sid>`).
2. Task ids with status; branch, worktree, PR.
3. Done and verified (command and result), then not verified.
4. The exact next step, and anything half-finished (a running command, a held lock or lease, a
   partly applied migration).
5. Open cards and questions (`RUN-…`, `Q-…`) and unread letters.
6. Limits from the CEO or reviewer that still apply.
7. Which provider wrote it, and when.

No secrets. The first prompt after a switch is: "Read the state file at <path>, check it against
`git status` and the ledger, then continue." A hook can remind, but cannot be relied on under Codex,
so the rule has to be in the session's brief and in `AGENTS.md`.

## Open before building

1. The same `--env` switch test for Codex.
2. Wrapper as provider command for claude, codex and `agy acp`.
3. Whether Paseo's Claude sessions appear in `scripts/live-sessions.sh` and accept `SendMessage`.
4. Hook port or a provider limit for Codex and AGY (CTO decision).

## Built: one Project Head in Paseo (first version)

This section wins over the design above where they differ.

Turn it on, on the host that will run the Project Head (the daemon from this kit, installed):

1. `bash scripts/hub/org-python.sh -m tools.paseo_ph configure` writes the providers into Paseo's `config.json`:
   built-in `claude` runs `org-claude.sh`, `codex` and `antigravity` run `org-other.sh`, the rest are disabled.
2. Restart the Paseo daemon.
3. `touch ~/.local/share/mooniex-paseo/home/org-on`. This file is the one switch.
4. From a C-level session: `bash scripts/spawn-ph.sh --project <Name> --runner paseo --kind ... --brief ...`.

**Turn it all off again:** `rm <paseo home>/org-on`. No Project Head can then start or run under Paseo;
tmux sessions and ordinary Paseo chats are untouched. Claims that exist stay held until their chat is
archived: switching off frees nothing.

Without `--runner paseo` nothing changes. `ORG_PASEO_HOME` and `ORG_PASEO_CLI` override the daemon home and CLI.

- Gates: the same claim lock, one PH per project, owner record, brief, resource gate. A spawn is refused
  before any claim when the daemon does not answer or a provider lacks the wrapper.
- Claim: `state/locks/project_head-<sid>.paseo` holds the agent id. A failed `paseo run` releases the claim.
  If Paseo cannot say whether an agent was created, the claim stays until it can.
- Liveness: only an archived or unknown agent is dead. A closed (idle) agent is alive; a stopped daemon
  counts as alive. **To end a Paseo PH, archive its chat** (`paseo agent archive <id>`).
- Wake: worker reports, `send_to_cxo`, mail wake and cross-host letters queue the marker in the chat.
  `scripts/session_orphans.py` shows such a chat as `paseo` and never reaps it.
- Role: Paseo replaces the system prompt, so a SessionStart hook points at `roles/project_head.md`,
  the brief and `state/handoff/project_head-<sid>.md`.
- Providers: Claude. Codex is refused (no org hooks yet). AGY is refused unless all of this holds:
  `<paseo home>/org-agy-ph-on` exists (default off) and `scripts/paseo/agy-hooks` (PR #1024) is present; it then
  gets `ORG_PASEO=1`, `--add-dir` and mode `default` (`acp-default-mode.py` refuses a change of mode).
  Its PreToolUse hooks under `agy acp` were tested live (allow, deny, subagent, swarm). AGY stays off until the
  `.env` guard is merged. An AGY turn gets no role pointer: it has the first prompt and the chat tail.
- Model and effort: the role's, passed to `paseo run`; the wrapper adds the fallback model.
- Permissions: the wrapper removes Paseo's `--allow-dangerously-skip-permissions`, so bypass mode cannot be
  chosen in a Project Head chat.
- tmux: a Project Head under Paseo cannot start a tmux server (`scripts/paseo/bin/tmux`); it can use a
  running one. A tmux binary called by its absolute path is not covered.
- Restarts (tested): with `agents.resumeOnStartup` false the chat stays listed as closed and answers the next
  message with its earlier context. With true the daemon sends "Resume working." to every chat that was
  mid-turn, which re-runs the cut-off step unattended, all chats at once. Keep it false.

Not covered yet: C-levels; spawn over the mesh or by card; Windows; `--resume` of a Paseo PH (reopen its chat
instead); SafeRestart (`tools/restart_run.py`) does not see it; no tmux-style session name, tab or Remote
Control row, and `live-sessions.sh` may show it under another name; per-session memory scope; the session cap
and `session_gc` count launcher locks only; `escalation_watch._ph_locks` sees launcher locks only; ORG_PH_AGY_BRAIN shell mode.
