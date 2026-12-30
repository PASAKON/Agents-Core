#!/usr/bin/env bash
# Create a sparse git worktree by default to keep Contabo disk under 88%.
# Usage: scripts/org-worktree.sh <branch> [extra folders...]
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "usage: scripts/org-worktree.sh <branch> [extra folders...]" >&2
  exit 64
fi

branch=$1
shift
extras=("$@")

here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
ROOT=${here%%/worktrees/*}

# Refuse at 88% disk or more before creating any git state.
used=$(df -P "$ROOT" | awk 'NR==2 {sub(/%/, "", $5); print $5}')
if ! [[ "$used" =~ ^[0-9]+$ ]]; then
  echo "org-worktree: could not read disk usage for $ROOT" >&2
  exit 69
fi
if [ "$used" -ge 88 ]; then
  echo "org-worktree: refusing — disk at $ROOT is ${used}% full (limit: 88%)" >&2
  exit 1
fi

if ! git -C "$ROOT" check-ref-format --branch "$branch" >/dev/null 2>&1; then
  echo "org-worktree: invalid branch name: $branch" >&2
  exit 64
fi

slug=${branch//\//-}
wt="$ROOT/worktrees/$slug"
if [ -e "$wt" ] || [ -L "$wt" ]; then
  echo "org-worktree: target path already exists: $wt" >&2
  exit 1
fi

if git -C "$ROOT" rev-parse --verify --quiet origin/main >/dev/null; then
  base=origin/main
elif git -C "$ROOT" rev-parse --verify --quiet main >/dev/null; then
  base=main
else
  echo "org-worktree: neither origin/main nor main exists in $ROOT" >&2
  exit 1
fi

# Keep every tracked top-level folder except docs, knowledge, prototypes, output;
# always include docs/ops and docs/design (when present) plus any [extra folders].
dirs=()
while IFS= read -r d; do
  [ -n "$d" ] || continue
  case "$d" in
    docs|knowledge|prototypes|output) continue ;;
    *) dirs+=("$d") ;;
  esac
done < <(git -C "$ROOT" ls-tree --name-only -d "$base")

for sub in docs/ops docs/design; do
  if git -C "$ROOT" cat-file -e "$base:$sub" 2>/dev/null; then
    dirs+=("$sub")
  fi
done

for ex in ${extras[@]+"${extras[@]}"}; do
  ex=${ex%/}
  if [ -z "$ex" ] || [[ "$ex" == /* ]] || [[ "$ex" == *".."* ]]; then
    echo "org-worktree: invalid extra folder: $ex" >&2
    exit 64
  fi
  seen=0
  for existing in ${dirs[@]+"${dirs[@]}"}; do
    if [ "$existing" = "$ex" ]; then
      seen=1
      break
    fi
  done
  [ "$seen" -eq 1 ] || dirs+=("$ex")
done

mkdir -p "$ROOT/worktrees"
git -C "$ROOT" worktree add --no-checkout -b "$branch" "$wt" "$base"
cleanup() {
  git -C "$ROOT" worktree remove --force "$wt" >/dev/null 2>&1 || true
  git -C "$ROOT" branch -D "$branch" >/dev/null 2>&1 || true
}
trap cleanup ERR

git -C "$wt" sparse-checkout set --cone "${dirs[@]}"
git -C "$wt" checkout -q
trap - ERR

echo "org-worktree: ready $wt ($branch from $base, ${#dirs[@]} sparse folders, disk ${used}%)"
