#!/usr/bin/env bash
# Paseo on the Contabo VPS: own Node 22 folder, own systemd unit with a RAM limit. Runs as root.
# Never touches /usr/bin/node, Console, org-lunar-* or any other service, and never starts tmux.
# Firewall: only its own nft table. Never ufw, fail2ban's f2b-table or Tailscale's ts-input.
# Usage: bash scripts/paseo/contabo.sh plan|install|start|stop|status|uninstall
#        bash scripts/paseo/contabo.sh make-passwords [mac] [contabo] [winbox] [--rotate] [--phone-ip <address>]...
# shellcheck disable=SC2034  # variables are read by common.sh
# shellcheck source=scripts/paseo/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/common.sh"

HOST=contabo
BASE="${PASEO_KIT_BASE:-/opt/mooniex-paseo}"
UNIT_NAME=mooniex-paseo.service
UNIT="${PASEO_KIT_SYSTEMD_DIR:-/etc/systemd/system}/$UNIT_NAME"
WAKE_NAME=mooniex-paseo-wake.service
ANCHOR_NAME=mooniex-tmux-anchor.service
ANCHOR_UNIT="${UNIT%/*}/$ANCHOR_NAME"
ORG_CODE=/opt/MoonieXHQ/Agents/Core # not REPO_DIR: the kit may run from a temporary copy
WAKE_UNIT="${UNIT%/*}/$WAKE_NAME"
PATH_DROPIN="$UNIT.d/path.conf" # added by hand on 2026-12-24; the unit now sets the same PATH
MEMINFO="${PASEO_KIT_MEMINFO:-/proc/meminfo}"
NFT_FILE="$BASE/port-lock.nft" # the only copy of the phone address
NFT_TABLE=mooniex_paseo
NFT="$(command -v nft || echo /usr/sbin/nft)"
SERVICE_FILES=("$UNIT" "$WAKE_UNIT" "$ANCHOR_UNIT" "$NFT_FILE" "$BASE/node22" "$BASE/dl")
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
  command -v nft >/dev/null 2>&1 || problem "nft: not found, port $PORT cannot be limited to the phone"
}

# One to three phones. Each must be a tailnet address (CGNAT 100.64/10) that is not one of the
# org's machines. Messages give its position, never the address.
MAX_PHONES=3
host_check_options() {
  local octet='(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])' hosts="$REPO_DIR/config/hosts.yaml"
  local re="^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.$octet\.$octet\$"
  local phone n=0 seen=" "
  if [ "${#PHONES[@]}" -eq 0 ]; then
    problem "phone: --phone-ip <the CEO's phone Tailscale address> is required"
    return 0
  fi
  [ "${#PHONES[@]}" -le "$MAX_PHONES" ] || problem "phone: at most $MAX_PHONES --phone-ip addresses"
  for phone in "${PHONES[@]}"; do
    n=$((n + 1))
    if ! [[ "$phone" =~ $re ]]; then
      problem "phone: --phone-ip number $n is not a Tailscale IPv4 address"
      continue
    fi
    case "$seen" in *" $phone "*) problem "phone: --phone-ip number $n is given twice" ;; esac
    seen="$seen$phone "
    if [ ! -f "$hosts" ]; then
      problem "phone: config/hosts.yaml is missing, cannot check --phone-ip"
    elif grep -Eq "(^|[^0-9.])${phone//./\\.}([^0-9.]|$)" "$hosts"; then
      problem "phone: --phone-ip number $n is a machine in config/hosts.yaml, not a phone"
    fi
  done
}

host_plan_changes() {
  say "  download https://nodejs.org/dist/v$NODE_VERSION/$(node_tarball), verify SHA256, unpack to $BASE/node22"
  say "  leave /usr/bin/node and PATH as they are"
  say "  write $NFT_FILE (root, 0600): nft table inet $NFT_TABLE, port $PORT open to lo and the phones only"
  say "  write $ANCHOR_UNIT: shared org tmux anchor session outside Paseo cgroup"
  say "  write $WAKE_UNIT: after each start, tells the org sessions they were cut"
  say "  write $UNIT (MemoryMax=$MEMORY_MAX MemorySwapMax=$SWAP_MAX OOMScoreAdjust=500), then systemctl daemon-reload"
  say "  verify sha256 and patch idle-runtime-cleanup/index.js via apply-idle-patch.mjs (#186 Part A)"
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
  tar --no-same-owner -xJf "$tar" -C "$BASE/node22" --strip-components=1
  rm -f "$tar"
}

# Agents inherit the daemon's environment, so PATH here is what their shells see.
# node22 must never be on it: `node` has to stay /usr/bin/node (v20) for them.
service_path() {
  # /root/.local/bin holds agy. An install from a Run card does not have it on its own PATH.
  local out=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/root/.local/bin bin dir
  for bin in claude codex agy; do
    dir="$(command -v "$bin" 2>/dev/null)" || continue
    dir="$(dirname "$dir")"
    case ":$out:" in *":$dir:"*) ;; *) out="$out:$dir" ;; esac
  done
  case ":$out:" in *":$BASE/node22/"*) die "node22 would be on the agents' PATH" ;; esac
  printf '%s' "$out"
}

# Loaded by the unit before the daemon. One file, one transaction, safe to load again.
# Priority -10 runs before ufw, so the drop is final; an accept here still passes the later chains.
write_port_lock() {
  local phone
  {
    cat <<EOF
add table inet $NFT_TABLE
flush table inet $NFT_TABLE
add chain inet $NFT_TABLE input { type filter hook input priority -10; policy accept; }
add rule inet $NFT_TABLE input iifname "lo" tcp dport $PORT accept
EOF
    for phone in "${PHONES[@]}"; do
      printf 'add rule inet %s input ip saddr %s tcp dport %s accept\n' "$NFT_TABLE" "$phone" "$PORT"
    done
    printf 'add rule inet %s input tcp dport %s drop\n' "$NFT_TABLE" "$PORT"
  } >"$NFT_FILE"
  chmod 600 "$NFT_FILE"
}

lock_loaded() { nft list table inet "$NFT_TABLE" >/dev/null 2>&1; }

host_write_service() {
  local path
  path="$(service_path)"
  write_port_lock
  cat >"$ANCHOR_UNIT" <<EOF
[Unit]
Description=Shared org tmux anchor session outside Paseo cgroup (scripts/paseo/contabo.sh)
After=local-fs.target

[Service]
Type=oneshot
RemainAfterExit=yes
User=root
Environment=HOME=/root
UnsetEnvironment=DBUS_SESSION_BUS_ADDRESS XDG_RUNTIME_DIR
ExecStart=/bin/sh -c '/usr/bin/tmux has-session -t org-anchor 2>/dev/null || /usr/bin/tmux new-session -d -s org-anchor'
OOMPolicy=continue

[Install]
WantedBy=multi-user.target
EOF
  cat >"$UNIT" <<EOF
[Unit]
Description=Paseo daemon (scripts/paseo/contabo.sh)
After=network-online.target tailscaled.service $ANCHOR_NAME
Wants=network-online.target $ANCHOR_NAME
# No start limit: after a reboot tmux may come up well after this unit, which then keeps retrying.
StartLimitIntervalSec=0

[Service]
Type=simple
User=root
WorkingDirectory=/root
Environment=HOME=/root
Environment=ORG_PASEO_HOME=$BASE/home
Environment=PATH=$path
Environment=GIT_TERMINAL_PROMPT=0
Environment=GIT_ASKPASS=/bin/false
Environment=GIT_HTTP_LOW_SPEED_LIMIT=1000
Environment=GIT_HTTP_LOW_SPEED_TIME=15
Environment="GIT_SSH_COMMAND=/usr/bin/ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=10 -o ServerAliveCountMax=2"
UnsetEnvironment=ANTHROPIC_API_KEY OPENAI_API_KEY GEMINI_API_KEY GOOGLE_API_KEY OPENROUTER_API_KEY ORG_DB_URL PASEO_PASSWORD PASEO_LISTEN
# Refuses to start unless the shared tmux server is already up, so no agent in this unit
# can be the one that creates it. list-sessions never starts a server.
# Port lock first: if it does not load, Paseo does not start.
ExecStartPre=$NFT -f $NFT_FILE
ExecStartPre=/usr/bin/tmux list-sessions
# Before the daemon can open a chat: end what the last run left outside this unit.
ExecStartPre=/usr/bin/bash $ORG_CODE/scripts/paseo/stop-leftovers.sh
ExecStartPre=$NODE $BASE/kit.mjs check-config $BASE/home/config.json
ExecStartPre=$NODE $BASE/kit.mjs wait-address $BASE/home/config.json 60
ExecStart=$NODE $BASE/app/node_modules/@getpaseo/cli/bin/paseo daemon run --home $BASE/home
# Each start of the daemon cut every chat, so the org sessions are told. It never holds the start back.
ExecStartPost=-/usr/bin/systemctl start --no-block $WAKE_NAME
Restart=on-failure
RestartSec=60
TimeoutStartSec=10min
TimeoutStopSec=30
KillMode=control-group
MemoryHigh=$MEMORY_HIGH
MemoryMax=$MEMORY_MAX
MemorySwapMax=$SWAP_MAX
OOMPolicy=continue
OOMScoreAdjust=500
CPUWeight=300
TasksMax=512

[Install]
WantedBy=multi-user.target
EOF
  cat >"$WAKE_UNIT" <<EOF
[Unit]
Description=Tell the org sessions in Paseo that it was restarted (tools/paseo_ph.py)
After=$UNIT_NAME

[Service]
Type=oneshot
User=root
WorkingDirectory=$ORG_CODE
Environment=HOME=/root
Environment=PATH=$path
Environment=ORG_PASEO_HOME=$BASE/home
ExecStart=$ORG_CODE/.venv/bin/python -m tools.paseo_ph restarted
TimeoutStartSec=30min
EOF
  chmod 644 "$UNIT" "$WAKE_UNIT" "$ANCHOR_UNIT"
  remove_path_dropin # it would hide this unit's PATH
  systemctl daemon-reload
}

host_running() { systemctl is-active --quiet "$UNIT_NAME"; }

host_start() {
  systemctl enable --now "$ANCHOR_NAME"
  tmux list-sessions >/dev/null 2>&1 || die "the shared tmux server is not running; not starting Paseo"
  systemctl enable --now "$UNIT_NAME"
}

# The port stays locked until the daemon is down.
host_stop() {
  if [ -f "$UNIT" ]; then systemctl disable --now "$UNIT_NAME" || return 1; fi
  if command -v nft >/dev/null 2>&1 && lock_loaded; then nft delete table inet "$NFT_TABLE"; fi
}

host_started_note() {
  say "CHECK the port lock now:"
  say "  from the Mac: nc -vz -G 5 $(tailscale_ip) $PORT   must TIME OUT"
  say "  from each phone: the Paseo app must connect"
}

host_port_busy() { [ -n "$(ss -ltnH "sport = :$PORT" 2>/dev/null)" ]; }

host_status() {
  systemctl show "$UNIT_NAME" -p MemoryCurrent -p MemoryMax -p TasksCurrent 2>/dev/null || true
  if lock_loaded; then say "port lock: loaded"; else say "port lock: NOT loaded"; fi
  say "log: journalctl -u $UNIT_NAME, $BASE/home/daemon.log"
}

remove_path_dropin() {
  rm -f "$PATH_DROPIN"
  rmdir "${PATH_DROPIN%/*}" 2>/dev/null || true # another drop-in keeps the folder
}

host_after_remove() { remove_path_dropin; systemctl daemon-reload; }

# ---- daemon passwords: made here, kept in Infisical, only their hashes are printed ----

INFISICAL_PROJECT=Agents-Core
INFISICAL_ENV=prod
INFISICAL_FOLDER=paseo

infisical() { python3 "$REPO_DIR/tools/infisical_setup.py" "$@"; }

make_passwords() {
  local rotate=0 hosts=() host name out hash expires
  PHONES=()
  HASH=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      mac | contabo | winbox) hosts+=("$1") ;;
      --rotate) rotate=1 ;;
      --phone-ip) PHONES+=("${2:?--phone-ip needs an address}"); shift ;;
      *) die "usage: $0 make-passwords [mac] [contabo] [winbox] [--rotate] [--phone-ip <address>]..." ;;
    esac
    shift
  done
  [ "${#hosts[@]}" -gt 0 ] || hosts=(mac contabo winbox)
  PROBLEMS=()
  host_preflight
  check_tailscale
  check_base
  # Checked before anything is made, so a bad address does not cost a second rotation.
  if [ "${#PHONES[@]}" -gt 0 ]; then host_check_options; fi
  [ -f "$REPO_DIR/tools/infisical_setup.py" ] || problem "password store: tools/infisical_setup.py is missing"
  refuse_if_problems

  infisical mkdir "$INFISICAL_PROJECT" "$INFISICAL_ENV" "$INFISICAL_FOLDER" >&2 ||
    die "cannot write /$INFISICAL_FOLDER in Infisical (is the keyfetch-writer credential still valid?); no password made"
  for host in "${hosts[@]}"; do
    name="PASEO_$(printf '%s' "$host" | tr '[:lower:]' '[:upper:]')_PASSWORD"
    # stdout (the last 4 characters) is thrown away; only the error text is kept
    if out="$(infisical last4 "$INFISICAL_PROJECT" "$INFISICAL_ENV" "$name" --path "/$INFISICAL_FOLDER" 2>&1 >/dev/null)"; then
      [ "$rotate" = 1 ] || die "$name is already in Infisical; add --rotate to replace it. No password made"
    else
      case "$out" in
        *"has no secret $name"*) ;;
        *) die "cannot check $name: $out. No password made" ;;
      esac
    fi
  done

  # An if, not ||: set -e must stay on inside prepare_app.
  if [ ! -x "$NODE" ] || [ ! -f "$BASE/app/.installed" ]; then prepare_app >&2; fi
  expires="$(python3 -c 'import datetime as d; print(d.date.today()+d.timedelta(days=365))')"
  for host in "${hosts[@]}"; do
    name="PASEO_$(printf '%s' "$host" | tr '[:lower:]' '[:upper:]')_PASSWORD"
    hash="$("$NODE" "$KIT_DIR/kit.mjs" make-password "$BASE/app" -- \
      python3 "$REPO_DIR/tools/infisical_setup.py" put "$INFISICAL_PROJECT" "$INFISICAL_ENV" "$name" \
      --stdin --path "/$INFISICAL_FOLDER" --comment "Paseo daemon login on $host" \
      --meta provider_name=self --meta console_url=n/a --meta scope=paseo-daemon-login \
      --meta "expires=$expires" --meta owner=cto)" || die "$name was not stored; no hash for $host"
    say "$host hash: $hash"
  done
}

if [ "${1:-}" = make-passwords ]; then
  shift
  make_passwords "$@"
else
  paseo_main "$@"
fi
