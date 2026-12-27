#!/usr/bin/env bash
# Install, enable, verify, or roll back MoonieX Care Drive filing queue drain (PM-20261227-039).
#
# Usage (CEO Run card):
#   bash scripts/install-care-drive-drain.sh --dry-run    # default: read-only preflight only
#   bash scripts/install-care-drive-drain.sh --apply      # dry-run first -> install units -> enable flag -> verify
#   bash scripts/install-care-drive-drain.sh --rollback   # remove flag -> disable/remove units (keeps queue intact)
#
# Safety:
# - Never prints secrets or customer names.
# - Never uploads to Google Drive during install or verify (runs --drain-queue --dry-run only).
# - Never deletes the local queue file or any Drive object on rollback.
set -euo pipefail

MODE="dry-run"
case "${1:-}" in
  ""|--dry-run) MODE="dry-run" ;;
  --apply) MODE="apply" ;;
  --rollback) MODE="rollback" ;;
  -h|--help)
    sed -n '2,12p' "$0"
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
QUEUE_PATH="${QUEUE_PATH:-/opt/MoonieXHQ/Work/MoonieXCare/state/drive-queue.jsonl}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
PYTHON_BIN="${PYTHON_BIN:-$REPO_ROOT/.venv/bin/python}"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3)"
fi

UNIT_SVC="org-care-drive-drain.service"
UNIT_TMR="org-care-drive-drain.timer"
FLAG_NAME="CARE_DRIVE_FILING_ENABLED"
SRC_SVC="$REPO_ROOT/deploy/systemd/$UNIT_SVC"
SRC_TMR="$REPO_ROOT/deploy/systemd/$UNIT_TMR"
DST_SVC="$SYSTEMD_DIR/$UNIT_SVC"
DST_TMR="$SYSTEMD_DIR/$UNIT_TMR"
FLAG_FILE="$ORG_FLAGS_DIR/$FLAG_NAME"

preflight() {
  echo "[preflight] mode=$MODE repo=$REPO_ROOT"
  local req
  for req in \
    "$SRC_SVC" \
    "$SRC_TMR" \
    "$REPO_ROOT/scripts/hub/with-org-db-env.sh" \
    "$REPO_ROOT/tools/infisical_setup.py" \
    "$REPO_ROOT/tools/care_drive_file.py" \
    "$REPO_ROOT/scripts/gdrive-bridge/ilag_rest.py"
  do
    if [ ! -f "$req" ]; then
      echo "ERROR: missing required file: $req" >&2
      exit 1
    fi
  done

  local qdir
  qdir="$(dirname "$QUEUE_PATH")"
  if [ ! -d "$qdir" ]; then
    echo "ERROR: queue parent directory missing: $qdir" >&2
    exit 1
  fi
  if [ -e "$QUEUE_PATH" ] && [ ! -r "$QUEUE_PATH" ]; then
    echo "ERROR: queue file not readable: $QUEUE_PATH" >&2
    exit 1
  fi

  echo "[preflight] running queue dry-run check (no uploads)"
  PYTHONPATH="$REPO_ROOT" "$PYTHON_BIN" -m tools.care_drive_file \
    --drain-queue --dry-run --queue-path "$QUEUE_PATH" >/dev/null
  echo "[preflight] OK"
}

verify_flag() {
  local expect="$1"
  if [ "$expect" = "on" ]; then
    if [ ! -f "$FLAG_FILE" ]; then
      echo "ERROR: flag file missing: $FLAG_FILE" >&2
      exit 1
    fi
    if [ "$ORG_FLAGS_DIR" = "/etc/org-flags" ]; then
      PYTHONPATH="$REPO_ROOT" "$PYTHON_BIN" -c \
        "from lib import org_flags; assert org_flags.on('$FLAG_NAME'), 'flag not active'"
    fi
  else
    if [ -e "$FLAG_FILE" ]; then
      echo "ERROR: flag file still present: $FLAG_FILE" >&2
      exit 1
    fi
    if [ "$ORG_FLAGS_DIR" = "/etc/org-flags" ] && [ "${!FLAG_NAME:-}" != "1" ]; then
      PYTHONPATH="$REPO_ROOT" "$PYTHON_BIN" -c \
        "from lib import org_flags; assert not org_flags.on('$FLAG_NAME'), 'flag still active'"
    fi
  fi
}

case "$MODE" in
  dry-run)
    preflight
    echo "[dry-run] would install: $DST_SVC and $DST_TMR (0644)"
    echo "[dry-run] would run: $SYSTEMCTL daemon-reload && $SYSTEMCTL enable --now $UNIT_TMR"
    echo "[dry-run] would enable flag: $FLAG_FILE (0644)"
    echo "[dry-run] rollback command: bash $REPO_ROOT/scripts/install-care-drive-drain.sh --rollback"
    ;;

  apply)
    preflight
    echo "[apply] installing systemd units to $SYSTEMD_DIR"
    mkdir -p "$SYSTEMD_DIR"
    install -m 0644 "$SRC_SVC" "$DST_SVC"
    install -m 0644 "$SRC_TMR" "$DST_TMR"

    echo "[apply] reloading systemd and enabling timer"
    "$SYSTEMCTL" daemon-reload
    if command -v systemd-analyze >/dev/null 2>&1 && [ "$SYSTEMD_DIR" = "/etc/systemd/system" ]; then
      systemd-analyze verify "$DST_SVC" "$DST_TMR"
    fi
    "$SYSTEMCTL" enable --now "$UNIT_TMR"

    echo "[apply] enabling flag $FLAG_NAME via org_flags file"
    mkdir -p -m 0755 "$ORG_FLAGS_DIR"
    install -m 0644 /dev/null "$FLAG_FILE"

    echo "[verify] checking timer, flag, and queue dry-run"
    "$SYSTEMCTL" is-enabled "$UNIT_TMR" >/dev/null
    "$SYSTEMCTL" is-active "$UNIT_TMR" >/dev/null
    verify_flag on
    PYTHONPATH="$REPO_ROOT" "$PYTHON_BIN" -m tools.care_drive_file \
      --drain-queue --dry-run --queue-path "$QUEUE_PATH" >/dev/null
    echo "[ok] installed and active: $UNIT_TMR + $FLAG_FILE"
    echo "[rollback] bash $REPO_ROOT/scripts/install-care-drive-drain.sh --rollback"
    ;;

  rollback)
    echo "[rollback] removing flag $FLAG_FILE (stops new enqueueing)"
    rm -f "$FLAG_FILE"
    verify_flag off

    echo "[rollback] stopping/disabling and removing systemd units"
    "$SYSTEMCTL" disable --now "$UNIT_TMR" >/dev/null 2>&1 || true
    rm -f "$DST_SVC" "$DST_TMR"
    "$SYSTEMCTL" daemon-reload

    echo "[ok] rolled back: flag off and timer removed (queue file kept untouched at $QUEUE_PATH)"
    ;;
esac
