#!/usr/bin/env python3
"""Run an ACP server and keep its sessions in mode `default`: `acp-default-mode.py <cmd> [args...]`.

`agy acp` takes no mode flag; the client picks the mode with a request. A request
for any other mode is answered with an error and never reaches the server.
A request that opens a session gets the Project Head's pointer (ph_pointer.py) in
its system prompt. Everything else passes through, one JSON message per line.
"""
import json
import signal
import subprocess
import sys
import threading

import ph_pointer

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


def main() -> int:
    child = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda n, _f: child.send_signal(n))
    pointer = ph_pointer.text(agy=True)
    out, lock = sys.stdout.buffer, threading.Lock()

    def write(data: bytes) -> None:
        with lock:
            out.write(data)
            out.flush()

    def feed() -> None:
        try:
            for line in sys.stdin.buffer:
                reply = refused(line)
                if reply is None:
                    child.stdin.write(with_pointer(line, pointer))
                    child.stdin.flush()
                else:
                    write(json.dumps(reply).encode() + b"\n")
            child.stdin.close()
        except OSError:
            pass

    threading.Thread(target=feed, daemon=True).start()
    for line in child.stdout:
        write(line)
    return child.wait()


if __name__ == "__main__":
    sys.exit(main())
