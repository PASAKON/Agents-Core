# REPORT task-fe9422da

## Changes

- `tools/care_runner.py`: when the ready queue is empty, fetch up to 100 OA threads and read those with unread messages or today's timestamp (HH:MM, Today/วันนี้, or today's ISO date in Bangkok). Feed their text through the existing pipeline, CareGate, draft hold, and escalation path.
- Persist processed thread keys and last message identities in the runtime SQLite database. Prefer supplied message IDs; the current OA reader supplies only visible text, so use its SHA-256 snapshot fingerprint otherwise. Record upstream content IDs too for cross-source deduplication when an OA ID is available. Synthetic events are never marked done in the remote queue. Failed reads/turns remain retryable.
- Enforce sender OFF in this runner, including when `--live-send` is supplied. Preserve money/QR/%/back-pay and escalation `held_for_coo` handling. No service, sender flag, or deployment configuration changed.
- `tests/test_care_oa_fallback.py`: offline replay, today selection, queue precedence, persistent deduplication, new message IDs, read/model failure retries, sender hold, and money/escalation holds.
- `tests/test_care_hold_guard.py`: stub credential lookup so the existing offline tests do not attempt to access real credentials.
- `scripts/test_care_winbox_outbox.py`: mock the OA idle check and use a plain reply fixture; the previous bank-account wording triggers the existing money hold.

## Validation

- Required care command, using `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_care_*.py`: **83 passed**. Bare `python` is absent; system `python3` has no pytest.
- Combined runner/care checks: **91 passed** with `scripts/test_care_winbox_outbox.py tests/test_care_*.py`.
- Fake OA replay: first run processes **1** unread thread; second run processes **0** and returns `idle_zero_tokens`. Both calls reopen the same SQLite database. New content or a new supplied message ID processes again.
- `git diff --check`: passed.
- Initial bounded suite comparison (`--maxfail=10`) against a read-only archive of local `main` at `8a76d04d678e5507f5cb7a32d34490c42731f146`: both runs had **10 failed, 147 passed, 1 skipped**; failure node sets were identical. This was before fixing the older runner test above. It establishes only the observed prefix, not the full CI failure-set requirement.
- Longer full-suite comparison: both checkouts reached roughly 14% and timed out at **600 seconds** (exit 124). They showed matching visible progress, including failures/errors, but produced no completed failure-set report. Temporary comparison checkout/logs were removed. Focused tests were rerun after the final care/test changes.

## Not checked / risk

- Full CI failure-set containment is **not established** because both full-suite runs timed out. Local Python is 3.12; hosted CI uses 3.14 plus PostgreSQL. Gitleaks/OSV and hosted CI were not run. The task's initial HEAD also differs from local main in unrelated files; those were not modified by this task.
- No live OA/browser, real model invocation, or customer delivery was exercised. Sender remains OFF; release belongs to COO/CEO.
- The OA reader has no stable thread ID or LINE last-message ID today. Display names and full visible-text fingerprints are fallbacks: identical names can collide, and changed history/UI text can cause reprocessing. Cross-source deduplication requires a shared identity; existing webhook history cannot reliably be matched to unstructured OA text. A real ID supplied later takes precedence.
- OA fallback currently feeds visible text only; it does not download OA media. The list is bounded to 100 threads and uses the existing reader's selection/visibility limits.
- The persistent completion ledger covers sequential replay, not atomic exactly-once execution across concurrent runners or a crash between CareGate completion and ledger persistence.

## Blockers

- No implementation blocker. Full CI comparison remains a validation limitation; Claude review/CI should verify the complete failure set before merge.
- Referenced `../Memory/MEMORY.md` does not exist relative to this assigned worktree. Repository documentation and the supplied brief were used. No MAILBOX.md was present during checks.

## Skill learning

- (none)
