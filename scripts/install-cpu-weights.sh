#!/usr/bin/env bash
# Install, check, or roll back persistent CPUWeight/Nice systemd drop-ins.
# NEVER restarts or reloads any running service, and refuses tmux-bearing units.
#
# Usage:
#   scripts/install-cpu-weights.sh --check
#   scripts/install-cpu-weights.sh --apply
#   scripts/install-cpu-weights.sh --rollback <backup-dir>
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFEST="${CPU_WEIGHTS_MANIFEST:-$REPO_ROOT/deploy/systemd/cpu-weights/manifest.tsv}"
DROPIN_SRC_ROOT="${CPU_WEIGHTS_SRC_ROOT:-$REPO_ROOT/deploy/systemd}"
SYSTEMD_ETC="${CPU_WEIGHTS_ETC_DIR:-/etc/systemd/system}"
SYSTEMCTL="${CPU_WEIGHTS_SYSTEMCTL:-systemctl}"
BACKUP_BASE="${CPU_WEIGHTS_BACKUP_BASE:-/opt/MoonieXHQ/Work}"
DROPIN_NAME="50-cpu-weight.conf"

MODE="--check"
ROLLBACK_DIR=""
if [ "$#" -ge 1 ]; then
  case "$1" in
    --check) MODE="--check" ;;
    --apply) MODE="--apply" ;;
    --rollback)
      MODE="--rollback"
      ROLLBACK_DIR="${2:-}"
      [ -n "$ROLLBACK_DIR" ] || { echo "ERROR: --rollback requires <backup-dir>" >&2; exit 2; }
      ;;
    *)
      echo "usage: $0 [--check | --apply | --rollback <backup-dir>]" >&2
      exit 2
      ;;
  esac
fi

refuse_tmux_unit() {
  case "$1" in
    org-tmux*|mooniex-tmux*|*tmux-anchor*)
      echo "REFUSED: will never touch tmux-bearing unit $1" >&2
      exit 3
      ;;
  esac
}

unit_exists() {
  "$SYSTEMCTL" cat "$1" >/dev/null 2>&1
}

read_manifest() {
  awk -F'\t' 'NF >= 4 && $1 !~ /^#/ { print $1 "\t" $2 "\t" $3 "\t" $4 }' "$MANIFEST"
}

check_all() {
  local match=0 diff=0 missing=0 absent=0
  while IFS=$'\t' read -r unit nice weight cls; do
    refuse_tmux_unit "$unit"
    local src="$DROPIN_SRC_ROOT/${unit}.d/$DROPIN_NAME"
    local dst="$SYSTEMD_ETC/${unit}.d/$DROPIN_NAME"
    if [ ! -f "$src" ]; then
      echo "ERR_SRC  $unit ($src missing)"
      diff=$((diff + 1))
      continue
    fi
    if ! unit_exists "$unit"; then
      echo "ABSENT   $unit ($cls, not installed on this host)"
      absent=$((absent + 1))
      continue
    fi
    local cur_w cur_n cur_drop cur_frag persistence
    cur_w="$("$SYSTEMCTL" show "$unit" -p CPUWeight --value 2>/dev/null || echo "?")"
    cur_n="$("$SYSTEMCTL" show "$unit" -p Nice --value 2>/dev/null || echo "?")"
    cur_drop="$("$SYSTEMCTL" show "$unit" -p DropInPaths --value 2>/dev/null || echo "")"
    cur_frag="$("$SYSTEMCTL" show "$unit" -p FragmentPath --value 2>/dev/null || echo "")"
    persistence="none"
    case "$cur_drop" in
      *"/etc/systemd/system/${unit}.d/${DROPIN_NAME}"*) persistence="persistent:repo" ;;
      *"/etc/systemd/system.control/"*) persistence="persistent:control" ;;
      *"/run/systemd/"*) persistence="runtime-only" ;;
    esac
    if [ -f "$dst" ] && cmp -s "$src" "$dst"; then
      echo "MATCH    $unit ($cls) cpu_weight=$cur_w nice=$cur_n persist=$persistence frag=$cur_frag"
      match=$((match + 1))
    elif [ -f "$dst" ]; then
      echo "DIFF     $unit ($cls) cpu_weight=$cur_w nice=$cur_n persist=$persistence"
      diff=$((diff + 1))
    else
      echo "MISSING  $unit ($cls) cpu_weight=$cur_w nice=$cur_n persist=$persistence"
      missing=$((missing + 1))
    fi
  done < <(read_manifest)
  echo "summary: match=$match diff=$diff missing=$missing absent=$absent"
}

apply_all() {
  if [ "${CPU_WEIGHTS_ALLOW_NON_ROOT:-0}" != "1" ] && [ "$(id -u)" != "0" ]; then
    echo "ERROR: --apply must run as root" >&2
    exit 1
  fi
  local ts bdir orig_dir installed_list
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  bdir="$BACKUP_BASE/cpu-weights-backup-$ts"
  orig_dir="$bdir/orig"
  installed_list="$bdir/installed.list"
  install -d -m 0700 "$bdir" "$orig_dir"
  : > "$installed_list"
  chmod 0600 "$installed_list"

  local wrote=0 skipped=0
  while IFS=$'\t' read -r unit nice weight cls; do
    refuse_tmux_unit "$unit"
    local src="$DROPIN_SRC_ROOT/${unit}.d/$DROPIN_NAME"
    local dst_dir="$SYSTEMD_ETC/${unit}.d"
    local dst="$dst_dir/$DROPIN_NAME"
    if [ ! -f "$src" ]; then
      echo "ERROR: missing source drop-in $src" >&2
      exit 1
    fi
    if ! unit_exists "$unit"; then
      echo "SKIP     $unit (not installed on this host)"
      skipped=$((skipped + 1))
      continue
    fi
    if [ -f "$dst" ]; then
      install -d -m 0700 "$orig_dir/${unit}.d"
      cp -p "$dst" "$orig_dir/${unit}.d/$DROPIN_NAME"
      echo "RESTORE:$unit" >> "$installed_list"
    else
      echo "REMOVE:$unit" >> "$installed_list"
    fi
    install -d -m 0755 "$dst_dir"
    install -m 0644 "$src" "$dst"
    echo "WROTE    $dst ($cls)"
    wrote=$((wrote + 1))
  done < <(read_manifest)

  "$SYSTEMCTL" daemon-reload
  echo "applied: wrote=$wrote skipped=$skipped backup=$bdir (zero services restarted)"
  check_all
}

rollback_all() {
  if [ "${CPU_WEIGHTS_ALLOW_NON_ROOT:-0}" != "1" ] && [ "$(id -u)" != "0" ]; then
    echo "ERROR: --rollback must run as root" >&2
    exit 1
  fi
  local list_file="$ROLLBACK_DIR/installed.list"
  [ -f "$list_file" ] || { echo "ERROR: missing $list_file" >&2; exit 2; }
  local removed=0 restored=0
  while IFS=':' read -r action unit; do
    [ -n "${unit:-}" ] || continue
    refuse_tmux_unit "$unit"
    case "$unit" in
      */*|*..*|*\\*) echo "REFUSED: invalid unit name $unit" >&2; exit 3 ;;
    esac
    local dst="$SYSTEMD_ETC/${unit}.d/$DROPIN_NAME"
    local bak="$ROLLBACK_DIR/orig/${unit}.d/$DROPIN_NAME"
    if [ "$action" = "RESTORE" ] && [ -f "$bak" ]; then
      install -m 0644 "$bak" "$dst"
      echo "RESTORED $dst"
      restored=$((restored + 1))
    elif [ "$action" = "REMOVE" ] && [ -f "$dst" ]; then
      rm -f "$dst"
      rmdir "$SYSTEMD_ETC/${unit}.d" 2>/dev/null || true
      echo "REMOVED  $dst"
      removed=$((removed + 1))
    fi
  done < "$list_file"
  "$SYSTEMCTL" daemon-reload
  echo "rollback done: restored=$restored removed=$removed (zero services restarted)"
}

case "$MODE" in
  --check) check_all ;;
  --apply) apply_all ;;
  --rollback) rollback_all ;;
esac
