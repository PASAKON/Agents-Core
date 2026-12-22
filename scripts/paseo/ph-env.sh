# Sourced by org-claude.sh and org-other.sh for a Project Head; needs ROOT.
# Puts the tmux guard (bin/tmux) in front of every tmux call the session makes.
# shellcheck shell=bash
ORG_REAL_TMUX="${ORG_REAL_TMUX:-$(command -v tmux || echo tmux)}"
if [ "$ORG_REAL_TMUX" = "$ROOT/scripts/paseo/bin/tmux" ]; then
  echo "org: cannot find the real tmux" >&2
  exit 2
fi
export ORG_REAL_TMUX
export TMUX_BIN="$ROOT/scripts/paseo/bin/tmux"
export PATH="$ROOT/scripts/paseo/bin:$PATH"
