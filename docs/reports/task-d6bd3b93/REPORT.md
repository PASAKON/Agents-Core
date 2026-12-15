# task-d6bd3b93 — mac_read (Python half)

## Summary
Read-only Mac window for C-levels: `tools/mac_read.py` (`local` on the Mac, `client` on Contabo), `config/mac-read.yaml`, 116 tests, the COO MCP tool and the design doc. The CTO-side tool (registry entry + `cto_mcp_server.py` stub) is NOT landed: the self-repo guard refused `lib/org_tools_registry.py`, which is not in `touches`; it is ready as `docs/reports/task-d6bd3b93/registry.patch`.

## Files Changed
- tools/mac_read.py — new. Verbs sessions.list, session.digest, session.read, file.read, status; lane scope, deny list, redaction; `local` and `client` modes; `mac_read(verb, args)`.
- config/mac-read.yaml — new. Lanes, can_see, folder scope, scan_cap. Parsed by a stdlib subset parser (checked equal to yaml.safe_load in a test).
- tests/test_mac_read.py — new, 116 tests.
- runners/coo_mcp_server.py — `mac_read` in TOOL_NAMES, a lazy-import function, and the `_serve` registration.
- docs/design/mac-read.md — access model, blast radius, redaction, audit/rate-limit contract for the Console, wiring status.
- docs/reports/task-d6bd3b93/registry.patch — the held-back change (see Issues).
- docs/reports/task-d6bd3b93/REPORT.md — this file.

## Commits
- 6b6eaa80 — tools: mac_read — read-only Mac sessions/files window (local + client), config, tests
- 9ef9c60a — runners: mac_read tool on the COO MCP server; registry test held back (path not in touches)
- 325f6047 — docs: mac-read design; registry patch for the paths outside touches
- (this report is committed after 325f6047)

## Tests
- ran: `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_mac_read.py tests/test_universal_takeover.py tests/test_coo_mcp_server.py tests/test_org_p2_gates.py scripts/test_tool_parity.py scripts/test_cto_mcp_server.py tests/test_mail_envelope_letters.py tests/test_coo_gate.py`
- passed: 584 (baseline before my change: 468; +116 new)
- failed: 1 — `tests/test_coo_gate.py::test_coo_ask_run_hub_error_comes_back_as_ok_false`, failing identically before my change (baseline run): the worker env has `WORKER_TASK_ID` set, so ask_run refuses with "a worker cannot claim role 'coo'" instead of "the hub is unreachable".
- skipped: 0
- Guard mutations: 11 guards broken one at a time (lane filter in `locate` and in `sessions.list`, realpath, second deny-list check, `hide`, brain-folder lane check, reminder stripping, files-touched filter, result redaction, `lane` stripping in the client, unknown-lane rule). The suite failed on every one; file restored from git after each. Script: scratch only.
- Patch check: `registry.patch` applied to a clean export of 325f6047: `tests/test_mac_read.py`, `scripts/test_tool_parity.py`, `scripts/test_cto_mcp_server.py`, `tests/test_org_p2_gates.py`, `tests/test_coo_mcp_server.py` pass; `test_registry_names_match_prod()` returns True; mac_read is in PH_WITHHELD_TOOLS and served to the CTO. (`scripts/test_org_tools_registry.py` under pytest fails 12 + 1 error with `ArchivedDB`, identically on the unpatched worktree; it is a script-style suite.)
- Real-data smoke on this box's own transcripts (counts only, no content read): lists 56/7/2 sessions for cto/cmo/coo in under 2 s; a 77.6 MB Claude transcript pages through in 20 pages, 3,941 turns, 22.5 s, 0 malformed turns; independent secret-regex scan of every output: 0 hits.

## Issues / Blockers
- BLOCKER (sent to CTO as dev_message): `lib/org_tools_registry.py` is outside `touches`; self_repo_guard (ADR 0020) refused the Edit. The registry entry, the `runners/cto_mcp_server.py` stub (it reads `reg.BY_NAME["mac_read"]`, so it cannot land alone) and the expected-name set in `scripts/test_org_tools_registry.py` are in `registry.patch`. To land: declare `lib/org_tools_registry.py` and `scripts/test_org_tools_registry.py` in touches, then `git apply -p1 docs/reports/task-d6bd3b93/registry.patch` (it also re-adds the registry test to `tests/test_mac_read.py`) and delete the patch file. Until then only the COO has the tool.
- Tier: this is a security boundary (lane scoping, path checks, redaction) written by Sonnet 5.5. I recommend an Opus / security_engineer review of `tools/mac_read.py` before merge; my mutation checks show the tests bite, not that the design has no hole.
- The Console half (route `POST /api/run/mac-read`, lane from the token, audit, rate limit, peer exec) is the paired task and was not touched or tested.

## Notes for Reviewer
- Reach of the change (pre-work list): `tools/takeover.py` is NOT edited; `mac_read` execs its `_UNIVERSAL_PROBE_PY` source (a string, so "import" is impossible) in a private namespace with `{"mode": "library"}` and uses its parsers. It replaces `_head_lines`/`_tail_lines` (windowing for paging) and stubs `_peek_unread_inbox`, `_git_summary`, `_find_matching_handoffs`. If takeover renames a parser the answer is `error: probe` and the tests fail. It also imports `tools.takeover.redact_secrets` and `infer_takeover_lane`, and `tools.ask_run._call/Refused/HubError`. `cxo_mcp_config` reads COO `TOOL_NAMES`, so the allowed-tools list for COO now includes `mcp__org__mac_read` (derived, no edit); `tests/test_coo_gate.py` pins that dynamically.
- Lane rule worth a look (`session_lane`): config words AND takeover's inference must name exactly one lane; none or two = `unknown` = CTO-only. takeover's own fallback "cto" counts as no evidence. On this box 31 of 56 CTO-visible sessions are `unknown`: an untitled session is invisible to CMO/COO by design.
- `locate()` counts id-prefix matches only among sessions the caller may see (my own first version counted all, a lane oracle; fixed before commit).
- Deny list is in code on purpose and checked on both the written path and the realpath. `file.read` pages are line-aligned so a secret is never split; the control test `test_secret_cut_by_page_boundary_control_leaks_without_alignment` proves the case can fail.
- gitleaks blocked my first commit on three synthetic secrets in the tests; I built them at run time instead of using `--no-verify`.

## Not checked / risk
- Not run on a real Mac or with the real Console peer; Python 3.9 not run (no 3.9 on this box). Only a 3.9 grammar check (`ast.parse(feature_version=(3,9))`) and a scan for 3.10+ APIs. A Mac-only difference (APFS case, `/Users/gob` paths, a different takeover version) could break it.
- Redaction is pattern-based: emails, personal names and free-text customer messages pass through (phone, LINE id, national id, account shapes and secrets are masked). A secret in an unknown format can leak; the lane and folder scope are the real controls.
- Lane words in `config/mac-read.yaml` are my reading of the brief (e.g. "care" for COO, "Console" for CTO) and need an owner's review; a wrong word hides a session or, for an ambiguous title, sends it to the CTO.
- `session.digest` reads only the last ~600 KB of a transcript; an offset-only `session.read` re-parses from the top each page (linear cost per page; the client should pass `next_cursor`, which makes it constant).

## Skill learning
- MISSING [CXO_Protocol_DevSpawn §touches] : a brief that asks for "an MCP tool in runners/cto_mcp_server.py" must also list `lib/org_tools_registry.py` and `scripts/test_org_tools_registry.py` in `touches` (registry parity tests require them); the guard stopped me after the design was done · evidence: task-d6bd3b93, self_repo_guard refusal, registry.patch
- MISSING [ALL_Protocol_Takeover §parsers] : the AGY/Codex/Claude parsers live inside the `_UNIVERSAL_PROBE_PY` string and cannot be imported; a library caller execs it with `{"mode": "library"}` argv, and gets only a tail window unless it replaces `_head_lines`/`_tail_lines` · evidence: tools/mac_read.py `_load_probe`, task-d6bd3b93
- COSTLY [no owner] : gitleaks pre-commit blocks synthetic secrets in test fixtures; build them at run time (`"Zq8v" + "Lm2X"`) instead of `--no-verify` · evidence: 6b6eaa80 (first commit refused, 3 findings)
- COSTLY [no owner] : the Bash hook refuses any `cd` with a variable in it, even inside a compound command; use absolute paths, `git -C`, or a Python script that sets `cwd` · evidence: task-d6bd3b93, 2 blocked calls
- COSTLY [no owner] : the repo's pytest config hides the final "N passed" line under `-q`; count progress dots, or drop `-q` · evidence: task-d6bd3b93 run6
- MISSING [no owner] : `tests/test_coo_gate.py::test_coo_ask_run_hub_error_comes_back_as_ok_false` fails in every worker session (WORKER_TASK_ID is set); it should `monkeypatch.delenv("WORKER_TASK_ID")` · evidence: baseline run, task-d6bd3b93
