#!/usr/bin/env bash
# Runs the script on stdin where it can do no harm, so that nobody has to allow it (CEO, 25 Dec 2026,
# O-20261225-1640-a464; the rule is tools/agy_permit.py):
#
#   bash scripts/paseo/box.sh <<'BOX'
#   <commands>
#   BOX
#
# Inside: no network, no secret file, no variable of the caller, no other process, its own /tmp. HQ can be read;
# only worktrees/, docs/plans, state/ph-briefs and Work/ can be written. 9 minutes, 1.5 GB of memory.
# On the Mac: box-mac.sh, up to an hour, for renders.
# A missing part of the box is a refusal, never a run without the box.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)
ROOT=${here%%/worktrees/*}
HQ=$(cd "$ROOT/../.." && pwd -P)
SOMPONG=$HQ/Projects/MoonieX/SomPong
BRAIN=$HOME/.gemini/antigravity-cli/brain
SHOTS=$HOME/.cache/ms-playwright
LIMIT=${BOX_SECONDS:-540}

[ $# -eq 0 ] || { echo "box: give the commands on stdin, not as arguments" >&2; exit 64; }
code=$(cat)
[ -n "$code" ] || { echo "box: no commands on stdin" >&2; exit 64; }
[ "$(uname -s)" != Darwin ] || exec /bin/bash "$here/scripts/paseo/box-mac.sh" "$code" "$ROOT" "${BOX_SECONDS:-3600}"
# The COS's user may not make a scope of its own; its room has a memory limit already.
limit=(systemd-run --scope --quiet --collect -p MemoryMax=1500M -p MemorySwapMax=0 -p CPUWeight=20 -p TasksMax=400 --)
[ "$(id -u)" -eq 0 ] || limit=()
command -v bwrap >/dev/null && command -v "${limit[0]:-bwrap}" >/dev/null || { echo "box: bwrap or systemd-run is missing; nothing ran" >&2; exit 69; }

args=(
  --unshare-all --die-with-parent --new-session --cap-drop ALL --clearenv
  --proc /proc --dev /dev --tmpfs /tmp --tmpfs /run
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/sbin /sbin --symlink usr/lib /lib --symlink usr/lib64 /lib64
  --dir /etc --dir /home/box
  --setenv PATH "/opt/node-v22/bin:/usr/local/bin:/usr/bin:/bin"
  --setenv HOME /home/box --setenv LANG C.UTF-8 --setenv TZ "${TZ:-Europe/Berlin}"
  --setenv PLAYWRIGHT_BROWSERS_PATH "$SHOTS" --setenv PYTHONDONTWRITEBYTECODE 1
  --setenv GIT_CONFIG_COUNT 1 --setenv GIT_CONFIG_KEY_0 safe.directory --setenv GIT_CONFIG_VALUE_0 "*"
)
for f in passwd group nsswitch.conf ld.so.cache ld.so.conf ld.so.conf.d alternatives fonts ssl/certs localtime mime.types; do
  [ -e "/etc/$f" ] && args+=(--ro-bind "/etc/$f" "/etc/$f")
done
for d in /opt/node-v22 "$SHOTS" "$HOME/.fonts"; do
  [ -d "$d" ] && args+=(--ro-bind "$d" "$d")
done

args+=(--ro-bind "$HQ" "$HQ")
for d in "$ROOT/worktrees" "$ROOT/docs/plans" "$ROOT/state/ph-briefs" "$HQ/Work" "$BRAIN"; do
  [ -d "$d" ] && args+=(--bind "$d" "$d")
done
for d in "$HQ/Work/LunarAgent"; do
  [ -d "$d" ] && args+=(--ro-bind "$d" "$d")
done
if [ "$(id -u)" -ne 0 ]; then       # the COS's drafts
  for d in "$SOMPONG/work/briefs" "$SOMPONG/work/quotes"; do
    [ -w "$d" ] && args+=(--bind "$d" "$d")
  done
fi
[ -d "$HQ/Archive" ] && args+=(--tmpfs "$HQ/Archive")

# Every file whose name says "secret" reads as empty. The names follow SECRET in tools/agy_permit.py. Left out: a link
# (what it points to is in this list or not in the box) and a folder of another user that is closed to others, which
# the box cannot open at all, having no capability.
secrets() {
  find "$1" \( -path "$HQ/Archive" -o -name node_modules -o -name .venv -o -name objects -path '*/.git/*' \
    -o -type d ! -readable ! -executable \
    -o -type d ! -user "$(id -u)" ! -perm -0001 \
    -o -type d -name venv -exec test '!' -L '{}/pyvenv.cfg' -a -f '{}/pyvenv.cfg' ';' \) -prune -o \
    -type f \( -iname '.env' -o -iname '.env.*' -o -iname '*.env' -o -iname '*.key' -o -iname '*.pem' -o -iname '*.p12' \
    -o -iname '.git-credentials' -o -iname '.netrc' -o -iname 'rclone.conf' -o -iname 'credentials*.json' \
    -o -iname '.credentials.json' -o -iname 'auth.json' -o -iname '*oauth-token' -o -iname 'org-coo.json' \) \
    ! -name '.env.example' ! -name '.env.sample' ! -name '.env.template' -print0
}
# One search at a time (27 Dec 2026: three rooms searched HQ in parallel and the disk stood still). A caller that waited
# takes the list of a search that began after it asked, so a list is never older than the command it serves.
asked=$(date +%s%N)
cache=$HOME/.cache/org-box
mkdir -p -m 700 "$cache" && [ -O "$cache" ] && exec 9>"$cache/lock" && flock -w 300 9 \
  || { echo "box: the search for secret files could not start; nothing ran" >&2; exit 69; }
if ! { [ -f "$cache/list" ] && [ "$(cat "$cache/began" 2>/dev/null || echo 0)" -gt "$asked" ]; }; then
  lists=$(mktemp -d)
  trap 'rm -rf "$lists"' EXIT
  rm -f "$cache/list" "$cache/began"
  began=$(date +%s%N)
  jobs=()
  for d in "$HQ"/* "$HQ"/.[!.]*; do
    [ -e "$d" ] && [ ! -L "$d" ] || continue
    secrets "$d" > "$lists/${#jobs[@]}" 2>"$lists/err.${#jobs[@]}" 9>&- & jobs+=($!)
  done
  for k in "${!jobs[@]}"; do
    # A file removed mid-scan or an unreadable (+x/-r) POSIX-ACL dir is not fatal;
    # probe fixed secret filenames inside any traverse-only dir so --ro-bind /dev/null still masks them.
    if ! wait "${jobs[$k]}"; then
      if grep -qvE 'No such file or directory|Permission denied' "$lists/err.$k"; then
        echo "box: the search for secret files failed; nothing ran" >&2; exit 69
      fi
      while IFS= read -r pd; do
        [ -n "$pd" ] && [ -d "$pd" ] && [ -x "$pd" ] || continue
        for sf in .env .env.local .env.prod .env.production .git-credentials .netrc rclone.conf .credentials.json auth.json org-coo.json; do
          [ -e "$pd/$sf" ] && [ ! -L "$pd/$sf" ] && printf '%s\0' "$pd/$sf" >> "$lists/$k"
        done
      done < <(sed -n "s/^find: [‘']\(.*\)[’']: Permission denied$/\1/p" "$lists/err.$k")
    fi
  done
  cat "$lists"/[0-9]* > "$cache/list"
  echo "$began" > "$cache/began"
  rm -rf "$lists"
  trap - EXIT
fi
# Skip any path whose ancestor directory belongs to another UID without world-execute (o+x):
# bwrap --unshare-all maps foreign UIDs to overflowuid and cannot traverse such ancestors.
while IFS= read -r -d '' f; do
  args+=(--ro-bind /dev/null "$f")
done < <(python3 -c '
import os, sys
uid = os.getuid()
out = []
for raw in sys.stdin.buffer.read().split(b"\0"):
    if not raw:
        continue
    path = os.fsdecode(raw)
    if not os.path.exists(path):
        continue
    skip = False
    cur = os.path.dirname(path)
    while True:
        try:
            st = os.stat(cur)
        except OSError:
            skip = True
            break
        if st.st_uid != uid and (st.st_mode & 0o001) == 0:
            skip = True
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    if not skip:
        out.append(raw)
if out:
    sys.stdout.buffer.write(b"\0".join(out) + b"\0")
' < "$cache/list")
exec 9>&-

# What people sent to SomPong and what it remembers of them (FAMILY in tools/agy_permit.py).
for d in state work/memory work/media; do
  [ -d "$SOMPONG/$d" ] && args+=(--tmpfs "$SOMPONG/$d")
done

case "$PWD/" in "$HQ"/*) dir=$PWD ;; *) dir=$ROOT ;; esac
args+=(--chdir "$dir")

exec ${limit[@]+"${limit[@]}"} \
  timeout --kill-after=5 "$LIMIT" bwrap "${args[@]}" -- /bin/bash -c "$code" </dev/null
