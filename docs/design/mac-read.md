# Mac read-only window for C-levels (`mac_read`)

**Order:** CEO, Q-20261215-1010-3496, "อนุมัติตามแบบนี้ ทุก C-level" and, through the CMO, "เฉพาะงานสายงานที่คุณดูแล
และ Session PH ย่อยเท่านั้น". **Task:** task-d6bd3b93 (this repo: the Python half). The transport, the audit and the
rate limit are the paired Console task (`mooniex-console`, route `POST /api/run/mac-read`).

Before this, a C-level on Contabo that needed to know what a Mac session did (a limit-reach, a hand-over, a Codex or
AGY room the CEO worked in) had to raise a Run card and wait for a tap. Now it reads the Mac itself, read-only,
for its own lane.

## What it is

One file, `tools/mac_read.py`, stdlib only and Python 3.9-compatible (the Mac's bare `python3` may be 3.9 and has no
PyYAML), two modes:

| Mode | Runs on | What it does |
|---|---|---|
| `local` | the Mac | Reads transcripts and files. The Console peer executor execs it with fixed argv: `python3 tools/mac_read.py local <verb> --json '<args-json>'`. Prints one JSON object and exits 0 (ok) or 1. |
| `client` | Contabo | `mac_read(verb, args)` calls the Console `POST /api/run/mac-read` with the session's org token (`tools.ask_run._call`, so the token loading is the one every Run Inbox tool uses). The MCP tool `mac_read` is a thin wrapper. |

Policy lives in `config/mac-read.yaml` (lanes, who sees which lane, folder scope). A missing or broken config refuses
every verb (`error: config`): it fails closed.

## Verbs

| Verb | Args | Returns |
|---|---|---|
| `sessions.list` | `since?` (`6h`, `3d`, ISO), `app?` (`claude\|agy\|codex`), `limit?` <= 300 | `[{app, id, title, lane, cwd, first_ts, last_ts, bytes}]`, newest first |
| `session.digest` | `id`, `since?` | first request, last user requests, last assistant answers, files touched, `RUN-`/`Q-` cards, commits, PRs, `quota_stopped`. For catching up after a limit-reach. Reads the last ~600 KB of the transcript (what `tools/takeover.py` reads); older turns come from `session.read`. |
| `session.read` | `id`, `offset?`, `limit?` <= 200 turns, `cursor?` | `[{ts, role, text}]`, `next_offset`, `done`, and `next_cursor` while more remains. No total cap: a 300 MB transcript pages through. |
| `file.read` | `path`, `offset?`, `limit?` <= 256 KB | text, `offset`, `next_offset`, `eof`. Pages begin and end on a line. |
| `status` | none | uptime, load, CPUs, RAM, disk, counts and names of claude/agy/codex processes. Never their arguments. |

`session.read` pages by turn index (`offset`). `next_cursor` (`<byte>:<turn index>`) is an optional shortcut that
lets the next page start where the last one stopped instead of re-parsing from the top; a wrong or stale cursor is
ignored or merely returns different turns, never more than the lane allows.

### Parsers are shared, not copied

AGY and Codex are normalised by the same parsers `tools/takeover.py` ships to every host. They live inside the string
`_UNIVERSAL_PROBE_PY`, so they cannot be imported by name. `mac_read._load_probe()` runs that same source in a private
namespace with a request that selects no mode (so nothing prints), then calls its `_parse_claude_jsonl`,
`_parse_agy_conversation`, `_parse_codex_rollout`, `_load_agy_db_index` and `_load_codex_index`. `tools/takeover.py`
is unchanged. Two things are replaced in that namespace:

* the line readers, so the parsers see a window of lines instead of only the tail of the file (this is what makes
  paging possible);
* the three helpers that read other sessions' mailboxes, run git or read hand-off docs. Nothing of those is returned.

If `takeover.py` renames one of the functions, `mac_read` answers `error: probe` and names the missing one; the tests
fail first.

## Access model

**Who may call.** Only a C-level. The tool is in the org tool registry but not in `PH_TOOLS`, so a Project Head is
not served it and `dispatch` refuses it. On the COO server it is in `TOOL_NAMES`.

**Whose lane.** The caller's lane comes from the org token the Console authenticates, never from the caller. The client
strips any `lane` the caller puts in `args`; the Console must overwrite it from the token. `local` rejects a lane
that is not a key of `can_see` (`lane_not_allowed`).

**What a lane sees.** `can_see` in the config: `cmo` sees `cmo`, `coo` sees `coo`, `cfo` sees `cfo`, `cgo` sees `cgo`,
`cto` sees `cto` and `unknown`. A session's lane is decided so that a wrong guess can only *hide* a session:

1. Words from `lanes:` in the config (project names, the lane word) are matched as whole words against the title,
   project, role label, owner and cwd. A PH title such as `PH#f9dc0412 (CMO) - BlackLiquidity` lands in `cmo`.
2. `tools/takeover.py infer_takeover_lane` is asked too. Its fallback answer is `cto` when it finds nothing, so a
   `cto` answer from it adds no evidence.
3. Exactly one lane must come out. None, or two (a title that says both CMO and CTO), is `unknown`: the CTO's only.

A session outside the caller's lane answers exactly as a session that does not exist (`not_found`, "no such session in
your lane"), and an id prefix is counted only among sessions the caller may see, so neither the message nor
`ambiguous_id` tells a caller that another lane's session exists.

**Which files.** `file.read` accepts only an absolute path that, after `realpath`, is either

* under `hq_root` (`/Users/gob/MoonieXHQ`) and inside a folder the config gives `all` (Agents/Core, Agents/Rules,
  Agents/Wikis) or the caller's own lane, and not in `files.hide`; or
* under `~/.gemini/antigravity/brain/<conversation>/` where that conversation is a session the caller's lane may see.

The check is on the real path, component-wise (`/Users/gob/MoonieXHQ-evil` is not under `/Users/gob/MoonieXHQ`),
case-insensitive (APFS), and a symlink that leaves the allowed tree is refused. The file is opened with
`O_NOFOLLOW`, must be a regular file (a FIFO, device or directory is refused) and must not be binary.

**Never returned.** The deny list is in code, not config, so no edit of the YAML can switch it off. It is checked on the
path as written *and* on its real path, so a harmless-looking symlink to a key file is refused:
`.env*`, `*.env`, `*.pem`, `*.key`, `*.p12/.pfx/.p8/.jks/.keystore/.kdbx`, `id_rsa*` and the other SSH key names,
`*token*.json`, `*secret*.json|yaml|yml|toml`, `credentials*`, `auth.json`, `.netrc`, `.npmrc`, `.pypirc`, `.pgpass`,
`.git-credentials`, `service-account*.json`, `Login Data*`, `Cookies*`, `Web Data*`, `Local State`, `known_hosts`, and
any path through `.ssh`, `.gnupg`, `.aws`, `.azure`, `.kube`, `.docker`, `.git`, `Library`, `User Data`, a `*profile*`
folder, `browser-home*` or `chrome-user-data*`.

## What is redacted

Every string in every answer (both modes: `local` before it leaves the Mac, `client` again on arrival) goes through
`redact()`. Structural fields (`id`, `ts`, `role`, `app`, `lane`) are not touched.

* Secret shapes: everything `tools.takeover.redact_secrets` knows (`sk-`, GitHub, Slack, JWT, Bearer), plus AWS and
  Google keys, Stripe keys, Telegram bot tokens, npm/GitLab/HF tokens, PEM private key blocks, `Authorization:` headers,
  `user:password@host` URLs, `name=value` where the name holds `token`, `secret`, `password`, `api_key`, ... and any
  200+ character base64-looking blob. Output: `[REDACTED]`.
* People and accounts: Thai mobile numbers and international `+` numbers (`[PHONE]`), LINE user ids
  `U` + 32 hex (`[LINE-ID]`), Thai national ids (`[ID-MASKED]`), bank-account shapes and numbers that follow
  `account`, `MT4/5`, `login`, `uid`, `พอร์ต`, `บัญชี` ... (`[ACCOUNT]`).
* `<system-reminder>` blocks are dropped from turns.
* A turn is cut at 6,000 characters; a `session.read` page at ~90,000 characters.
* `file.read` pages end and start on a line, so a secret is never split across two pages where neither half matches
  a pattern (test `test_secret_cut_by_page_boundary_*`, with a control that leaks when alignment is off).

Redaction is pattern matching. It lowers the chance of a leak; it is not a proof. The deny list, the lane scope and
the folder scope are the controls that do not depend on a pattern matching.

## Blast radius

What a stolen or misused C-level org token can do through this route, and nothing else:

* read sessions and files **of any C-level lane** on the Mac, redacted, within the Console's rate limit. The C-level
  org token is one shared secret; the lane comes from the caller's `X-Run-Session` name, which a token holder can set
  to any C-level. Lane scope is a policy filter for honest callers, not a security boundary. The CEO approved this
  blast radius on Q-20261215-1010-3496 ("a leaked C-level token reads every Mac transcript"). Real per-lane isolation
  needs one token per lane (a CEO + Infisical change, not built);
* no write, no delete, no command, no network call from the Mac, no process arguments, no environment;
* it cannot read `.env`/keys/cookies/browser data, or anything outside
  `/Users/gob/MoonieXHQ` and the AGY brain folders.

What it does **not** change: a Mac session's transcript can hold things its author typed. Customer messages in the COO
lane pass through with phone numbers, LINE ids and account numbers masked but names and message text intact. That is the
COO's own lane data, and the CEO's order is limited to the lane.

The `local` mode can read whatever the Mac user can. Its only protection is that the Console peer executor runs it with
fixed argv and the caller never chooses the command line; the Console must pass `--json` as one argv element (no shell).

## Audit and rate limit (the Console's half)

Not in this repo. The Console must, for every call: authenticate the org token and derive the lane from its class;
overwrite `args.lane`; log caller, lane, verb, a hash of the args (not the path or id in clear if the Console prefers),
the outcome code and the byte count; and rate-limit per token. Suggested starting point: 30 calls a minute and 2 MB a
minute per token, with `file.read` and `session.read` counted by bytes returned. This module returns `error` codes the
Console can log without reading content: `bad_args`, `lane_not_allowed`, `not_found`, `ambiguous_id`, `denied`,
`config`, `probe`, `internal` (the exception class name only, never its text, which can quote file content).

## Mac requirements

* A checkout of this repo on the Mac at the path the Console execs (`/Users/gob/MoonieXHQ/Agents/Core`), kept current by
  the usual kit sync. `config/mac-read.yaml` ships with it.
* `python3` 3.9 or newer, stdlib only. Not tested on a real Mac (see the task report).
* The Mac's own copy of `tools/takeover.py` is the one whose parsers run, so a Mac and a Contabo that disagree on
  takeover versions show up as `error: probe` rather than as wrong output.

## Wiring status (task-d6bd3b93)

Done and tested: `tools/mac_read.py`, `config/mac-read.yaml`, `tests/test_mac_read.py`, the COO MCP server tool.

Held until the CTO declares the paths (the self-repo guard refused `lib/org_tools_registry.py`, which this task's
`touches` does not list): the registry entry, the CTO server stub and the expected-name test. They are ready as
`docs/reports/task-d6bd3b93/registry.patch`, verified on a clean export of the commit
(`git apply -p1 docs/reports/task-d6bd3b93/registry.patch`). Without it, only the COO has the tool.

## Tests

`tests/test_mac_read.py`: config parsing and fail-closed, redaction, deny list, `file.read` (lane, hide, symlinks,
`..`, sibling prefix, case, FIFO, binary, bad args, paging, page-boundary secret), lane scope on every verb for every
lane, the no-oracle answers, paging past the parsers' own 400-turn window, digest, status, `run_local` never raising
or echoing content, the CLI, the client and the COO server. Each guard was also broken in turn (lane filter, realpath,
the second deny-list check, `hide`, the brain-folder lane check, reminder stripping, files-touched filter, redaction,
`lane` stripping, unknown-lane handling) and the suite failed every time.
