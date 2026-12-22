#!/usr/bin/env bash
# Paseo on the Mac: a launchd agent for the GUI user. No sudo.
# Usage: bash scripts/paseo/mac.sh plan|install|start|stop|status|uninstall
#        bash scripts/paseo/mac.sh make-password contabo|winbox [--rotate-password]
# shellcheck disable=SC2034  # variables are read by common.sh
# shellcheck source=scripts/paseo/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

HOST=mac
BASE="${PASEO_KIT_BASE:-$HOME/.local/share/mooniex-paseo}"
DEFAULT_SINK=keychain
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
"$NODE" "$BASE/kit.mjs" check-config "$BASE/home/config.json" || exit 1
exec "$NODE" "$BASE/app/node_modules/@getpaseo/cli/bin/paseo" daemon run --home "$BASE/home"
EOF
  chmod 700 "$BASE/run.sh"
  cat >"$BASE/$LABEL.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$(xml "$BASE/run.sh")</string></array>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$(xml "$(agent_path)")</string></dict>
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
  if [ -f "$BASE/keychain-entry" ]; then
    say "password: security find-generic-password -a mooniex-paseo -s mooniex-paseo -w | tr -d '\\n' | pbcopy"
  fi
}

host_after_remove() { :; }

# A password for another machine: kept in this Keychain, only its hash leaves this Mac.
make_password() {
  local host="${1:-}" replace="" name hash
  case "$host" in contabo | winbox) ;; *) die "usage: $0 make-password contabo|winbox [--rotate-password]" ;; esac
  case "${2:-}" in
    "") ;;
    --rotate-password) replace=--replace ;;
    *) die "unknown option $2" ;;
  esac
  [ -f "$BASE/manifest.json" ] && [ -f "$BASE/app/.installed" ] || die "install the Mac kit first: bash $0 install"
  name="mooniex-paseo-$host"
  hash="$("$NODE" "$KIT_DIR/kit.mjs" make-password "$BASE/app" "$name" $replace)" || exit 1
  : >"$BASE/keychain-entry-$host"
  kit manifest-add "$BASE/manifest.json" "$BASE/keychain-entry-$host"
  say "password hash for $host (safe to put in a Run card):"
  say "  $hash"
  say "on $host: install --password-hash '$hash'"
  say "copy the password for the phone:"
  say "  security find-generic-password -a $name -s $name -w | tr -d '\\n' | pbcopy"
}

if [ "${1:-}" = make-password ]; then
  shift
  make_password "$@"
else
  paseo_main "$@"
fi
