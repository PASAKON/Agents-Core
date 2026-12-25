#!/usr/bin/env bash
# In front of every provider that is not Claude: `org-other.sh <cli> [args...]`.
# A chat that is not an org session passes through. For an org session:
# - AGY, for a Project Head only when <paseo home>/org-agy-ph-on exists
#   (default: it does not), or for a C-level only when <paseo home>/org-agy-clevel-on
#   and <paseo home>/org-clevel-on allow it (default: it does not), in mode default.
#   The org guards in scripts/paseo/agy-hooks are added with ORG_PASEO=1; without that
#   folder AGY does not start.
# - AGY for the COO only when <paseo home>/org-agy-coo-on exists (default: it does not). coo.sh starts it as the
#   user `sompong` behind coo-agy.py, which keeps the family's messages away from it.
# - Codex for a Project Head only when <paseo home>/org-codex-ph-on exists
#   (default: it does not) and scripts/hook-codex-guard-bridge.py is present.
# - everything else is refused.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cli="${1:?usage: org-other.sh <cli> [args...]}"
shift
# shellcheck source=scripts/paseo/room.sh
. "$ROOT/scripts/paseo/room.sh"
# Paseo gives `agy --version` 5 s and calls AGY "not available" after that. On a busy host agy needs longer, so
# its answer is kept until the program file changes. TERM is ignored so that a late answer is kept too.
agy_version() {
  local file cache out
  # shellcheck disable=SC2012  # one known file; its listing only has to change when the file does
  file="$(ls -lLi "$(command -v "$cli")" 2>/dev/null)" || exec "$cli" --version
  cache="$(paseo_home)/agy-version.cache"
  if [ "$(head -n 1 "$cache" 2>/dev/null)" = "$file" ]; then tail -n +2 "$cache"; return; fi
  trap '' TERM
  out="$("$cli" --version)" || return
  if [ -n "$out" ]; then
    { printf '%s\n%s\n' "$file" "$out" >"$cache.$$" && mv -f "$cache.$$" "$cache"; } 2>/dev/null || true
  fi
  printf '%s\n' "$out"
}
case "${1:-}" in
  --version | -v)
    [ "${cli##*/}" = agy ] || exec "$cli" "$@"
    agy_version
    exit
    ;;
esac
[ -n "${ORG_PASEO_PH:-}${ORG_PASEO_LEARNER:-}${ORG_PASEO_COO:-}" ] || [ -n "${CXO_ROLE:-}" ] || exec "$cli" "$@"

acp=""
for a in "$@"; do [ "$a" != acp ] || acp=1; done
# Paseo shows only "ACP connection closed" when the program ends without an answer. So a refusal first answers
# Paseo's opening request with an error that carries the reason, and the app shows that.
refuse() {
  local line=""
  echo "org-other: $cli $1; switch back to Claude" >&2
  if [ -n "$acp" ] && IFS= read -r -t 10 line; then
    REASON="${cli##*/} $1" python3 -c '
import json, os, sys
try:
    rid = json.loads(sys.argv[1]).get("id")
except (ValueError, AttributeError):
    rid = None
text = "ห้องนี้ใช้ AI ตัวนี้ไม่ได้ ให้เลือก Claude กลับ (" + os.environ["REASON"] + ")"
print(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": text}}))
' "$line" || true
  fi
  exit 2
}
home="$(paseo_home)"
ORG_PY="$ROOT/.venv/bin/python"; [ -x "$ORG_PY" ] || ORG_PY=python3
# A C-level that came through tools/clevel_handover.py carries only the learner token. As in org-claude.sh,
# the handover's state file says whether it has the role; one that still learns never leaves Claude.
if [ -n "${ORG_PASEO_LEARNER:-}" ]; then
  [ -z "${ORG_PASEO_PH:-}${ORG_PASEO_CLEVEL:-}${ORG_PASEO_COO:-}" ] || refuse "has two org identities in one chat"
  phase="$(cd "$ROOT" && ORG_PASEO_HOME="$home" "$ORG_PY" -m tools.clevel_handover phase "$ORG_PASEO_LEARNER")" ||
    refuse "is not allowed: the handover does not know this chat"
  [ "$phase" = granted ] || refuse "is not allowed for a session that still learns"
  who="${ORG_PASEO_LEARNER%-*}"
  export CXO_SESSION=1 CXO_ROLE="${who%-*}" CXO_SESSION_ID="${who##*-}"
  export ORG_PASEO_CLEVEL="$CXO_SESSION_ID"
fi
ROLE="${CXO_ROLE:-}"
if [ -n "${ORG_PASEO_COO:-}" ]; then
  [ -z "${ORG_PASEO_PH:-}${ORG_PASEO_CLEVEL:-}$ROLE" ] && [ "${cli##*/}" = agy ] ||
    refuse "is not allowed for the COO"
  [ -e "$home/org-agy-coo-on" ] || refuse "is switched off for the COO"
elif [ -n "${ORG_PASEO_CLEVEL:-}" ]; then
  [ -z "${ORG_PASEO_COO:-}" ] && [ -z "${ORG_PASEO_PH:-}" ] && [ "${cli##*/}" = agy ] &&
    [ "${CXO_SESSION_ID:-}" = "$ORG_PASEO_CLEVEL" ] || refuse "is not allowed for a Project Head or C-level session"
  [ -e "$home/org-agy-clevel-on" ] || refuse "is switched off for C-level sessions"
  [ -e "$home/org-clevel-on" ] || refuse "cannot run: C-level under Paseo is switched off"
  (cd "$ROOT" && ORG_PASEO_HOME="$home" "$ORG_PY" -m tools.paseo_clevel check --role "$ROLE" --session "$CXO_SESSION_ID") >&2 ||
    refuse "cannot run: C-level check failed"
else
  [ -z "${ORG_PASEO_COO:-}" ] && [ -n "${ORG_PASEO_PH:-}" ] && [ "$ROLE" = project_head ] &&
    [ "${CXO_SESSION_ID:-}" = "$ORG_PASEO_PH" ] || refuse "is not allowed for a Project Head or C-level session"
  [ -e "$home/org-on" ] || refuse "cannot run: Project Heads under Paseo are switched off"
  case "${cli##*/}" in
    agy)
      [ -e "$home/org-agy-ph-on" ] || refuse "is switched off for Project Heads"
      ;;
    codex)
      [ -e "$home/org-codex-ph-on" ] || refuse "is switched off for Project Heads"
      [ -f "$ROOT/scripts/hook-codex-guard-bridge.py" ] ||
        refuse "cannot run: the Codex org guard bridge is missing"
      CODEX_HOME_DIR="${CODEX_HOME:-$HOME/.codex}"
      python3 - "$CODEX_HOME_DIR" "$PWD" "$ROOT" <<'PY' || refuse "cannot run: Codex hooks.json does not wire all 3 guard events"
import json, re, sys
from pathlib import Path
codex_home, cwd, root = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
# Check config.toml did not disable [features] hooks
cfg = codex_home / "config.toml"
if cfg.is_file():
    text = cfg.read_text(encoding="utf-8", errors="replace")
    if re.search(r"^\s*hooks\s*=\s*false\b", text, re.MULTILINE | re.IGNORECASE):
        sys.exit(1)
need = {"PreToolUse", "UserPromptSubmit", "Stop"}
found = set()
for cand in (Path("/etc/codex/hooks.json"), codex_home / "hooks.json", cwd / ".codex" / "hooks.json"):
    if not cand.is_file():
        continue
    try:
        data = json.loads(cand.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        continue
    hooks = data.get("hooks", data) if isinstance(data, dict) else {}
    if not isinstance(hooks, dict):
        continue
    for ev in need:
        entries = hooks.get(ev)
        if not isinstance(entries, list):
            continue
        blob = json.dumps(entries)
        if "hook-codex-guard-bridge.py" in blob:
            found.add(ev)
sys.exit(0 if need.issubset(found) else 1)
PY
      ;;
    *)
      refuse "is not allowed for a Project Head or C-level session"
      ;;
  esac
fi
if [ "${cli##*/}" = agy ]; then
  guards="$ROOT/scripts/paseo/agy-hooks"
  [ -f "$guards/.agents/hooks.json" ] || refuse "cannot run: the org guards are missing ($guards)"
fi
prev=""
for a in "$@"; do
  case "$a" in
    *dangerously-skip-permissions*|*dangerously-bypass-approvals-and-sandbox*|--full-auto|--yolo)
      refuse "was asked to skip permissions"
      ;;
    --ask-for-approval=never|-a=never|--sandbox=danger-full-access|-s=danger-full-access)
      refuse "was asked to skip permissions"
      ;;
    --mode=default) ;;
    --mode=*) refuse "starts an org session in mode default only" ;;
  esac
  if [ "$prev" = -a ] || [ "$prev" = --ask-for-approval ]; then
    [ "$a" != never ] || refuse "was asked to skip permissions"
  fi
  if [ "$prev" = -s ] || [ "$prev" = --sandbox ]; then
    [ "$a" != danger-full-access ] || refuse "was asked to skip permissions"
  fi
  if [ "$prev" = -c ] || [ "$prev" = --config ]; then
    case "$a" in
      *approval_policy*never*|*sandbox_mode*danger-full-access*) refuse "was asked to skip permissions" ;;
    esac
  fi
  case "$a" in
    --config=*approval_policy*never*|--config=*sandbox_mode*danger-full-access*|-c=*approval_policy*never*|-c=*sandbox_mode*danger-full-access*)
      refuse "was asked to skip permissions"
      ;;
  esac
  [ "$prev" != --mode ] || [ "$a" = default ] || refuse "starts an org session in mode default only"
  prev="$a"
done
if [ -n "${ORG_PASEO_COO:-}" ]; then
  export ORG_PASEO_HOME="$home"
  no() { refuse "cannot start for the COO: $1"; }
  COO_AGY="$(readlink -f "$(command -v "$cli")")" || no "agy is not installed"
  # shellcheck source=scripts/paseo/coo.sh
  . "$ROOT/scripts/paseo/coo.sh" # does not return
fi
unset CTO_SESSION CTO_SESSION_ID WORKER_TASK_ID ORG_PH_SHELL
# shellcheck source=scripts/paseo/ph-env.sh
. "$ROOT/scripts/paseo/ph-env.sh"
if [ -n "${ORG_PASEO_CLEVEL:-}" ] && [ "$ROLE" = cto ]; then
  export CTO_SESSION=1 CTO_SESSION_ID="$CXO_SESSION_ID"
fi
export ORG_PASEO=1 ORG_PASEO_HOME="$home"
HOST_KEY="$("$ORG_PY" "$ROOT/scripts/lib/coo_host.py" host 2>/dev/null || true)"
if [ -n "$HOST_KEY" ] && [ -n "$ROLE" ] && [ -n "${CXO_SESSION_ID:-}" ]; then
  (cd "$ROOT" && bash scripts/hub/org-python.sh -m tools.register_cxo --role "$ROLE" \
      --session "$CXO_SESSION_ID" --host "$HOST_KEY" --keep-spawned 2>/dev/null || true) >/dev/null 2>&1 </dev/null &
fi
if [ "${cli##*/}" = codex ]; then
  export ORG_CODEX_GUARD_BRIDGE="$ROOT/scripts/hook-codex-guard-bridge.py"
  exec bash "$ROOT/scripts/hub/with-org-db-env.sh" "$cli" "$@"
fi
# agy acp has no mode flag: the filter keeps the session in mode default.
exec bash "$ROOT/scripts/hub/with-org-db-env.sh" python3 "$ROOT/scripts/paseo/acp-default-mode.py" \
  "$cli" "$@" --add-dir "$guards"
