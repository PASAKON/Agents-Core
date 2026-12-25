#!/bin/bash
# Switch the Mac's AGY rooms to "every tool is answered by rule, no Allow button" (CEO, O-20261225-1640-a464).
# For one Run card: git show origin/main:scripts/paseo/mac-no-prompt.sh > <temp>; bash <temp> <room id>...
# It first tries origin/main's box in a temporary folder. Only when every trial passes and every room is quiet does it
# pull the clone, set the flag and load the rooms again. Otherwise nothing has changed. macOS bash 3.2.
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
quiet() {
  local id now
  for id in "$@"; do
    now=$(status "$id")
    case "$now" in idle|closed) ;; *) echo "STOP: room $id is $now; nothing changed" >&2; exit 1 ;; esac
  done
}
quiet "$@"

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
try "home is closed" closed "cat '$HOME/.zsh_history' '$HOME/.zshrc' '$HOME/.gitconfig' 2>/dev/null; ls '$HOME/Library' '$HOME/.ssh' 2>/dev/null; echo closed"
try "tools are read-only" closed "touch '$ROOT/tools/x' 2>/dev/null && echo open; echo closed"
try "no network" closed 'curl -sm 5 https://example.com >/dev/null 2>&1 && echo open; echo closed'
try "this Mac's services are closed" closed 'for p in $(/usr/sbin/netstat -anp tcp | awk "/LISTEN/ {sub(/.*[.]/, \"\", \$4); print \$4}" | sort -un); do (exec 3<>/dev/tcp/127.0.0.1/$p) 2>/dev/null && echo "open $p"; done; echo closed'
try "the Mac is not driven" closed 'open -g . 2>/dev/null && echo open; osascript -e 1 2>/dev/null && echo open; launchctl list >/dev/null 2>&1 && echo open; echo closed'
try "Work can be written" work "t=\$(mktemp '$HQ/Work/.box-XXXXXX') && rm \"\$t\" && echo work"
try "git reads" ok "git -C '$ROOT' status --short >/dev/null && git -C '$ROOT' log -1 --format=%h >/dev/null && echo ok"
try "python and ffmpeg" ok 'python3 -c "print(end=str())" && ffmpeg -v error -f lavfi -i color=red:s=64x64:d=0.2 -c:v libx264 "$TMPDIR/a.mp4" && [ -s "$TMPDIR/a.mp4" ] && echo ok'
try "hyperframes starts" ok 'npx --yes hyperframes --version >/dev/null && echo ok'
try "a browser draws a page" ok 'mkdir "$TMPDIR/p" && cd "$TMPDIR/p" && printf "<body style=background:red>x" > a.html
c=$(ls -d "$HOME"/.cache/hyperframes/chrome/*/*/*/chrome-headless-shell "$HOME"/.cache/puppeteer/chrome-headless-shell/*/*/chrome-headless-shell "$HOME"/Library/Caches/ms-playwright/chromium_headless_shell-*/*/*headless* 2>/dev/null | tail -n 1)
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
echo "DONE: no Allow buttons in the Mac's AGY rooms"
