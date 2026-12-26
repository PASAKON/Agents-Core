#!/usr/bin/env bash
# One org skill set for Claude Code, AGY and Codex. See unify_skills.py.
set -euo pipefail
dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The stub definition comes from scripts/skill-curator.py, which needs PyYAML (in the repo .venv).
main="$(git -C "$dir" worktree list --porcelain 2>/dev/null | sed -n '1s/^worktree //p' || true)"
for py in "${MOONIE_KIT_PYTHON:-}" "$dir/../../.venv/bin/python" "$main/.venv/bin/python" python3; do
  if [[ -n "$py" ]] && "$py" -c 'import yaml' 2>/dev/null; then
    exec "$py" "$dir/unify_skills.py" "$@"
  fi
done
echo "unify-skills: needs a Python with PyYAML (create the repo .venv or set MOONIE_KIT_PYTHON)" >&2
exit 2
