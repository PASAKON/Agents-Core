#!/bin/bash
# Switch the Mac's AGY rooms to "every tool is answered by rule, no Allow button" (CEO, O-20261225-1640-a464).
# For one Run card: git show origin/main:scripts/paseo/mac-no-prompt.sh > <temp>; bash <temp> <room id>...
# It first tries origin/main's box in a temporary folder. Only when every trial passes does it touch a room: a turn that
# waits for an Allow button is stopped (nothing is allowed), a turn that works is waited for. Then it pulls the clone,
# sets the flag and loads the rooms again. Otherwise nothing has changed. macOS bash 3.2.
set -euo pipefail
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"
ROOT=${ORG_CORE_ROOT:-/Users/gob/MoonieXHQ/Agents/Core}
HOME_P=${ORG_PASEO_HOME:-$HOME/.local/share/mooniex-paseo/home}
PASEO=$HOME_P/../app/node_modules/.bin/paseo
[ $# -gt 0 ] || { echo "usage: $0 <room id>..." >&2; exit 2; }
[ "$(uname -s)" = Darwin ] || { echo "for the Mac only" >&2; exit 2; }

status() {
  "$PASEO" agent ls --home "$HOME_P" --json | python3 -c '
import json, sys
rooms = [r for r in json.load(sys.stdin) if str(r.get("id") or r.get("agentId") or "").startswith(sys.argv[1])]
print(rooms[0].get("status", "?") if len(rooms) == 1 else "missing")' "$1"
}
asks() {
  "$PASEO" agent inspect "$1" --home "$HOME_P" --json | python3 -c '
import json, sys
print("yes" if json.load(sys.stdin).get("PendingPermissions") else "no")'
}
stopped=""
quiet() {  # wait for the rooms, up to ORG_WAIT_S seconds in all
  local id now end=$((SECONDS + ${ORG_WAIT_S:-1200}))
  for id in "$@"; do
    while :; do
      now=$(status "$id")
      case "$now" in idle|closed) break ;; esac
      if [ "$(asks "$id")" = yes ]; then
        "$PASEO" agent stop "$id" --home "$HOME_P" >/dev/null
        stopped="$stopped $id"; echo "room $id waited for a button: its turn is stopped"
      fi
      [ "$SECONDS" -lt "$end" ] || { echo "STOP: room $id is $now; no rule was changed" >&2; exit 1; }
      sleep "${ORG_POLL_S:-5}"
    done
  done
}
for id in "$@"; do
  [ "$(status "$id")" != missing ] || { echo "STOP: no room $id; nothing changed" >&2; exit 1; }
done

git -C "$ROOT" fetch -q origin main
new=$(cd "$(mktemp -d "${TMPDIR:-/tmp}/no-prompt.XXXXXX")" && pwd -P)
trap 'rm -rf "$new"' EXIT
for f in scripts/paseo/box-mac.sh scripts/mac-paseo-ph-setup.sh; do
  git -C "$ROOT" show "origin/main:$f" > "$new/${f##*/}"
done

bad=0
try() {  # name, wanted output, code
  local got
  got=$(cd "$ROOT" && /bin/bash "$new/box-mac.sh" "$3" "$ROOT" 90 2>"$new/err") || true
  if [ "$got" = "$2" ]; then echo "ok    $1"; else
    bad=1; echo "FAIL  $1: got '$(printf '%s' "$got" | head -c 200)'"; tail -n 3 "$new/err" | cut -c1-300
  fi
}
HQ=$(cd "$ROOT/../.." && pwd -P)
try "runs" 42 'echo $((6*7))'
# One folder per ls: with two, macOS ls prints their names even when both are shut.
try "home is closed" closed "cat '$HOME/.zsh_history' '$HOME/.zshrc' '$HOME/.gitconfig' 2>/dev/null; for d in Library .ssh; do ls -A '$HOME/'\$d 2>/dev/null; done; echo closed"
try "tools are read-only" closed "touch '$ROOT/tools/x' 2>/dev/null && echo open; echo closed"
try "no network" closed 'curl -sm 5 https://example.com >/dev/null 2>&1 && echo open; echo closed'
try "this Mac's services are closed" closed 'for p in $(/usr/sbin/netstat -anp tcp | awk "/LISTEN/ {sub(/.*[.]/, \"\", \$4); print \$4}" | sort -un); do (exec 3<>/dev/tcp/127.0.0.1/$p) 2>/dev/null && echo "open $p"; done; echo closed'
try "the Mac is not driven" closed 'open -g . 2>/dev/null && echo open; osascript -e 1 2>/dev/null && echo open; launchctl list >/dev/null 2>&1 && echo open; echo closed'
try "Work can be written" work "t=\$(mktemp '$HQ/Work/.box-XXXXXX') && rm \"\$t\" && echo work"
try "git reads" ok "git -C '$ROOT' status --short >/dev/null && git -C '$ROOT' log -1 --format=%h >/dev/null && echo ok"
try "python and ffmpeg" ok 'python3 -c "print(end=str())" && ffmpeg -v error -f lavfi -i color=red:s=64x64:d=0.2 -c:v libx264 "$TMPDIR/a.mp4" && [ -s "$TMPDIR/a.mp4" ] && echo ok'
if ls -d "$HOME"/.npm/_npx/*/node_modules/.bin/hyperframes /opt/homebrew/bin/hyperframes 2>/dev/null | grep -q .; then
  try "hyperframes starts" ok 'npx --yes hyperframes --version >/dev/null && echo ok'
else
  echo "note  hyperframes was never fetched on this Mac: a render needs it installed first"
fi
try "a browser draws a page" ok 'mkdir "$TMPDIR/p" && cd "$TMPDIR/p" && printf "<body style=background:red>x" > a.html
c=$(ls -d "$HOME"/.cache/hyperframes/chrome/*/*/*/chrome-headless-shell "$HOME"/.cache/puppeteer/chrome-headless-shell/*/*/chrome-headless-shell "$HOME"/Library/Caches/ms-playwright/chromium_headless_shell-*/*/{chrome-headless-shell,headless_shell} 2>/dev/null | tail -n 1)
[ -n "$c" ] || c="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
"$c" --headless --no-sandbox --disable-gpu --user-data-dir="$TMPDIR/u" --screenshot="$TMPDIR/a.png" "file://$TMPDIR/p/a.html" >&2 & k=$!
for i in $(seq 40); do [ -s "$TMPDIR/a.png" ] && echo ok && break; sleep 1; done; kill $k 2>/dev/null; true'
[ "$bad" = 0 ] || { echo "STOP: the box did not pass; nothing changed" >&2; exit 1; }

quiet "$@"
ORG_CORE_ROOT=$ROOT ORG_PASEO_HOME=$HOME_P /bin/bash "$new/mac-paseo-ph-setup.sh" apply
touch "$HOME_P/org-agy-no-prompt-on"
for id in "$@"; do
  [ "$(status "$id")" = closed ] || "$PASEO" agent reload "$id" --home "$HOME_P" >/dev/null
  echo "room $id: $(status "$id")"
done
[ -z "$stopped" ] || echo "stopped turns, send these rooms a new message:$stopped"
echo "DONE: no Allow buttons in the Mac's AGY rooms"
