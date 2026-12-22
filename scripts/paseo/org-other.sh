#!/usr/bin/env bash
# In front of every provider that is not Claude: `org-other.sh <cli> [args...]`.
# A chat that is not an org session passes through. For an org session:
# - AGY, for a Project Head only, and only when <paseo home>/org-agy-ph-on exists
#   (default: it does not). The org guards in scripts/paseo/agy-hooks are added;
#   without that folder AGY does not start.
# - everything else is refused (Codex has no org hooks yet).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cli="${1:?usage: org-other.sh <cli> [args...]}"
shift
case "${1:-}" in --version | -v) exec "$cli" "$@" ;; esac
[ -n "${ORG_PASEO_PH:-}" ] || [ -n "${CXO_ROLE:-}" ] || exec "$cli" "$@"

refuse() {
  echo "org-other: $cli $1; switch back to Claude" >&2
  exit 2
}
home="${ORG_PASEO_HOME:-$HOME/.local/share/mooniex-paseo/home}"
[ "${cli##*/}" = agy ] && [ -n "${ORG_PASEO_PH:-}" ] && [ "${CXO_ROLE:-}" = project_head ] &&
  [ "${CXO_SESSION_ID:-}" = "$ORG_PASEO_PH" ] || refuse "is not allowed for a Project Head or C-level session"
[ -e "$home/org-on" ] || refuse "cannot run: Project Heads under Paseo are switched off"
[ -e "$home/org-agy-ph-on" ] || refuse "is switched off for Project Heads"
guards="$ROOT/scripts/paseo/agy-hooks"
[ -f "$guards/.agents/hooks.json" ] || refuse "cannot run: the org guards are missing ($guards)"
for a in "$@"; do
  [ "$a" != --dangerously-skip-permissions ] || refuse "was asked to skip permissions"
done
unset CTO_SESSION CTO_SESSION_ID WORKER_TASK_ID ORG_PH_SHELL
# shellcheck source=scripts/paseo/ph-env.sh
. "$ROOT/scripts/paseo/ph-env.sh"
export ORG_PASEO=1
exec bash "$ROOT/scripts/hub/with-org-db-env.sh" "$cli" "$@" --add-dir "$guards"
