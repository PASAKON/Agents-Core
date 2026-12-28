#!/usr/bin/env bash
# Installer for #113 Mac Lid-Closed AC-Only Watcher + Apple Silicon Thermal Guard.
# Modes: --check (default) | --apply | --rollback | --dry-run-plist
set -euo pipefail

LABEL="com.mooniex.mac-clamshell-guard"
PLIST="/Library/LaunchDaemons/${LABEL}.plist"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
GUARD_PY="${REPO_ROOT}/tools/mac_clamshell_guard.py"
CONFIG_YAML="${REPO_ROOT}/config/mac-clamshell-guard.yaml"
LOG_PATH="/var/log/org-mac-clamshell.log"
MODE="${1:---check}"

render_plist() {
  cat <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-c</string>
    <string>/usr/bin/pmset -a disablesleep 0; exec /usr/bin/python3 "${GUARD_PY}" run --config "${CONFIG_YAML}"</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ExitTimeOut</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>${LOG_PATH}</string>
  <key>StandardErrorPath</key>
  <string>${LOG_PATH}</string>
</dict>
</plist>
PLIST_EOF
}

if [[ "${MODE}" == "--dry-run-plist" ]]; then
  render_plist
  exit 0
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "Refused: ${MODE} requires macOS (Darwin). Use --dry-run-plist on Linux." >&2
  exit 2
fi

case "${MODE}" in
  --check)
    echo "=== Mac Chip ==="
    sysctl -n machdep.cpu.brand_string 2>/dev/null || uname -m
    echo "=== Current pmset -g ==="
    pmset -g | grep -E "SleepDisabled|sleep|disablesleep" || pmset -g
    echo "=== Battery / AC ==="
    pmset -g ps
    echo "=== Clamshell State ==="
    ioreg -r -k AppleClamshellState -d 4 | grep -i AppleClamshellState || echo "unknown"
    echo "=== Thermal Pressure ==="
    if command -v /usr/bin/powermetrics >/dev/null 2>&1 && [[ "${EUID}" -eq 0 ]]; then
      /usr/bin/powermetrics --samplers thermal -n 1 -i 100 | grep -i "pressure level" || true
    else
      pmset -g therm || true
    fi
    echo "=== Simulation (0 real pmset calls) ==="
    /usr/bin/python3 "${GUARD_PY}" --config "${CONFIG_YAML}" simulate
    ;;
  --apply)
    if [[ "${EUID}" -ne 0 ]]; then
      echo "Refused: --apply requires root (LaunchDaemon + pmset + powermetrics)." >&2
      exit 1
    fi
    render_plist > "${PLIST}"
    chmod 644 "${PLIST}"
    chown root:wheel "${PLIST}"
    launchctl bootout system "${PLIST}" 2>/dev/null || true
    if ! launchctl bootstrap system "${PLIST}" 2>/dev/null; then
      launchctl load -w "${PLIST}"
    fi
    echo "Installed and started ${LABEL} (${PLIST})."
    pmset -g | grep -i SleepDisabled || true
    ;;
  --rollback)
    if [[ "${EUID}" -ne 0 ]]; then
      echo "Refused: --rollback requires root." >&2
      exit 1
    fi
    launchctl bootout system "${PLIST}" 2>/dev/null || launchctl unload -w "${PLIST}" 2>/dev/null || true
    rm -f "${PLIST}"
    /usr/bin/pmset -a disablesleep 0
    echo "Rolled back ${LABEL} and forced disablesleep 0."
    pmset -g | grep -i SleepDisabled || true
    ;;
  *)
    echo "Usage: $0 [--check|--apply|--rollback|--dry-run-plist]" >&2
    exit 2
    ;;
esac
