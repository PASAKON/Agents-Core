#!/usr/bin/env bash
# In front of every provider that is not Claude: `org-other.sh <cli> [args...]`.
# A chat that is not an org session passes through. For an org session:
# - AGY, for a Project Head only, and only when <paseo home>/org-agy-ph-on exists
#   (default: it does not), in mode default. The org guards in scripts/paseo/agy-hooks
#   are added with ORG_PASEO=1; without that folder AGY does not start.
# - everything else is refused (Codex has no org hooks yet).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cli="${1:?usage: org-other.sh <cli> [args...]}"
shift
case "${1:-}" in --version | -v) exec "$cli" "$@" ;; esac
[ -n "${ORG_PASEO_PH:-}${ORG_PASEO_LEARNER:-}${ORG_PASEO_COO:-}" ] || [ -n "${CXO_ROLE:-}" ] || exec "$cli" "$@"

refuse() {
  echo "org-other: $cli $1; switch back to Claude" >&2
  exit 2
}
# shellcheck source=scripts/paseo/room.sh
. "$ROOT/scripts/paseo/room.sh"
home="$(paseo_home)"
[ -z "${ORG_PASEO_COO:-}" ] && [ "${cli##*/}" = agy ] && [ -n "${ORG_PASEO_PH:-}" ] && [ "${CXO_ROLE:-}" = project_head ] &&
  [ "${CXO_SESSION_ID:-}" = "$ORG_PASEO_PH" ] || refuse "is not allowed for a Project Head or C-level session"
[ -e "$home/org-on" ] || refuse "cannot run: Project Heads under Paseo are switched off"
[ -e "$home/org-agy-ph-on" ] || refuse "is switched off for Project Heads"
guards="$ROOT/scripts/paseo/agy-hooks"
[ -f "$guards/.agents/hooks.json" ] || refuse "cannot run: the org guards are missing ($guards)"
prev=""
for a in "$@"; do
  case "$a" in
    *dangerously-skip-permissions*) refuse "was asked to skip permissions" ;;
    --mode=default) ;;
    --mode=*) refuse "starts a Project Head in mode default only" ;;
  esac
  [ "$prev" != --mode ] || [ "$a" = default ] || refuse "starts a Project Head in mode default only"
  prev="$a"
done
unset CTO_SESSION CTO_SESSION_ID WORKER_TASK_ID ORG_PH_SHELL
# shellcheck source=scripts/paseo/ph-env.sh
. "$ROOT/scripts/paseo/ph-env.sh"
export ORG_PASEO=1
# agy acp has no mode flag: the filter keeps the session in mode default.
exec bash "$ROOT/scripts/hub/with-org-db-env.sh" python3 "$ROOT/scripts/paseo/acp-default-mode.py" \
  "$cli" "$@" --add-dir "$guards"
