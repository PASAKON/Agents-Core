# shellcheck shell=bash
# Sourced by mac.sh and contabo.sh (bash 3.2 compatible). Each host script defines:
#   HOST BASE SERVICE_FILES[] NODE NPM
#   host_preflight host_plan_changes host_prepare_node host_write_service
#   host_start host_stop host_running host_status host_port_busy host_after_remove
# and may override host_check_options and host_started_note.
set -euo pipefail
umask 077

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$KIT_DIR/../.." && pwd)"

conf() { sed -n "s/^$1=//p" "$KIT_DIR/versions.conf" | head -n 1; }
PASEO_VERSION="$(conf PASEO_VERSION)"
PORT="$(conf PASEO_PORT)"
NODE_MIN="$(conf NODE_MIN)"
# shellcheck disable=SC2034  # used by contabo.sh
MAX_USED_PCT="$(conf MAX_USED_PCT)"

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

host_check_options() { :; }
host_started_note() { :; }

PROBLEMS=()
problem() { PROBLEMS+=("$1"); }

version_ge() { # have want
  awk -v a="${1#v}" -v b="$2" 'BEGIN{split(a,x,".");split(b,y,".");
    for(i=1;i<=3;i++){ if(x[i]+0>y[i]+0) exit 0; if(x[i]+0<y[i]+0) exit 1 } exit 0 }'
}

# check_disk <dir> <min free GB> [refuse at used %]
check_disk() {
  local dir="$1" min="$2" max="${3:-}" row used free
  while [ ! -d "$dir" ]; do dir="$(dirname "$dir")"; done
  row="$(df -Pk "$dir" | awk 'NR==2{gsub("%","",$5); print $5, int($4/1048576)}')"
  used="${row%% *}"
  free="${row##* }"
  [ "$free" -ge "$min" ] || problem "disk: ${free} GB free at $dir, need at least ${min} GB"
  if [ -n "$max" ] && [ "$used" -ge "$max" ]; then
    problem "disk: ${used}% used at $dir, the limit is below ${max}%"
  fi
}

tailscale_ip() { tailscale ip -4 2>/dev/null | grep -E '^100\.' | head -n 1 || true; }

registry_ip() { # host's tailnet address according to config/hosts.yaml
  local file="$REPO_DIR/config/hosts.yaml"
  [ -f "$file" ] || return 0
  awk -v h="$1" '/^hosts:/{in_hosts=1; next}
    in_hosts && /^  [A-Za-z0-9_-]+:[[:space:]]*$/{cur=$1; sub(":","",cur); next}
    in_hosts && cur==h && $1=="mesh_ssh:"{split($2,p,"@"); print p[2]; exit}' "$file"
}

check_tailscale() {
  local want
  IP="$(tailscale_ip)"
  if [ -z "$IP" ]; then
    problem "tailscale: no 100.x address (is Tailscale installed and connected?)"
    return 0
  fi
  want="$(registry_ip "$HOST")"
  if [ -n "$want" ] && [ "$want" != "$IP" ]; then
    problem "tailscale: this machine is $IP but config/hosts.yaml says $HOST is $want"
  fi
}

check_node_version() { # path label
  local have
  if ! have="$("$1" -v 2>/dev/null)"; then
    problem "node: $2 not found ($1)"
  elif ! version_ge "$have" "$NODE_MIN"; then
    problem "node: $2 is $have, Paseo needs >= $NODE_MIN"
  fi
}

check_base() {
  if [ -d "$BASE" ] && [ ! -f "$BASE/manifest.json" ] && [ -n "$(ls -A "$BASE")" ]; then
    problem "$BASE exists, is not empty and has no manifest from this kit"
  fi
}

# shellcheck disable=SC2016  # a literal bcrypt prefix
has_password() { [ -f "$BASE/home/config.json" ] && grep -q '"password": "\$2' "$BASE/home/config.json"; }

# Kept in sync with BCRYPT in kit.mjs and the check in winbox.ps1.
valid_hash() {
  # shellcheck disable=SC2016  # literal dollar signs of a bcrypt hash
  local re='^\$2[aby]\$12\$[./A-Za-z0-9]{53}$'
  [[ "$1" =~ $re ]]
}

check_password() {
  if [ -n "$HASH" ]; then
    valid_hash "$HASH" || problem "password: --password-hash is not a bcrypt cost-12 hash (quote it in single quotes)"
  elif ! has_password; then
    problem "password: no --password-hash. On Contabo (Run card): contabo.sh make-passwords $HOST"
  fi
}

kit() { "$(command -v node || printf '%s' "$NODE")" "$KIT_DIR/kit.mjs" "$@"; }

set_daemon_password() {
  if [ -n "$HASH" ]; then
    "$NODE" "$KIT_DIR/kit.mjs" set-hash "$BASE/home/config.json" "$HASH"
  else
    say "password: already set, kept"
  fi
}

# Patch Paseo's idle-runtime-cleanup/index.js to read room-lifecycle.json (#186 Part A).
# Verifies pinned stock SHA-256 first and refuses if a Paseo upgrade changed the file.
apply_idle_cleanup_patch() {
  local rel target
  rel="$(conf IDLE_CLEANUP_PATH)"
  [ -n "$rel" ] || die "IDLE_CLEANUP_PATH missing from scripts/paseo/versions.conf"
  target="$BASE/$rel"
  [ -f "$target" ] || die "idle cleanup file missing: $target"
  "$NODE" "$KIT_DIR/apply-idle-patch.mjs" "$target" --versions "$KIT_DIR/versions.conf"
}

# Install scripts are switched off for npm; the three packages that have one are handled here.
# msgpackr-extract (optional) loads a prebuilt platform package and needs nothing.
install_app() {
  local app="$BASE/app" stamp
  stamp="$(cksum <"$KIT_DIR/app/package-lock.json")"
  if [ "$(cat "$app/.installed" 2>/dev/null)" = "$stamp" ]; then
    say "app: Paseo $PASEO_VERSION already installed"
    apply_idle_cleanup_patch
    return 0
  fi
  mkdir -p "$app"
  cp "$KIT_DIR/app/package.json" "$KIT_DIR/app/package-lock.json" "$app/"
  (cd "$app" && PATH="$(dirname "$NODE"):$PATH" "$NPM" ci --ignore-scripts --omit=dev --no-audit --no-fund \
    --cache "$BASE/npm-cache")
  (cd "$app/node_modules/node-pty" && "$NODE" scripts/prebuild.js && "$NODE" scripts/post-install.js) ||
    die "node-pty has no prebuilt binary for this platform"
  (cd "$app/node_modules/esbuild" && "$NODE" install.js)
  chmod +x "$app"/node_modules/node-pty/prebuilds/*/spawn-helper 2>/dev/null || true
  (cd "$app" && "$NODE" -e 'require("node-pty").spawn("/bin/sh",["-c","exit 0"],{}).onExit(e=>process.exit(e.exitCode))') ||
    die "node-pty cannot start a terminal"
  printf '%s\n' "$stamp" >"$app/.installed"
  rm -rf "$BASE/npm-cache" # a few hundred MB nothing needs after a good install
  apply_idle_cleanup_patch
}

refuse_if_problems() {
  [ "${#PROBLEMS[@]}" -eq 0 ] && return 0
  printf 'REFUSED:\n' >&2
  printf '  - %s\n' "${PROBLEMS[@]}" >&2
  exit 1
}

preflight() {
  PROBLEMS=()
  host_preflight
  check_tailscale
  check_base
  check_password
  host_check_options
}

# install starts nothing, so a busy port only matters to start.
port_note() {
  if host_port_busy; then
    say "NOTE: something already listens on port $PORT; start will refuse until it is free. ${PORT_HINT:-}"
  fi
}

cmd_plan() {
  preflight
  say "PLAN for $HOST. Nothing is changed."
  say "Paseo $PASEO_VERSION (app/package-lock.json), files under $BASE"
  say ""
  say "install would:"
  say "  create $BASE (mode 700) with manifest.json, kit.mjs, app/, home/"
  host_plan_changes
  say "  npm ci --ignore-scripts in $BASE/app, then run the node-pty and esbuild install scripts"
  say "  verify sha256 and patch idle-runtime-cleanup/index.js (refuses on upgrade mismatch)"
  if [ -n "$HASH" ]; then
    say "  write the given password hash to config.json (no plain password on this machine)"
  elif has_password; then
    say "  keep the existing daemon password"
  else
    say "  write the hash given with --password-hash (none given)"
  fi
  say "  record the Codex trusted-folder list so uninstall can remove entries added later"
  say "  write $BASE/home/config.json:"
  sed "s/__LISTEN__/${IP:-<tailscale-ip>}:$PORT/; s/^/    /" "$KIT_DIR/config.template.json"
  say ""
  say "start would: check the config, then start the service. stop would: stop it."
  say "uninstall --yes would: stop, remove only what manifest.json lists, remove Codex trust entries Paseo added."
  say ""
  port_note
  if [ "${#PROBLEMS[@]}" -eq 0 ]; then
    say "preflight: OK"
  else
    say "preflight: install would REFUSE now:"
    printf '  - %s\n' "${PROBLEMS[@]}"
  fi
}

# shellcheck disable=SC2016  # $HASH does expand inside the double quotes
on_install_exit() {
  local code=$?
  [ "$code" -eq 0 ] && return 0
  printf '\nInstall stopped part way. Fix the error above, then run one of:\n' >&2
  local phones="" phone
  for phone in ${PHONES[@]+"${PHONES[@]}"}; do phones="$phones --phone-ip <phone-ip>"; done
  printf '  bash %s install%s%s      (safe to run again)\n' "$0" \
    "${HASH:+ --password-hash '$HASH'}" "$phones" >&2
  printf '  bash %s uninstall --yes        (remove what was made)\n' "$0" >&2
}

# The base folder, manifest, Node and app files. install and contabo.sh make-passwords share it.
prepare_app() {
  local made_base=()
  [ -d "$BASE" ] || made_base=("$BASE")
  mkdir -p "$BASE"
  chmod 700 "$BASE"
  kit manifest-init "$BASE/manifest.json" "$HOST" "$BASE"
  kit manifest-add "$BASE/manifest.json" ${made_base[@]+"${made_base[@]}"} \
    "$BASE/app" "$BASE/home" "$BASE/kit.mjs" "$BASE/npm-cache" "${SERVICE_FILES[@]}"
  host_prepare_node
  install_app
}

cmd_install() {
  if [ -f "$BASE/manifest.json" ] && host_running; then
    say "Already installed and running; nothing changed. Stop it first to reinstall or rotate the password."
    return 0
  fi
  preflight
  refuse_if_problems
  port_note
  trap on_install_exit EXIT
  prepare_app
  mkdir -p "$BASE/home"
  chmod 700 "$BASE/home"
  cp "$KIT_DIR/kit.mjs" "$BASE/kit.mjs"
  "$NODE" "$KIT_DIR/kit.mjs" render "$KIT_DIR/config.template.json" "$IP" "$PORT" "$BASE/home/config.json"
  kit codex-snapshot "$BASE/manifest.json" "${CODEX_HOME:-$HOME/.codex}/config.toml"
  set_daemon_password
  "$NODE" "$KIT_DIR/kit.mjs" check-config "$BASE/home/config.json"
  host_write_service
  trap - EXIT
  say "Installed, not started. Next: bash $0 start"
}

cmd_start() {
  [ -f "$BASE/manifest.json" ] || die "not installed; run install first"
  kit check-config "$BASE/home/config.json"
  if host_running; then say "already running"; host_started_note; return 0; fi
  if host_port_busy; then die "port $PORT is taken. ${PORT_HINT:-}"; fi
  local ip
  ip="$(tailscale_ip)"
  grep -q "\"listen\": \"$ip:$PORT\"" "$BASE/home/config.json" ||
    die "Tailscale address is '${ip:-none}', config.json listens elsewhere; run install again"
  host_start
  say "started on $ip:$PORT (check: bash $0 status)"
  host_started_note
}

# The daemon needs a few seconds to end; an install right after "stopped" must not find it alive.
wait_stopped() {
  local i
  for ((i = 0; i < 30; i++)); do
    if ! host_running && ! host_port_busy; then return 0; fi
    sleep 1
  done
  return 1
}

cmd_stop() {
  local was_running=0
  if host_running; then was_running=1; fi
  host_stop
  if [ "$was_running" = 1 ]; then wait_stopped || die "Paseo is still shutting down after 30 s; see status"; fi
  say "stopped"
}

cmd_status() {
  if [ ! -f "$BASE/manifest.json" ]; then say "not installed ($BASE)"; return 0; fi
  say "installed: Paseo $PASEO_VERSION in $BASE"
  if kit check-config "$BASE/home/config.json"; then say "config: relay off, Tailscale only, password set"; fi
  if host_running; then say "service: running"; else say "service: stopped"; fi
  if host_port_busy; then say "port $PORT: listening"; else say "port $PORT: not listening"; fi
  host_status
}

cmd_uninstall() {
  if [ ! -f "$BASE/manifest.json" ]; then say "nothing installed at $BASE"; return 0; fi
  if [ "$YES" = 0 ]; then
    say "uninstall removes what $BASE/manifest.json lists, including Paseo chats in $BASE/home:"
    sed -n 's/^ *"\(\/[^"]*\)",*$/  \1/p' "$BASE/manifest.json"
    say "Run again with --yes (add --keep-home to keep chats, config and password)."
    return 1
  fi
  host_stop || die "could not stop Paseo; nothing removed"
  kit codex-clean "$BASE/manifest.json" "${CODEX_HOME:-$HOME/.codex}/config.toml" "$BASE/home"
  local args=() file
  for file in "${SERVICE_FILES[@]}"; do args+=(--allow "$file"); done
  if [ "$KEEP_HOME" = 1 ]; then args+=(--keep-home); fi
  kit remove-files "$BASE/manifest.json" "${args[@]}"
  host_after_remove
  say "The password kept in Infisical is not deleted from here."
  say "uninstalled"
}

paseo_main() {
  local cmd="${1:-}"
  [ "$#" -gt 0 ] && shift
  YES=0
  KEEP_HOME=0
  IP=""
  HASH=""
  PHONES=()
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --password-hash) HASH="${2:?--password-hash needs a value}"; shift ;;
      --phone-ip)
        [ "$HOST" = contabo ] || die "--phone-ip is only for contabo.sh"
        PHONES+=("${2:?--phone-ip needs an address}")
        shift
        ;;
      --yes) YES=1 ;;
      --keep-home) KEEP_HOME=1 ;;
      *) die "unknown option $1" ;;
    esac
    shift
  done
  case "$cmd" in
    plan) cmd_plan ;;
    install) cmd_install ;;
    start) cmd_start ;;
    stop) cmd_stop ;;
    status) cmd_status ;;
    uninstall) cmd_uninstall ;;
    *) die "usage: $0 plan|install|start|stop|status|uninstall [--password-hash '<hash>'] [--phone-ip <address>]... [--yes] [--keep-home]" ;;
  esac
}
