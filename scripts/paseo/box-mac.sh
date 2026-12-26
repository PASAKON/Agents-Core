#!/bin/bash
# The Mac half of scripts/paseo/box.sh, which starts it: the same box, made with sandbox-exec. macOS bash 3.2.
# $1 = what to run, $2 = Agents/Core, $3 = seconds. `box-mac.sh --profile <core> <tmp> [ports...]` prints the rules.
#
# Inside: no network but this Mac's own new ports, no secret file, nothing of the user's home but tool caches; only
# worktrees/, docs/plans, state/ph-briefs, Work/ and temporary folders can be written, and nothing of another
# program's temporary files can be deleted. What listened on this Mac before
# (signed-in browsers, the studio) cannot be reached. Programs that drive the Mac itself do not start.
# There is no limit on memory here.
set -euo pipefail

profile() {
  local root=$1 tmp=$2 hq port p; shift 2
  hq=$(cd "$root/../.." && pwd -P)
  # A path with a quote or a backslash would end the string in the rules.
  case "$root$tmp$HOME" in *[\"\\]*) echo "box: a path with a quote" >&2; return 1 ;; esac
  cat <<SB
(version 1)
(allow default)
(deny network*)
(allow network-bind network-inbound (local ip "localhost:*"))
(allow network-outbound (remote ip "localhost:*"))
(allow network* (subpath "$tmp") (literal "/private/var/run/mDNSResponder"))
SB
  for port in "$@"; do echo "(deny network-outbound (remote ip \"localhost:$port\"))"; done
  cat <<SB
(deny appleevent-send)
(deny lsopen)
(deny job-creation)
(deny signal)
(allow signal (target same-sandbox))
SB
  for p in /usr/bin/open /usr/bin/osascript /bin/launchctl /usr/bin/security /usr/bin/ssh /usr/bin/scp /usr/bin/sftp \
    /usr/bin/crontab /usr/bin/at /usr/sbin/screencapture /usr/bin/pbpaste /usr/bin/shortcuts /usr/bin/automator; do
    echo "(deny process-exec* (literal \"$p\"))"
  done
  cat <<SB
(deny file-read-data (subpath "$HOME") (subpath "/Volumes"))
(allow file-read-data (literal "$HOME") (subpath "$hq") (subpath "$HOME/.gemini/antigravity-cli/brain")
  (subpath "$HOME/.gemini/antigravity/brain") (subpath "$HOME/.cache") (subpath "$HOME/.npm") (subpath "$HOME/.nvm")
  (subpath "$HOME/.local/bin") (subpath "$HOME/.local/lib") (subpath "$HOME/.local/share/uv")
  (subpath "$HOME/.claude/skills") (subpath "$HOME/Library/Caches/ms-playwright") (subpath "$HOME/Library/Fonts"))
(deny file-write*)
(allow file-write* (literal "/dev/null") (literal "/dev/zero") (regex #"^/dev/(fd/|tty|dtracehelper)")
  (subpath "/private/tmp") (subpath "/private/var/folders") (subpath "$root/worktrees")
  (subpath "$root/docs/plans") (subpath "$root/state/ph-briefs") (subpath "$hq/Work")
  (subpath "$HOME/.gemini/antigravity-cli/brain"))
(deny file-write-unlink (subpath "/private/tmp") (subpath "/private/var/folders"))
(allow file-write* (subpath "$tmp"))
(deny file-read-data file-write* (subpath "$hq/Archive") (subpath "$hq/Projects/MoonieX/ComfyRunpod/studio/data")
  (subpath "$HOME/.cache/huggingface/token")
  (regex #"/\.env$") (regex #"/\.env\.[^/]*$") (regex #"/[^/]*\.env$") (regex #"/\.git-credentials$") (regex #"/\.netrc$")
  (regex #"/rclone\.conf$") (regex #"/\.?credentials[^/]*\.json$") (regex #"/auth\.json$") (regex #"oauth-token$")
  (regex #"/org-coo\.json$")
  (require-all (subpath "$hq") (regex #"\.(key|pem|p12)$") (require-not (regex #"/(node_modules|\.venv)/"))))
SB
}

if [ "${1:-}" = --profile ]; then shift; profile "$@"; exit; fi

code=$1 root=$2 seconds=$3
hq=$(cd "$root/../.." && pwd -P)
for p in sandbox-exec netstat perl; do
  command -v "$p" >/dev/null || PATH=$PATH:/usr/sbin command -v "$p" >/dev/null ||
    { echo "box: $p is missing; nothing ran" >&2; exit 69; }
done
tmp=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/box.XXXXXX")" && pwd -P)
trap 'rm -rf "$tmp"' EXIT
# netstat, not lsof: without root, lsof does not show the ports of other users.
ports=$(/usr/sbin/netstat -anp tcp | awk '/LISTEN/ {sub(/.*[.]/, "", $4); print $4}' | sort -un)
[ -n "$ports" ] || { echo "box: the open ports could not be read; nothing ran" >&2; exit 69; }
# shellcheck disable=SC2086  # one word per port
profile "$root" "$tmp" $ports > "$tmp/rules.sb"
case "$PWD/" in "$hq"/*) dir=$PWD ;; *) dir=$root ;; esac
cd "$dir"

# Without a network, `npx hyperframes` (no version) starts only from a global folder: show it the newest fetched copy.
prefix=()
hf=$(ls -td "$HOME"/.npm/_npx/*/node_modules/.bin/hyperframes 2>/dev/null | head -n 1) || true
if [ -n "$hf" ] && [ ! -e /opt/homebrew/bin/hyperframes ]; then
  mkdir -p "$tmp/npm/bin" "$tmp/npm/lib"
  ln -s "$hf" "$tmp/npm/bin/hyperframes"
  prefix=("npm_config_prefix=$tmp/npm")
fi

# macOS has no `timeout`. The whole group ends with the time, with this script, and with its first process.
rc=0
env -i HOME="$HOME" USER="${USER:-}" LANG=en_US.UTF-8 TMPDIR="$tmp" PYTHONDONTWRITEBYTECODE=1 \
  PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
  npm_config_offline=true npm_config_update_notifier=false npm_config_logs_max=0 \
  PYTHONNOUSERSITE=1 npm_config_userconfig=/dev/null GIT_CONFIG_GLOBAL=/dev/null \
  GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory "GIT_CONFIG_VALUE_0=*" ${prefix[@]+"${prefix[@]}"} \
  perl -e '
    my $s = shift; my $p = fork // exit 69;
    if (!$p) { setpgrp(0, 0); exec @ARGV or exit 69 }
    my $end = sub { kill "TERM", -$p; sleep 3; kill "KILL", -$p; exit shift };
    $SIG{ALRM} = sub { print STDERR "box: the time is up\n"; $end->(124) };
    $SIG{$_} = sub { $end->(143) } for qw(TERM INT HUP);
    alarm $s; waitpid $p, 0; my $r = $?; kill "KILL", -$p;
    exit($r & 127 ? 128 + ($r & 127) : $r >> 8);
  ' "$seconds" /usr/bin/sandbox-exec -f "$tmp/rules.sb" /bin/bash -c "$code" </dev/null || rc=$?
exit "$rc"
