# shellcheck shell=bash
# Sourced by org-claude.sh for SomPong, the COS/COO (tools/paseo_cos.py, alias tools/paseo_coo.py).
# Paseo runs as root; SomPong never does: claude starts as the unix user `sompong` with an empty
# environment plus the list below, the one scripts/cxo-claude.sh gives the tmux session. Whatever
# cannot be confirmed stops the start.
# org-other.sh sources it too, with COS_AGY (or COO_AGY) set to the agy program, or COS_CODEX set
# to the codex program: then AGY or Codex starts as the same user and in the same environment behind
# cos-agy.py / cos-codex.py, which keeps the family's messages away from it.
declare -F no >/dev/null || no() { echo "org-claude (COS): $1" >&2; exit 2; }
[ -z "${ORG_PASEO_PH:-}${ORG_PASEO_CLEVEL:-}${ORG_PASEO_LEARNER:-}${CXO_ROLE:-}" ] || no "two org identities in one chat"
[ "$(id -u)" = 0 ] || no "the Paseo service must run as root to start claude as another user"
_COS_TOKEN="${ORG_PASEO_COS:-${ORG_PASEO_COO:-}}"
_COS_AGY="${COS_AGY:-${COO_AGY:-}}"
_COS_CODEX="${COS_CODEX:-}"
[ -z "$_COS_AGY" ] || [ -z "$_COS_CODEX" ] || no "cannot start both agy and codex"
got="$(cd "$ROOT" && "$ORG_PY" -m tools.paseo_coo phase "$_COS_TOKEN")" || no "this chat is not the COS now"
phase="${got% *}" sid="${got#* }"

SUPPORT_LINK="${SOMPONG_SUPPORT_DIR:-/opt/MoonieXHQ/Projects/MoonieX/Support}"
if [ -z "${SOMPONG_DIR:-}" ] && [ -e "$SUPPORT_LINK" ]; then
  SOMPONG_DIR="$SUPPORT_LINK"
else
  SOMPONG_DIR="${SOMPONG_DIR:-/opt/MoonieXHQ/Projects/MoonieX/SomPong}"
fi
COO_DIR="${ORG_PASEO_COS_DIR:-${ORG_PASEO_COO_DIR:-/var/lib/org-paseo-coo}}"
COO_USER="${SOMPONG_USER:-sompong}"
uid="$(id -u "$COO_USER" 2>/dev/null)" || no "unix user $COO_USER does not exist"
[ "$uid" != 0 ] || no "$COO_USER is root"
COO_HOME="$(getent passwd "$COO_USER" | cut -d: -f6)"
COO_CLAUDE="$COO_HOME/.local/bin/claude"
[ -x "$COO_CLAUDE" ] || no "claude is not installed for $COO_USER ($COO_CLAUDE)"
if [ -n "$_COS_AGY" ]; then
  [ "$phase" = live ] || no "this chat still learns"
  # AGY 1.6.3 saves a new login as *-unified.
  [ -s "$COO_HOME/.gemini/antigravity-cli/antigravity-oauth-token" ] ||
    [ -s "$COO_HOME/.gemini/antigravity-cli/antigravity-oauth-token-unified" ] ||
    no "the user $COO_USER has no AGY login yet"
  # Root's agy is out of reach for $COO_USER. A hard link costs no disk and follows an update at the next start.
  # Not in COO_DIR: tools/paseo_coo.py changes the mode of everything in there.
  agy_dir="${ORG_PASEO_COS_AGY_DIR:-${ORG_PASEO_COO_AGY_DIR:-/var/lib/org-paseo-coo-agy}}"
  install -d -m 0755 "$agy_dir" || no "cannot make $agy_dir"
  [ "$_COS_AGY" -ef "$agy_dir/agy" ] || ln -f "$_COS_AGY" "$agy_dir/agy" || no "cannot link agy for $COO_USER"
fi
if [ -n "$_COS_CODEX" ]; then
  [ "$phase" = live ] || no "this chat still learns"
  # Strictly use sompong's own Codex login — never root's ~/.codex.
  [ -s "$COO_HOME/.codex/auth.json" ] || no "the user $COO_USER has no Codex login yet"
  if runuser -u "$COO_USER" -- test -x "$_COS_CODEX" 2>/dev/null; then
    codex_bin="$_COS_CODEX"
  else
    codex_dir="${ORG_PASEO_COS_CODEX_DIR:-${ORG_PASEO_COO_CODEX_DIR:-/var/lib/org-paseo-coo-codex}}"
    install -d -m 0755 "$codex_dir" || no "cannot make $codex_dir"
    [ "$_COS_CODEX" -ef "$codex_dir/codex" ] || ln -f "$_COS_CODEX" "$codex_dir/codex" || no "cannot link codex for $COO_USER"
    runuser -u "$COO_USER" -- test -x "$codex_dir/codex" 2>/dev/null || no "codex is not executable by $COO_USER"
    codex_bin="$codex_dir/codex"
  fi
fi
cd "$SOMPONG_DIR" || no "no $SOMPONG_DIR"

ARGV=() prev=""
for a in "$@"; do
  case "$a" in
    --dangerously-skip-permissions | --allow-dangerously-skip-permissions) ;;
    --permission-mode=bypassPermissions) ARGV+=(--permission-mode=auto) ;;
    bypassPermissions) ARGV+=(auto) ;;
    # Paseo adds one only with its own tools in it (daemon.mcp.injectIntoAgents); they can approve permissions.
    --mcp-config | --mcp-config=*) no "Paseo wants to add its own MCP server to this chat" ;;
    *) ARGV+=("$a") ;;
  esac
  # The family gate is a project hook.
  sources=""
  case "$a" in --setting-sources=*) sources="${a#*=}," ;; esac
  [ "$prev" != --setting-sources ] || sources="$a,"
  case ",$sources" in , | *,project,*) ;; *) no "the project settings, and the family gate in them, are left out" ;; esac
  prev="$a"
done

COO_ENV=(
  "HOME=$COO_HOME" "USER=$COO_USER" "LOGNAME=$COO_USER"
  "PATH=$COO_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
  "TERM=dumb" "LANG=${LANG:-C.UTF-8}"
  "ORG_HOST=contabo" "SOMPONG_COO_SESSION=1" "SOMPONG_DELIVERY=paseo"
  "WIKI_ROOT_ORG=${WIKI_ROOT_ORG:-/opt/MoonieXHQ/Agents/Rules}"
  "WIKI_ROOT_MOONIEX=${WIKI_ROOT_MOONIEX:-/opt/MoonieXHQ/Agents/Wikis}"
  "DISABLE_AUTOUPDATER=1" "MCP_TIMEOUT=${MCP_TIMEOUT:-90000}"
  "CLAUDE_CODE_AUTO_COMPACT_WINDOW=${CLAUDE_CODE_AUTO_COMPACT_WINDOW:-300000}"
  "SOMPONG_INBOX_SOCKET=${SOMPONG_INBOX_SOCKET:-/var/lib/sompong-inbox/inbox.sock}"
  "MOONIEX_ORG_DB_URL_FILE=${MOONIEX_ORG_DB_URL_FILE:-/run/sompong-coo/org-db.url}"
)
# What Paseo tells the claude SDK, by name. Nothing else of the service's environment goes along.
for name in CLAUDE_CODE_ENTRYPOINT CLAUDE_AGENT_SDK_VERSION CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS \
  CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING CLAUDE_CODE_SDK_READS_SESSION_STATE; do
  [ -z "${!name:-}" ] || COO_ENV+=("$name=${!name}")
done

# The gate must be installed and the inbox must answer it, asked the way the session will ask.
runuser -u "$COO_USER" -- env -i "${COO_ENV[@]}" python3 "$ROOT/scripts/paseo/cos-gate-check.py" "$SOMPONG_DIR" "$phase" \
  </dev/null >&2 || no "the family gate cannot be confirmed"

# shellcheck source=scripts/lib/ph-prepare.sh
. "$ROOT/scripts/lib/ph-prepare.sh"
if [ "$phase" = learning ]; then
  # No MCP server: a second channel server would take the messages from the COS that still works.
  EXTRA=(--strict-mcp-config --tools "Read,Grep,Glob" --allowed-tools "Read,Grep,Glob")
else
  ROLE=coo IS_PH=0
  umask 027
  MCP_CONFIG="$COO_DIR/mcp.json" SETTINGS="$COO_DIR/settings.json"
  cxo_mcp_setup >&2
  "$ORG_PY" - "$ROOT" "$SETTINGS" "$COO_DIR/pointer.txt" "$sid" <<'PY' >&2 || no "cannot build the org hooks settings"
import json, shlex, sys
from pathlib import Path
root, out, pointer, sid = sys.argv[1:]
sys.path[:0] = [root, f"{root}/scripts/lib"]
from cxo_hooks_settings import hooks_settings
try:
    from lib.lessons import safe_lessons_prompt
    extra_lessons = safe_lessons_prompt("coo", Path(root) / "lessons")
except Exception:
    extra_lessons = ""
try:
    from lib import org_identity as oi
    cos_label = oi.role_ui_label("coo")
    cos_name = oi.persona_for("coo")
    identity_card = oi.format_identity_card("coo", sid)
except Exception:
    cos_label, cos_name, identity_card = "COS", "", ""
cos_who = f"{cos_name}, {cos_label}" if cos_name and cos_name.casefold() != cos_label.casefold() else cos_label
hooks = hooks_settings(json.loads(Path(root, ".claude/settings.json").read_text(encoding="utf-8")), root)["hooks"]
card_suffix = f"\n\n{identity_card}" if identity_card else ""
lessons_suffix = f"\n{extra_lessons}\n" if extra_lessons else "\n"
Path(pointer).write_text(
    f"You are {cos_who} #{sid}, the one {cos_label} session of this org, inside Paseo. Before anything else, read "
    f"{root}/roles/coo.md in full; it binds you. Two things differ from it: you run in Paseo, not in tmux, and a "
    "person's message reaches you as a normal message that starts with its <channel source=\"sompong\" ...> tag. "
    "repeat=\"1\" in the tag means it was sent before and not answered: look at history first, never do an errand "
    f"twice.{card_suffix}{lessons_suffix}", encoding="utf-8")
hooks.setdefault("SessionStart", []).append(
    {"hooks": [{"type": "command", "command": f"cat {shlex.quote(pointer)}"}]})
Path(out).write_text(json.dumps({"hooks": hooks}, indent=2) + "\n", encoding="utf-8")
PY
  made=("$MCP_CONFIG" "$SETTINGS" "$COO_DIR/pointer.txt")
  chgrp "$COO_USER" "${made[@]}" || no "cannot hand over the generated settings"
  chmod 0640 "${made[@]}" || no "cannot hand over the generated settings"
  COO_ENV+=("CXO_ROLE=coo" "CXO_SESSION=1" "CXO_SESSION_ID=$sid")
  [ -z "${LUNGNOTE_MCP_NODE:-}" ] || COO_ENV+=("LUNGNOTE_MCP_NODE=$LUNGNOTE_MCP_NODE")
  for tool in reply skip send ask_ceo history media drive_share; do ALLOWED="$ALLOWED mcp__sompong__$tool"; done
  # shellcheck disable=SC2206  # ALLOWED is a space-separated list, as in cxo-claude.sh
  EXTRA=(--mcp-config "$MCP_CONFIG" --mcp-config "$SOMPONG_DIR/.mcp.json" --strict-mcp-config
    --settings "$SETTINGS" --add-dir "$ROOT" --allowed-tools $ALLOWED)
fi
umask 022
room_limit "coo-$sid"
# Unified Family Gate across Claude, AGY, and Codex (#118): switched on by <paseo home>/org-cos-unified-gate-on.
# shellcheck disable=SC2154  # org-other.sh sets $home
[ ! -e "${home:-${ORG_PASEO_HOME:-/opt/mooniex-paseo/home}}/org-cos-unified-gate-on" ] || COO_ENV+=("ORG_COS_UNIFIED_GATE=1")
if [ -n "$_COS_AGY" ]; then
  # No Allow button in the room (O-20261225-1640-a464): tools/agy_permit.py answers. `sompong` cannot see this flag.
  # shellcheck disable=SC2154  # org-other.sh sets $home, sets and checks $guards
  [ ! -e "$home/org-agy-no-prompt-on" ] || COO_ENV+=("ORG_AGY_NO_PROMPT=1")
  # shellcheck disable=SC2154
  exec ${ROOM[@]+"${ROOM[@]}"} runuser -u "$COO_USER" -- env -i "${COO_ENV[@]}" "ORG_PASEO=1" \
    python3 "$ROOT/scripts/paseo/cos-agy.py" "$SOMPONG_DIR" "$COO_DIR/pointer.txt" "$MCP_CONFIG" "$SOMPONG_DIR/.mcp.json" \
    -- "$agy_dir/agy" ${ARGV[@]+"${ARGV[@]}"} --add-dir "$ROOT" --add-dir "$guards"
fi
if [ -n "$_COS_CODEX" ]; then
  # shellcheck disable=SC2154  # org-other.sh sets $home
  [ ! -e "$home/org-agy-no-prompt-on" ] || COO_ENV+=("ORG_AGY_NO_PROMPT=1")
  COO_ENV+=("CODEX_HOME=$COO_HOME/.codex" "ORG_CODEX_GUARD_BRIDGE=$ROOT/scripts/hook-codex-guard-bridge.py")
  # shellcheck disable=SC2154
  exec ${ROOM[@]+"${ROOM[@]}"} runuser -u "$COO_USER" -- env -i "${COO_ENV[@]}" "ORG_PASEO=1" \
    python3 "$ROOT/scripts/paseo/cos-codex.py" "$SOMPONG_DIR" "$COO_DIR/pointer.txt" "$MCP_CONFIG" "$SOMPONG_DIR/.mcp.json" \
    -- "$codex_bin" ${ARGV[@]+"${ARGV[@]}"}
fi
exec ${ROOM[@]+"${ROOM[@]}"} runuser -u "$COO_USER" -- env -i "${COO_ENV[@]}" "$COO_CLAUDE" \
  ${ARGV[@]+"${ARGV[@]}"} "${EXTRA[@]}"
