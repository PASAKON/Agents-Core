#!/usr/bin/env bash
# In front of every provider that is not Claude: `org-other.sh <cli> [args...]`.
# A chat that is not an org session passes through. For an org session:
# - AGY, for a Project Head only when <paseo home>/org-agy-ph-on exists
#   (default: it does not), or for a C-level only when <paseo home>/org-agy-clevel-on
#   and <paseo home>/org-clevel-on allow it (default: it does not), in mode default.
#   The org guards in scripts/paseo/agy-hooks are added with ORG_PASEO=1; without that
#   folder AGY does not start.
# - AGY for the COS only when <paseo home>/org-agy-coo-on exists (default: it does not). cos.sh starts it as the
#   user `sompong` behind cos-agy.py, which keeps the family's messages away from it.
# - Codex for the COS only when <paseo home>/org-codex-cos-on exists (default: it does not) and the Codex org guard
#   bridge + hooks check pass for `sompong`. cos.sh starts it as `sompong` behind cos-codex.py.
# - Codex for a Project Head only when <paseo home>/org-codex-ph-on exists
#   (default: it does not) and scripts/hook-codex-guard-bridge.py is present.
# - everything else is refused.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PY_ROOT="$(cd "$ROOT" && pwd -W 2>/dev/null || printf '%s' "$ROOT")"
cli="${1:?usage: org-other.sh <cli> [args...]}"
shift
cli_base="${cli##*/}"
cli_base="${cli_base%.exe}"
if [ -n "${LOCALAPPDATA:-}" ]; then
  local_app_u="$(cygpath -u "$LOCALAPPDATA" 2>/dev/null || printf '%s' "$LOCALAPPDATA")"
  PATH="$PATH:$local_app_u/agy/bin"
  # Prepend Git Bash ahead of WindowsApps\bash.exe (WSL stub with no distro).
  git_prefix=""
  for git_bin in "/c/Program Files/Git/bin" "/c/Program Files/Git/usr/bin" "$local_app_u/Programs/Git/bin"; do
    if [ -d "$git_bin" ]; then
      git_prefix="${git_prefix:+$git_prefix:}$git_bin"
    fi
  done
  if [ -n "$git_prefix" ]; then
    PATH="$git_prefix:$PATH"
  fi
  export PATH
fi
# shellcheck source=scripts/paseo/room.sh
. "$ROOT/scripts/paseo/room.sh"
ORG_PY="$ROOT/.venv/bin/python"
[ -x "$ORG_PY" ] || ORG_PY="$ROOT/.venv/Scripts/python.exe"
[ -x "$ORG_PY" ] || ORG_PY="$(command -v python3 2>/dev/null || command -v python)"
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
# Paseo's antigravity usage plugin gives `<cmd> -p /usage --output-format json` 18 s and sets refresh=manual.
# tools/quota.py already refreshes every 10 min and writes the raw SUCCESS stdout into Paseo home.
# Serve that cache when it is valid JSON (status=SUCCESS) and at most 15 min old; otherwise run real agy.
agy_usage_cache() {
  [ "$#" -ge 4 ] || return 1
  local cache
  local -a args=("$@")
  local n="${#args[@]}"
  [ "${args[$((n - 4))]}" = "-p" ] &&
    [ "${args[$((n - 3))]}" = "/usage" ] &&
    [ "${args[$((n - 2))]}" = "--output-format" ] &&
    [ "${args[$((n - 1))]}" = "json" ] || return 1
  cache="$(paseo_home)/agy-usage.cache.json"
  [ -f "$cache" ] && [ ! -L "$cache" ] || return 1
  "$ORG_PY" - "$cache" <<'PY'
import json, os, sys, time
from pathlib import Path

p = Path(sys.argv[1])
try:
    st = p.stat()
    age = time.time() - st.st_mtime
    if age < -60 or age > 900:
        sys.exit(1)
    raw = p.read_text(encoding="utf-8")
    obj = json.loads(raw)
    if not isinstance(obj, dict) or obj.get("status") != "SUCCESS":
        sys.exit(1)
except Exception:
    sys.exit(1)
sys.stdout.write(raw)
PY
}
case "${1:-}" in
  --version | -v)
    [ "$cli_base" = agy ] || exec "$cli" "$@"
    agy_version
    exit
    ;;
esac
if [ "$cli_base" = agy ] && agy_usage_cache "$@"; then
  exit 0
fi
[ -n "${ORG_PASEO_PH:-}${ORG_PASEO_LEARNER:-}${ORG_PASEO_COS:-}${ORG_PASEO_COO:-}" ] || [ -n "${CXO_ROLE:-}" ] || exec "$cli" "$@"

acp=""
for a in "$@"; do [ "$a" != acp ] || acp=1; done
# Paseo shows only "ACP connection closed" when the program ends without an answer. So a refusal first answers
# Paseo's opening request with an error that carries the reason, and the app shows that.
refuse() {
  local line=""
  echo "org-other: $cli $1; switch back to Claude" >&2
  if [ -n "$acp" ] && IFS= read -r -t 10 line; then
    REASON="$cli_base $1" "$ORG_PY" -c '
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
# A C-level that came through tools/clevel_handover.py carries only the learner token. As in org-claude.sh,
# the handover's state file says whether it has the role; one that still learns never leaves Claude.
if [ -n "${ORG_PASEO_LEARNER:-}" ]; then
  [ -z "${ORG_PASEO_PH:-}${ORG_PASEO_CLEVEL:-}${ORG_PASEO_COS:-}${ORG_PASEO_COO:-}" ] || refuse "has two org identities in one chat"
  phase="$(cd "$ROOT" && ORG_PASEO_HOME="$home" "$ORG_PY" -m tools.clevel_handover phase "$ORG_PASEO_LEARNER")" ||
    refuse "is not allowed: the handover does not know this chat"
  [ "$phase" = granted ] || refuse "is not allowed for a session that still learns"
  who="${ORG_PASEO_LEARNER%-*}"
  export CXO_SESSION=1 CXO_ROLE="${who%-*}" CXO_SESSION_ID="${who##*-}"
  export ORG_PASEO_CLEVEL="$CXO_SESSION_ID"
fi
ROLE="${CXO_ROLE:-}"
check_codex_guards() {
  [ -f "$ROOT/scripts/hook-codex-guard-bridge.py" ] ||
    refuse "cannot run: the Codex org guard bridge is missing"
  CODEX_HOME_DIR="${CODEX_HOME:-$HOME/.codex}"
  "$ORG_PY" - "$CODEX_HOME_DIR" "$PWD" "$ROOT" <<'PY' || refuse "cannot run: Codex hooks.json or config.toml failed org guard check"
import json, os, re, shlex, sys
from pathlib import Path

codex_home, cwd, root = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
bridge_real = os.path.realpath(root / "scripts" / "hook-codex-guard-bridge.py")

def _bad_cfg_dict(obj):
    if not isinstance(obj, dict):
        return False
    ap = obj.get("approval_policy")
    sm = obj.get("sandbox_mode")
    ar = obj.get("approvals_reviewer")
    if isinstance(ap, str) and ap.strip().lower() == "never":
        return True
    if isinstance(sm, str) and sm.strip().lower() == "danger-full-access":
        return True
    if isinstance(ar, str) and ar.strip() and ar.strip().lower() != "user":
        return True
    profs = obj.get("profiles")
    if isinstance(profs, dict):
        for pval in profs.values():
            if _bad_cfg_dict(pval):
                return True
    return False

# Codex skips a hook file in the user's own folder until somebody trusts it by hand; the system folder counts
# as managed. On Windows only that one is accepted (27 Dec: the user file was there and no guard ran).
windows = os.name == "nt"
system_dir = Path(os.environ.get("ProgramData", "C:/ProgramData"), "OpenAI", "Codex") if windows else Path("/etc/codex")
hook_files = [system_dir / "hooks.json"]
if not windows:
    hook_files += [codex_home / "hooks.json", cwd / ".codex" / "hooks.json"]

for cfg in (system_dir / "config.toml", codex_home / "config.toml", cwd / ".codex" / "config.toml"):
    if not cfg.is_file():
        continue
    text = cfg.read_text(encoding="utf-8", errors="replace")
    if re.search(r"^\s*hooks\s*=\s*false\b", text, re.MULTILINE | re.IGNORECASE):
        sys.exit(1)
    parsed = None
    try:
        import tomllib
        parsed = tomllib.loads(text)
    except Exception:
        parsed = None
    if isinstance(parsed, dict):
        if _bad_cfg_dict(parsed):
            sys.exit(1)
        feats = parsed.get("features")
        if isinstance(feats, dict) and feats.get("hooks") is False:
            sys.exit(1)
    else:
        if re.search(r"""^\s*approval_policy\s*=\s*['"]?never['"]?\b""", text, re.MULTILINE | re.IGNORECASE):
            sys.exit(1)
        if re.search(r"""^\s*sandbox_mode\s*=\s*['"]?danger-full-access['"]?\b""", text, re.MULTILINE | re.IGNORECASE):
            sys.exit(1)
        m_ar = re.search(r"""^\s*approvals_reviewer\s*=\s*['"]?([^'"\s#]+)['"]?""", text, re.MULTILINE | re.IGNORECASE)
        if m_ar and m_ar.group(1).strip().lower() != "user":
            sys.exit(1)

def _cmd_invokes_bridge(cmd_val):
    if isinstance(cmd_val, str):
        try:
            tokens = shlex.split(cmd_val)
        except ValueError:
            tokens = cmd_val.split()
    elif isinstance(cmd_val, list) and all(isinstance(t, str) for t in cmd_val):
        tokens = list(cmd_val)
    else:
        return False
    for tok in tokens:
        if not tok.endswith("hook-codex-guard-bridge.py"):
            continue
        for base in (Path("/"), root, cwd):
            cand = Path(tok) if os.path.isabs(tok) else (base / tok)
            try:
                if os.path.realpath(cand) == bridge_real:
                    return True
            except OSError:
                continue
    return False

def _is_enabled(entry):
    if entry.get("enabled") is False or entry.get("disabled") is True:
        return False
    return True

def _matches_all(entry):
    matcher = entry.get("matcher")
    return matcher is None or matcher in ("", "*")

need = {"PreToolUse", "UserPromptSubmit", "Stop"}
found = set()
for cand in hook_files:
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
        for entry in entries:
            if not isinstance(entry, dict) or not _is_enabled(entry) or not _matches_all(entry):
                continue
            if "command" in entry and _cmd_invokes_bridge(entry.get("command")):
                found.add(ev)
                break
            inner = entry.get("hooks")
            if isinstance(inner, list):
                for h in inner:
                    if isinstance(h, dict) and _is_enabled(h) and _matches_all(h) and _cmd_invokes_bridge(h.get("command")):
                        found.add(ev)
                        break
sys.exit(0 if need.issubset(found) else 1)
PY
}

if [ -n "${ORG_PASEO_COS:-${ORG_PASEO_COO:-}}" ]; then
  [ -z "${ORG_PASEO_PH:-}${ORG_PASEO_CLEVEL:-}$ROLE" ] || refuse "is not allowed for the COS"
  case "$cli_base" in
    agy)
      [ -e "$home/org-agy-cos-on" ] || [ -e "$home/org-agy-coo-on" ] || refuse "is switched off for the COS"
      ;;
    codex)
      [ -e "$home/org-codex-cos-on" ] || refuse "is switched off for the COS"
      _cos_user="${SOMPONG_USER:-sompong}"
      _cos_uid="$(id -u "$_cos_user" 2>/dev/null || true)"
      [ -n "$_cos_uid" ] || refuse "cannot run: unix user $_cos_user does not exist"
      [ "$_cos_uid" != 0 ] || refuse "cannot run: $_cos_user is root"
      _cos_home="$(getent passwd "$_cos_user" 2>/dev/null | cut -d: -f6 || true)"
      [ -n "$_cos_home" ] || refuse "cannot run: unix user $_cos_user has no home directory"
      CODEX_HOME="$_cos_home/.codex" check_codex_guards
      ;;
    *)
      refuse "is not allowed for the COS"
      ;;
  esac
elif [ -n "${ORG_PASEO_CLEVEL:-}" ]; then
  [ -z "${ORG_PASEO_COS:-${ORG_PASEO_COO:-}}" ] && [ -z "${ORG_PASEO_PH:-}" ] &&
    [ "${CXO_SESSION_ID:-}" = "$ORG_PASEO_CLEVEL" ] || refuse "is not allowed for a Project Head or C-level session"
  case "$cli_base" in
    agy)
      [ -e "$home/org-agy-clevel-on" ] || refuse "is switched off for C-level sessions"
      ;;
    codex)
      [ -e "$home/org-codex-clevel-on" ] || refuse "is switched off for C-level sessions"
      check_codex_guards
      ;;
    *)
      refuse "is not allowed for a Project Head or C-level session"
      ;;
  esac
  [ -e "$home/org-clevel-on" ] || refuse "cannot run: C-level under Paseo is switched off"
  (cd "$ROOT" && ORG_PASEO_HOME="$home" "$ORG_PY" -m tools.paseo_clevel check --role "$ROLE" --session "$CXO_SESSION_ID") >&2 ||
    refuse "cannot run: C-level check failed"
else
  [ -z "${ORG_PASEO_COS:-${ORG_PASEO_COO:-}}" ] && [ -n "${ORG_PASEO_PH:-}" ] &&
    { [ "$ROLE" = project_head ] || [ "$ROLE" = project_manager ]; } &&
    [ "${CXO_SESSION_ID:-}" = "$ORG_PASEO_PH" ] || refuse "is not allowed for a Project Head or C-level session"
  [ -e "$home/org-on" ] || refuse "cannot run: Project Heads under Paseo are switched off"
  case "$cli_base" in
    agy)
      [ -e "$home/org-agy-ph-on" ] || refuse "is switched off for Project Heads"
      ;;
    codex)
      [ -e "$home/org-codex-ph-on" ] || refuse "is switched off for Project Heads"
      check_codex_guards
      ;;
    *)
      refuse "is not allowed for a Project Head or C-level session"
      ;;
  esac
fi
if [ "$cli_base" = agy ]; then
  guards="$ROOT/scripts/paseo/agy-hooks"
  [ -f "$guards/.agents/hooks.json" ] || refuse "cannot run: the org guards are missing ($guards)"
fi
prev=""
NORM_ARGS=()
for a in "$@"; do
  out_a="$a"
  case "$a" in
    *dangerously-skip-permissions*|*dangerously-bypass-approvals-and-sandbox*|--full-auto|--yolo)
      refuse "was asked to skip permissions"
      ;;
    --ask-for-approval=never|-a=never|-anever|--sandbox=danger-full-access|-s=danger-full-access|-sdanger-full-access)
      refuse "was asked to skip permissions"
      ;;
    -c*approval_policy*never*|-c*sandbox_mode*danger-full-access*)
      refuse "was asked to skip permissions"
      ;;
    --mode=default) ;;
    --mode=*) out_a="--mode=default" ;;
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
  if [ "$prev" = --mode ] && [ "$a" != default ]; then
    out_a="default"
  fi
  NORM_ARGS+=("$out_a")
  prev="$a"
done
set -- ${NORM_ARGS[@]+"${NORM_ARGS[@]}"}
if [ -n "${ORG_PASEO_COS:-${ORG_PASEO_COO:-}}" ]; then
  export ORG_PASEO_HOME="$home"
  no() { refuse "cannot start for the COS: $1"; }
  if [ "$cli_base" = codex ]; then
    COS_CODEX="$(readlink -f "$(command -v "$cli")")" || no "codex is not installed"
  else
    COS_AGY="$(readlink -f "$(command -v "$cli")")" || no "agy is not installed"
    COO_AGY="$COS_AGY"
  fi
  # shellcheck source=scripts/paseo/cos.sh
  . "$ROOT/scripts/paseo/cos.sh" # does not return
fi
unset CTO_SESSION CTO_SESSION_ID WORKER_TASK_ID ORG_PH_SHELL
# shellcheck source=scripts/paseo/ph-env.sh
. "$ROOT/scripts/paseo/ph-env.sh"
if [ -n "${ORG_PASEO_CLEVEL:-}" ]; then
  if [ "$ROLE" = cto ]; then export CTO_SESSION=1 CTO_SESSION_ID="$CXO_SESSION_ID"; fi
  mkdir -p "$ROOT/state/locks"
  printf '%s\n' "$CXO_SESSION_ID" >"$ROOT/state/locks/$ROLE-active"
fi
export ORG_PASEO=1 ORG_PASEO_HOME="$home"
HOST_KEY="$("$ORG_PY" "$PY_ROOT/scripts/lib/cos_host.py" host 2>/dev/null || true)"
if [ -n "$HOST_KEY" ] && [ -n "$ROLE" ] && [ -n "${CXO_SESSION_ID:-}" ]; then
  (cd "$ROOT" && bash scripts/hub/org-python.sh -m tools.register_cxo --role "$ROLE" \
      --session "$CXO_SESSION_ID" --host "$HOST_KEY" --keep-spawned 2>/dev/null || true) >/dev/null 2>&1 </dev/null &
fi
# Apply the same host-controlled room limits as org-claude.sh. Otherwise these
# providers and their children share the daemon's cgroup and can throttle it.
# shellcheck source=scripts/lib/ph-prepare.sh
. "$ROOT/scripts/lib/ph-prepare.sh"
room_limit "$ROLE-$CXO_SESSION_ID"
# shellcheck source=scripts/lib/job-scope.sh
. "$ROOT/scripts/lib/job-scope.sh"
job_scope_setup "$ROLE" "$CXO_SESSION_ID" >&2
if [ "$cli_base" = codex ]; then
  export ORG_CODEX_GUARD_BRIDGE="$PY_ROOT/scripts/hook-codex-guard-bridge.py"
  for a in "$@"; do
    if [ "$a" = app-server ] || [ "$a" = acp ]; then
      exec ${ROOM[@]+"${ROOM[@]}"} bash "$ROOT/scripts/hub/with-org-db-env.sh" "$ORG_PY" "$PY_ROOT/scripts/paseo/codex-default-mode.py" "$cli" "$@"
    fi
  done
  exec ${ROOM[@]+"${ROOM[@]}"} bash "$ROOT/scripts/hub/with-org-db-env.sh" "$cli" "$@"
fi
# agy acp has no mode flag: the filter keeps the session in mode default.
PY_GUARDS="$PY_ROOT/scripts/paseo/agy-hooks"
exec ${ROOM[@]+"${ROOM[@]}"} bash "$ROOT/scripts/hub/with-org-db-env.sh" "$ORG_PY" "$PY_ROOT/scripts/paseo/acp-default-mode.py" \
  "$cli" "$@" --add-dir "$PY_GUARDS"
