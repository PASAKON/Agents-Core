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

Paseo also waits without a limit for the answer to every other request, and its ACP library leaves a request open
when the server ends. One `session/set_model` that agy never answered locked the COS room until a restart of the
daemon (30 Dec). So a control request gets an error after CONTROL_TIMEOUT_S, and when agy ends each request that is
still open gets one.
"""
from __future__ import annotations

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
OTHER_MODES = {"accept-edits", "acceptEdits", "plan", "auto", "full-access", "bypass", "bypassPermissions"}
# Only the quick setters. A prompt runs for hours, and opening a session starts its tool servers, which can take
# longer than this on a busy box.
CONTROL = {"session/set_model", "session/set_mode", "session/set_config_option"}


def _control_timeout_s() -> float:
    try:
        value = float(os.environ.get("ORG_ACP_CONTROL_TIMEOUT_S") or 15)
    except ValueError:
        return 15.0
    return value if 0 < value <= 600 else 15.0


CONTROL_TIMEOUT_S = _control_timeout_s()


def normalize_mode(line: bytes) -> bytes:
    """Clamp any non-`default` Paseo UI mode request to `default` so User switches never fail while AGY stays guarded."""
    try:
        msg = json.loads(line)
        if not isinstance(msg, dict):
            return line
        method, params = msg.get("method"), msg.get("params")
        if not isinstance(params, dict):
            return line
        changed = False
        if method == "session/set_mode":
            if "modeId" in params and params.get("modeId") != "default":
                params["modeId"] = "default"
                changed = True
            if "mode" in params and params.get("mode") != "default":
                params["mode"] = "default"
                changed = True
            if not changed and params.get("modeId") != "default":
                params["modeId"] = "default"
                changed = True
        elif method == "session/set_config_option":
            value = params.get("value")
            if (value in OTHER_MODES or params.get("configId") == "mode") and value != "default":
                params["value"] = "default"
                changed = True
        if not changed:
            return line
    except (ValueError, AttributeError, TypeError):
        return line
    return json.dumps(msg).encode("utf-8") + b"\n"


def refused(line: bytes):
    """Mode changes are clamped to `default` by `normalize_mode`; kept for backwards-compatible imports."""
    return None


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


def _init_cache(cmd, line: bytes):
    """(path of the kept answer, request id) for an `initialize` request, else None.

    Keyed by `[exe, [st_size, st_mtime_ns], args]` (ignoring client `params`) so minor
    differences between a snapshot probe and a live chat share one mode-0600 cache file
    and answer `initialize` in <5ms.
    """
    try:
        msg = json.loads(line)
        if not isinstance(msg, dict) or msg.get("method") != "initialize" or "id" not in msg:
            return None
        exe = os.path.realpath(cmd[0]) if os.sep in cmd[0] else cmd[0]
        st = os.stat(exe) if os.path.exists(exe) else None
        key = json.dumps([exe, st and [st.st_size, st.st_mtime_ns], list(cmd[1:])],
                         sort_keys=True, default=str)
    except (ValueError, TypeError, OSError):
        return None
    base = os.environ.get("ORG_ACP_INIT_CACHE") or os.path.join(os.path.expanduser("~"), ".cache", "org-acp-init")
    return os.path.join(base, hashlib.sha256(key.encode()).hexdigest() + ".json"), msg["id"]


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


class OpenRequests:
    """The client's requests that the server has not answered. Each gets one answer: the server's, or an error."""

    def __init__(self, send, timeout_s: float) -> None:
        self._send, self._timeout_s = send, timeout_s
        self._lock = threading.Lock()
        self._open: dict = {}        # request id -> its timer, or None when it may take as long as it needs
        self._late: set = set()      # ids answered with a timeout; the server's own answer is dropped
        self._ended = False

    def add(self, line: bytes) -> None:
        """Note the request in `line`, just before it goes to the server."""
        try:
            msg = json.loads(line)
        except ValueError:
            return
        if not isinstance(msg, dict) or not isinstance(msg.get("method"), str) or not isinstance(msg.get("id"), (int, str)):
            return
        rid, timer = msg["id"], None
        with self._lock:
            self._late.discard(rid)
            if not self._ended:
                if msg["method"] in CONTROL:
                    timer = threading.Timer(self._timeout_s, self._timed_out, (rid, msg["method"]))
                    timer.daemon = True
                self._open[rid] = timer
                if timer:
                    timer.start()
                return
        self._fail(rid, "the ACP server has ended")

    def answered(self, rid) -> bool:
        """The server answered `rid`. False when the client already has a timeout for it."""
        with self._lock:
            if rid in self._late:
                self._late.discard(rid)
                return False
            timer = self._open.pop(rid, None)
        if timer:
            timer.cancel()
        return True

    def end(self, tell: bool) -> None:
        """The server has ended: no answer comes any more. `tell` is False when the client left first."""
        with self._lock:
            self._ended = True
            left, self._open = self._open, {}
        for rid, timer in left.items():
            if timer:
                timer.cancel()
            if tell:
                self._fail(rid, "the ACP server ended before it answered")

    def _timed_out(self, rid, method: str) -> None:
        with self._lock:
            if rid not in self._open:
                return
            del self._open[rid]
            self._late.add(rid)
        print(f"acp: {method} got no answer in {self._timeout_s:g}s", file=sys.stderr, flush=True)
        self._fail(rid, f"ACP control request timed out after {self._timeout_s:g}s")

    def _fail(self, rid, why: str) -> None:
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": why}})
        except (OSError, ValueError):      # the client has gone
            pass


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
    # One lock for each direction: a server that stops reading must not hold up an answer to Paseo.
    to_child, to_client = threading.Lock(), threading.Lock()
    init = {}      # request id -> (path of the kept answer, whether Paseo already has an answer)

    def write(out, data) -> None:
        if data is not None:
            with to_child if out is child.stdin else to_client:
                out.write(data if isinstance(data, bytes) else json.dumps(data).encode() + b"\n")
                out.flush()

    open_requests = OpenRequests(lambda reply: write(sys.stdout.buffer, reply), CONTROL_TIMEOUT_S)
    client_left = threading.Event()

    def feed() -> None:
        try:
            for line in sys.stdin.buffer:
                line = normalize_mode(line)
                reply = refused(line)
                cache = _init_cache(cmd, line)
                if reply is None and cache is not None:
                    kept = _kept(cache[0])
                    init[cache[1]] = (cache[0], kept is not None)
                    if kept is not None:
                        write(sys.stdout.buffer, {"jsonrpc": "2.0", "id": cache[1], "result": kept})
                if reply is None:
                    line, reply = to_agent(line)
                    # The pointer is ours and goes in last: a filter would cut the message tag that the COS's explains.
                    if line and not (cache is not None and init[cache[1]][1]):
                        open_requests.add(line)
                    write(child.stdin, line and with_pointer(line, pointer))
                write(sys.stdout.buffer, reply)
            client_left.set()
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
        if isinstance(mid, (int, str)) and not open_requests.answered(mid):
            continue
        if mid is not None and mid in init:
            path, answered = init.pop(mid)
            if isinstance(msg.get("result"), dict):
                _keep(path, msg["result"])
            if answered:
                continue
        line, reply = from_agent(line)
        try:
            write(child.stdin, reply)
        except (OSError, ValueError):      # it has ended
            pass
        write(sys.stdout.buffer, line)
    open_requests.end(tell=not client_left.is_set())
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
