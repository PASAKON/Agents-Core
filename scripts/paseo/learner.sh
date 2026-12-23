# shellcheck shell=bash
# Sourced by org-claude.sh for a session that learns a C-level's work. No org identity, no hub address,
# no MCP server, four file tools, and learner-guard.py in front of each of them.
unset CXO_ROLE CXO_SESSION CXO_SESSION_ID CTO_SESSION CTO_SESSION_ID WORKER_TASK_ID WORKER_ROLE ORG_DB_URL
umask 077
own="$ROOT/state/handoff/${ORG_PASEO_LEARNER%-*}"
python3 - "$ROOT" "$own/settings.json" "$ORG_PY" <<'PY' >&2
import json, shlex, sys
root, out, py = sys.argv[1:]
guard = f"{shlex.quote(py)} {shlex.quote(root + '/scripts/paseo/learner-guard.py')}"
hook = lambda command: [{"hooks": [{"type": "command", "command": command, "timeout": 60}]}]
# `|| exit 2`: Claude lets a tool run when a hook ends with any other error.
json.dump({"hooks": {"PreToolUse": hook(f"{guard} || exit 2"),
                     "PostToolUse": [{"matcher": "Write|Edit", **hook(f"{guard} sent")[0]}]}},
          open(out, "w", encoding="utf-8"), indent=2)
PY
ARGV=()
for a in "$@"; do
  case "$a" in
    --dangerously-skip-permissions | --allow-dangerously-skip-permissions) ;;
    --permission-mode=bypassPermissions) ARGV+=(--permission-mode=auto) ;;
    bypassPermissions) ARGV+=(auto) ;;
    *) ARGV+=("$a") ;;
  esac
done
export DISABLE_AUTOUPDATER=1
cd "$ROOT" || exit 2
# shellcheck source=scripts/lib/ph-prepare.sh
. "$ROOT/scripts/lib/ph-prepare.sh"
room_limit "learner-${ORG_PASEO_LEARNER%-*}"
exec ${ROOM[@]+"${ROOM[@]}"} "$REAL" ${ARGV[@]+"${ARGV[@]}"} --settings "$own/settings.json" --strict-mcp-config \
  --tools "Read,Grep,Glob,Write,Edit" --allowed-tools "Read,Grep,Glob,Write,Edit"
