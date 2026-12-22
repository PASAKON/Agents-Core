#!/usr/bin/env bash
# One org skill set for Claude Code, AGY and Codex: check | plan | apply | undo (see unify_skills.py).
# macOS (bash 3.2) and Linux. Windows is not covered: it needs junctions instead of symlinks.
set -euo pipefail
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/unify_skills.py" "$@"
