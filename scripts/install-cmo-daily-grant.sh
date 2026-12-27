#!/usr/bin/env bash
# Install, inspect, or roll back the CMO daily standing-grant systemd timers.
#
# Spec: docs/plans/cmo-daily-standing-grant-2026-12-28.md
# Usage:
#   bash scripts/install-cmo-daily-grant.sh --dry-run    # default: read-only preflight only
#   bash scripts/install-cmo-daily-grant.sh --apply      # install units + dirs (DOES NOT create grant file)
#   bash scripts/install-cmo-daily-grant.sh --rollback   # stop/remove units + grant file (keeps state)
#
# Safety:
# - NEVER creates or writes /etc/org-flags/cmo-daily-grant.yaml (only the CEO's red card writes it).
# - NEVER modifies config/spend-budgets.yaml.
# - NEVER prints secrets.
# - Rollback disables/removes both timers and keeps state/logs intact.
set -euo pipefail

MODE="dry-run"
case "${1:-}" in
  ""|--dry-run) MODE="dry-run" ;;
  --apply) MODE="apply" ;;
  --rollback) MODE="rollback" ;;
  -h|--help)
    sed -n '2,14p' "$0"
    exit 0
    ;;
  *)
    echo "ERROR: unknown argument: ${1} (use --dry-run, --apply, or --rollback)" >&2
    exit 2
    ;;
esac

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
ORG_FLAGS_DIR="${ORG_FLAGS_DIR:-/etc/org-flags}"
STATE_DIR="${STATE_DIR:-/var/lib/org-cmo-daily-grant}"
QUEUE_DIR="${QUEUE_DIR:-/opt/MoonieXHQ/Work/cmo-daily-grant/queue}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
PYTHON_BIN="${PYTHON_BIN:-$REPO_ROOT/.venv/bin/python}"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3)"
fi

UNIT_SVC="org-cmo-daily-grant.service"
UNIT_TMR="org-cmo-daily-grant.timer"
CFO_SVC="org-cmo-daily-grant-cfo.service"
CFO_TMR="org-cmo-daily-grant-cfo.timer"
GRANT_FILE="$ORG_FLAGS_DIR/cmo-daily-grant.yaml"

preflight() {
  echo "[preflight] mode=$MODE repo=$REPO_ROOT"
  local req
  for req in \
    "$REPO_ROOT/deploy/systemd/$UNIT_SVC" \
    "$REPO_ROOT/deploy/systemd/$UNIT_TMR" \
    "$REPO_ROOT/deploy/systemd/$CFO_SVC" \
    "$REPO_ROOT/deploy/systemd/$CFO_TMR" \
    "$REPO_ROOT/scripts/hub/with-org-db-env.sh" \
    "$REPO_ROOT/tools/cmo_daily_grant.py" \
    "$REPO_ROOT/tools/write_cmo_daily_grant.py" \
    "$REPO_ROOT/tools/flow_shoot_card.py" \
    "$REPO_ROOT/tools/fal_tts.py" \
    "$REPO_ROOT/tools/care_drive_file.py" \
    "$REPO_ROOT/lib/spend_gate.py" \
    "$REPO_ROOT/lib/spend_ledger.py" \
    "$REPO_ROOT/config/spend-budgets.yaml"
  do
    if [ ! -f "$req" ]; then
      echo "ERROR: missing required file: $req" >&2
      exit 1
    fi
  done
  PYTHONPATH="$REPO_ROOT" "$PYTHON_BIN" -m tools.cmo_daily_grant --help >/dev/null
  echo "[preflight] OK (grant file present=$(test -e "$GRANT_FILE" && echo yes || echo no))"
}

case "$MODE" in
  dry-run)
    preflight
    echo "[dry-run] would install: $UNIT_SVC, $UNIT_TMR, $CFO_SVC, $CFO_TMR (0644)"
    echo "[dry-run] would create: $STATE_DIR (0700, root-only) and $QUEUE_DIR (0755)"
    echo "[dry-run] would NOT create: $GRANT_FILE (CEO red card only)"
    echo "[dry-run] rollback command: bash $REPO_ROOT/scripts/install-cmo-daily-grant.sh --rollback"
    ;;

  apply)
    preflight
    mkdir -p -m 0700 "$STATE_DIR"
    mkdir -p -m 0755 "$QUEUE_DIR"
    mkdir -p "$SYSTEMD_DIR"
    install -m 0644 "$REPO_ROOT/deploy/systemd/$UNIT_SVC" "$SYSTEMD_DIR/$UNIT_SVC"
    install -m 0644 "$REPO_ROOT/deploy/systemd/$UNIT_TMR" "$SYSTEMD_DIR/$UNIT_TMR"
    install -m 0644 "$REPO_ROOT/deploy/systemd/$CFO_SVC" "$SYSTEMD_DIR/$CFO_SVC"
    install -m 0644 "$REPO_ROOT/deploy/systemd/$CFO_TMR" "$SYSTEMD_DIR/$CFO_TMR"
    "$SYSTEMCTL" daemon-reload
    if command -v systemd-analyze >/dev/null 2>&1 && [ "$SYSTEMD_DIR" = "/etc/systemd/system" ]; then
      systemd-analyze verify "$SYSTEMD_DIR/$UNIT_SVC" "$SYSTEMD_DIR/$UNIT_TMR" "$SYSTEMD_DIR/$CFO_SVC" "$SYSTEMD_DIR/$CFO_TMR"
    fi
    "$SYSTEMCTL" enable --now "$UNIT_TMR"
    "$SYSTEMCTL" enable --now "$CFO_TMR"
    echo "[ok] installed and active: $UNIT_TMR + $CFO_TMR (no grant created; jobs refused until CEO card writes $GRANT_FILE)"
    echo "[rollback] bash $REPO_ROOT/scripts/install-cmo-daily-grant.sh --rollback"
    ;;

  rollback)
    "$SYSTEMCTL" disable --now "$UNIT_TMR" >/dev/null 2>&1 || true
    "$SYSTEMCTL" disable --now "$CFO_TMR" >/dev/null 2>&1 || true
    rm -f "$SYSTEMD_DIR/$UNIT_SVC" "$SYSTEMD_DIR/$UNIT_TMR" "$SYSTEMD_DIR/$CFO_SVC" "$SYSTEMD_DIR/$CFO_TMR"
    rm -f "$GRANT_FILE"
    "$SYSTEMCTL" daemon-reload
    echo "[ok] rolled back: timers removed and grant deleted if present (state kept at $STATE_DIR)"
    ;;
esac
