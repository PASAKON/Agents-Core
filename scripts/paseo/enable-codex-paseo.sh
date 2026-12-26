#!/usr/bin/env bash
# Idempotent setup/check script for Codex inside Paseo on Contabo (O-20261226-0640-c681).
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
CODEX_HOME_DIR="${CODEX_HOME:-/root/.codex}"
BRIDGE="$ROOT/scripts/hook-codex-guard-bridge.py"
ETC_CODEX="/etc/codex"
FLAG_PH="$PASEO_HOME/org-codex-ph-on"
FLAG_CLEVEL="$PASEO_HOME/org-codex-clevel-on"

hooks_json() {
  python3 - "$BRIDGE" <<'PY'
import json, sys
bridge = sys.argv[1]
data = {
    "hooks": {
        ev: [{
            "matcher": "*",
            "hooks": [{
                "type": "command",
                "command": f"python3 {bridge} {ev}",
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
  for f in "$ETC_CODEX/hooks.json" "$CODEX_HOME_DIR/hooks.json"; do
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
  for flag in "$FLAG_PH" "$FLAG_CLEVEL"; do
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
mkdir -p "$ETC_CODEX" "$CODEX_HOME_DIR" "$PASEO_HOME"
PAYLOAD="$(hooks_json)"
printf '%s\n' "$PAYLOAD" >"$ETC_CODEX/hooks.json.tmp"
chmod 0644 "$ETC_CODEX/hooks.json.tmp"
mv -f "$ETC_CODEX/hooks.json.tmp" "$ETC_CODEX/hooks.json"

printf '%s\n' "$PAYLOAD" >"$CODEX_HOME_DIR/hooks.json.tmp"
chmod 0600 "$CODEX_HOME_DIR/hooks.json.tmp"
mv -f "$CODEX_HOME_DIR/hooks.json.tmp" "$CODEX_HOME_DIR/hooks.json"

ensure_hooks_enabled_in_toml "$CODEX_HOME_DIR/config.toml"
touch "$FLAG_PH" "$FLAG_CLEVEL"
check_all
