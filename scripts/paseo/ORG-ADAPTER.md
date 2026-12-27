# Org sessions inside Paseo: one Project Head (first version)

## Turn it on

On the host that will run the Project Head, with the daemon from this kit installed:

1. `bash scripts/hub/org-python.sh -m tools.paseo_ph configure` writes the providers into Paseo's `config.json`:
   built-in `claude` runs `org-claude.sh`, `codex` and `antigravity` run `org-other.sh`, the rest are disabled.
   `claude` and `codex` go through `as/claude` and `as/codex`: Paseo's Usage page skips a login whose command file
   has any other name.
2. Restart the Paseo daemon.
3. `touch ~/.local/share/mooniex-paseo/home/org-on`. This file is the one switch.
4. From a C-level session: `bash scripts/spawn-ph.sh --project <Name> --runner paseo --kind ... --brief ...`.

**After every `install` of the kit, run step 1 again.** `install` writes `config.json` anew, without the org
providers. Until then a spawn is refused.

**Turn it all off:** `rm <paseo home>/org-on`. No Project Head can then start or run under Paseo; tmux sessions
and ordinary Paseo chats are untouched. Claims that exist stay held until their chat is archived.

Without `--runner paseo` nothing changes. The daemon home is `~/.local/share/mooniex-paseo/home`, or
`/opt/mooniex-paseo/home` when only that exists (Contabo). `ORG_PASEO_HOME` and `ORG_PASEO_CLI` override home and CLI.

## A C-level in Paseo (first version, off by default)

CEO decision Q-20261223-1032-b1e2: build it, then try CMO first. Contabo only, Claude only.

1. `echo cmo >> <paseo home>/org-clevel-on`. Its own switch, one role per line; `org-on` does not cover it.
2. `bash scripts/hub/org-python.sh -m tools.paseo_clevel start --role cmo`.

One session per C-level: the start is refused while a session of that role is live in tmux or in Paseo, or
when tmux cannot say. The wrapper checks again each time Paseo opens the chat. The tmux launchers refuse a
role that is live in Paseo when `ORG_SINGLE_CLEVEL` is on (for the CTO always).

**Turn it off:** remove the role from `org-clevel-on`. A chat that is already running goes on until its claude
process ends, so archive it (`paseo archive <agent id>`) before you start the role in tmux.

**Paseo is broken and the role must come back in tmux:** a claim that Paseo cannot answer for counts as alive.
Stop the Paseo service first, so that no second session can run. Then move
`state/locks/<role>-<id>.paseo` away and start the role in tmux.

Letters reach it like any other C-level, and wake its chat. `live-sessions.sh` lists it only while its claude
process runs: Paseo closes an idle chat, and the next letter opens it again. SomPong's `read_session` cannot show
it, because there is no pane.

The check for a live tmux room needs the real tmux socket: never set `PrivateTmp=yes` on the Paseo service. tmux
would answer "error connecting", which reads as "no room", and two sessions of one C-level could run.

### Memory

On a host with the flag `ORG_SESSION_SCOPE`, every org chat runs in a systemd scope of its own
(`org-paseo-<role>-<id>-<pid>.scope`, the limits of a tmux session), so a heavy one cannot slow the daemon or another
chat. The scope is bound to the Paseo service: when the service stops, the chats stop too. With `ORG_JOB_SCOPE`, what
the Bash tool starts gets a limit of its own as well (`scripts/lib/job-scope.sh`). Ordinary chats stay in the service.

### After a reboot or a restart of the daemon (Contabo)

Paseo starts by itself once the shared tmux server is up, and keeps every chat. Before the daemon starts,
`stop-leftovers.sh` ends claude processes and background jobs of org chats that outlived the last run; if it cannot,
the service does not start and tries again. So no chat gets a second claude and no job is started twice. Then
`mooniex-paseo-wake.service` tells each org session, one at a time, that its timers and jobs are gone. The planned
restart (`tools/restart_plan.py`) leaves these sessions out and warns when one is in the middle of a turn.
On the Mac nobody is told: a letter or the CEO's next message wakes the chat.

### Handover from a live tmux C-level

`python -m tools.clevel_handover <verb> --role <role> --session <id>`, run on that host by the CTO. The new session
learns first and gets the role last:

1. `begin` writes a digest of the old transcript (`tools/session_digest.py`) and opens a learner chat. It has no org
   role, no MCP server and four file tools; `learner-guard.py` lets it read this repo without `state/`, the wikis and
   its own folder, and write only its notes, questions and exam answers.
2. It asks the old session with `questions/NN.md`, which arrive as letters; the old one replies with `answer`.
3. The old session writes `background.md` (its timers, waits and running jobs, or "none") and an `exam` of at least
   8 questions, one or more of them standing orders of the CEO. `grade` fails on one wrong standing order or on more
   than 2 wrong answers.
4. `switch` closes the old room, checks that it is gone, and gives the learner the role under the same id. If any
   step after that fails, the old session opens again in tmux with its own history.
5. `back` returns the C-level to tmux with the Paseo chat's history, `back --old` with the old session's.

`switch` and `back` never open one side before the other is proven closed. If Paseo cannot confirm it, they stop and
say so, and then no session of that role may be running: archive the agent by hand and run `back --old`.

## From a C-level on another host (Mac only)

On Contabo: `bash scripts/spawn-ph.sh --host mac --runner paseo --project <Name> --kind ... --brief ...`, or
`bash scripts/hub/org-python.sh -m tools.spawn_ph mesh --host mac --project <Name> --runner paseo`.

- Same gates, claim, owner record and fixed brief stub as the tmux mesh spawn; the Paseo preflight runs on
  the Mac before any claim. winbox is refused. A Mac checkout without this refuses the request and starts
  nothing.
- Send the brief as a letter: `send_to_cxo` to `project_head-<sid>`. It needs `ORG_MESH_DISPATCH=1` in the
  sender's environment and works on the host that started the PH (record
  `state/locks/project_head-<sid>.remote`). The Mac accepts it from the owner's lane only, stores it, then queues
  a wake in the chat. A tmux Project Head on another host is briefed with `SendMessage` (Remote Control), which
  a Paseo chat does not have.

## How it behaves

- Gates: the same claim lock, one PH per project, owner record, brief and resource gate. A spawn is refused
  before any claim when the daemon does not answer or a provider lacks the wrapper.
- Claim: `state/locks/project_head-<sid>.paseo` holds the agent id. A failed `paseo run` releases the claim.
  If Paseo cannot say whether an agent was created, the claim stays until it can.
- Liveness: only an archived or unknown agent is dead. A closed (idle) agent is alive; a stopped daemon
  counts as alive. **To end a Paseo PH, archive its chat** (`paseo agent archive <id>`).
- Wake: `lib/mailbox.py` stays the store. Worker reports, `send_to_cxo`, mail wake and cross-host letters queue
  the marker in the chat (`paseo agent send --behavior queue`), which does not cut off a running turn and reopens
  a closed chat. `scripts/session_orphans.py` shows such a chat as `paseo` and never reaps it.
- Role: Paseo replaces the system prompt, so a SessionStart hook points at `roles/project_head.md`, the brief
  and `state/handoff/project_head-<sid>.md`.
- Model and effort: the role's, passed to `paseo run`. An effort that Paseo does not offer for the model is
  left out, with a warning. The wrapper adds the fallback model.
- Newest model (CEO, 24 Dec 2026): each time an org chat opens, the wrapper turns any `claude-opus-*` into
  `opus[1m]`, `claude-sonnet-*` into `sonnet` and `claude-haiku-*` into `haiku`. claude's aliases follow each new
  release; Paseo's own list does not. A model picked in the app while the chat is open runs as picked until the
  chat opens again. claude ends with an error for a model it does not know. An alias only reaches a model that the
  installed claude knows, so the claude of each unix user (root, sompong) has to be up to date.
- Permissions: the wrapper removes Paseo's `--allow-dangerously-skip-permissions`, so bypass mode cannot be
  chosen in a Project Head chat.

## Providers

Claude. Codex is refused unless `<paseo home>/org-codex-ph-on` exists (`org-codex-clevel-on` for a C-level).
`enable-codex-paseo.sh apply` sets both only after Codex itself lists the secret-env guard, the self-repo guard, the
inbox drain and the phone-only-command check as trusted. Codex skips an untrusted hook file in silence, so the hooks
go in its system folder: `/etc/codex`, on winbox `C:\ProgramData\OpenAI\Codex`.

AGY is refused unless all of this holds: `<paseo home>/org-agy-ph-on` exists (default off) and
`scripts/paseo/agy-hooks` (PR #1024) is present. It then gets `ORG_PASEO=1`, `--add-dir` and mode `default`
(`acp-default-mode.py` refuses a change of mode). Its PreToolUse hooks under `agy acp` were tested live (allow,
deny, subagent, swarm). The same filter adds the role pointer to AGY's system prompt, with the shell commands
that replace the org MCP tools, which AGY does not get.

Measured on the Mac, 23 Dec 2026, one short test chat, Claude to AGY and back: role, a remembered word, the folder
guard and letters worked on both. AGY asks before each command that its own allow list lacks, so a Project Head
there waits until someone answers in Paseo. A long chat and a real task on AGY are not tested. AGY stays off
until the CTO decides otherwise.

A Project Head starts on AGY when `config/plans.yaml` `ph_brain_models` names a model for its project and
`org-agy-ph-on` exists (CEO 2026-12-25: PH CtoDesk on Gemini Helium Medium). `spawn-ph.sh --runner paseo` then opens
the chat on AGY in mode `default`; the flag `ORG_PH_AGY_BRAIN` has no part in it. That flag
only keeps a new Project Head from starting on Claude under Paseo; one that is open can be switched to Claude, Codex
or AGY in the app (CEO 2026-12-26, O-20261226-0640-c681).

A C-level chat may run AGY only when `<paseo home>/org-agy-clevel-on` exists and `org-clevel-on` lists its role
(#1061). This includes a chat that came through `tools/clevel_handover.py`, but only once its phase is `granted`:
one that still learns stays on Claude.

The COS may run AGY only when `<paseo home>/org-agy-coo-on` exists (default off). `coo.sh` then starts it as the user
`sompong`, never as root, with the environment and the tool servers of the Claude chat. That user needs its own AGY
login. The family gate is a Claude hook, so on AGY there is none; instead no message of the family reaches it:
- SomPong's message bridge holds each event that is not the CEO's until the chat is on Claude again, and tells the CEO
  once for each. Install that bridge version before you create the flag.
- `coo-agy.py`, between Paseo and AGY, asks the inbox who sent each event. It refuses a prompt with a family message
  and cuts those messages out of the old chat that Paseo adds after a switch. It fails closed.
- AGY asks in the app before each tool, except `reply` (text only) and `skip` for an event of the CEO's, and `ask_ceo`.
What Claude wrote about the family before the switch stays in the old chat, and AGY can read it. So can it read the
COS's own files. After the switch back, the old chat that Paseo adds holds message tags, so the family gate treats
Claude's first turn as the family's and asks the CEO more often.

A refusal answers Paseo's opening ACP request with an error, so the app shows the reason and asks for Claude
instead of "ACP connection closed".

`clevel_handover back` opens tmux with the latest Claude conversation. Words said on AGY are not in it, so bring
the state file up to date and switch the chat back to Claude before you run `back`. Paseo then hands over the tail of
the chat, AGY's part included, once a message starts Claude; without that, only the state file has it.

## Identity, secrets and the switch of AI

- `--env` values are saved in Paseo's agent record and follow the chat to every provider. So `--env` carries
  identity only (`ORG_PASEO_PH`, `CXO_*`, `ORG_PH_*`), never `ORG_DB_URL`, a token or a key. The wrapper
  fetches the database address when the process starts.
- A PH gets no `CTO_SESSION_ID`, so the daemon's own environment must hold none of these and no secret: every
  agent and terminal inherits it.
- `ORG_DB_URL` stays readable from the session's own shell, as in tmux.
- After a switch of AI (measured on the Mac, 23 Dec: Claude to AGY to Claude), Paseo starts claude without an
  effort. The wrapper then adds the role's. An effort or "thinking off" chosen in the chat wins; choosing
  the default (`auto`) also gives the role's effort. Paseo shows `auto` after the switch back, while claude runs
  at the role's effort (`medium`): check the process arguments, not the label. The role's effort does not follow
  the chat to AGY, which ran at `high`.
- The hub row keeps its first `spawned_at` through a switch or a reopened chat. `resume_uuid` is filled at close
  from `state/locks/project_head-<sid>.uuid`, which the SessionStart hook writes: the latest Claude conversation.
  After a switch that conversation holds only the tail Paseo handed over, and never an AGY turn made after it.
- After a switch of AI, Paseo hands over only the tail of the chat (80 rows, 100,000 characters in source commit
  74b33f8). The start of a task is often gone. The session keeps `state/handoff/<role>-<sid>.md`, rewritten
  after each step, with no secrets: goal and who asked; task ids, branch and PR; what is verified and what is
  not; the next step and anything half done; open cards and questions; limits that still apply; which AI wrote it.

## tmux and restarts

- A Project Head under Paseo cannot start a tmux server (`scripts/paseo/bin/tmux`). With a server running,
  tmux works as usual; with none, every command fails as tmux itself would. A tmux binary called by its
  absolute path is not covered.
- Restarts (tested): with `agents.resumeOnStartup` false the chat stays listed as closed and answers the next
  message with its earlier context. With true the daemon sends "Resume working." to every chat that was
  mid-turn, which re-runs the cut-off step unattended, all chats at once. Keep it false.

## Not covered yet

workers; spawn by card; Windows; `--resume` of a Paseo PH (reopen its chat
instead); SafeRestart (`tools/restart_run.py`) does not see it; no tmux-style session name, tab or Remote
Control row, and `live-sessions.sh` may show it under another name; per-session memory scope; the session cap
and `session_gc` count launcher locks only; `escalation_watch._ph_locks` sees launcher locks only;
ORG_PH_AGY_BRAIN shell mode.
