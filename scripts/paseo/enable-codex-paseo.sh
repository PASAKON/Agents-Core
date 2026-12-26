#!/usr/bin/env bash
# Idempotent setup/check script for Codex inside Paseo on Contabo and winbox (O-20261226-0640-c681).
# winbox (Git Bash) has no /etc/codex; there the user's own ~/.codex holds the guards.
#
# Usage:
#   bash scripts/paseo/enable-codex-paseo.sh check
#   bash scripts/paseo/enable-codex-paseo.sh apply
set -euo pipefail

mode="${1:-check}"
case "$mode" in
  check | apply) ;;
  *) echo "usage: enable-codex-paseo.sh check|apply" >&2; exit 2 ;;
esac

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=scripts/paseo/room.sh
. "$ROOT/scripts/paseo/room.sh"
PASEO_HOME="$(paseo_home)"
FLAGS=("$PASEO_HOME/org-codex-ph-on" "$PASEO_HOME/org-codex-clevel-on")
CODEX_HOME_DIR="${CODEX_HOME:-$HOME/.codex}"
BRIDGE="$ROOT/scripts/hook-codex-guard-bridge.py"
GUARD_PY=python3
HOOK_DIRS=(/etc/codex "$CODEX_HOME_DIR")
if [ -x "$ROOT/.venv/Scripts/python.exe" ]; then
  # Codex runs a hook outside Git Bash, so it gets Windows paths and the venv's own interpreter.
  WIN_ROOT="$(cd "$ROOT" && pwd -W)"
  BRIDGE="$WIN_ROOT/scripts/hook-codex-guard-bridge.py"
  GUARD_PY="$WIN_ROOT/.venv/Scripts/python.exe"
  HOOK_DIRS=("$CODEX_HOME_DIR")
  FLAGS=("$PASEO_HOME/org-codex-ph-on") # no C-level runs on winbox
fi

hooks_json() {
  python3 - "$BRIDGE" "$GUARD_PY" <<'PY'
import json, sys
bridge, guard_py = sys.argv[1:3]
data = {
    "hooks": {
        ev: [{
            "matcher": "*",
            "hooks": [{
                "type": "command",
                "command": f"{guard_py} {bridge} {ev}",
            }],
        }]
        for ev in ("PreToolUse", "UserPromptSubmit", "Stop")
    }
}
print(json.dumps(data, indent=2))
PY
}

ensure_hooks_enabled_in_toml() {
  local cfg="$1"
  python3 - "$cfg" <<'PY'
import re, sys
from pathlib import Path
p = Path(sys.argv[1])
if not p.exists():
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("[features]\nhooks = true\n", encoding="utf-8")
    sys.exit(0)
text = p.read_text(encoding="utf-8")
if re.search(r"^\s*approval_policy\s*=\s*['\"]?never['\"]?\b", text, re.MULTILINE | re.IGNORECASE):
    print(f"REFUSED: {p} sets approval_policy = never", file=sys.stderr)
    sys.exit(2)
if re.search(r"^\s*sandbox_mode\s*=\s*['\"]?danger-full-access['\"]?\b", text, re.MULTILINE | re.IGNORECASE):
    print(f"REFUSED: {p} sets sandbox_mode = danger-full-access", file=sys.stderr)
    sys.exit(2)
if re.search(r"^\s*hooks\s*=\s*true\b", text, re.MULTILINE | re.IGNORECASE):
    sys.exit(0)
if re.search(r"^\s*hooks\s*=\s*false\b", text, re.MULTILINE | re.IGNORECASE):
    text = re.sub(r"^(\s*hooks\s*=\s*)false\b", r"\1true", text, count=1, flags=re.MULTILINE | re.IGNORECASE)
elif re.search(r"^\s*\[features\]\s*$", text, re.MULTILINE):
    text = re.sub(r"(^\s*\[features\]\s*$)", r"\1\nhooks = true", text, count=1, flags=re.MULTILINE)
else:
    text = text.rstrip() + "\n\n[features]\nhooks = true\n"
tmp = p.with_suffix(".toml.tmp")
tmp.write_text(text, encoding="utf-8")
tmp.replace(p)
PY
}

check_all() {
  local rc=0
  if command -v codex >/dev/null 2>&1; then
    echo "codex: $(codex --version)"
  else
    echo "MISSING: codex CLI" >&2
    rc=1
  fi
  [ -f "$BRIDGE" ] && echo "bridge: $BRIDGE OK" || { echo "MISSING: $BRIDGE" >&2; rc=1; }
  local d f
  for d in "${HOOK_DIRS[@]}"; do
    f="$d/hooks.json"
    if [ -f "$f" ] && grep -q "$BRIDGE" "$f"; then
      echo "hooks: $f OK"
    else
      echo "MISSING/INCOMPLETE: $f" >&2
      rc=1
    fi
  done
  local cfg="$CODEX_HOME_DIR/config.toml"
  if [ -f "$cfg" ] && grep -qiE '^\s*hooks\s*=\s*true\b' "$cfg"; then
    echo "config: $cfg [features] hooks=true OK"
  else
    echo "MISSING: $cfg [features] hooks=true" >&2
    rc=1
  fi
  for flag in "${FLAGS[@]}"; do
    [ -e "$flag" ] && echo "flag: $flag ON" || { echo "FLAG OFF: $flag" >&2; rc=1; }
  done
  return "$rc"
}

if [ "$mode" = check ]; then
  check_all
  exit $?
fi

# apply
[ -f "$BRIDGE" ] || { echo "MISSING: $BRIDGE" >&2; exit 2; }
mkdir -p "${HOOK_DIRS[@]}" "$PASEO_HOME"
PAYLOAD="$(hooks_json)"
for d in "${HOOK_DIRS[@]}"; do
  # A hooks.json with other hooks in it is somebody's work: stop instead of writing over it.
  if [ -s "$d/hooks.json" ] && ! grep -q "hook-codex-guard-bridge.py" "$d/hooks.json"; then
    echo "REFUSED: $d/hooks.json has hooks that are not ours; add the bridge by hand" >&2
    exit 2
  fi
  mode_bits=0600
  [ "$d" != /etc/codex ] || mode_bits=0644
  printf '%s\n' "$PAYLOAD" >"$d/hooks.json.tmp"
  chmod "$mode_bits" "$d/hooks.json.tmp"
  mv -f "$d/hooks.json.tmp" "$d/hooks.json"
done

ensure_hooks_enabled_in_toml "$CODEX_HOME_DIR/config.toml"
touch "${FLAGS[@]}"
check_all
