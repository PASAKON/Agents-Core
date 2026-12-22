#!/usr/bin/env bash
# In front of every provider that is not Claude: `org-other.sh <cli> [args...]`.
# An org session is refused: Codex has no org hooks yet, and under `agy acp` the
# tool-call hooks are not proven. Other chats pass through.
set -euo pipefail
cli="${1:?usage: org-other.sh <cli> [args...]}"
shift
case "${1:-}" in --version|-v) exec "$cli" "$@" ;; esac
if [ -n "${ORG_PASEO_PH:-}" ] || [ -n "${CXO_ROLE:-}" ]; then
  echo "org-other: $cli is not allowed for a Project Head or C-level session; switch back to Claude" >&2
  exit 2
fi
exec "$cli" "$@"
