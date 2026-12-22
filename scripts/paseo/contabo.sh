#!/usr/bin/env bash
# Paseo on the Contabo VPS: own Node 22 folder, own systemd unit with a RAM limit. Runs as root.
# Never touches /usr/bin/node, Console, org-lunar-* or any other service, and never starts tmux.
# Usage: bash scripts/paseo/contabo.sh plan|install|start|stop|status|uninstall
# shellcheck disable=SC2034  # variables are read by common.sh
# shellcheck source=scripts/paseo/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

HOST=contabo
BASE="${PASEO_KIT_BASE:-/opt/mooniex-paseo}"
DEFAULT_SINK="hash"
UNIT_NAME=mooniex-paseo.service
UNIT="${PASEO_KIT_SYSTEMD_DIR:-/etc/systemd/system}/$UNIT_NAME"
MEMINFO="${PASEO_KIT_MEMINFO:-/proc/meminfo}"
SERVICE_FILES=("$UNIT" "$BASE/node22" "$BASE/dl")
NODE_VERSION="$(conf NODE_VERSION)"
NODE="$BASE/node22/bin/node"
NPM="$BASE/node22/bin/npm"

# 7.9 GB box with about 4.2 GB available and 2.3 of 4 GB swap in use: Paseo and every agent it
# opens share at most 2.5 GB RAM and 256 MB swap. OOMScoreAdjust 500 makes the kernel pick these
# processes before Console and tmux (default 0).
MEMORY_HIGH=2048M
MEMORY_MAX=2560M
SWAP_MAX=256M

node_tarball() { printf 'node-v%s-linux-x64.tar.xz' "$NODE_VERSION"; }

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1"; else shasum -a 256 "$1"; fi | awk '{print $1}'
}

ram_used_pct() {
  awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{if(t) printf "%d", (t-a)*100/t; else print 100}' "$MEMINFO"
}

host_preflight() {
  local used
  [ "$(uname -s)" = Linux ] || problem "this script is for Linux"
  [ "$(uname -m)" = x86_64 ] || problem "the pinned Node download is x86_64 only"
  [ "$(id -u)" = 0 ] || problem "run as root (from the CEO's Run card)"
  check_disk "$BASE" "$(conf MIN_FREE_GB)" "$MAX_USED_PCT"
  used="$(ram_used_pct)"
  [ "$used" -lt "$MAX_USED_PCT" ] || problem "ram: ${used}% used, the limit is below ${MAX_USED_PCT}%"
  version_ge "$NODE_VERSION" "$NODE_MIN" || problem "node: pinned $NODE_VERSION is older than $NODE_MIN"
}

host_plan_changes() {
  say "  download https://nodejs.org/dist/v$NODE_VERSION/$(node_tarball), verify SHA256, unpack to $BASE/node22"
  say "  leave /usr/bin/node and PATH as they are"
  say "  write $UNIT (MemoryMax=$MEMORY_MAX MemorySwapMax=$SWAP_MAX OOMScoreAdjust=500), then systemctl daemon-reload"
}

host_prepare_node() {
  if [ "$("$NODE" -v 2>/dev/null)" = "v$NODE_VERSION" ]; then return 0; fi
  local tar want got
  mkdir -p "$BASE/dl"
  tar="$BASE/dl/$(node_tarball)"
  curl -fsSL --proto '=https' -o "$tar" "https://nodejs.org/dist/v$NODE_VERSION/$(node_tarball)"
  want="$(conf NODE_SHA256_LINUX_X64)"
  got="$(sha256_of "$tar")"
  if [ "$got" != "$want" ]; then
    rm -f "$tar"
    die "Node download SHA256 mismatch (got $got, pinned $want)"
  fi
  rm -rf "$BASE/node22"
  mkdir -p "$BASE/node22"
  tar -xJf "$tar" -C "$BASE/node22" --strip-components=1
  rm -f "$tar"
}

# Agents inherit the daemon's environment, so PATH here is what their shells see.
# node22 must never be on it: `node` has to stay /usr/bin/node (v20) for them.
service_path() {
  local out=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin bin dir
  for bin in claude codex agy; do
    dir="$(command -v "$bin" 2>/dev/null)" || continue
    dir="$(dirname "$dir")"
    case ":$out:" in *":$dir:"*) ;; *) out="$out:$dir" ;; esac
  done
  case ":$out:" in *":$BASE/node22/"*) die "node22 would be on the agents' PATH" ;; esac
  printf '%s' "$out"
}

host_write_service() {
  local path
  path="$(service_path)"
  cat >"$UNIT" <<EOF
[Unit]
Description=Paseo daemon (scripts/paseo/contabo.sh)
After=network-online.target tailscaled.service
Wants=network-online.target
# No start limit: after a reboot tmux may come up well after this unit, which then keeps retrying.
StartLimitIntervalSec=0

[Service]
Type=simple
User=root
WorkingDirectory=/root
Environment=HOME=/root
Environment=PATH=$path
UnsetEnvironment=ANTHROPIC_API_KEY OPENAI_API_KEY GEMINI_API_KEY GOOGLE_API_KEY OPENROUTER_API_KEY ORG_DB_URL PASEO_PASSWORD PASEO_LISTEN
# Refuses to start unless the shared tmux server is already up, so no agent in this unit
# can be the one that creates it. list-sessions never starts a server.
ExecStartPre=/usr/bin/tmux list-sessions
ExecStartPre=$NODE $BASE/kit.mjs check-config $BASE/home/config.json
ExecStart=$NODE $BASE/app/node_modules/@getpaseo/cli/bin/paseo daemon run --home $BASE/home
Restart=on-failure
RestartSec=60
TimeoutStopSec=30
KillMode=control-group
MemoryHigh=$MEMORY_HIGH
MemoryMax=$MEMORY_MAX
MemorySwapMax=$SWAP_MAX
OOMPolicy=continue
OOMScoreAdjust=500
CPUWeight=50
TasksMax=512

[Install]
WantedBy=multi-user.target
EOF
  chmod 644 "$UNIT"
  systemctl daemon-reload
}

host_running() { systemctl is-active --quiet "$UNIT_NAME"; }

host_start() {
  tmux list-sessions >/dev/null 2>&1 || die "the shared tmux server is not running; not starting Paseo"
  systemctl enable --now "$UNIT_NAME"
}

host_stop() {
  [ -f "$UNIT" ] || return 0
  systemctl disable --now "$UNIT_NAME"
}

host_port_busy() { [ -n "$(ss -ltnH "sport = :$PORT" 2>/dev/null)" ]; }

host_status() {
  systemctl show "$UNIT_NAME" -p MemoryCurrent -p MemoryMax -p TasksCurrent 2>/dev/null || true
  say "log: journalctl -u $UNIT_NAME, $BASE/home/daemon.log"
}

host_after_remove() { systemctl daemon-reload; }

paseo_main "$@"
