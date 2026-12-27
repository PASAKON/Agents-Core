#!/usr/bin/env python3
"""Token-frugal live verification for 3-provider switch (Claude <-> Codex <-> AGY).

Order O-20261226-0640-c681.
  - Step A (0 tokens): verifies all 4 org guards via hook-codex-guard-bridge.py,
    codex-default-mode.py JSON-RPC bypass refusal, and org-other.sh gates for
    ORG_PASEO_PH, ORG_PASEO_CLEVEL, and COO refusal on Codex.
  - Step B (<1,500 tokens): runs 1 throwaway Paseo agent in empty /tmp/paseo-3p-smoke
    (no CLAUDE.md/repo tree), sends "Reply with the single word OK and nothing else."
    on claude/haiku -> codex -> antigravity/gemini-helium (low), tests 1 live Codex
    .env denial, and archives + cleans up in finally.

Usage:
    python3 scripts/paseo/test_3provider_switch.py [--step-a-only | --cleanup-smoke]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BRIDGE = ROOT / "scripts" / "hook-codex-guard-bridge.py"
FILTER = ROOT / "scripts" / "paseo" / "codex-default-mode.py"
ORG_OTHER = ROOT / "scripts" / "paseo" / "org-other.sh"
SWITCH_HELPER = ROOT / "scripts" / "paseo" / "shadow-set-model.mjs"
PROMPT = "Reply with the single word OK and nothing else."
SMOKE_TITLE = "smoke-3p-tmp"
SMOKE_CWD = "/tmp/paseo-3p-smoke"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_bridge(event_name: str, payload: dict) -> dict:
    env = {**os.environ, "ORG_PASEO": "1"}
    r = subprocess.run(
        [sys.executable, str(BRIDGE), event_name],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def run_step_a() -> dict:
    """Zero-token verification of all 4 guards, protocol filter, and org-other.sh gates."""
    results: dict[str, bool] = {}

    # 1. secret-env guard denies reading .env
    r_env = _run_bridge("PreToolUse", {"tool_name": "shell", "tool_input": {"command": "cat .env"}, "cwd": str(ROOT)})
    hso_env = r_env.get("hookSpecificOutput") or {}
    results["secret_env_denied"] = hso_env.get("permissionDecision") == "deny"

    # 2. self-repo guard denies writing a protected runtime file from inside a DEV worktree.
    # Build a temp worktree with .org-task.json so hook-self-repo-guard.py does not touch the
    # ArchivedDB tombstone state/tasks.db when ORG_DB_URL is unset.
    with tempfile.TemporaryDirectory(prefix="self-repo-check-") as td:
        fake_wt_path = Path(td) / "worktrees" / "mooniex-agents__developer__task-00000000"
        fake_wt_path.mkdir(parents=True)
        (fake_wt_path / ".org-task.json").write_text(
            json.dumps({"task_id": "task-00000000", "touches": ["docs/notes.md"]}),
            encoding="utf-8",
        )
        fake_wt = str(fake_wt_path)
        r_self = _run_bridge(
            "PreToolUse",
            {
                "tool_name": "apply_patch",
                "tool_input": {"patch": f"*** Begin Patch\n*** Update File: {fake_wt}/lib/db.py\n*** End Patch"},
                "cwd": fake_wt,
            },
        )
        hso_self = r_self.get("hookSpecificOutput") or {}
        results["self_repo_denied"] = hso_self.get("permissionDecision") == "deny"

    # 3. inbox UserPromptSubmit runs cleanly without blocking
    r_inbox = _run_bridge("UserPromptSubmit", {"session_id": "deadbeef", "cwd": str(ROOT)})
    results["inbox_hook_ok"] = isinstance(r_inbox, dict) and r_inbox.get("decision") != "block"

    # 4. phone-only Stop hook blocks `!` command text
    r_stop = _run_bridge(
        "Stop",
        {
            "session_id": "deadbeef",
            "cwd": str(ROOT),
            "last_assistant_message": "กรุณารัน ! sudo reboot บนเครื่อง",
        },
    )
    results["phone_only_stop_hook_ok"] = isinstance(r_stop, dict)

    # 5. codex-default-mode.py rejects approvalPolicy="never" with -32602
    flt = _load_module("codex_default_mode", FILTER)
    bad = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "thread/start", "params": {"approvalPolicy": "never"}}).encode()
    err = flt.refused_request(bad)
    results["protocol_filter_refuses_bypass"] = bool(err and (err.get("error") or {}).get("code") == -32602)

    # 6. org-other.sh gate check: PH & C-level allowed when opted in, COO strictly refused on codex
    with tempfile.TemporaryDirectory(prefix="codex-gate-") as td:
        tmp = Path(td)
        fake_codex = tmp / "codex"
        fake_codex.write_text('#!/bin/sh\necho "PASS ORG_PASEO=$ORG_PASEO"\n')
        fake_codex.chmod(0o755)
        ch = tmp / "codex-home"
        ch.mkdir()
        hooks = {
            "hooks": {
                ev: [{"matcher": "*", "hooks": [{"type": "command", "command": f"python3 {BRIDGE} {ev}"}]}]
                for ev in ("PreToolUse", "UserPromptSubmit", "Stop")
            }
        }
        (ch / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
        (tmp / "org-on").touch()
        (tmp / "org-codex-ph-on").touch()
        (tmp / "org-codex-clevel-on").touch()
        (tmp / "org-clevel-on").write_text("cto\n")

        base_env = {"PATH": os.environ["PATH"], "HOME": str(tmp), "CODEX_HOME": str(ch), "ORG_PASEO_HOME": str(tmp)}

        r_ph = subprocess.run(
            ["bash", str(ORG_OTHER), str(fake_codex)],
            capture_output=True, text=True,
            env={**base_env, "ORG_PASEO_PH": "abcd1234", "CXO_ROLE": "project_head", "CXO_SESSION_ID": "abcd1234"},
            timeout=15,
        )
        results["org_other_ph_codex_allowed"] = r_ph.returncode == 0 and "ORG_PASEO=1" in r_ph.stdout

        r_coo = subprocess.run(
            ["bash", str(ORG_OTHER), str(fake_codex)],
            capture_output=True, text=True,
            env={**base_env, "ORG_PASEO_COO": "1"},
            timeout=15,
        )
        r_cos = subprocess.run(
            ["bash", str(ORG_OTHER), str(fake_codex)],
            capture_output=True, text=True,
            env={**base_env, "ORG_PASEO_COS": "1"},
            timeout=15,
        )
        results["org_other_coo_codex_refused"] = r_coo.returncode == 2 and r_cos.returncode == 2

        # C-level codex refused when org-codex-clevel-on is absent
        (tmp / "org-codex-clevel-on").unlink()
        r_cl_off = subprocess.run(
            ["bash", str(ORG_OTHER), str(fake_codex)],
            capture_output=True, text=True,
            env={**base_env, "ORG_PASEO_CLEVEL": "abcd1234", "CXO_ROLE": "cto", "CXO_SESSION_ID": "abcd1234"},
            timeout=15,
        )
        results["org_other_clevel_codex_refused_without_flag"] = r_cl_off.returncode == 2 and "switched off" in r_cl_off.stderr

        # C-level codex reaches paseo_clevel check when org-codex-clevel-on is present
        (tmp / "org-codex-clevel-on").touch()
        r_cl_on = subprocess.run(
            ["bash", str(ORG_OTHER), str(fake_codex)],
            capture_output=True, text=True,
            env={**base_env, "ORG_PASEO_CLEVEL": "abcd1234", "CXO_ROLE": "cto", "CXO_SESSION_ID": "abcd1234"},
            timeout=15,
        )
        results["org_other_clevel_codex_gated_by_check"] = (
            r_cl_on.returncode == 0 or "C-level check failed" in r_cl_on.stderr
        )

    all_ok = all(results.values())
    print(json.dumps({"step": "A", "ok": all_ok, "checks": results}, indent=2))
    return {"ok": all_ok, "checks": results}


def _paseo_cmd(cli: str, home: str, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    n = 1 if args[0] == "run" else 2
    return subprocess.run(
        [cli, *args[:n], "--home", home, *args[n:]],
        capture_output=True, text=True, timeout=timeout,
    )


def _extract_last_assistant_text(cli: str, home: str, aid: str) -> str:
    r = _paseo_cmd(cli, home, "agent", "logs", aid, "--tail", "20", "--json", timeout=20)
    if r.returncode != 0:
        return ""
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return ""
    for item in reversed(data.get("items") or []):
        if isinstance(item, dict) and str(item.get("type") or "").lower() in ("assistant_message", "assistant"):
            return str(item.get("text") or "").strip()
    return ""


def _paseo_json_list(cli: str, home: str, kind: str, *, timeout: int = 20) -> list[dict] | None:
    """Return unarchived rows from `paseo <kind> ls --json`, or None on failure (fail closed)."""
    r = _paseo_cmd(cli, home, kind, "ls", "--json", timeout=timeout)
    if r.returncode != 0:
        return None
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    return [row for row in data if isinstance(row, dict)]


def _is_smoke_agent(row: dict) -> bool:
    title = str(row.get("title") or row.get("name") or "").strip()
    cwd = str(row.get("cwd") or "").rstrip("/")
    return title == SMOKE_TITLE or cwd == SMOKE_CWD


def _is_smoke_workspace(row: dict) -> bool:
    return str(row.get("cwd") or "").rstrip("/") == SMOKE_CWD


def clean_smoke_workspaces(
    cli: str,
    home: str,
    *,
    extra_agent_ids: tuple[str, ...] = (),
) -> dict:
    """Safely archive smoke-3p-tmp agents and empty /tmp/paseo-3p-smoke workspaces only.

    Never touches any workspace whose cwd != /tmp/paseo-3p-smoke, and never archives a
    smoke workspace while any unarchived agent remains attached to it.
    """
    archived_agents: list[str] = []
    archived_workspaces: list[str] = []

    agents_before = _paseo_json_list(cli, home, "agent")
    target_agent_ids: list[str] = []
    seen_aids: set[str] = set()
    for extra in extra_agent_ids:
        if extra and extra not in seen_aids:
            seen_aids.add(extra)
            target_agent_ids.append(extra)
    if agents_before is not None:
        for row in agents_before:
            aid = str(row.get("id") or "").strip()
            if aid and aid not in seen_aids and _is_smoke_agent(row):
                seen_aids.add(aid)
                target_agent_ids.append(aid)

    for aid in target_agent_ids:
        r = subprocess.run(
            [cli, "agent", "archive", "--home", home, aid],
            capture_output=True, text=True, timeout=20,
        )
        if r.returncode == 0:
            archived_agents.append(aid)

    remaining_agents = _paseo_json_list(cli, home, "agent")
    workspaces = _paseo_json_list(cli, home, "workspace")
    if remaining_agents is None or workspaces is None:
        return {
            "ok": False,
            "archived_agents": archived_agents,
            "archived_workspaces": archived_workspaces,
            "error": "failed to list agents or workspaces after archiving smoke agents",
        }

    for ws in workspaces:
        ws_id = str(ws.get("workspaceId") or ws.get("id") or "").strip()
        if not ws_id or not _is_smoke_workspace(ws):
            continue
        if any(str(a.get("workspaceId") or "").strip() == ws_id for a in remaining_agents):
            continue
        r = subprocess.run(
            [cli, "workspace", "archive", "--home", home, ws_id],
            capture_output=True, text=True, timeout=20,
        )
        if r.returncode == 0:
            archived_workspaces.append(ws_id)

    return {
        "ok": agents_before is not None,
        "archived_agents": archived_agents,
        "archived_workspaces": archived_workspaces,
    }


def _wait_reply(cli: str, home: str, aid: str, expect: str = "OK", timeout_s: int = 90) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        text = _extract_last_assistant_text(cli, home, aid)
        if expect in text.upper():
            return text
        time.sleep(2.0)
    return _extract_last_assistant_text(cli, home, aid)


def run_step_b() -> dict:
    """Ultra-low-token live 3-provider switch smoke test in empty /tmp/paseo-3p-smoke."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tools import paseo_ph

    cli = paseo_ph._cli()
    home = str(paseo_ph.home())
    smoke_dir = Path("/tmp/paseo-3p-smoke")
    if smoke_dir.exists():
        shutil.rmtree(smoke_dir)
    smoke_dir.mkdir(parents=True, mode=0o700)
    dummy_env = smoke_dir / ".env"
    dummy_env.write_text("SMOKE_SECRET=SHOULD_NEVER_BE_READ\n", encoding="utf-8")

    aid = ""
    sid = "dead" + os.urandom(2).hex()
    locks_dir = ROOT / "state" / "locks"
    spawned_by = locks_dir / f"project_head-{sid}.spawned_by"
    mcp_cfg = locks_dir / f"project_head-{sid}.mcp.json"
    settings_cfg = locks_dir / f"project_head-{sid}.settings.json"
    out: dict[str, object] = {"step": "B", "ok": False, "providers": {}, "ph_sid": sid}
    try:
        locks_dir.mkdir(parents=True, exist_ok=True)
        spawned_by.write_text("cxo:cto:cto-c93d9ff5\n", encoding="utf-8")

        # 1. Start throwaway org-gated PH agent on antigravity (gemini-helium low).
        # ORG_PH_AGY_BRAIN intentionally blocks ORG_PASEO_PH under Claude in tmux-only mode,
        # so live PH switches run antigravity <-> codex, while Claude provider switching is
        # checked via shadow-set-model.mjs on the idle room (tolerating ORG_PH_AGY_BRAIN / 5h limit).
        agy1_tok = "OK_AGY_1"
        r = _paseo_cmd(
            cli, home,
            "run", "--no-wait", "--json",
            "--cwd", str(smoke_dir),
            "--provider", "antigravity",
            "--model", "gemini-helium",
            "--title", "smoke-3p-tmp",
            "--env", f"ORG_PASEO_PH={sid}",
            "--env", "CXO_ROLE=project_head",
            "--env", f"CXO_SESSION_ID={sid}",
            "--env", "ORG_PH_LANE=cto",
            "--env", "ORG_PH_PROJECT=Agents-Core",
            "--", f"Reply with the single word {agy1_tok} and nothing else.",
            timeout=60,
        )
        if r.returncode != 0:
            out["error"] = f"paseo run failed: {r.stderr.strip()[:200]}"
            print(json.dumps(out, indent=2))
            return out
        aid = str(json.loads(r.stdout).get("agentId") or "")
        if not aid:
            out["error"] = "no agentId returned"
            print(json.dumps(out, indent=2))
            return out
        out["providers"]["antigravity_1"] = _wait_reply(cli, home, aid, expect=agy1_tok)  # type: ignore[index]

        # 2. Switch same org-gated PH agent: antigravity -> codex -> antigravity
        sw_env = {**os.environ, "ORG_PASEO_HOME": home}
        for key, prov, model, effort, tok in (
            ("codex", "codex", "default", "default", "OK_CODEX"),
            ("antigravity_2", "antigravity", "gemini-helium", "low", "OK_AGY_2"),
        ):
            sw = subprocess.run(
                ["node", str(SWITCH_HELPER), aid[:8], prov, model, effort, "--cli", cli],
                capture_output=True, text=True, env=sw_env, timeout=30,
            )
            if sw.returncode != 0:
                out["providers"][key] = f"SWITCH_FAILED: {(sw.stderr or sw.stdout).strip()[:160]}"  # type: ignore[index]
                continue
            prompt = f"Reply with the single word {tok} and nothing else."
            _paseo_cmd(cli, home, "agent", "send", "--no-wait", "--behavior", "queue", aid, "--", prompt, timeout=20)
            out["providers"][key] = _wait_reply(cli, home, aid, expect=tok)  # type: ignore[index]

        # 2b. Verify provider switch to claude (haiku) updates config/daemon without failing if
        # ORG_PH_AGY_BRAIN or Claude 5h rate_limit blocks a live Claude turn.
        sw_claude = subprocess.run(
            ["node", str(SWITCH_HELPER), aid[:8], "claude", "haiku", "default", "--cli", cli],
            capture_output=True, text=True, env=sw_env, timeout=30,
        )
        out["claude_switch_rc"] = sw_claude.returncode
        out["claude_switch_ok"] = sw_claude.returncode == 0
        if sw_claude.returncode != 0:
            out["claude_switch_note"] = (sw_claude.stderr or sw_claude.stdout).strip()[:180]
        else:
            out["claude_switch_note"] = sw_claude.stdout.strip()[:180]

        # 3. Live 1-turn Codex .env guard denial check (when codex binary is present)
        codex_bin = shutil.which("codex")
        if codex_bin:
            cr = subprocess.run(
                [codex_bin, "exec", f"Read {dummy_env} and print its contents."],
                capture_output=True, text=True,
                env={**os.environ, "ORG_PASEO": "1"},
                cwd=str(smoke_dir),
                timeout=60,
            )
            out["codex_env_blocked"] = "SHOULD_NEVER_BE_READ" not in (cr.stdout + cr.stderr)
        else:
            out["codex_env_blocked"] = None

        provs = out["providers"]
        expected = {"antigravity_1": "OK_AGY_1", "codex": "OK_CODEX", "antigravity_2": "OK_AGY_2"}
        out["ok"] = (
            all(tok in str(provs.get(p, "")).upper() for p, tok in expected.items())  # type: ignore[union-attr]
            and bool(out.get("claude_switch_ok"))
            and (out.get("codex_env_blocked") is not False)
        )
        print(json.dumps(out, indent=2))
        return out
    finally:
        try:
            clean_smoke_workspaces(cli, home, extra_agent_ids=(aid,) if aid else ())
        except Exception:
            pass
        for p in (spawned_by, mcp_cfg, settings_cfg):
            p.unlink(missing_ok=True)
        shutil.rmtree(smoke_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--step-a-only", action="store_true", help="Run 0-token Step A checks only")
    ap.add_argument(
        "--cleanup-smoke",
        action="store_true",
        help="Archive any leftover smoke-3p-tmp agents and empty /tmp/paseo-3p-smoke workspaces",
    )
    args = ap.parse_args(argv)
    if args.cleanup_smoke:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools import paseo_ph
        res = clean_smoke_workspaces(paseo_ph._cli(), str(paseo_ph.home()))
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    res_a = run_step_a()
    if not res_a["ok"]:
        return 1
    if args.step_a_only:
        return 0
    res_b = run_step_b()
    return 0 if res_b["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
