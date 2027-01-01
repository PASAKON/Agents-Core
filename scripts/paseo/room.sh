# shellcheck shell=bash
# Sourced by org-claude.sh, learner.sh and org-other.sh; needs ROOT.

# On Windows (Git Bash) a bare `python3` is the Microsoft Store stub, which only prints "Python was not found".
# The launchers, the guards and the org hooks call `python3`, so the venv goes first in PATH there, as
# windows/cxo-claude.ps1 does. Anywhere else this changes nothing.
if [ -x "${ROOT:-}/.venv/Scripts/python.exe" ]; then
  [ -x "$ROOT/.venv/Scripts/python3.exe" ] || cp "$ROOT/.venv/Scripts/python.exe" "$ROOT/.venv/Scripts/python3.exe" || true
  export PATH="$ROOT/.venv/Scripts:$PATH"
fi

# The daemon's home on this host, by the same rule as tools/paseo_ph.home().
paseo_home() {
  local mine="$HOME/.local/share/mooniex-paseo/home" shared="${ORG_PASEO_SHARED_HOME:-/opt/mooniex-paseo/home}" win_local=""
  if [ -n "${ORG_PASEO_HOME:-}" ]; then printf '%s' "$ORG_PASEO_HOME"; return; fi
  if [ -n "${LOCALAPPDATA:-}" ]; then
    win_local="$(cygpath -u "$LOCALAPPDATA" 2>/dev/null || printf '%s' "$LOCALAPPDATA")/mooniex-paseo/home"
    if [ -d "$win_local" ]; then printf '%s' "$win_local"; return; fi
  fi
  if [ ! -d "$mine" ] && [ -d "$shared" ]; then printf '%s' "$shared"
  else printf '%s' "$mine"; fi
}

# room_limit <name>: sets ROOM to the command prefix that gives this chat a memory limit of its own,
# with the host flag and the values of a tmux session (ORG_SESSION_SCOPE, scripts/cxo-claude.sh).
# Without it every chat shares the limit of the Paseo service, and one heavy chat slows them all.
# A scope is outside the service, so it is bound to it: when the daemon ends, the chat ends too.
# stop-leftovers.sh makes sure of it before the next start. The name has the process id because an old scope
# stays while something it started still runs.
room_limit() {
  ROOM=()
  org_flag ORG_SESSION_SCOPE && [ "$(id -u)" = 0 ] && command -v systemd-run >/dev/null 2>&1 || return 0
  ROOM=(systemd-run --scope --quiet --collect --unit "org-paseo-$1-$$" --description="Paseo chat $1"
    -p "MemoryHigh=${ORG_SESSION_MEM_HIGH:-1536M}" -p "MemoryMax=${ORG_SESSION_MEM_MAX:-2560M}")
  local service
  service="$(sed -n 's#.*/\([^/]*\.service\)$#\1#p' "${ORG_CGROUP_FILE:-/proc/self/cgroup}" 2>/dev/null | head -n 1)"
  [ -z "$service" ] || ROOM+=(-p "BindsTo=$service" -p "After=$service")
  ROOM+=(--)
}

# latest_model <claude's arguments>: preserves explicit User model selections in Paseo 0.22+ (Q-20270101-1325-021b).
# Earlier Paseo releases lacked Opus 5.6 / Sonnet 5.6 / Haiku 5.5 in their manifest; Paseo 0.22.4+ and Claude Code 2.1.354+
# carry the full catalog, so any model the User picks in Paseo UI is passed through verbatim.
latest_model() {
  ARGS=("$@")
}
