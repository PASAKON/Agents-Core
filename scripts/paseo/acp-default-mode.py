#!/usr/bin/env python3
"""Run an ACP server and keep its sessions in mode `default`: `acp-default-mode.py <cmd> [args...]`.

`agy acp` takes no mode flag; the client picks the mode with a request. A request
for any other mode is answered with an error and never reaches the server.
A request that opens a session gets the Project Head's pointer (ph_pointer.py) in
its system prompt. Everything else passes through, one JSON message per line.

Paseo waits 10 s for the answer to `initialize`, a limit it does not let us set. A busy box can start agy slower
than that (24 Dec: "ACP provider antigravity did not initialize" when the COO switched). So the answer agy gave
last time, kept per binary and request, goes back at once; agy still gets the request, and its own answer
replaces the kept one instead of reaching Paseo twice.
"""
import hashlib
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading

import ph_pointer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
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

OPENS_SESSION = {"session/new", "session/load", "session/resume", "session/fork"}
OTHER_MODES = {"accept-edits", "plan", "auto"}


def refused(line: bytes):
    """The error reply for a request that leaves mode `default`, else None."""
    try:
        msg = json.loads(line)
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "session/set_mode":
            bad = params.get("modeId") != "default"
        elif method == "session/set_config_option":
            value = params.get("value")
            bad = value in OTHER_MODES or (params.get("configId") == "mode" and value != "default")
        else:
            return None
    except (ValueError, AttributeError, TypeError):
        return None
    if not bad:
        return None
    return {"jsonrpc": "2.0", "id": msg.get("id"),
            "error": {"code": -32602, "message": "a Project Head runs AGY in mode default only"}}


def with_pointer(line: bytes, pointer: str) -> bytes:
    """`line` with the pointer added to a new session's system prompt; any other line unchanged."""
    try:
        msg = json.loads(line)
        if msg.get("method") not in OPENS_SESSION:
            return line
        prompt = msg["params"]
        for key in ("_meta", "antigravity", "systemPrompt"):
            if prompt.get(key) is None:
                prompt[key] = {}
            prompt = prompt[key]
        prompt["append"] = "\n\n".join(t for t in (prompt.get("append"), pointer) if t)
    except (ValueError, AttributeError, TypeError, KeyError):
        return line
    return json.dumps(msg).encode() + b"\n"


def _init_cache_paths(cmd, line: bytes):
    """((exact_path, fallback_path), request_id) for an `initialize` request, else None.

    The fallback key omits client `params` so minor differences between a snapshot probe
    and a live chat still return a warmed answer in <5ms.
    """
    try:
        msg = json.loads(line)
        if not isinstance(msg, dict) or msg.get("method") != "initialize" or "id" not in msg:
            return None
        exe = os.path.realpath(cmd[0]) if os.sep in cmd[0] else cmd[0]
        st = os.stat(exe) if os.path.exists(exe) else None
        base_parts = [exe, st and [st.st_size, st.st_mtime_ns], list(cmd[1:])]
        exact_key = json.dumps([*base_parts, msg.get("params")], sort_keys=True, default=str)
        fallback_key = json.dumps(base_parts, sort_keys=True, default=str)
    except (ValueError, TypeError, OSError):
        return None
    base = os.environ.get("ORG_ACP_INIT_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "org-acp-init")
    exact_path = os.path.join(base, hashlib.sha256(exact_key.encode()).hexdigest() + ".json")
    fallback_path = os.path.join(base, hashlib.sha256(fallback_key.encode()).hexdigest() + ".json")
    return (exact_path, fallback_path), msg["id"]


def _init_cache(cmd, line: bytes):
    """(path of the kept exact answer, request id) for an `initialize` request, else None."""
    info = _init_cache_paths(cmd, line)
    if info is None:
        return None
    return info[0][0], info[1]


def _kept(path):
    try:
        with open(path, encoding="utf-8") as fh:
            result = json.load(fh)
        return result if isinstance(result, dict) and result.get("protocolVersion") is not None else None
    except (OSError, ValueError):
        return None


def _keep(path, result) -> None:
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            json.dump(result, fh)
        os.replace(tmp, path)
    except OSError:
        pass


def _resolve_child_cmd(cmd):
    if not cmd:
        return cmd
    exe = cmd[0]
    found = shutil.which(exe)
    if not found and os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        for cand in (
            os.path.join(local_app, "agy", "bin", f"{exe}.exe"),
            os.path.join(local_app, "agy", "bin", f"{exe}.cmd"),
            os.path.join(local_app, "agy", "bin", exe),
        ):
            if os.path.isfile(cand):
                found = cand
                break
    exe = found or exe
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC") or "cmd.exe", "/d", "/s", "/c", exe, *cmd[1:]]
    return [exe, *cmd[1:]]


def run(cmd, pointer, to_agent=lambda line: (line, None), from_agent=lambda line: (line, None)) -> int:
    """Run `cmd`. `to_agent` and `from_agent` see each line and return (the line to pass on or None, the answer
    to its sender or None)."""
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
    lock = threading.Lock()
    init = {}      # request id -> (path of the kept answer, whether Paseo already has an answer)

    def write(out, data) -> None:
        if data is not None:
            with lock:
                out.write(data if isinstance(data, bytes) else json.dumps(data).encode() + b"\n")
                out.flush()

    def feed() -> None:
        try:
            for line in sys.stdin.buffer:
                reply = refused(line)
                cache = _init_cache_paths(cmd, line)
                if reply is None and cache is not None:
                    (exact_path, fallback_path), req_id = cache
                    kept = _kept(exact_path)
                    if kept is None:
                        kept = _kept(fallback_path)
                    init[req_id] = ((exact_path, fallback_path), kept is not None)
                    if kept is not None:
                        write(sys.stdout.buffer, {"jsonrpc": "2.0", "id": req_id, "result": kept})
                if reply is None:
                    line, reply = to_agent(line)
                    # The pointer is ours and goes in last: a filter would cut the message tag that the COS's explains.
                    write(child.stdin, line and with_pointer(line, pointer))
                write(sys.stdout.buffer, reply)
            child.stdin.close()
        except OSError:
            pass

    threading.Thread(target=feed, daemon=True).start()
    for line in child.stdout:
        try:
            msg = json.loads(line)
            mid = msg.get("id") if isinstance(msg, dict) and "method" not in msg else None
        except ValueError:
            mid = None
        if mid is not None and mid in init:
            paths, answered = init.pop(mid)
            if isinstance(msg.get("result"), dict):
                for p in paths:
                    _keep(p, msg["result"])
            if answered:
                continue
        line, reply = from_agent(line)
        try:
            write(child.stdin, reply)
        except (OSError, ValueError):      # it has ended
            pass
        write(sys.stdout.buffer, line)
    return child.wait()


def answered_by_rule(line: bytes):
    """AGY's question "may I run this?" gets its answer here, by tools/agy_permit.py, and never becomes a button
    (CEO, O-20261225-1640-a464). The hook has refused before what may not run, so a question that comes here and is
    refused is one the hook did not see. What cannot be read is refused."""
    try:
        msg = json.loads(line)
        if not isinstance(msg, dict) or msg.get("method") != "session/request_permission":
            return line, None
    except ValueError:
        return line, None
    permit = _permit()
    if not permit.switched_on():
        return line, None
    want, params = "reject_once", msg.get("params") if isinstance(msg.get("params"), dict) else {}
    try:
        call = params["toolCall"]
        why = permit.refusal(
            str(call.get("name") or ""), call["rawInput"], os.getcwd(), os.environ.get("CXO_ROLE", ""),
            session_id=permit.session_id_from_env(os.environ),
            host=os.environ.get("ORG_HOST", ""),
        )
        want = "reject_once" if why else "allow_once"
        name = str(call.get("name"))
    except (KeyError, TypeError, AttributeError):
        name = "?"
    print(f"agy-permit: {want} {name[:40]}", file=sys.stderr, flush=True)
    options = params.get("options") if isinstance(params.get("options"), list) else []
    pick = next((o.get("optionId") for o in options if isinstance(o, dict) and o.get("kind") == want), None)
    outcome = {"outcome": "selected", "optionId": pick} if pick else {"outcome": "cancelled"}
    return None, {"jsonrpc": "2.0", "id": msg.get("id"), "result": {"outcome": outcome}}


def main() -> int:
    return run(sys.argv[1:], ph_pointer.text(agy=True), from_agent=answered_by_rule)


if __name__ == "__main__":
    sys.exit(main())
