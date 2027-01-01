#!/usr/bin/env bash
# The command Paseo starts instead of `claude` (config.json providers.claude).
# A chat without the ORG_PASEO_PH marker gets plain claude. A Project Head chat
# (spawn_ph --runner paseo sets the marker with --env, and it survives a provider
# switch) gets what scripts/cxo-claude.sh gives a tmux one, plus ORG_DB_URL,
# and so does a C-level chat (tools/paseo_clevel.py sets ORG_PASEO_CLEVEL),
# fetched here at process start. Nothing may print to stdout: Paseo reads it.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
REAL="${ORG_CLAUDE_BIN:-$(command -v claude)}"

case "${1:-}" in --version|-v) exec "$REAL" "$@" ;; esac
[ -n "${ORG_PASEO_PH:-}${ORG_PASEO_CLEVEL:-}${ORG_PASEO_LEARNER:-}${ORG_PASEO_COS:-}${ORG_PASEO_COO:-}" ] || exec "$REAL" "$@"

# shellcheck source=scripts/paseo/room.sh
. "$ROOT/scripts/paseo/room.sh"
latest_model "$@"; set -- ${ARGS[@]+"${ARGS[@]}"}
ORG_PASEO_HOME="$(paseo_home)"; export ORG_PASEO_HOME
ORG_PY="$ROOT/.venv/bin/python"; [ -x "$ORG_PY" ] || ORG_PY=python3
# SomPong, the COS/COO: another unix user, another environment.
if [ -n "${ORG_PASEO_COS:-${ORG_PASEO_COO:-}}" ]; then . "$ROOT/scripts/paseo/cos.sh"; fi # does not return
# A session that learns a C-level's work (tools/clevel_handover.py). Its state file, which it cannot
# write, says each time the chat opens whether it still learns or has been given the role.
if [ -n "${ORG_PASEO_LEARNER:-}" ]; then
  [ -z "${ORG_PASEO_PH:-}${ORG_PASEO_CLEVEL:-}" ] || { echo "org-claude: two org identities in one chat" >&2; exit 2; }
  phase="$(cd "$ROOT" && "$ORG_PY" -m tools.clevel_handover phase "$ORG_PASEO_LEARNER")" || exit 2
  case "$phase" in
    learning) . "$ROOT/scripts/paseo/learner.sh" ;; # does not return
    granted)
      who="${ORG_PASEO_LEARNER%-*}"
      export CXO_SESSION=1 CXO_ROLE="${who%-*}" CXO_SESSION_ID="${who##*-}"
      export ORG_PASEO_CLEVEL="$CXO_SESSION_ID"
      ;;
    *) exit 2 ;;
  esac
fi
ROLE="${CXO_ROLE:-}"
if [ -n "${ORG_PASEO_CLEVEL:-}" ]; then
  if [ -n "${ORG_PASEO_PH:-}" ] || [ "${CXO_SESSION_ID:-}" != "$ORG_PASEO_CLEVEL" ]; then
    echo "org-claude: this chat's org identity does not match" >&2
    exit 2
  fi
  # The flag, the claim, and one session per C-level: each time the chat opens.
  (cd "$ROOT" && "$ORG_PY" -m tools.paseo_clevel check --role "$ROLE" --session "$CXO_SESSION_ID") >&2 || exit 2
elif { [ "$ROLE" != project_head ] && [ "$ROLE" != project_manager ]; } || [ "${CXO_SESSION_ID:-}" != "$ORG_PASEO_PH" ]; then
  echo "org-claude: only a Project Head started by spawn_ph runs under Paseo" >&2
  exit 2
elif [ ! -e "$ORG_PASEO_HOME/org-on" ]; then
  echo "org-claude: Project Heads under Paseo are switched off (no org-on file in the Paseo home)" >&2
  exit 2
fi
unset CTO_SESSION CTO_SESSION_ID WORKER_TASK_ID ORG_PH_SHELL
# Paseo asks claude to allow switching permissions off. A Project Head never may.
ARGV=()
model="" prev="" has_fallback=0 effort_chosen=0
for a in "$@"; do
  case "$a" in
    --model=*) model="${a#--model=}" ;;
    --fallback-model | --fallback-model=*) has_fallback=1 ;;
    --effort | --effort=* | --thinking=disabled) effort_chosen=1 ;;
  esac
  [ "$prev" != --model ] || model="$a"
  [ "$prev $a" != "--thinking disabled" ] || effort_chosen=1
  prev="$a"
  case "$a" in
    --dangerously-skip-permissions | --allow-dangerously-skip-permissions) ;;
    --permission-mode=bypassPermissions) ARGV+=(--permission-mode=auto) ;;
    bypassPermissions) ARGV+=(auto) ;;
    *) ARGV+=("$a") ;;
  esac
done
# The same fallback cxo-claude.sh gives; claude refuses one equal to the model.
if [ "$has_fallback" = 0 ] && [ "$model" != claude-fable-5 ]; then ARGV+=(--fallback-model claude-fable-5); fi
set -- ${ARGV[@]+"${ARGV[@]}"}
# shellcheck source=scripts/paseo/ph-env.sh
. "$ROOT/scripts/paseo/ph-env.sh"

# shellcheck source=scripts/lib/ph-prepare.sh
. "$ROOT/scripts/lib/ph-prepare.sh"
PH_LANE="${ORG_PH_LANE:-}"
PH_PROJECT="${ORG_PH_PROJECT:-}"
# ORG_PH_AGY_BRAIN picks what a new Project Head starts on (tools/paseo_ph.py preflight). It does not stop one
# that is open from being switched to Claude in the app (CEO 2026-12-26, O-20261226-0640-c681).
cxo_ph_gate
# After a switch of AI back to Claude, Paseo starts claude with no effort. A
# Project Head then runs at its role's (the source spawn_ph uses). An effort or
# "thinking off" chosen in the chat is in the arguments and wins.
if [ "$effort_chosen" = 0 ]; then
  effort="$(cd "$ROOT" && "$ORG_PY" -c 'import sys
from tools import paseo_clevel, spawn_ph
role = sys.argv[1]
print((spawn_ph._ph_engine() if role in ("project_head", "project_manager") else paseo_clevel.engine(role))[1])' "$ROLE" 2>/dev/null || true)"
  case "$effort" in
    low | medium | high | xhigh | max) set -- "$@" --effort "$effort" ;;
    *) echo "org-claude: cannot read the role's effort; starting without one" >&2 ;;
  esac
fi

LOCKS="$ROOT/state/locks"
if [ -n "${ORG_PASEO_CLEVEL:-}" ]; then
  if [ "$ROLE" = cto ]; then export CTO_SESSION=1 CTO_SESSION_ID="$CXO_SESSION_ID"; fi
  # Letters to a role go to its active session (tools/send_to_cxo.py).
  printf '%s\n' "$CXO_SESSION_ID" >"$LOCKS/$ROLE-active"
fi
caller_umask="$(umask)"
umask 077
MCP_CONFIG="$LOCKS/$ROLE-$CXO_SESSION_ID.mcp.json"
SETTINGS="$LOCKS/$ROLE-$CXO_SESSION_ID.settings.json"
cxo_mcp_setup >&2
# Paseo sets the system prompt itself, so the role goes in through a SessionStart
# hook. The org hooks load from the project when cwd is this repo; add them only
# elsewhere, or each would run twice.
python3 - "$ROOT" "$PWD" "$SETTINGS" <<'PY' >&2
import json, shlex, sys
from pathlib import Path
root, cwd, out = sys.argv[1:4]
sys.path[:0] = [f"{root}/scripts/lib"]
from cxo_hooks_settings import hooks_settings
hooks = {}
if Path(cwd).resolve() != Path(root).resolve():
    settings = json.loads(Path(root, ".claude/settings.json").read_text(encoding="utf-8"))
    hooks = hooks_settings(settings, root)["hooks"]
start = {"type": "command", "command": f"bash {shlex.quote(root + '/scripts/paseo/session-start.sh')}"}
hooks.setdefault("SessionStart", []).append({"hooks": [start]})
Path(out).write_text(json.dumps({"hooks": hooks}, indent=2) + "\n", encoding="utf-8")
PY
# The wiki roots off the Mac, as cxo-claude.sh resolves them.
for pair in WIKI_ROOT_ORG:Rules WIKI_ROOT_MOONIEX:Wikis; do
  var="${pair%:*}"
  for d in "/opt/MoonieXHQ/Agents/${pair#*:}" "$HOME/MoonieXHQ/Agents/${pair#*:}"; do
    if [ -z "${!var:-}" ] && [ -d "$d" ]; then export "$var=$d"; fi
  done
done
export DISABLE_AUTOUPDATER=1
# On Windows claude also has a PowerShell tool. The org guards match the Bash tool only, so a shell command must go there.
export CLAUDE_CODE_USE_POWERSHELL_TOOL=0
# On a busy host the org MCP server needs longer than claude's 30 s to connect; without it the chat has no org tools.
export MCP_TIMEOUT="${MCP_TIMEOUT:-90000}"
: "${CLAUDE_CODE_AUTO_COMPACT_WINDOW:=300000}"
export CLAUDE_CODE_AUTO_COMPACT_WINDOW

HOST_KEY="$("$ORG_PY" "$ROOT/scripts/lib/cos_host.py" host 2>/dev/null || true)"
if [ -n "$HOST_KEY" ]; then
  (cd "$ROOT" && bash scripts/hub/org-python.sh -m tools.register_cxo --role "$ROLE" \
      --session "$CXO_SESSION_ID" --host "$HOST_KEY" --keep-spawned 2>/dev/null || true) >/dev/null 2>&1 </dev/null &
fi

STRICT_ARGS=()
if [ "${CXO_STRICT_MCP:-1}" = "1" ]; then STRICT_ARGS=(--strict-mcp-config); fi
umask "$caller_umask"
room_limit "$ROLE-$CXO_SESSION_ID"
# shellcheck source=/dev/null  # its second half runs only as a program
. "$ROOT/scripts/lib/job-scope.sh"
job_scope_setup "$ROLE" "$CXO_SESSION_ID" >&2
# shellcheck disable=SC2086  # ALLOWED is a space-separated list, as in cxo-claude.sh
exec ${ROOM[@]+"${ROOM[@]}"} bash "$ROOT/scripts/hub/with-org-db-env.sh" "$REAL" "$@" \
  --mcp-config "$MCP_CONFIG" ${STRICT_ARGS[@]+"${STRICT_ARGS[@]}"} \
  --settings "$SETTINGS" ${CHROME_ARGS[@]+"${CHROME_ARGS[@]}"} \
  --allowed-tools $ALLOWED
