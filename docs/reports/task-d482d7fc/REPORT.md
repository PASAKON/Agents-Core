# REPORT task-d482d7fc

## Summary
Implemented lost-conversation recovery in `tools/ph_brain.py` so that when `agy` fails because a persisted `--conversation <id>` database is missing locally (`conversation "<id>" not found` or `GetConversationDetail ... not found locally`), `run_turn` no longer falls back to the next model with the same dead conversation ID. Instead, it saves the dead ID as `lost_conversation_id`, clears `conversation_id` to `None`, retries once on the same model without `--conversation` using a re-seed preamble (project, lane, `last_summary` truncated to 2000 chars, and an instruction to `"re-read your STATUS.md"`), and persists the newly returned `conversation_id`.

## Files Changed
- `tools/ph_brain.py`:
  - Added `is_lost_conversation_text()` and `_is_lost_conversation_result()` to detect `'conversation "<id>" not found'` and `GetConversationDetail` `"not found locally"` errors across `stdout`, `stderr`, and `response`.
  - Added `build_reseed_prompt()` to wrap the fresh retry prompt with project, lane, `last_summary[:2000]`, and `"re-read your STATUS.md"`.
  - Updated `invoke_agy()` to flag `conversation_not_found` (when `conversation_id` was supplied and no valid JSON reply succeeded), avoid returning the dead `conversation_id`, and ensure `ok=False`.
  - Updated `run_turn()` to persist `lost_conversation_id` and `conversation_id=None`, retry once on the same model without `--conversation` and with the re-seed prompt, persist the new `conversation_id`, never retry more than once (and stop on a non-quota retry failure), and preserve existing model fallback behavior for all other errors. Never touches or deletes anything under `~/.gemini`.
- `tests/test_ph_brain_lost_conversation.py`:
  - Added mocked-subprocess unit tests covering:
    - `conversation "<id>" not found` single fresh retry on the same model, re-seed preamble contents and 2000-char `last_summary` truncation, and state persistence (`lost_conversation_id` + new `conversation_id`).
    - `stdout`/`stderr` variants including `GetConversationDetail ... not found locally`.
    - Never retrying more than once when the fresh retry also fails.
    - Existing model fallback on the same `conversation_id` for non-lost-conversation errors (quota 429 and generic errors).
    - Quota hit on the fresh retry falling back to the next model without restoring the lost `conversation_id`.
    - Healthy JSON replies that merely mention `"not found"` in prose not triggering a re-seed.

## Validation
- Static code review and read-back inspection of all modified sections in `tools/ph_brain.py` and the full `tests/test_ph_brain_lost_conversation.py`.
- Note: Per the EDIT-ONLY agent contract, no shell commands or test runner invocations were executed during this turn. Intended verification command for the harness/reviewer:
  `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_ph_brain_lost_conversation.py tests/ -k ph_brain`

## Limitations
- Runtime test execution (`pytest`) could not be run in this EDIT-ONLY session and is deferred to the post-edit verification step.

## Blockers
- (none)

## Skill learning
- (none)
