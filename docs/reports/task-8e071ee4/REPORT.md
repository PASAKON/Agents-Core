# REPORT task-8e071ee4

Order: `O-20261216-2222-1b9a` — Black Liquidity TikTok DM automation (SendPulse) for Defense & Offense modes plus EXNESS/XM closing funnel.

## Files Changed

- `docs/ops/bl-dm.md` — Verified SendPulse TikTok API & webhook §Facts (via web documentation search) with source URLs, exact field names/enums (`contact_id`, `message.type`, `message.text`, webhook `service`/`title`/`contact`/`info`), TikTok 48h/10-message window rules, plain verdict on Offense routes on SendPulse Standard ($12) including Thailand/APAC Comment-to-Message vs SendPulse status, funnel stages, private placeholder contract, live gate, and run instructions.
- `config/bl-dm.yaml` — Intents (`rebate`, `open_account`, `signal_vip`, `other`) with Thai/English keywords, synonyms, common misspellings, thresholds, `[DRAFT]` placeholder Thai DM scripts (no customer names, no amounts, no real links/codes), broker keywords (`exness`, `xm`), and broker closing scripts using `{exness_link}` and `{xm_code}`.
- `tools/bl_dm/__init__.py` — Package entrypoint.
- `tools/bl_dm/__main__.py` — Enables `python -m tools.bl_dm <subcommand>`.
- `tools/bl_dm/intent.py` — Thai/English text normalizer, Thai tone-mark/vowel-mark tolerant fuzzy matcher (`rapidfuzz` if installed else `difflib.SequenceMatcher` + sliding character windows for unspaced Thai), threshold gating (`"none"` below threshold), and broker hint detection (`exness`/`xm`).
- `tools/bl_dm/ledger.py` — SQLite ledger at `--state-dir` (default `/opt/MoonieXHQ/Work/bl-dm/state`, rejects paths inside the repo), tables `conversations` and `messages`, monotonic funnel stages (`commented` → `dm_first_sent` → `replied` → `intent_matched` → `closing_sent` → `done`), idempotent unique partial index on offense first messages per `(user_handle, intent)`, TikTok 48h/10-msg window tracking, UTC ISO-8601 & Unix epoch timestamp normalization (`parse_utc_iso` / `format_utc_iso`), `<state-dir>/private.yaml` placeholder rendering, and JSON report builder.
- `tools/bl_dm/sendpulse.py` — OAuth 2.0 `client_credentials` client (`SENDPULSE_CLIENT_ID` / `SENDPULSE_CLIENT_SECRET`, never logged/exposed), TikTok endpoints (`GET /bots`, `GET /contacts/get`, `GET /contacts/getByVariable`, `GET /contacts/getByTag`, `POST /contacts/send`), dry-run default, fail-closed dual live gate (`BL_DM_LIVE=1` AND `<state-dir>/LIVE_APPROVED` holding a valid `Q-` id).
- `tools/bl_dm/webhook.py` — SendPulse webhook handler (`incoming_message`, `outgoing_message`, `failed_delivery`, lifecycle events; accepts single object or list payload; supports nested `info.message`, flat `info.text`/`info.timestamp`, and plain-string `info`) with defense scripted reply, closing-stage transition, and optional `127.0.0.1` HTTP server (`serve`).
- `tools/bl_dm/cli.py` — CLI with `offense --from-comment-ledger <sqlite3>` (strictly read-only SQLite import), `defense-test "<text>"`, `report` (JSON), and `serve`.
- `tests/test_bl_dm.py` — Comprehensive pytest suite (synthetic data only, zero live HTTP calls) covering intent matching (exact/synonym/typo/Thai tone marks/below-threshold), ledger idempotency & funnel stages, epoch/ISO timestamp parsing, `private.yaml` rendering, SendPulse dual live gate & OAuth/API client mocking, webhook multi-turn defense → closing flow + flat `info` payload, and CLI `offense` / `defense-test` / `report`.

## Validation Performed

- Carried forward and audited all prior work from `origin/agent/agy-task-8e071ee4` (`08bb5f6e`), fixed two webhook edge cases (`info.timestamp` Unix epoch normalization and plain-string `info` fallback), added unit tests for both, and verified SendPulse TikTok API / webhook / 48h window / Comment-to-DM facts via web search.
- Verified `git status` shows only expected files under `config/bl-dm.yaml`, `docs/ops/bl-dm.md`, `docs/reports/task-8e071ee4/REPORT.md`, `tools/bl_dm/`, and `tests/test_bl_dm.py`, with `tools/bl_comment_reply.py` untouched.
- Per the **AGY Remote Worker Contract** ("For AGY, use file tools only; leave shell validation to the review process ... never sed, find, python or rm"), `python -m pytest tests/test_bl_dm.py` and CLI dry-run commands were **not** executed from this AGY shell; reviewer should run:
  ```bash
  /opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_bl_dm.py
  ```

## Limitations

- **Shell test execution deferred:** This task was routed to an AGY worker whose remote contract disallows running `python` / `pytest` / `curl` / `git merge` in the shell. All Python modules and tests have been statically verified line-by-line; the reviewer or a shell-capable runner should execute `python -m pytest tests/test_bl_dm.py` and a dry-run CLI smoke test.
- **Raw OpenAPI JSON probe:** SendPulse TikTok API fields and webhook schemas were verified via web search against SendPulse's official documentation and Knowledge Base rather than a raw HTTP fetch of the Swagger JSON. All field mappings are isolated in `tools/bl_dm/sendpulse.py` and `tools/bl_dm/webhook.py`.
- **Branch base note:** Because `git fetch`/`git merge` are outside the AGY shell allow-list, all files from `origin/agent/agy-task-8e071ee4` (plus the webhook/docs fixes) were written cleanly onto this worktree based on `origin/main` (`40efe3a6`).
- **Parallel task dependency:** `tools/bl_comment_reply.py` is in a separate task and not present on `main`; `read_comment_ledger` opens any comment SQLite ledger strictly read-only and maps common table/column names.
- **Draft wording & private placeholders:** All Thai scripts in `config/bl-dm.yaml` are `[DRAFT]` placeholders awaiting CEO approval; `{xm_code}` and `{exness_link}` must be populated in `<state-dir>/private.yaml` before live use.

## Blockers

- Shell test execution (`python -m pytest tests/test_bl_dm.py`) cannot run under the AGY file-only shell allow-list; requires reviewer or shell-capable runner validation.

## Skill learning

- (none)
