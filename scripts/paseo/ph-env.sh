# Sourced by org-claude.sh and org-other.sh for a Project Head; needs ROOT.
# Puts the tmux guard (bin/tmux) in front of every tmux call the session makes.
# shellcheck shell=bash
# The first tmux in PATH that is not a guard. None: the guard answers 127.
if [ -z "${ORG_REAL_TMUX:-}" ]; then
  ORG_REAL_TMUX=tmux
  while IFS= read -r found; do
    case "$found" in
      */scripts/paseo/bin/tmux) ;;
      *) ORG_REAL_TMUX="$found"; break ;;
    esac
  done < <(type -aP tmux)
fi
export ORG_REAL_TMUX
export TMUX_BIN="$ROOT/scripts/paseo/bin/tmux"
export PATH="$ROOT/scripts/paseo/bin:$PATH"
