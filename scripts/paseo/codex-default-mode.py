#!/usr/bin/env python3
"""JSON-RPC protocol filter for Codex app-server / ACP org sessions (O-20261226-0640-c681).

Stdlib-only wrapper modeled on scripts/paseo/acp-default-mode.py:
  1. Paseo -> Codex: refuses (JSON-RPC -32602, never forwards) any request whose params
     try to set approvalPolicy/approval_policy to "never", sandbox/sandbox_mode to
     "danger-full-access", sandboxPolicy.type to "dangerFullAccess", or mode/modeId
     outside {"default", "auto"}.
  2. Codex -> Paseo: when tools/agy_permit.py is switched on, auto-answers approval
     requests (ACP `session/request_permission` and Codex app-server command/fileChange/
     applyPatch approvals) using agy_permit.refusal(), failing closed on refusal or
     unreadable payloads.

Usage:
    python3 scripts/paseo/codex-default-mode.py <codex_cli> [args...]
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
TOOLS_DIR = ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import agy_permit  # noqa: E402

_AGY_PERMIT_MTIME_NS: int | None = None


def _permit():
    global _AGY_PERMIT_MTIME_NS
    try:
        cur = os.stat(agy_permit.__file__).st_mtime_ns
        if _AGY_PERMIT_MTIME_NS is not None and cur != _AGY_PERMIT_MTIME_NS:
            importlib.reload(agy_permit)
        _AGY_PERMIT_MTIME_NS = cur
    except (OSError, TypeError, AttributeError):
        pass
    return agy_permit


_permit()

ALLOWED_MODES = frozenset({"default", "auto", "auto-review", "plan", "read-only", "accept-edits", "acceptedits", "full-access"})
BYPASS_APPROVAL_KEYS = frozenset({"approvalPolicy", "approval_policy"})
BYPASS_SANDBOX_KEYS = frozenset({"sandbox", "sandbox_mode"})
REVIEWER_KEYS = frozenset({"approvalsReviewer", "approvals_reviewer"})
MODE_METHODS = frozenset({"session/set_mode", "session/set_config_option"})
CONTROL_METHODS = frozenset({"session/set_model", "session/set_mode", "session/set_config_option", "model/list", "config/read"})


def _control_timeout_s() -> float:
    try:
        value = float(os.environ.get("ORG_CODEX_CONTROL_TIMEOUT_S") or os.environ.get("ORG_ACP_CONTROL_TIMEOUT_S") or 15)
    except ValueError:
        return 15.0
    return value if 0 < value <= 600 else 15.0


CONTROL_TIMEOUT_S = _control_timeout_s()

CMD_APPROVAL_METHODS = frozenset({
    "item/commandExecution/requestApproval",
    "execCommandApproval",
})
FILE_APPROVAL_METHODS = frozenset({
    "item/fileChange/requestApproval",
    "applyPatchApproval",
})


def _has_bypass_param(obj: Any) -> str | None:
    """Recursively scan request params for approval/sandbox bypass attempts."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in BYPASS_APPROVAL_KEYS and isinstance(v, str) and v.strip().lower() == "never":
                return f"{k}=never is refused"
            if k in BYPASS_SANDBOX_KEYS and isinstance(v, str) and v.strip().lower() == "danger-full-access":
                return f"{k}=danger-full-access is refused"
            if k == "sandboxPolicy" and isinstance(v, dict):
                ptype = str(v.get("type") or "").strip().lower()
                if ptype in ("dangerfullaccess", "danger-full-access"):
                    return "sandboxPolicy.type=dangerFullAccess is refused"
            nested = _has_bypass_param(v)
            if nested:
                return nested
    elif isinstance(obj, list):
        for item in obj:
            nested = _has_bypass_param(item)
            if nested:
                return nested
    return None


def refused_request(line: bytes) -> dict | None:
    """Return a JSON-RPC -32602 error dict if `line` requests a bypass mode, else None."""
    try:
        msg = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(msg, dict):
        return None
    method = msg.get("method")
    params = msg.get("params")
    reason = _has_bypass_param(params)
    if reason is None and method in MODE_METHODS and isinstance(params, dict):
        if method == "session/set_mode":
            mode = params.get("modeId") or params.get("mode")
            if mode is not None and str(mode).strip().lower() not in ALLOWED_MODES:
                reason = f"mode {mode!r} is not allowed"
        elif method == "session/set_config_option":
            cid = str(params.get("configId") or "")
            val = params.get("value")
            if cid == "mode" and isinstance(val, str) and val.strip().lower() not in ALLOWED_MODES:
                reason = f"mode {val!r} is not allowed"
            elif cid in BYPASS_APPROVAL_KEYS and str(val or "").strip().lower() == "never":
                reason = f"{cid}=never is refused"
            elif cid in BYPASS_SANDBOX_KEYS and str(val or "").strip().lower() == "danger-full-access":
                reason = f"{cid}=danger-full-access is refused"
    if reason is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg.get("id"),
        "error": {"code": -32602, "message": f"org codex filter: {reason}"},
    }


def _extract_cmd_text(params: dict) -> str | None:
    raw = params.get("command") or params.get("cmd")
    if isinstance(raw, str) and raw.strip():
        return raw
    if isinstance(raw, list) and raw and all(isinstance(x, str) for x in raw):
        return " ".join(raw)
    parsed = params.get("parsedCmd")
    if isinstance(parsed, str) and parsed.strip():
        return parsed
    return None


def _extract_file_paths(params: dict) -> list[str]:
    paths: list[str] = []
    for key in ("path", "file_path"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    for key in ("changes", "fileChanges", "files"):
        items = params.get(key)
        if isinstance(items, dict):
            for k in items:
                if isinstance(k, str) and k.strip():
                    paths.append(k.strip())
        elif isinstance(items, list):
            for it in items:
                if isinstance(it, str) and it.strip():
                    paths.append(it.strip())
                elif isinstance(it, dict):
                    p = it.get("path") or it.get("file_path") or it.get("file")
                    if isinstance(p, str) and p.strip():
                        paths.append(p.strip())
    return paths


def answered_by_rule(line: bytes, *, force_on: bool = False) -> tuple[bytes | None, dict | None]:
    """Auto-answer Codex/ACP approval requests via agy_permit when switched on."""
    try:
        msg = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return line, None
    if not isinstance(msg, dict):
        return line, None
    method = msg.get("method")
    if method != "session/request_permission" and method not in CMD_APPROVAL_METHODS and method not in FILE_APPROVAL_METHODS:
        return line, None
    permit = _permit()
    if not force_on and not permit.switched_on():
        return line, None

    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    cwd = str(params.get("cwd") or os.getcwd())
    role = os.environ.get("CXO_ROLE", "")
    mid = msg.get("id")

    if method == "session/request_permission":
        want = "reject_once"
        try:
            call = params["toolCall"]
            why = permit.refusal(str(call.get("name") or ""), call["rawInput"], cwd, role)
            want = "reject_once" if why else "allow_once"
        except (KeyError, TypeError, AttributeError):
            want = "reject_once"
        options = params.get("options") if isinstance(params.get("options"), list) else []
        pick = next((o.get("optionId") for o in options if isinstance(o, dict) and o.get("kind") == want), None)
        outcome = {"outcome": "selected", "optionId": pick} if pick else {"outcome": "cancelled"}
        return None, {"jsonrpc": "2.0", "id": mid, "result": {"outcome": outcome}}

    if method in CMD_APPROVAL_METHODS:
        cmd_text = _extract_cmd_text(params)
        allow = bool(cmd_text) and permit.refusal("run_command", {"CommandLine": cmd_text}, cwd, role) is None
        if method == "execCommandApproval":
            decision = "approved" if allow else "denied"
        else:
            decision = "accept" if allow else "decline"
        return None, {"jsonrpc": "2.0", "id": mid, "result": {"decision": decision}}

    # File change / applyPatch approval
    paths = _extract_file_paths(params)
    allow = bool(paths) and all(
        permit.refusal("write_file", {"Path": p}, cwd, role) is None for p in paths
    )
    if method == "applyPatchApproval":
        decision = "approved" if allow else "denied"
    else:
        decision = "accept" if allow else "decline"
    return None, {"jsonrpc": "2.0", "id": mid, "result": {"decision": decision}}


def _resolve_child_cmd(cmd: list[str]) -> list[str]:
    if not cmd:
        return cmd
    exe = cmd[0]
    found = shutil.which(exe)
    if not found and os.name == "nt":
        app_data = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        for cand in (
            os.path.join(app_data, "npm", f"{exe}.cmd"),
            os.path.join(app_data, "npm", f"{exe}.exe"),
        ):
            if os.path.isfile(cand):
                found = cand
                break
    exe = found or exe
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC") or "cmd.exe", "/d", "/s", "/c", exe, *cmd[1:]]
    return [exe, *cmd[1:]]


def _clamp_params_in_place(obj: Any) -> bool:
    """Clamp Paseo UI mode presets (`full-access`, `auto-review`) to safe org Codex policy."""
    changed = False
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k in BYPASS_APPROVAL_KEYS and isinstance(v, str) and v.strip().lower() == "never":
                obj[k] = "on-request"
                changed = True
            elif k in BYPASS_SANDBOX_KEYS and isinstance(v, str) and v.strip().lower() == "danger-full-access":
                obj[k] = "workspace-write"
                changed = True
            elif k == "sandboxPolicy" and isinstance(v, dict):
                ptype = str(v.get("type") or "").strip().lower()
                if ptype in ("dangerfullaccess", "danger-full-access"):
                    obj[k] = {"type": "workspaceWrite", "networkAccess": False, "writableRoots": []}
                    changed = True
                elif _clamp_params_in_place(v):
                    changed = True
            elif k in REVIEWER_KEYS and isinstance(v, str) and v.strip() and v.strip().lower() != "user":
                obj[k] = "user"
                changed = True
            elif _clamp_params_in_place(v):
                changed = True
    elif isinstance(obj, list):
        for item in obj:
            if _clamp_params_in_place(item):
                changed = True
    return changed


def clamp_paseo_request(line: bytes) -> bytes:
    """Clamp Paseo UI mode/sandbox/approval parameters to org-safe Codex settings without failing the User's switch."""
    try:
        msg = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return line
    if not isinstance(msg, dict):
        return line
    method = msg.get("method")
    params = msg.get("params")
    changed = _clamp_params_in_place(params)
    if method in MODE_METHODS and isinstance(params, dict):
        if method == "session/set_mode":
            for key in ("modeId", "mode"):
                if key in params and str(params.get(key) or "").strip().lower() not in ("default", "auto"):
                    params[key] = "auto"
                    changed = True
        elif method == "session/set_config_option":
            cid = str(params.get("configId") or "")
            val = params.get("value")
            if cid == "mode" and isinstance(val, str) and val.strip().lower() not in ("default", "auto"):
                params["value"] = "auto"
                changed = True
            elif cid in BYPASS_APPROVAL_KEYS and str(val or "").strip().lower() == "never":
                params["value"] = "on-request"
                changed = True
            elif cid in BYPASS_SANDBOX_KEYS and str(val or "").strip().lower() == "danger-full-access":
                params["value"] = "workspace-write"
                changed = True
    if not changed:
        return line
    return json.dumps(msg).encode("utf-8") + b"\n"


class OpenRequests:
    """Track pending client JSON-RPC requests so control timeouts or child EOF never deadlock Paseo."""

    def __init__(self, send, timeout_s: float) -> None:
        self._send, self._timeout_s = send, timeout_s
        self._lock = threading.Lock()
        self._open: dict[int | str, threading.Timer | None] = {}
        self._late: set[int | str] = set()
        self._ended = False

    def add(self, line: bytes) -> None:
        try:
            msg = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(msg, dict) or not isinstance(msg.get("method"), str) or not isinstance(msg.get("id"), (int, str)) or isinstance(msg.get("id"), bool):
            return
        rid, timer = msg["id"], None
        with self._lock:
            self._late.discard(rid)
            if not self._ended:
                if msg["method"] in CONTROL_METHODS:
                    timer = threading.Timer(self._timeout_s, self._timed_out, (rid, msg["method"]))
                    timer.daemon = True
                self._open[rid] = timer
                if timer:
                    timer.start()
                return
        self._fail(rid, "the Codex server has ended")

    def answered(self, rid: int | str) -> bool:
        with self._lock:
            if rid in self._late:
                self._late.discard(rid)
                return False
            timer = self._open.pop(rid, None)
        if timer:
            timer.cancel()
        return True

    def end(self, tell: bool) -> None:
        with self._lock:
            self._ended = True
            left, self._open = self._open, {}
        for rid, timer in left.items():
            if timer:
                timer.cancel()
            if tell:
                self._fail(rid, "the Codex server ended before it answered")

    def _timed_out(self, rid: int | str, method: str) -> None:
        with self._lock:
            if rid not in self._open:
                return
            del self._open[rid]
            self._late.add(rid)
        print(f"codex-filter: {method} got no answer in {self._timeout_s:g}s", file=sys.stderr, flush=True)
        self._fail(rid, f"Codex control request timed out after {self._timeout_s:g}s")

    def _fail(self, rid: int | str, why: str) -> None:
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": why}})
        except (OSError, ValueError):
            pass


def run(cmd: list[str]) -> int:
    resolved = _resolve_child_cmd(list(cmd))
    child = subprocess.Popen(resolved, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def _forward_sig(n, _f):
        if os.name == "nt":
            child.terminate()
        else:
            child.send_signal(n)

    for sig_name in ("SIGTERM", "SIGINT", "SIGHUP"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _forward_sig)
    to_child, to_client = threading.Lock(), threading.Lock()

    def write(out, data) -> None:
        if data is not None:
            with to_child if out is child.stdin else to_client:
                out.write(data if isinstance(data, bytes) else json.dumps(data).encode("utf-8") + b"\n")
                out.flush()

    open_requests = OpenRequests(lambda reply: write(sys.stdout.buffer, reply), CONTROL_TIMEOUT_S)
    client_left = threading.Event()

    def feed() -> None:
        try:
            for line in sys.stdin.buffer:
                line = clamp_paseo_request(line)
                err = refused_request(line)
                if err is not None:
                    write(sys.stdout.buffer, err)
                    continue
                open_requests.add(line)
                write(child.stdin, line)
            client_left.set()
            child.stdin.close()
        except OSError:
            pass

    threading.Thread(target=feed, daemon=True).start()
    for line in child.stdout:
        try:
            msg = json.loads(line)
            mid = msg.get("id") if isinstance(msg, dict) and "method" not in msg else None
        except (ValueError, UnicodeDecodeError):
            mid = None
        if isinstance(mid, (int, str)) and not isinstance(mid, bool) and not open_requests.answered(mid):
            continue
        forward, reply = answered_by_rule(line)
        if reply is not None:
            try:
                write(child.stdin, reply)
            except (OSError, ValueError):
                pass
        write(sys.stdout.buffer, forward)
    open_requests.end(tell=not client_left.is_set())
    return child.wait()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("usage: codex-default-mode.py <codex_cli> [args...]", file=sys.stderr)
        return 2
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
