#!/usr/bin/env bash
# Run by the Paseo service before each start of the daemon (scripts/paseo/contabo.sh).
#
# The daemon opens the org chats again, and tells them that their jobs are gone. Both must be true
# first: a claude left from the last run would be a second one for the same chat, and a job left in
# orgjobs-<role>_<id>.slice (scripts/lib/job-scope.sh, outside this service) would be started twice.
# Only sessions with a Paseo claim lose their jobs; those of tmux sessions are not touched.
# Exits 1 when something is still running, and then the service does not start and tries again.
set -uo pipefail
LOCKS="${ORG_LOCKS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/state/locks}"

units=()
listed="$(systemctl list-units --plain --no-legend --type=scope 'org-paseo-*.scope')" || exit 1
while read -r unit _; do
  if [ -n "$unit" ]; then units+=("$unit"); fi
done <<<"$listed"
for claim in "$LOCKS"/*.paseo; do
  [ -e "$claim" ] || continue
  name="$(basename "$claim" .paseo)"
  units+=("orgjobs-${name%-*}_${name##*-}.slice")
done

left=0
for unit in ${units[@]+"${units[@]}"}; do
  case "$(systemctl is-active "$unit" 2>/dev/null)" in inactive | failed | unknown) continue ;; esac
  systemctl stop "$unit"
  case "$(systemctl is-active "$unit" 2>/dev/null)" in
    inactive | failed | unknown) echo "stopped $unit" ;;
    *) echo "still running: $unit" >&2; left=1 ;;
  esac
done
exit "$left"
