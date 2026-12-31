#!/usr/bin/env python3
"""Generate the per-role MCP config for a C-level (CXO) Claude session.

Single source of truth for cto-claude.sh and cxo-claude.sh, which used to
carry two drifting copies: cto-claude.sh built a temp config inline, while
cxo-claude.sh read the committed config/cto.mcp.json with Mac paths baked
in (that file breaks on Contabo, ROOT=/opt/MoonieXHQ/Agents/Core).

Why this exists at all: without --strict-mcp-config a CXO session inherits
every MCP server it can see — Agents/.mcp.json, ~/.claude.json, and every
enabled plugin — roughly 13 servers, ~1.5 GB of phys_footprint on an 8 GB
box, for a role whose tool allowlist only covers org + lungnote. Emitting
an explicit per-role set and launching with --strict-mcp-config keeps the
servers a role actually calls and drops the rest.

A server is emitted only when its command/script is actually present, so
the same launcher works on a box where LungNote or the Supabase CLI was
never installed instead of spawning a server that fails its handshake.

It also emits the matching --allowed-tools list (--print-allowed), because a
server that loads but whose tools are not on the allowlist is the worst of
both worlds: it pays the process + schema cost every launch, then prompts on
every call. Deriving both from this one file makes that pair impossible to
desync — the launchers no longer carry a hand-copied tool string.

Usage:
    python3 scripts/lib/cxo_mcp_config.py --role cto --root "$ROOT" \
        --out /tmp/cto-mcp-XXXX.json
    python3 scripts/lib/cxo_mcp_config.py --role cto --root "$ROOT" \
        --print-allowed                       # space-separated tool names
    python3 scripts/lib/cxo_mcp_config.py --servers meigen --root "$ROOT" \
        --out /tmp/borrow.json                # explicit set, ignores roles

Env overrides (no code edit needed):
    CXO_EXTRA_MCP=meigen,meta-ads-135   add servers to this role
    CXO_SKIP_MCP=supabase               drop servers from this role
    CXO_SUPABASE_WRITE=1                drop --read-only from the supabase server
    MOONIEX_ORG_DB_ENV=/path/org-db.env hub env file (default ~/.config/mooniex/org-db.env)
    MOONIEX_NODE_YAML=/path/node.yaml   node file (default ~/.config/mooniex/node.yaml)

The org server starts through scripts/hub/with-org-db-env.sh only when the node
file has the line `org_db: hub` (scripts/hub/cutover-mac.sh --apply writes it)
AND the env file exists (existence only, never read). The env file alone is not
the switch: it predates the cutover.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Optional server locations. Overridable so a non-Mac box can point
# elsewhere without touching this file.
def _first_existing(*paths: str) -> str:
    """First path that exists, else the first candidate (so the caller's
    is_file() check still reports it missing with a sensible name)."""
    for candidate in paths:
        if candidate and Path(candidate).is_file():
            return candidate
    return paths[0]


# Mac dev checkout first, then the Contabo deploy under /opt. Adding a box means
# adding a path here (or exporting LUNGNOTE_MCP_JS), not editing the launchers.
LUNGNOTE_MCP_JS = os.environ.get("LUNGNOTE_MCP_JS") or _first_existing(
    "/Users/gob/MoonieXHQ/Projects/LungNote/Mcp/index.js",
    "/opt/MoonieXHQ/Projects/LungNote/Mcp/index.js",
    str(Path.home() / "MoonieXHQ" / "Projects" / "LungNote" / "Mcp" / "index.js"),  # winbox
)
# @supabase/realtime-js needs a native `WebSocket` global, which Node gained in
# 22. The Mac's system `node` is already 26+ (Homebrew), so this is invisible
# there; Contabo's system `node` is 20 (confirmed 2026-08-07 — the server
# throws ERR_WEBSOCKET_NOT_SUPPORTED on boot), so that box has to name its
# /opt/node-v22 build explicitly. See cto-claude.sh / cxo-claude.sh for where
# this gets set on a non-Mac box.
LUNGNOTE_MCP_NODE = os.environ.get("LUNGNOTE_MCP_NODE", "node")
MOONIEX_COORD_MCP_JS = os.environ.get(
    "MOONIEX_COORD_MCP_JS",
    str(Path.home() / ".claude" / "mcp" / "mooniex-coord" / "index.mjs"),
)

# Primary Supabase project (webapp + claudeflow share it; the CFO tiles read
# webapp_cfo_* from here). The other three refs in Agents/.mcp.json were
# called once each in 6,478 logged MCP calls, so they stay opt-in via
# CXO_EXTRA_MCP rather than loading in every session.
SUPABASE_PROJECT_REF = os.environ.get(
    "CXO_SUPABASE_PROJECT_REF", "tlokhyqpthvxabweekps"
)

# Which servers each role gets. Derived from a usage audit over 199
# transcripts / 6,478 MCP calls (2026-04-23..2026-08-06): org 852,
# lungnote 285, meigen 43, supabase 28, meta-ads-135 14, mooniex-coord 2.
#
# mooniex-coord is deliberately NOT in BASE despite being cross-role: 2 calls
# out of 6,478 does not earn a process + tool schemas in every session on
# every box. Sessions that actually need agent-to-agent messaging opt in with
# CXO_EXTRA_MCP=mooniex-coord (or borrow it, see scripts/mcp-borrow.sh).
BASE_SERVERS = ("org", "lungnote")
ROLE_SERVERS: dict[str, tuple[str, ...]] = {
    "cto": BASE_SERVERS + ("supabase",),
    "cfo": BASE_SERVERS + ("supabase",),
    "cgo": BASE_SERVERS + ("supabase", "meta-ads-135"),
    "cmo": BASE_SERVERS + ("meta-ads-135", "meigen"),
    # COO (2026-09-27): portfolio + routing + the org's own operating system.
    # BASE covers the whole job -- org (tasks, wiki, send_to_cxo, stats,
    # recall) and lungnote (deadlines, todos). No supabase (data is the
    # CTO/CFO lane), no meta-ads (CGO/CMO), no meigen (creative, CMO); and
    # mooniex-coord stays opt-in as for everyone (CXO_EXTRA_MCP).
    "coo": BASE_SERVERS,
    "cos": BASE_SERVERS,
    # CAWO (CEO Q-20261231-1216-4c21): read-only telemetry C-level. BASE only --
    # zero supabase (0-DDL), zero meta-ads-135/meigen (can_spend=false), zero mooniex-coord.
    "cawo": BASE_SERVERS,
    # Project Head (org restructure P2): BASE only. The org server itself
    # serves a PH only its allowlist (PH_TOOLS in lib/org_tools_registry.py),
    # and the --allowed-tools list below follows it.
    "project_head": BASE_SERVERS,
}

# Tools each server contributes to --allowed-tools, WITHOUT the mcp__<server>__
# prefix. Only names listed here are pre-approved; anything a server exposes
# beyond this still works but goes through the normal permission prompt, which
# is how write-shaped tools stay gated. `org` is filled from the registry at
# import time so a new org tool cannot go missing from the launchers again
# (same guarantee test_tool_parity.py gives the three Python surfaces).
SERVER_TOOLS: dict[str, tuple[str, ...]] = {
    "org": (),  # populated below from lib.org_tools_registry
    "lungnote": (
        "list_todos",
        "add_todo",
        "complete_todo",
        "list_recent",
        "read_note",
        "create_note",
        "append_note",
        "search_notes",
    ),
    # execute_sql is safe to pre-approve only because the server itself runs
    # with --read-only (see _build). apply_migration is omitted on purpose:
    # prod DDL goes through the Supabase SQL Editor / db push, never a chat.
    "supabase": ("list_tables", "list_migrations", "list_extensions", "execute_sql"),
    "mooniex-coord": (
        "read_inbox",
        "send_message",
        "list_active_agents",
        "directory",
        "read_thread",
        "claim_message",
    ),
    # generate_image / generate_video are deliberately absent: they spend real
    # money, and MoonieX generates through Fal.ai, never MeiGen (CEO 2026-07-13).
    # MeiGen is here for the free prompt/reference tools only.
    "meigen": ("search_gallery", "enhance_prompt", "get_inspiration", "list_models"),
    # meta-ads-mcp exposes 134 tools, 68 of them read-shaped. Pre-approving all
    # of them would just move the bloat; this is the read set the CGO/CMO jobs
    # actually need (how did it perform, what did it cost). Every create/update/
    # delete tool stays off the list on purpose — those spend budget, so they
    # should cost a deliberate approval.
    "meta-ads-135": (
        "list_ad_accounts",
        "get_ad_account",
        "get_account_insights",
        "list_campaigns",
        "get_campaign_insights",
        "list_adsets",
        "get_adset_insights",
        "list_ads",
        "get_ad_insights",
    ),
}

# Built-in (non-MCP) tools every C-level session gets.
BUILTIN_TOOLS = ("Read", "Grep", "Glob", "Bash")


def _venv_python(root: str) -> Path:
    """The repo venv's interpreter: bin/python on Mac/Linux, Scripts\\python.exe
    on winbox (a Windows venv has no bin/ at all)."""
    posix = Path(root) / ".venv" / "bin" / "python"
    if posix.exists():
        return posix
    windows = Path(root) / ".venv" / "Scripts" / "python.exe"
    if windows.exists():
        return windows
    # No venv yet: name the interpreter this OS would have, so the "missing"
    # message in main() points at a path that could exist here.
    return windows if _is_windows() else posix


def _org_tool_names(root: str, role: str = "") -> tuple[str, ...]:
    """org's tool names, straight from the registry that defines them.

    Resolved in a subprocess under the venv interpreter, not by importing
    here: the launchers invoke this file with the system `python3`, and
    lib.org_tools_registry imports lib.config which needs PyYAML. A direct
    import therefore raises ModuleNotFoundError on exactly the path that
    matters. Guessing the names instead is not an option — a wrong list is
    a session whose org tools silently prompt — so this raises on failure.
    """
    venv = _venv_python(root)
    code = (
        "import sys; sys.path.insert(0, %r);"
        "from lib.org_tools_registry import served_names;"
        "print(' '.join(served_names(%r)))" % (str(root), role or None)
    )
    proc = subprocess.run(
        [str(venv) if venv.exists() else sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=root,
    )
    names = tuple(proc.stdout.split())
    if proc.returncode != 0 or not names:
        raise RuntimeError(
            "cxo_mcp_config: cannot read org tool names from "
            f"lib.org_tools_registry: {proc.stderr.strip().splitlines()[-1:] or ['no output']}"
        )
    return names


# The COS session (SomPong, unix user `sompong`) gets its own "org" server: runners/
# coo_mcp_server.py holds no hub credential and only talks to the COS gate's socket, and it serves
# only the worker tools CEO card Q-20261013-1948-4a33 gives SomPong (researcher, data_analyst,
# browser_operator). Its tool names come from the server itself, so the two cannot drift.
COO_ROLE = "coo"
COS_ROLE = "cos"
COO_ORG_MODULE = "runners.coo_mcp_server"
COS_ORG_MODULE = COO_ORG_MODULE


def _coo_tool_names(root: str) -> tuple[str, ...]:
    """coo_mcp_server.TOOL_NAMES. That module imports only the stdlib at load time, so it loads
    under the launcher's system python3 (unlike lib.org_tools_registry, see _org_tool_names)."""
    path = Path(root) / "runners" / "coo_mcp_server.py"
    spec = importlib.util.spec_from_file_location("_coo_mcp_server_names", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cxo_mcp_config: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return tuple(module.TOOL_NAMES)


_cos_tool_names = _coo_tool_names


WRAPPER_NAME = "with-org-db-env.sh"


def _is_windows() -> bool:
    return sys.platform == "win32"


def node_yaml_path() -> Path:
    """The host's node file (~/.config/mooniex/node.yaml, docs/design/org-mesh.md
    C1); $MOONIEX_NODE_YAML overrides it for tests."""
    return Path(
        os.environ.get("MOONIEX_NODE_YAML")
        or Path.home() / ".config" / "mooniex" / "node.yaml"
    )


_ORG_DB_KEY = re.compile(r"^org_db\s*:")


def _org_db_value(line: str) -> str:
    """Value of a top-level `org_db:` line, trailing ` # comment` removed."""
    value = line.split(":", 1)[1]
    return re.sub(r"\s+#.*$", "", value).strip()


def hub_is_live() -> bool:
    """True only when this host's node file has a top-level `org_db: hub` line.

    This is the per-host cutover switch. The env file alone is NOT the
    cutover: it exists on the Mac and on Contabo before it (it is the
    cutover's input), so keying on it would move every new session to the
    hub while the watchdog, hooks and CLI writes stay on state/tasks.db -- a
    split ledger, without the CEO's window. Any other value (`sqlite`,
    `hubx`, quoted), a commented-out line, a missing key or a missing file
    means "not live". stdlib line match, not yaml: this file runs under the
    system python3, where PyYAML is absent. The last `org_db:` line wins.
    """
    try:
        text = node_yaml_path().read_text(encoding="utf-8")
    except OSError:
        return False
    value = None
    for line in text.splitlines():
        if _ORG_DB_KEY.match(line):
            value = _org_db_value(line)
    return value == "hub"


def set_org_db(text: str, value: str | None) -> str:
    """`text` (a node file) with its `org_db:` line set to `value`, or removed
    when `value` is None. An existing line is replaced in place and further
    `org_db:` lines are dropped, so the key never appears twice; every other
    line (`host:` above all) is kept byte for byte. Idempotent."""
    out: list[str] = []
    placed = False
    for line in text.splitlines(keepends=True):
        if _ORG_DB_KEY.match(line):
            if value is not None and not placed:
                out.append(f"org_db: {value}\n")
                placed = True
            continue
        out.append(line)
    if value is not None and not placed:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(f"org_db: {value}\n")
    return "".join(out)


def org_db_wrapper(root: str) -> str | None:
    """Path of scripts/hub/with-org-db-env.sh when this host should start the
    org MCP server through it, else None (docs/design/tasks-db-hub.md §3.3).

    Wrapped only when ALL hold: the host's node file says `org_db: hub`
    (hub_is_live), the env file exists, the wrapper script exists, and the
    platform is not Windows (the wrapper is bash; winbox is W3.4).

    The wrapper sources the hub env file (ORG_DB_URL) at spawn time, so the
    secret reaches the server without landing in this generated config or in
    any tracked file. Only the env file's EXISTENCE is tested here: it is
    never opened, and nothing from it goes into `env`.
    """
    if _is_windows() or not hub_is_live():
        return None
    env_file = Path(
        os.environ.get("MOONIEX_ORG_DB_ENV")
        or Path.home() / ".config" / "mooniex" / "org-db.env"
    )
    wrapper = Path(root) / "scripts" / "hub" / WRAPPER_NAME
    if env_file.is_file() and wrapper.is_file():
        return str(wrapper)
    return None


# Windows has no bash, so winbox reaches the hub through the wrapper's leg b
# directly: `infisical_setup.py run Agents-Core prod --as winbox -- <command>`
# (W3.4, CEO 2026-10-03). There is never an org-db.env on winbox: the secret
# lives only in the environment of the process that needs it.
INFISICAL_SETUP_NAME = "infisical_setup.py"
WINDOWS_IDENTITY = "winbox"            # tools/infisical_setup.py self_host() on Windows
HUB_PROJECT = ("Agents-Core", "prod")  # where ORG_DB_URL lives (tasks-db-hub §3.3, leg b)


def _basename(path: str) -> str:
    """Last component of `path` on either separator (a Windows path read on a POSIX host)."""
    return re.split(r"[\\/]", path)[-1]


def _windows_cred_exists(identity: str) -> bool:
    """True when `identity`'s Infisical credential file exists where
    tools/infisical_setup.py read_cred looks on Windows: the machine file
    (%ProgramData%\\Infisical\\<id>.env) or option B's user file
    (%LOCALAPPDATA%\\MoonieX\\Infisical\\<id>.env, CEO 2026-10-02).

    Existence only: the file is never opened. An overridden INFISICAL_CRED_DIR
    (tests) turns the user file off unless INFISICAL_USER_CRED_DIR names one,
    the same rule infisical_setup.user_cred_path keeps, so a test can never
    fall back to a real credential.
    """
    machine_dir = os.environ.get("INFISICAL_CRED_DIR") or os.path.join(
        os.environ.get("ProgramData", r"C:\ProgramData"), "Infisical")
    user_dir = os.environ.get("INFISICAL_USER_CRED_DIR")
    if user_dir is None and "INFISICAL_CRED_DIR" not in os.environ:
        user_dir = os.path.join(
            os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local"),
            "MoonieX", "Infisical")
    return any(os.path.isfile(os.path.join(d, f"{identity}.env"))
               for d in (machine_dir, user_dir) if d)


def windows_hub_prefix(root: str) -> list[str] | None:
    """argv that starts a command with Agents-Core prod's secrets (ORG_DB_URL)
    on Windows, or None (docs/ops/node-dispatch.md, W3.4).

    Only when ALL hold: the platform is Windows, the node file says
    `org_db: hub` (hub_is_live, the same per-host switch as on the Mac and
    Contabo), the venv python and tools/infisical_setup.py exist, and this box
    holds winbox's credential file. On Windows `run` waits for its child and
    hands back the exit code, so a stdio MCP server keeps its pipes; it prints
    secret NAMES only, on stderr.
    """
    if not _is_windows() or not hub_is_live():
        return None
    python = _venv_python(root)
    setup = Path(root) / "tools" / INFISICAL_SETUP_NAME
    if not (python.exists() and setup.is_file() and _windows_cred_exists(WINDOWS_IDENTITY)):
        return None
    return [str(python), "-E", "-s", str(setup), "run", *HUB_PROJECT,
            "--as", WINDOWS_IDENTITY, "--"]


def hub_route(root: str) -> str:
    """How this host's org MCP server reaches the hub: `infisical` (Windows,
    windows_hub_prefix), `wrapper` (POSIX, org_db_wrapper) or `none`.
    windows/cxo-claude.ps1 asks through `--hub-route`, so the launcher and the
    generated config never disagree."""
    if _is_windows():
        return "infisical" if windows_hub_prefix(root) else "none"
    return "wrapper" if org_db_wrapper(root) else "none"


def wrap_org_entry(entry: dict, root: str) -> dict:
    """`entry` routed to the hub's secrets: through the env wrapper when
    org_db_wrapper() says so, on Windows through windows_hub_prefix().

    An entry that is already routed is returned as is: its command is the
    wrapper (a checkout where scripts/hub/cutover_flip.py once rewrote a
    template), or its args already run infisical_setup.py. Wrapping it twice
    would hand the wrapper itself to `exec`.
    """
    if _basename(entry["command"]) == WRAPPER_NAME:
        return entry
    if any(_basename(a) == INFISICAL_SETUP_NAME for a in entry.get("args", [])):
        return entry
    if _is_windows():
        prefix = windows_hub_prefix(root)
        if prefix is None:
            return entry
        return {**entry, "command": prefix[0],
                "args": [*prefix[1:], entry["command"], *entry.get("args", [])]}
    wrapper = org_db_wrapper(root)
    if wrapper is None:
        return entry
    return {**entry, "command": wrapper, "args": [entry["command"], *entry.get("args", [])]}


def _build(name: str, root: str, role: str = "") -> dict | None:
    """Return the MCP entry for `name`, or None when it isn't installed here."""
    if name == "org":
        # PYTHONPATH, not only "cwd": Claude Code 2.1.296 starts a stdio server in the SESSION's
        # cwd and does not apply the entry's "cwd", so `-m runners.<server>` from SomPong's
        # Projects/MoonieX/SomPong could not import `runners` and the org server closed at start
        # (CONNECTION_CLOSED, SomPong restart 2026-10-14 10:04 TH).
        python = _venv_python(root)
        if not python.exists():
            return None
        if role in (COO_ROLE, COS_ROLE):
            # No hub credential anywhere in this process tree: not wrapped (COO_ORG_MODULE above).
            return {
                "command": str(python),
                "args": ["-m", COO_ORG_MODULE],
                "cwd": root,
                "env": {"PYTHONUNBUFFERED": "1", "PYTHONPATH": root},
            }
        return wrap_org_entry(
            {
                "command": str(python),
                "args": ["-m", "runners.cto_mcp_server"],
                "cwd": root,
                "env": {"PYTHONUNBUFFERED": "1", "PYTHONPATH": root},
            },
            root,
        )

    if name == "lungnote":
        if not Path(LUNGNOTE_MCP_JS).is_file():
            return None
        return {
            "type": "stdio",
            "command": LUNGNOTE_MCP_NODE,
            "args": [LUNGNOTE_MCP_JS],
            "env": {},
        }

    if name == "mooniex-coord":
        if not Path(MOONIEX_COORD_MCP_JS).is_file():
            return None
        return {
            "type": "stdio",
            "command": "node",
            "args": [MOONIEX_COORD_MCP_JS],
            "env": {},
        }

    if name == "supabase":
        # --read-only is what makes execute_sql safe to pre-approve in
        # SERVER_TOOLS: the server refuses writes, so the guarantee is
        # enforced server-side instead of by prompt fatigue. A session that
        # genuinely needs to write sets CXO_SUPABASE_WRITE=1, which drops the
        # flag AND (because execute_sql is then a write vector) should be
        # paired with a deliberate look at what it is about to run.
        read_only = os.environ.get("CXO_SUPABASE_WRITE") != "1"
        # No PAT in the env: use Supabase's hosted server with OAuth, so no
        # token sits on disk (2026-10-02: two PATs were found in plaintext in
        # .claude/settings.local.json and removed). The CEO signs in once
        # through /mcp; Claude Code keeps the OAuth token in the keychain.
        if not os.environ.get("SUPABASE_ACCESS_TOKEN"):
            url = (
                f"https://mcp.supabase.com/mcp?project_ref={SUPABASE_PROJECT_REF}"
                "&features=database"
            )
            if read_only:
                url += "&read_only=true"
            return {"type": "http", "url": url}
        if not shutil.which("mcp-server-supabase"):
            return None
        args = [f"--project-ref={SUPABASE_PROJECT_REF}", "--features=database"]
        if read_only:
            args.append("--read-only")
        # Token left unexpanded on purpose — Claude Code resolves ${VAR} against
        # the session env. Only a machine that exports a PAT (from Infisical,
        # never a settings file) takes this branch.
        return {
            "command": "mcp-server-supabase",
            "args": args,
            "env": {"SUPABASE_ACCESS_TOKEN": "${SUPABASE_ACCESS_TOKEN}"},
        }

    if name == "meta-ads-135":
        if not shutil.which("meta-ads-mcp"):
            return None
        return {
            "type": "stdio",
            "command": "meta-ads-mcp",
            "args": [],
            "env": {
                "META_ADS_ACCESS_TOKEN": "${META_ADS_ACCESS_TOKEN}",
                "META_AD_ACCOUNT_ID": "1374787969502492",
            },
        }

    if name == "meigen":
        if not shutil.which("npx"):
            return None
        return {"command": "npx", "args": ["-y", "meigen@1.3.3"]}

    return None


def _names_for(role: str, explicit: str = "") -> list[str]:
    """Server names for `role`, or exactly `explicit` when given.

    --servers is the borrow path (scripts/mcp-borrow.sh): one throwaway
    session gets one server and nothing else, so the role tables and the
    CXO_EXTRA/SKIP env pair are bypassed entirely — a borrow must be
    reproducible regardless of what the calling shell exports.
    """
    if explicit:
        names = [n.strip() for n in explicit.split(",") if n.strip()]
    else:
        names = list(ROLE_SERVERS.get(role, BASE_SERVERS))
        for extra in os.environ.get("CXO_EXTRA_MCP", "").split(","):
            extra = extra.strip()
            if extra and extra not in names:
                names.append(extra)
        skip = {s.strip() for s in os.environ.get("CXO_SKIP_MCP", "").split(",") if s.strip()}
        names = [n for n in names if n not in skip]
    _check_cawo_mcp(role, names)
    return names


def _check_cawo_mcp(role: str, servers: list[str]) -> None:
    repo_root = str(Path(__file__).resolve().parents[2])
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from lib import cawo_policy
    cawo_policy.check_mcp_servers(role, servers)


def _allowed_for(servers: list[str], root: str, builtins: bool = True,
                 role: str = "") -> list[str]:
    """--allowed-tools entries for exactly the servers that got emitted.
    `role`: the session's role, so a Project Head's org list leaves out the
    tools its server withholds; "" reads CXO_ROLE from the env."""
    tools: list[str] = []
    for name in servers:
        base = SERVER_TOOLS.get(name, ())
        if name == "org":
            base = _cos_tool_names(root) if role in (COO_ROLE, COS_ROLE) else _org_tool_names(root, role)
        tools += [f"mcp__{name}__{t}" for t in base]
    if builtins:
        tools += list(BUILTIN_TOOLS)
    return tools


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", default="")
    ap.add_argument("--servers", default="", help="explicit comma list; ignores --role")
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument(
        "--print-allowed",
        action="store_true",
        help="print the matching --allowed-tools list to stdout instead of writing --out",
    )
    ap.add_argument(
        "--no-builtins",
        action="store_true",
        help="with --print-allowed, omit Read/Grep/Glob/Bash (borrow sessions want MCP only)",
    )
    ap.add_argument(
        "--hub-route",
        action="store_true",
        help="print how the org MCP server reaches the hub here (infisical / wrapper / none) and exit",
    )
    args = ap.parse_args()
    if args.hub_route:
        print(hub_route(args.root))
        return 0
    if not args.role and not args.servers:
        ap.error("one of --role or --servers is required")
    if not args.out and not args.print_allowed:
        ap.error("one of --out or --print-allowed is required")

    servers: dict[str, dict] = {}
    missing: list[str] = []
    for name in _names_for(args.role, args.servers):
        entry = _build(name, args.root, args.role)
        if entry is None:
            missing.append(name)
        else:
            servers[name] = entry

    # A role launch without org is a broken session; an explicit --servers
    # borrow has no such requirement (it may be meigen-only), but it must
    # still resolve to at least one real server rather than an empty config.
    if not args.servers and "org" not in servers:
        print(
            f"cxo_mcp_config: org MCP server unavailable "
            f"({_venv_python(args.root)} missing) — refusing to launch",
            file=sys.stderr,
        )
        return 1
    if not servers:
        print(
            f"cxo_mcp_config: none of the requested servers are installed here "
            f"({','.join(missing)})",
            file=sys.stderr,
        )
        return 1

    if args.print_allowed:
        print(" ".join(_allowed_for(list(servers), args.root, not args.no_builtins,
                                    role=args.role)))
        return 0

    Path(args.out).write_text(
        json.dumps({"mcpServers": servers}, indent=2) + "\n", encoding="utf-8")
    print(
        f"cxo_mcp_config: role={args.role or args.servers} servers={','.join(servers)}"
        + (f" skipped(not installed)={','.join(missing)}" if missing else ""),
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
