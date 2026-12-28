#!/usr/bin/env bash
# Install, verify, or roll back the permanent G2 queue oneshot systemd timer.
#
# Usage (CTO Run card):
#   bash scripts/install-g2-queue.sh --dry-run    # default: read-only preflight
#   bash scripts/install-g2-queue.sh --apply      # preflight -> install units -> enable timer -> verify
#   bash scripts/install-g2-queue.sh --rollback   # disable & remove units (keeps queue data untouched)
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

UNITS=(
  org-g2-queue.service
  org-g2-queue.timer
)

preflight() {
  echo "[preflight] mode=$MODE repo=$REPO_ROOT"
  local req
  for req in \
    "$REPO_ROOT/tools/g2_queue.py" \
    "$REPO_ROOT/tools/g2_transcribe.py" \
    "$REPO_ROOT/config/video-transcripts.yaml" \
    "$REPO_ROOT/scripts/hub/with-org-db-env.sh"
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
  echo "[preflight] OK"
}

case "$MODE" in
  dry-run)
    preflight
    echo "[dry-run] would install: ${UNITS[*]} into $SYSTEMD_DIR"
    echo "[dry-run] would enable --now: org-g2-queue.timer"
    echo "[dry-run] rollback command: bash $REPO_ROOT/scripts/install-g2-queue.sh --rollback"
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
        "$SYSTEMD_DIR/org-g2-queue.service" \
        "$SYSTEMD_DIR/org-g2-queue.timer"
    fi
    "$SYSTEMCTL" enable --now org-g2-queue.timer
    "$SYSTEMCTL" is-enabled org-g2-queue.timer >/dev/null
    "$SYSTEMCTL" is-active org-g2-queue.timer >/dev/null
    echo "[ok] installed and active: org-g2-queue.timer (every 2 min, oneshot)"
    echo "[rollback] bash $REPO_ROOT/scripts/install-g2-queue.sh --rollback"
    ;;

  rollback)
    "$SYSTEMCTL" disable --now org-g2-queue.timer >/dev/null 2>&1 || true
    for u in "${UNITS[@]}"; do
      rm -f "$SYSTEMD_DIR/$u"
    done
    "$SYSTEMCTL" daemon-reload
    echo "[ok] rolled back: org-g2-queue timer removed (queue data kept untouched)"
    ;;
esac
