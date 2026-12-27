#!/usr/bin/env bash
# Preparation a session needs before claude starts. Sourced by scripts/cxo-claude.sh
# and scripts/paseo/org-claude.sh. The caller sets ROOT (and ROLE, MCP_CONFIG,
# PH_LANE, PH_PROJECT where a function reads them). Bodies are moved unchanged.
# shellcheck disable=SC2034  # the variables set here are read by the caller

# Host flags (lib/org_flags.py): on when /etc/org-flags/<NAME> exists or the env
# says 1. A session started from tmux, the relay or node_dispatch takes the tmux
# server's environment, so the file is what reaches every launch.
ORG_FLAGS_DIR=/etc/org-flags
org_flag() { [ "${!1:-}" = "1" ] || [ -f "$ORG_FLAGS_DIR/$1" ]; }

cxo_ph_gate() {
IS_PH=0
if [ "$ROLE" = "project_head" ]; then
  IS_PH=1
  if ! org_flag ORG_PH_ROLES; then
    echo "project_head is off on this host (host flag ORG_PH_ROLES turns it on; org restructure P2)" >&2
    exit 2
  fi
  PH_LANE="$(printf '%s' "$PH_LANE" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  PH_PY="$ROOT/.venv/bin/python"; [ -x "$PH_PY" ] || PH_PY=python3
  if ! PH_PROBLEM="$(cd "$ROOT" && PH_LANE="$PH_LANE" PH_PROJECT="$PH_PROJECT" \
        PH_SID="${CXO_SESSION_ID:-}" PH_LOCKS="$ROOT/state/locks" "$PH_PY" -c '
import os, re, sys
my_uid = getattr(os, "geteuid", lambda: 0)()  # Windows has no uids: st_uid is 0 there
from lib.roles import ph_lane_refusal, ph_project_refusal
lane, sid = os.environ["PH_LANE"], os.environ["PH_SID"]
why = ph_lane_refusal(lane) or ph_project_refusal(os.environ["PH_PROJECT"])
if not why and not re.fullmatch(r"[0-9a-f]{8}", sid):
    why = "no CXO_SESSION_ID from scripts/spawn-ph.sh; start a Project Head with it"
if not why:
    rec = os.path.join(os.environ["PH_LOCKS"], f"project_head-{sid}.spawned_by")
    try:
        st = os.stat(rec)
        kind, owner_lane, owner = open(rec).read().strip().split(":", 2)
    except (OSError, ValueError):
        kind = owner_lane = owner = ""
        st = None
    if st is None or st.st_uid not in (0, my_uid) or kind != "cxo" or owner_lane != lane or not owner:
        why = (f"no owner record for project_head-{sid} naming lane {lane}; "
               "start a Project Head with scripts/spawn-ph.sh")
print(why or "")
sys.exit(1 if why else 0)
')"; then
    echo "project_head: ${PH_PROBLEM:-cannot check --lane/--project}" >&2
    exit 2
  fi
  if [ ! -f "$ROOT/roles/project_head.md" ]; then
    echo "project_head: roles/project_head.md does not exist yet — the COO writes it (plan §13)" >&2
    exit 2
  fi
fi
}

cxo_mcp_setup() {
# Per-role MCP set, generated fresh per launch (removed in cleanup below).
# Replaces the committed config/cto.mcp.json, which hardcoded the Mac dev
# path and so broke on Contabo (ROOT=/opt/MoonieXHQ/Agents/Core) — the same bug
# cto-claude.sh already worked around. Shared generator keeps the two
# launchers from drifting.
# lungnote-mcp needs Node's native WebSocket (added in 22) for
# @supabase/realtime-js; Contabo's system `node` is 20, hence the dedicated
# /opt/node-v22 build mooniex-console already uses. Mac's system node is 26+,
# so this is a no-op there. See scripts/lib/cxo_mcp_config.py.
if [ -z "${LUNGNOTE_MCP_NODE:-}" ] && [ -x /opt/node-v22/bin/node ]; then
  export LUNGNOTE_MCP_NODE=/opt/node-v22/bin/node
fi
# (this block used to sit ~300 lines lower, AFTER the MCP config was generated — so every Contabo
# session got `node` (v20, no WebSocket) for lungnote and the server died at boot: CONNECTION_CLOSED
# on 2026-09-22/24 sessions. Exports must precede cxo_mcp_config.py. Fixed 2026-09-24.)

python3 "$ROOT/scripts/lib/cxo_mcp_config.py" --role "$ROLE" --root "$ROOT" --out "$MCP_CONFIG"

# Tool whitelist for THIS role, derived from the same generator that emitted
# the server set above. C-levels share org powers (agents.yaml) but not their
# server sets — CMO has meigen/meta-ads where CFO has supabase — so one
# hardcoded string could never be right for every role, and the one that used to
# live here covered org + lungnote only. See cto-claude.sh for the full note.
ALLOWED="$(python3 "$ROOT/scripts/lib/cxo_mcp_config.py" --role "$ROLE" --root "$ROOT" --print-allowed)"

# A Project Head does short one-off browser jobs itself (a login check, one view
# count, one post click; CEO via SomPong 2026-10-14), so it gets the same Chrome
# surface a browser_operator worker has (lib/roles.py CHROME_TOOLS) and --chrome,
# which is what makes those tools resolve under --strict-mcp-config.
CHROME_ARGS=()
if [ "$IS_PH" = "1" ]; then
  # The shell brain is for a tmux session. A chat in the Paseo app runs the AI that was picked there.
  if [ -z "${ORG_PASEO_PH:-}" ] && org_flag ORG_PH_AGY_BRAIN; then
    export ORG_PH_SHELL=1
    MODEL="haiku"
    EFFORT="low"
    ROLE_PROMPT="$(cat "$ROOT/roles/ph_shell.md")"
    printf '{"mcpServers":{}}\n' > "$MCP_CONFIG"
    ALLOWED="Bash"
    CHROME_ARGS=()
  else
    ALLOWED="$ALLOWED $(cd "$ROOT" && "$PH_PY" -c 'from lib.roles import CHROME_TOOLS; print(" ".join(CHROME_TOOLS))')"
    CHROME_ARGS=(--chrome)
  fi
fi
}
