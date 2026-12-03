# REPORT task-c2863869

## Changes
- `tools/care_runner.py`: recognize OA time-only timestamps with either a colon or dot and optional ` น.` suffix, including read-but-unanswered threads from today.
- Replace the unconditional `live_send = False` with the existing `care_state` sender kill switch. An atomic, one-time `care_sender_hold_20261203` migration sets `care_sender_enabled=false` and records the release hold reason, including for previously enabled databases. Later hourly runs preserve manual operator changes. Sending requires both `--live-send` and an enabled flag; the real drain also checks the kill switch.
- `tests/test_care_oa_fallback.py`: cover dot timestamps, initial hold for absent/true/false prior flags, persistent manual re-enable, idle and processed drain paths, explicit dry run, and subsequent disable. All sends are mocked.

## Validation performed
- `PATH=/opt/MoonieXHQ/Agents/Core/.venv/bin:$PATH python -m pytest tests/test_care_*.py`: **89 passed**. The default shell has no `python`; the existing Python 3.12 venv supplied it.
- Same care command against an isolated archive of local `main` (`0eea06f8d05e94aefaf439f573ea15be1afd3c4b`): **83 passed**.
- Broader pytest runs on both revisions were attempted and interrupted before completion after failures appeared. Diagnostic reruns with `python -m pytest scripts lib tests --confcutdir=. -x --tb=short` both produced **1 failed, 93 passed, 1 skipped**. Both first fail at `scripts/test_dev_tab_color.py::test_zero_in_flight_does_no_api_work`, with `RuntimeError: tests must not touch a real checkout's tasks.db (ADR 0021)` from `lib/db.py`.
- `git diff --check`: passed.

## Not checked / risk
- The complete CI failure-set subset criterion is **not verified**. Matching first failures do not establish the complete failure sets. CI uses Python 3.14 and Postgres; this local check used Python 3.12 without the CI Postgres service. Gitleaks and OSV CI jobs were not run.
- No live OA/browser access, model invocation, or customer sends were performed. No production database or service was modified; the sender hold migrates when the deployed hourly runner next opens its runtime. Sender remains OFF by default; no live re-enable was performed.
- Operators must let the one-time migration run before using the existing manual sender re-enable command after COO/CEO release. Re-enabling before the first migrated run would be reset by that run.
- The worktree starts at `6e8e7485`, which contains unrelated differences from local main; these were not changed.

## Blockers
- Full CI failure-set comparison remains outstanding; the local broader suite hits the same pre-existing database safety guard on both revisions. CI/reviewer validation is required to close that done-check.
- Referenced `../Memory/MEMORY.md` is absent in this worktree; repository guidance and the task brief were used.

## Skill learning
- (none)
