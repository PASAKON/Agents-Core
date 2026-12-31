#!/usr/bin/env bash
# Paseo on the Mac: a launchd agent for the GUI user. No sudo.
# Usage: bash scripts/paseo/mac.sh plan|install|start|stop|status|uninstall
# shellcheck disable=SC2034  # variables are read by common.sh
# shellcheck source=scripts/paseo/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

HOST=mac
BASE="${PASEO_KIT_BASE:-$HOME/.local/share/mooniex-paseo}"
LABEL=com.mooniex.paseo
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SERVICE_FILES=("$BASE/$LABEL.plist" "$BASE/run.sh" "$PLIST")
NODE="$(command -v node || echo node)"
NPM="$(command -v npm || echo npm)"
DOMAIN="gui/$(id -u)"
PORT_HINT="If it is the test install: bash \$HOME/paseo-test/pause.sh (the phone is offline until this kit's 'start')."

host_preflight() {
  [ "$(uname -s)" = Darwin ] || problem "this script is for macOS"
  [ "$(id -u)" != 0 ] || problem "run as the Mac user, without sudo"
  check_disk "$HOME" "$(conf MAC_MIN_FREE_GB)"
  local bytes
  bytes="$(sysctl -n hw.memsize 2>/dev/null || echo 0)"
  [ $((bytes / 1073741824)) -ge "$(conf MAC_MIN_RAM_GB)" ] ||
    problem "ram: less than $(conf MAC_MIN_RAM_GB) GB in this machine"
  check_node_version "$NODE" "node on PATH"
}

host_plan_changes() {
  say "  use $NODE ($("$NODE" -v 2>/dev/null || echo missing)); no Node download"
  say "  write $BASE/run.sh and $BASE/$LABEL.plist"
  say "  verify sha256 and patch idle-runtime-cleanup/index.js via apply-idle-patch.mjs (#186 Part A)"
  say "  (start copies the plist to $PLIST and loads it; stop unloads and removes it)"
}

host_prepare_node() { :; }

# Folders of the agent CLIs, so the daemon finds the same claude / codex / agy as a terminal.
agent_path() {
  local out="" bin dir
  for bin in node claude codex agy git tailscale; do
    dir="$(dirname "$(command -v "$bin" 2>/dev/null || echo /usr/bin/true)")"
    case ":$out:" in *":$dir:"*) ;; *) out="${out:+$out:}$dir" ;; esac
  done
  printf '%s' "$out:/usr/bin:/bin:/usr/sbin:/sbin"
}

xml() { printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }

host_write_service() {
  cat >"$BASE/run.sh" <<EOF
#!/bin/bash
# Written by scripts/paseo/mac.sh. Refuses to start without relay off, Tailscale bind and a password.
unset ANTHROPIC_API_KEY OPENAI_API_KEY GEMINI_API_KEY GOOGLE_API_KEY OPENROUTER_API_KEY ORG_DB_URL PASEO_PASSWORD PASEO_LISTEN
export ORG_PASEO_HOME="$BASE/home"
"$NODE" "$BASE/kit.mjs" check-config "$BASE/home/config.json" || exit 1
# At login Tailscale may not be up yet. A failed exit makes launchd try again (KeepAlive).
"$NODE" "$BASE/kit.mjs" wait-address "$BASE/home/config.json" 300 || exit 1
exec "$NODE" "$BASE/app/node_modules/@getpaseo/cli/bin/paseo" daemon run --home "$BASE/home"
EOF
  chmod 700 "$BASE/run.sh"
  cat >"$BASE/$LABEL.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$(xml "$BASE/run.sh")</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$(xml "$(agent_path)")</string><key>ORG_PASEO_HOME</key><string>$(xml "$BASE/home")</string></dict>
  <key>WorkingDirectory</key><string>$(xml "$HOME")</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$(xml "$BASE/home/launchd.log")</string>
  <key>StandardErrorPath</key><string>$(xml "$BASE/home/launchd.log")</string>
</dict></plist>
EOF
}

host_running() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

host_start() {
  mkdir -p "$(dirname "$PLIST")"
  cp "$BASE/$LABEL.plist" "$PLIST"
  launchctl bootstrap "$DOMAIN" "$PLIST"
}

host_stop() {
  if host_running; then launchctl bootout "$DOMAIN/$LABEL" || return 1; fi
  rm -f "$PLIST"
}

host_port_busy() { lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; }

host_status() {
  say "log: $BASE/home/daemon.log"
}

host_after_remove() { :; }

paseo_main "$@"
