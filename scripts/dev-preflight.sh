#!/usr/bin/env bash
# Developer pre-PR preflight (AUDIT-283133-IMPL).
# Runs: (1) scripts/skill-lint.py, (2) affected pytest tests, (3) tools/kit_overlap.py.
# Full suite runs in 8-shard parallel pytest CI (PR #1339); this script checks
# the slice affected by your branch before opening a PR.
set -euo pipefail

REPO="$(pwd)"
BASE="origin/main"
SKIP_OVERLAP=0
STRICT_LINT=0
TESTS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      REPO="$2"
      shift 2
      ;;
    --base)
      BASE="$2"
      shift 2
      ;;
    --skip-overlap)
      SKIP_OVERLAP=1
      shift
      ;;
    --strict-lint)
      STRICT_LINT=1
      shift
      ;;
    -h|--help)
      cat <<'USAGE'
Usage: bash scripts/dev-preflight.sh [--repo <path>] [--base <ref>] [--skip-overlap] [--strict-lint] [pytest paths...]

Checks before opening a PR (full suite runs in 8-shard CI, PR #1339):
  1. scripts/skill-lint.py (if present)
  2. pytest on explicit paths, or affected tests inferred from git diff <base>...HEAD
  3. tools/kit_overlap.py (lists files shared with other open PRs / Contabo local main)
USAGE
      exit 0
      ;;
    *)
      TESTS+=("$1")
      shift
      ;;
  esac
done

cd "$REPO"

if [[ -x ".venv/bin/python" ]]; then
  PY=".venv/bin/python"
elif [[ -x "/opt/MoonieXHQ/Agents/Core/.venv/bin/python" ]]; then
  PY="/opt/MoonieXHQ/Agents/Core/.venv/bin/python"
else
  PY="python3"
fi

echo "==> [1/3] skill-lint"
if [[ -f "scripts/skill-lint.py" ]]; then
  if "$PY" scripts/skill-lint.py check; then
    echo "skill-lint: clean"
  elif [[ "$STRICT_LINT" -eq 1 ]]; then
    echo "skill-lint: findings present (--strict-lint set)" >&2
    exit 1
  else
    echo "warn: skill-lint reported findings (lint, not a gate; use --strict-lint to fail)"
  fi
else
  echo "skip: scripts/skill-lint.py not present in $REPO"
fi

echo "==> [2/3] affected pytest (full suite runs in 8-shard CI, PR #1339)"
if [[ ${#TESTS[@]} -eq 0 ]]; then
  mapfile -t CHANGED < <(git diff --name-only "${BASE}...HEAD" 2>/dev/null || true)
  for f in "${CHANGED[@]}"; do
    if [[ "$f" =~ ^tests/test_.*\.py$ && -f "$f" ]]; then
      TESTS+=("$f")
    elif [[ "$f" =~ ^(lib|tools|runners)/([^/]+)\.py$ ]]; then
      candidate="tests/test_${BASH_REMATCH[2]}.py"
      if [[ -f "$candidate" ]]; then
        TESTS+=("$candidate")
      fi
    fi
  done
  # Deduplicate while preserving order
  if [[ ${#TESTS[@]} -gt 0 ]]; then
    mapfile -t TESTS < <(printf '%s\n' "${TESTS[@]}" | awk '!seen[$0]++')
  fi
fi

if [[ ${#TESTS[@]} -gt 0 ]]; then
  echo "running: $PY -m pytest -p no:cacheprovider -p no:warnings ${TESTS[*]}"
  env -u PYTEST_SHARD "$PY" -m pytest -p no:cacheprovider -p no:warnings "${TESTS[@]}"
else
  echo "skip: no affected test files inferred (pass paths explicitly or rely on 8-shard CI #1339)"
fi

echo "==> [3/3] kit_overlap"
if [[ "$SKIP_OVERLAP" -eq 1 ]]; then
  echo "skip: --skip-overlap set"
elif [[ -f "tools/kit_overlap.py" ]]; then
  "$PY" tools/kit_overlap.py
else
  echo "skip: tools/kit_overlap.py not present in $REPO"
fi

echo "==> preflight PASS"
