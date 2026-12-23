#!/usr/bin/env python3
"""Guards for the per-role MCP split (audit 2026-08-07).

Three defects motivated this file, and each one has a test here that fails if
it comes back:

  G1  A role loaded servers whose tools were NOT on --allowed-tools. Both
      launchers carried a hand-copied string naming org + lungnote only, while
      role cto also loaded supabase — so supabase paid its process and schema
      cost on every launch, then prompted on every call. Fixed by deriving
      --allowed-tools from the same generator that emits the server set.
  G2  mooniex-coord sat in BASE_SERVERS for every role on the strength of 2
      calls out of 6,478 logged. Fixed by making it opt-in.
  G3  CXO_EXTRA_MCP / CXO_SKIP_MCP were documented per-launch overrides that
      silently did nothing through spawn-cto.sh / spawn-cxo.sh, because
      osascript `write text` starts a fresh login shell that does not inherit
      the caller's exports. Fixed by re-exporting them inside CHAT_CMD.

Also pinned: supabase runs --read-only by default (the only reason execute_sql
is safe to pre-approve), and the org tool names come from lib/org_tools_registry
so the shell launchers cannot fall behind the registry the way test_tool_parity's
three Python surfaces cannot.

Run via:  python scripts/test_mcp_role_config.py
     or:  pytest scripts/test_mcp_role_config.py
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))

import cxo_mcp_config as cfg  # noqa: E402

GEN = str(ROOT / "scripts" / "lib" / "cxo_mcp_config.py")
LAUNCHERS = ("scripts/cto-claude.sh", "scripts/cxo-claude.sh")
SPAWNERS = ("scripts/spawn-cto.sh", "scripts/spawn-cxo.sh")

_failures = 0


@functools.lru_cache(maxsize=1)
def _effective_root() -> Path:
    """--root to hand cxo_mcp_config.py: real ROOT on a dev Mac that already
    has a `.venv` there, else a throwaway stand-in (GH #57 — a worktree or a
    fresh CI checkout has none, and cxo_mcp_config.py correctly *refuses* a
    role launch without org's venv python, so every --print-allowed call
    would fail here for real). The stand-in mirrors ROOT one level deep via
    symlinks (so lib.org_tools_registry and everything it transitively
    imports still resolve to the real files), plus a stub `.venv` built from
    sys.prefix — the interpreter already running this test, which has this
    same requirements.txt installed, in CI same as here.

    Symlinking straight to sys.executable is NOT enough: CPython resolves
    that symlink fully before searching for pyvenv.cfg, lands on the real
    install (e.g. Homebrew's), finds no pyvenv.cfg next to it, and silently
    falls back to that install's OWN site-packages — so the subprocess
    "succeeds" but can't import anything this project's requirements.txt put
    in the venv (measured: `ModuleNotFoundError: No module named 'yaml'`).
    Mirroring bin/*python*, pyvenv.cfg and lib/ one level under a directory
    literally named `.venv` is what makes CPython's own pyvenv.cfg lookup
    (one directory above whichever `bin/python*` got invoked) land on the
    real config, so sys.prefix — and therefore site-packages — resolves
    correctly. Never writes into the real venv, only reads it to symlink."""
    if (ROOT / ".venv" / "bin" / "python").exists():
        return ROOT
    stub = Path(tempfile.mkdtemp(prefix="cxo-mcp-root-"))
    for entry in ROOT.iterdir():
        if entry.name in (".venv", ".git"):
            continue
        (stub / entry.name).symlink_to(entry)
    prefix = Path(sys.prefix)
    venv_dir = stub / ".venv"
    venv_bin = venv_dir / "bin"
    venv_bin.mkdir(parents=True)
    for exe in (prefix / "bin").glob("python*"):
        (venv_bin / exe.name).symlink_to(exe)
    if not (venv_bin / "python").exists():
        (venv_bin / "python").symlink_to(sys.executable)
    cfg_file = prefix / "pyvenv.cfg"
    if cfg_file.exists():
        (venv_dir / "pyvenv.cfg").symlink_to(cfg_file)
    lib_dir = prefix / "lib"
    if lib_dir.exists():
        (venv_dir / "lib").symlink_to(lib_dir)
    return stub


def _mark(ok: bool, msg: str) -> None:
    global _failures
    if not ok:
        _failures += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {msg}")


def _gen(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run the generator with the system python3, exactly as the launchers do."""
    return subprocess.run(
        ["python3", GEN, "--root", str(_effective_root()), *args],
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    )


def _allowed(role: str) -> list[str]:
    proc = _gen("--role", role, "--print-allowed")
    assert proc.returncode == 0, f"--print-allowed failed for {role}: {proc.stderr}"
    return proc.stdout.split()


def test_g2_coord_is_opt_in() -> None:
    print("G2: mooniex-coord is opt-in, not in every role")
    _mark("mooniex-coord" not in cfg.BASE_SERVERS, "not in BASE_SERVERS")
    for role, servers in cfg.ROLE_SERVERS.items():
        _mark("mooniex-coord" not in servers, f"not in ROLE_SERVERS[{role}]")
    _mark("mooniex-coord" not in cfg._names_for("cto"), "absent from role cto by default")
    # Demotion, not removal: opt-in has to actually work.
    os.environ["CXO_EXTRA_MCP"] = "mooniex-coord"
    try:
        _mark(
            "mooniex-coord" in cfg._names_for("cto"),
            "CXO_EXTRA_MCP=mooniex-coord brings it back",
        )
    finally:
        del os.environ["CXO_EXTRA_MCP"]


def test_g1_allowed_matches_servers() -> None:
    print("G1: the allowlist names exactly the servers that got loaded")
    for role in sorted(cfg.ROLE_SERVERS):
        allowed = _allowed(role)
        # A server whose binary is missing on this box is skipped, and its
        # tools must be skipped with it.
        emitted = [n for n in cfg._names_for(role) if cfg._build(n, str(_effective_root()))]
        named = {t.split("__")[1] for t in allowed if t.startswith("mcp__")}
        _mark(
            named == set(emitted),
            f"{role}: {sorted(named)} == emitted {sorted(emitted)}",
        )
        for builtin in cfg.BUILTIN_TOOLS:
            _mark(builtin in allowed, f"{role}: keeps built-in {builtin}")


def test_org_tools_come_from_registry() -> None:
    print("org tool names are the registry's, not a copy")
    sys.path.insert(0, str(ROOT))
    from lib.org_tools_registry import served_names  # noqa: PLC0415

    # served_names(): the registry, less the envelope-mail tools while
    # ORG_MAIL_ENVELOPE is off in this env (the allowlist subprocess inherits it)
    expected = {f"mcp__org__{n}" for n in served_names()}
    got = {t for t in _allowed("cto") if t.startswith("mcp__org__")}
    _mark(got == expected, f"all {len(expected)} served registry tools present, no extras")


def test_launchers_derive_allowed() -> None:
    print("G1: neither launcher hardcodes a tool list any more")
    for rel in LAUNCHERS:
        text = (ROOT / rel).read_text()
        # cxo-claude.sh takes the shared part from ph-prepare.sh, which it sources.
        if '. "$ROOT/scripts/lib/ph-prepare.sh"' in text:
            text += (ROOT / "scripts/lib/ph-prepare.sh").read_text()
        # Capture to end-of-line, not to the next quote: the derived form nests
        # quotes ("$ROOT/...") and a [^"]* group would truncate before the flag
        # this test is looking for, passing the "no hand-copied names" check for
        # the wrong reason.
        m = re.search(r"^ALLOWED=(.*)$", text, re.M)
        _mark(m is not None, f"{rel}: has an ALLOWED assignment")
        if m:
            body = m.group(1)
            _mark(
                "cxo_mcp_config.py" in body and "--print-allowed" in body,
                f"{rel}: ALLOWED is derived from the generator",
            )
            _mark(
                "mcp__org__wiki_read" not in body,
                f"{rel}: no hand-copied tool names remain",
            )


def test_g3_spawn_forwards_env() -> None:
    print("G3: spawn scripts forward per-launch env into the new login shell")
    for rel in SPAWNERS:
        text = (ROOT / rel).read_text()
        _mark("ENV_PREFIX" in text, f"{rel}: builds ENV_PREFIX")
        # What G3 protects is that the overrides reach the process at all,
        # given that osascript starts a fresh login shell inheriting none of
        # the caller's exports. WHERE they are re-exported is free: the
        # original fix inlined them in CHAT_CMD; since the tmux mirror landed
        # (2026-08-07) the tab runs `tmux new-session ... bash <run file>` and
        # the exports live in that run file. Both put them in front of the
        # launcher inside the new shell, so accept either shape instead of
        # pinning one and failing the next refactor for a reason that has
        # nothing to do with the gap.
        _mark(
            re.search(r'\$\{ENV_PREFIX\}export', text) is not None,
            f"{rel}: ENV_PREFIX is re-exported into the command the new shell runs",
        )
        for var in ("CXO_EXTRA_MCP", "CXO_SKIP_MCP", "CXO_STRICT_MCP"):
            _mark(var in text, f"{rel}: forwards {var}")

        # Execute the real loop text out of the script, so this tests shipped
        # code rather than a paraphrase. Extracting beats invoking spawn-cto.sh,
        # which would take locks and open an iTerm window.
        loop = re.search(r"(ENV_PREFIX=\"\"\nfor v in .*?\ndone)", text, re.S)
        _mark(loop is not None, f"{rel}: ENV_PREFIX loop is extractable")
        if loop:
            proc = subprocess.run(
                ["bash", "-uc", loop.group(1) + '\nprintf "%s" "$ENV_PREFIX"'],
                capture_output=True,
                text=True,
                env={**os.environ, "CXO_EXTRA_MCP": "meigen", "CXO_SKIP_MCP": ""},
            )
            out = proc.stdout
            _mark(
                "export CXO_EXTRA_MCP=meigen &&" in out,
                f"{rel}: loop exports a set var ({out.strip() or '<empty>'})",
            )
            _mark("CXO_SKIP_MCP" not in out, f"{rel}: loop skips an empty var")


def test_supabase_oauth_when_no_pat() -> None:
    print("supabase without a PAT in env = hosted OAuth server, read-only")
    saved = os.environ.pop("SUPABASE_ACCESS_TOKEN", None)
    try:
        entry = cfg._build("supabase", str(ROOT))
        _mark(entry is not None and entry.get("type") == "http", "no PAT -> http entry")
        url = (entry or {}).get("url", "")
        _mark(url.startswith("https://mcp.supabase.com/mcp?"), "hosted Supabase URL")
        _mark(f"project_ref={cfg.SUPABASE_PROJECT_REF}" in url, "scoped to one project")
        _mark("read_only=true" in url, "read_only=true by default")
        _mark("env" not in (entry or {}) and "headers" not in (entry or {}), "no token in the entry")
        os.environ["CXO_SUPABASE_WRITE"] = "1"
        try:
            _mark("read_only" not in cfg._build("supabase", str(ROOT))["url"],
                  "CXO_SUPABASE_WRITE=1 drops read_only")
        finally:
            del os.environ["CXO_SUPABASE_WRITE"]
    finally:
        if saved is not None:
            os.environ["SUPABASE_ACCESS_TOKEN"] = saved


def test_supabase_read_only_by_default() -> None:
    print("supabase is read-only unless explicitly told otherwise")
    saved = os.environ.get("SUPABASE_ACCESS_TOKEN")
    os.environ["SUPABASE_ACCESS_TOKEN"] = "synthetic-not-a-token"
    try:
        _check_supabase_stdio_read_only()
    finally:
        if saved is None:
            del os.environ["SUPABASE_ACCESS_TOKEN"]
        else:
            os.environ["SUPABASE_ACCESS_TOKEN"] = saved


def _check_supabase_stdio_read_only() -> None:
    entry = cfg._build("supabase", str(_effective_root()))
    if entry is None:
        _mark(True, "supabase CLI not installed here — skipped")
        return
    _mark("--read-only" in entry["args"], "default args carry --read-only")
    allowed = _allowed("cto")
    _mark(
        "mcp__supabase__execute_sql" in allowed,
        "execute_sql is pre-approved (safe only because of --read-only)",
    )
    _mark(
        "mcp__supabase__apply_migration" not in allowed,
        "apply_migration stays off the allowlist",
    )
    os.environ["CXO_SUPABASE_WRITE"] = "1"
    try:
        _mark(
            "--read-only" not in cfg._build("supabase", str(ROOT))["args"],
            "CXO_SUPABASE_WRITE=1 drops --read-only",
        )
    finally:
        del os.environ["CXO_SUPABASE_WRITE"]


def test_borrow_mode() -> None:
    print("--servers borrow mode is isolated from role config and env")
    os.environ["CXO_EXTRA_MCP"] = "supabase"
    try:
        _mark(
            cfg._names_for("", "meigen") == ["meigen"],
            "explicit --servers ignores CXO_EXTRA_MCP",
        )
    finally:
        del os.environ["CXO_EXTRA_MCP"]
    proc = _gen("--servers", "lungnote", "--print-allowed", "--no-builtins")
    tools = proc.stdout.split()
    if cfg._build("lungnote", str(_effective_root())) is None:
        _mark(True, "lungnote not installed — skipping non-empty allowlist test")
    else:
        _mark(proc.returncode == 0 and bool(tools), "borrow allowlist is non-empty")
        _mark(
            all(t.startswith("mcp__lungnote__") for t in tools),
            "--no-builtins yields MCP tools only (no Read/Bash)",
        )
if __name__ == "__main__":
    for fn in (
        test_g2_coord_is_opt_in,
        test_g1_allowed_matches_servers,
        test_org_tools_come_from_registry,
        test_launchers_derive_allowed,
        test_g3_spawn_forwards_env,
        test_supabase_oauth_when_no_pat,
        test_supabase_read_only_by_default,
        test_borrow_mode,
    ):
        fn()
        print()
    print(f"{'FAILED' if _failures else 'OK'} — {_failures} failure(s)")
    sys.exit(1 if _failures else 0)
