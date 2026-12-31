# Role Lessons (`lessons/<role>.yaml`)

Loaded automatically at session start by:
- `scripts/cxo-claude.sh` (appended to `--append-system-prompt`)
- `scripts/paseo/ph_pointer.py` (Paseo Claude SessionStart hook and AGY system prompt)
- `scripts/paseo/cos.sh` (COS Paseo SessionStart pointer)
- `tools/paseo_clevel.py` (`first_prompt`)
- `tools/spawn_ph.py` (`first_prompt`)

## Rules
- At most `20` entries per role (`lib/lessons.py` refuses more than `20`).
- Required fields on every entry: `date` (`YYYY-MM-DD`), `miss`, `rule`, `evidence`.
- Every entry must come from a real card, review finding, tester report, or CI record. Never invent entries.
- This repository is public: no customer names, handles, account IDs, or quotes.
- Validate locally with `.venv/bin/python -m lib.lessons --validate`.
