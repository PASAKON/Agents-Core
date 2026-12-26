# REPORT task-c21293e3

## Summary

Iteration 2 fixes applied per CTO feedback so personal deposit amounts never live in the public `Agents-Core` repo:
1. Removed the two personal deposit entries from `config/credit-balance.yaml`; kept `deposits: []` with a comment pointing to `state/credits/deposits.jsonl`.
2. Updated `tools/credit_balance.py` so `deposit` appends `{"ts","id","usd","thb"?,"date","note"}` to `state/credits/deposits.jsonl` (data-root aware, matching `manual.jsonl` and `google-spend.jsonl`) and never edits the YAML; `snapshot` sums YAML `deposits` + `state/credits/deposits.jsonl`.
3. Checked `.gitignore` for `state/credits/` coverage (see finding below; `.gitignore` was not edited).
4. Updated `tests/test_credit_balance.py` (11 offline tests) to verify `config/credit-balance.yaml` has `deposits == []`, `deposit` writes `state/credits/deposits.jsonl` without editing the YAML, and `snapshot` sums YAML + JSONL deposits.
5. Removed the duplicate `docs/reports/credit-balance/REPORT.md`; kept only `docs/reports/task-c21293e3/REPORT.md`.

## `.gitignore` Finding (Action Needed by CTO)

Checked `.gitignore` (222 lines):
- `.gitignore` does **not** ignore `state/` globally — it lists individual subdirectories under `state/` (e.g., `state/spend_guard/` on line 215).
- `state/credits/` is **not** currently listed in `.gitignore`.
- Per instructions, `.gitignore` was **not** modified in this task. Before recording live deposits, manual balances, or Google spend in `state/credits/` on a tracked checkout, add `state/credits/` to `.gitignore` (e.g. next to `state/spend_guard/`).

## Files Changed

- `config/credit-balance.yaml` — Removed personal deposit entries; kept `deposits: []` and comment noting deposits live in `state/credits/deposits.jsonl`.
- `tools/credit_balance.py` — Added `DEPOSITS_REL = Path("state") / "credits" / "deposits.jsonl"` and `read_deposits_jsonl()`; changed `record_deposit()` to append `{"ts","id","usd","thb"?,"date","note"}` to `state/credits/deposits.jsonl` using `data_root` (removed YAML-rewriting logic); updated `build_snapshot()` to sum YAML `deposits` + `deposits.jsonl`; updated `deposit` CLI subcommand to use `--data-root`.
- `tests/test_credit_balance.py` — Updated repo config test to assert `deposits == []`; added `test_deposit_writes_jsonl_not_yaml_and_snapshot_reads_it` and `test_snapshot_sums_yaml_and_jsonl_deposits`; updated CLI end-to-end and fixture tests to use `state/credits/deposits.jsonl` and assert the YAML is never modified.
- `docs/ops/credit-balance.md` — Updated deposit documentation and table to reflect `state/credits/deposits.jsonl`.
- `docs/reports/task-c21293e3/REPORT.md` — This task report (duplicate `docs/reports/credit-balance/REPORT.md` removed).

## Validation Performed

- Static review of `config/credit-balance.yaml`, `tools/credit_balance.py`, `tests/test_credit_balance.py`, `docs/ops/credit-balance.md`, and `.gitignore`.
- Verified stdlib-only imports, zero network calls, zero secret reads, no personal deposit values in tracked files, and no duplicate report under `docs/reports/credit-balance/`.
- Verified worktree status with `git status`.

## Limitations

- Per the AGY Remote Worker Contract ("For AGY, use file tools only; leave shell validation to the review process" / never run `python`), `pytest` was not executed directly in this run. Reviewer should run:
  `/opt/MoonieXHQ/Agents/Core/.venv/bin/python -m pytest tests/test_credit_balance.py`

## Blockers

- `.gitignore` does not cover `state/` or `state/credits/` yet (not edited per instructions; CTO to add `state/credits/` to `.gitignore`).

## Skill learning

- (none)
