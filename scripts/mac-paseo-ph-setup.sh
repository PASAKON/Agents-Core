#!/usr/bin/env bash
# Prepare the Mac's Paseo daemon for the two Editor PHs (BlackLiquidity, MyPasakon).
# macOS-safe: bash 3.2, BSD tools, no `timeout`. Never restarts the daemon, never
# touches claude-home/settings.json, never prints config values, tokens, or passwords.
#
# Usage:
#   bash scripts/mac-paseo-ph-setup.sh check
#   bash scripts/mac-paseo-ph-setup.sh apply
set -euo pipefail

MODE="${1:-check}"
case "$MODE" in
  check|apply) ;;
  *) echo "usage: $0 check|apply" >&2; exit 2 ;;
esac

# The paseo CLI is a `#!/usr/bin/env node` script; a card's shell may lack Homebrew.
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"

# A clone that has no copy of this script yet: git show origin/main:<this file> to a temp file, with ORG_CORE_ROOT set.
ROOT="${ORG_CORE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
PY="$ROOT/.venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3 || command -v python)"
fi

resolve_paseo_home() {
  if [ -n "${ORG_PASEO_HOME:-}" ]; then
    printf '%s\n' "$ORG_PASEO_HOME"
    return
  fi
  mine="$HOME/.local/share/mooniex-paseo/home"
  if [ ! -d "$mine" ] && [ -d "/opt/mooniex-paseo/home" ]; then
    printf '%s\n' "/opt/mooniex-paseo/home"
  else
    printf '%s\n' "$mine"
  fi
}

PASEO_HOME="$(resolve_paseo_home)"
PASEO_CLI="${ORG_PASEO_CLI:-$PASEO_HOME/../app/node_modules/.bin/paseo}"
if [ ! -x "$PASEO_CLI" ]; then
  PASEO_CLI="$(command -v paseo || true)"
fi
AGY_CLI="${ORG_AGY_BIN:-$(command -v agy || true)}"
WANT_MODEL="${ORG_WANT_MODEL:-gemini-helium}"

dirty_tracked() {
  git -C "$ROOT" status --porcelain --untracked-files=no
}

config_problem() {
  ORG_PASEO_HOME="$PASEO_HOME" "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); from tools import paseo_ph; print(paseo_ph.config_problem() or "")' "$ROOT"
}

run_check() {
  sha="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
  dirty="$(dirty_tracked)"
  if [ -n "$dirty" ]; then
    clean_state="dirty"
  else
    clean_state="clean"
  fi
  free_gb="$(df -k / | awk 'NR==2 {printf "%.1f", $4/1024/1024}')"
  org_on="absent"
  [ -e "$PASEO_HOME/org-on" ] && org_on="present"
  agy_on="absent"
  [ -e "$PASEO_HOME/org-agy-ph-on" ] && agy_on="present"
  cfg_err="$(config_problem 2>/dev/null || echo "check failed")"
  [ -z "$cfg_err" ] && cfg_state="ok" || cfg_state="$cfg_err"

  daemon_state="down"
  agent_count="?"
  if [ -n "$PASEO_CLI" ] && [ -x "$PASEO_CLI" ]; then
    if agents_json="$("$PASEO_CLI" agent ls --home "$PASEO_HOME" --json 2>/dev/null)"; then
      daemon_state="answering"
      agent_count="$(printf '%s' "$agents_json" | "$PY" -c 'import json,sys; d=json.loads(sys.stdin.read() or "[]"); print(len(d) if isinstance(d,list) else "?")' 2>/dev/null || echo "?")"
    fi
  else
    daemon_state="cli-missing"
  fi

  model_state="unknown"
  if [ -n "$AGY_CLI" ] && [ -x "$AGY_CLI" ]; then
    # Read it all first: with pipefail, `grep -q` closing the pipe early reads as "missing".
    models="$("$AGY_CLI" models 2>/dev/null </dev/null || true)"
    if printf '%s\n' "$models" | grep "$WANT_MODEL" >/dev/null; then
      model_state="listed"
    else
      model_state="missing"
    fi
  else
    model_state="cli-missing"
  fi

  printf 'clone_sha=%s\n' "$sha"
  printf 'clone_state=%s\n' "$clean_state"
  if [ -n "$dirty" ]; then
    printf 'dirty_files:\n%s\n' "$dirty"
  fi
  printf 'free_gb=%s\n' "$free_gb"
  printf 'paseo_home=%s\n' "$PASEO_HOME"
  printf 'daemon=%s\n' "$daemon_state"
  printf 'running_agents=%s\n' "$agent_count"
  printf 'org_on=%s\n' "$org_on"
  printf 'org_agy_ph_on=%s\n' "$agy_on"
  printf 'config_problem=%s\n' "$cfg_state"
  printf 'agy_model_%s=%s\n' "$WANT_MODEL" "$model_state"
}

if [ "$MODE" = "check" ]; then
  run_check
  exit 0
fi

# --- apply ---
git -C "$ROOT" fetch -q origin main
if ! git -C "$ROOT" merge-base --is-ancestor HEAD origin/main; then
  echo "REFUSED: clone cannot fast-forward to origin/main" >&2
  exit 1
fi

# Locally edited files may stay as they are, unless the pull changes them too. The one exception
# is the append-only credit ledger: its new local lines are kept and put back after the pull.
LEDGER="docs/ops/credit-ledger.jsonl"
ledger_keep=""
incoming="$(git -C "$ROOT" diff --name-only HEAD origin/main)"
clash="$(git -C "$ROOT" diff --name-only HEAD | while IFS= read -r f; do
  printf '%s\n' "$incoming" | grep -Fx -- "$f" || true
done)"
if [ "$clash" = "$LEDGER" ] && git -C "$ROOT" diff --cached --quiet -- "$LEDGER" \
    && [ "$(git -C "$ROOT" diff --numstat HEAD -- "$LEDGER" | cut -f2)" = "0" ]; then
  ledger_keep="$(mktemp "${TMPDIR:-/tmp}/credit-ledger.XXXXXX")"
  cp "$ROOT/$LEDGER" "$ledger_keep"
  git -C "$ROOT" checkout -q HEAD -- "$LEDGER"
elif [ -n "$clash" ]; then
  echo "REFUSED: these edited files also change in the pull; will not stash, reset, or overwrite:" >&2
  printf '%s\n' "$clash" >&2
  exit 1
fi

restore_ledger() {
  [ -n "$ledger_keep" ] || return 0
  "$PY" - "$ledger_keep" "$ROOT/$LEDGER" <<'PYEOF'
import sys
kept = open(sys.argv[1], encoding="utf-8").read().splitlines()
now = open(sys.argv[2], encoding="utf-8").read()
have = set(now.splitlines())
extra = [line for line in kept if line.strip() and line not in have]
with open(sys.argv[2], "a", encoding="utf-8") as f:
    f.write(("" if not now or now.endswith("\n") else "\n") + "".join(line + "\n" for line in extra))
print(f"credit ledger: {len(extra)} local lines kept")
PYEOF
  ledger_keep=""
}
trap restore_ledger EXIT

changed=0
head_sha="$(git -C "$ROOT" rev-parse HEAD)"
origin_sha="$(git -C "$ROOT" rev-parse origin/main)"
if [ "$head_sha" != "$origin_sha" ]; then
  git -C "$ROOT" merge -q --ff-only origin/main
  changed=1
fi
restore_ledger

mkdir -p "$PASEO_HOME"
cfg_err="$(config_problem 2>/dev/null || echo "check failed")"
if [ -n "$cfg_err" ]; then
  ORG_PASEO_HOME="$PASEO_HOME" "$PY" -m tools.paseo_ph configure
  changed=1
fi

if [ ! -e "$PASEO_HOME/org-on" ]; then
  touch "$PASEO_HOME/org-on"
  changed=1
fi
if [ ! -e "$PASEO_HOME/org-agy-ph-on" ]; then
  touch "$PASEO_HOME/org-agy-ph-on"
  changed=1
fi

if [ "$changed" -eq 1 ]; then
  if [ -n "$PASEO_CLI" ] && [ -x "$PASEO_CLI" ]; then
    "$PASEO_CLI" daemon reload --home "$PASEO_HOME"
  else
    echo "REFUSED: paseo CLI not found for reload" >&2
    exit 1
  fi
fi

run_check
