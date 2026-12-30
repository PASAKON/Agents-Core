#!/usr/bin/env bash
# Install, verify, or roll back daily zero-model CGO viral-loop timers (00:05 TH pull + 00:30+ TH wake).
#
# Usage (CTO Run card):
#   bash scripts/install-cgo-daily.sh --dry-run    # default: read-only preflight
#   bash scripts/install-cgo-daily.sh --apply      # preflight -> install units -> enable timers -> verify
#   bash scripts/install-cgo-daily.sh --rollback   # disable & remove units (keeps state/cgo data untouched)
set -euo pipefail

MODE="dry-run"
case "${1:-}" in
  ""|--dry-run) MODE="dry-run" ;;
  --apply) MODE="apply" ;;
  --rollback) MODE="rollback" ;;
  -h|--help)
    sed -n '2,8p' "$0"
    exit 0
    ;;
  *)
    echo "ERROR: unknown argument: ${1} (use --dry-run, --apply, or --rollback)" >&2
    exit 2
    ;;
esac

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
PYTHON_BIN="${PYTHON_BIN:-$REPO_ROOT/.venv/bin/python}"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3)"
fi

UNITS=(
  org-cgo-daily.service
  org-cgo-daily.timer
  org-cgo-daily-wake.service
  org-cgo-daily-wake.timer
)

preflight() {
  echo "[preflight] mode=$MODE repo=$REPO_ROOT"
  local req
  for req in \
    "$REPO_ROOT/config/cgo-daily.yaml" \
    "$REPO_ROOT/tools/cgo_daily.py" \
    "$REPO_ROOT/tools/bl_studio_pull.py" \
    "$REPO_ROOT/tools/yt_jadetally.py" \
    "$REPO_ROOT/scripts/hub/with-org-db-env.sh" \
    "$REPO_ROOT/tools/infisical_setup.py"
  do
    if [ ! -f "$req" ]; then
      echo "ERROR: missing required file: $req" >&2
      exit 1
    fi
  done
  for u in "${UNITS[@]}"; do
    if [ ! -f "$REPO_ROOT/deploy/systemd/$u" ]; then
      echo "ERROR: missing unit file: $REPO_ROOT/deploy/systemd/$u" >&2
      exit 1
    fi
  done
  PYTHONPATH="$REPO_ROOT" "$PYTHON_BIN" -m tools.cgo_daily pull --dry-run --json >/dev/null
  echo "[preflight] OK"
}

case "$MODE" in
  dry-run)
    preflight
    echo "[dry-run] would install: ${UNITS[*]} into $SYSTEMD_DIR"
    echo "[dry-run] would enable --now: org-cgo-daily.timer org-cgo-daily-wake.timer"
    echo "[dry-run] rollback command: bash $REPO_ROOT/scripts/install-cgo-daily.sh --rollback"
    ;;

  apply)
    preflight
    mkdir -p "$SYSTEMD_DIR"
    for u in "${UNITS[@]}"; do
      install -m 0644 "$REPO_ROOT/deploy/systemd/$u" "$SYSTEMD_DIR/$u"
    done
    "$SYSTEMCTL" daemon-reload
    if command -v systemd-analyze >/dev/null 2>&1 && [ "$SYSTEMD_DIR" = "/etc/systemd/system" ]; then
      systemd-analyze verify \
        "$SYSTEMD_DIR/org-cgo-daily.service" \
        "$SYSTEMD_DIR/org-cgo-daily.timer" \
        "$SYSTEMD_DIR/org-cgo-daily-wake.service" \
        "$SYSTEMD_DIR/org-cgo-daily-wake.timer"
    fi
    "$SYSTEMCTL" enable --now org-cgo-daily.timer org-cgo-daily-wake.timer
    "$SYSTEMCTL" is-enabled org-cgo-daily.timer >/dev/null
    "$SYSTEMCTL" is-active org-cgo-daily.timer >/dev/null
    "$SYSTEMCTL" is-enabled org-cgo-daily-wake.timer >/dev/null
    "$SYSTEMCTL" is-active org-cgo-daily-wake.timer >/dev/null
    echo "[ok] installed and active: org-cgo-daily.timer (00:05 TH) + org-cgo-daily-wake.timer (00:30+ TH, after pull ends)"
    echo "[rollback] bash $REPO_ROOT/scripts/install-cgo-daily.sh --rollback"
    ;;

  rollback)
    "$SYSTEMCTL" disable --now org-cgo-daily.timer org-cgo-daily-wake.timer >/dev/null 2>&1 || true
    for u in "${UNITS[@]}"; do
      rm -f "$SYSTEMD_DIR/$u"
    done
    "$SYSTEMCTL" daemon-reload
    echo "[ok] rolled back: CGO daily timers removed (state/cgo data kept untouched)"
    ;;
esac
