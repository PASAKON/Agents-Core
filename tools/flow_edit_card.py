#!/usr/bin/env python3
"""Contabo Run Inbox bridge for Flow Video Edit (1-4 clips, sha256-pinned job and runner)."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
from typing import Any
import uuid

ROOT = Path(__file__).resolve().parents[1]
WORK_ROOT = Path("/opt/MoonieXHQ/Work")
LIVE_LEDGER = Path("/opt/MoonieXHQ/Agents/Core/docs/ops/credit-ledger.jsonl")
PYTHON = r"C:\mooniex\pwvenv\Scripts\python.exe"
REMOTE = r"C:\mooniex\flowcard"
DEFAULT_INPUT_DIR = r"C:\mooniex\flowcard\inputs"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools import flow_edit  # noqa: E402


def pattern(regex: str):
    def validate(value: str) -> str:
        if not re.fullmatch(regex, value):
            raise argparse.ArgumentTypeError("invalid value: " + repr(value))
        return value
    return validate


def positive_int_cap(value: str) -> int:
    if not re.fullmatch(r"\d+", value):
        raise argparse.ArgumentTypeError("--max-credits must be a positive integer")
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("--max-credits must be > 0")
    return number


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--max-credits", required=True, type=positive_int_cap)
    p.add_argument("--job", required=True, type=pattern(r"/(?:[\w.-]+/)*[\w.-]+"))
    p.add_argument("--job-sha256", required=True, type=pattern(r"[0-9a-fA-F]{64}"))
    p.add_argument("--ledger", required=True, type=pattern(r"/(?:[\w.-]+/)*[\w.-]+"))
    p.add_argument("--dest", required=True, type=pattern(r"/(?:[\w.-]+/)*[\w.-]+"))
    p.add_argument("--input-dir", default=DEFAULT_INPUT_DIR, type=pattern(r"[A-Za-z]:\\[A-Za-z0-9_.\-\\]+"))
    p.add_argument("--resolution", choices=("720p", "360p"), default="720p")
    p.add_argument("--dry-run", action="store_true")
    for name in ("channel", "purpose", "task"):
        p.add_argument("--" + name, required=True, type=pattern(r"[\w .,:()/\-]{1,300}"))
    p.add_argument("--kind", choices=("test", "production", "reshoot", "setup", "other"), default="production")
    p.add_argument(
        "--who",
        type=pattern(r"[\w.-]{1,100}"),
        default=os.environ.get("CXO_ROLE", "") + "-" + os.environ.get("CXO_SESSION_ID", ""),
    )
    a = p.parse_args(argv)
    if sum(v == "--max-credits" or v.startswith("--max-credits=") for v in argv) != 1:
        p.error("--max-credits must occur exactly once")
    if a.who == "-":
        p.error("--who or CXO_ROLE and CXO_SESSION_ID required")
    for name in ("job", "ledger", "dest"):
        if ".." in Path(getattr(a, name)).parts:
            p.error("parent traversal forbidden")
    return a


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plain(path: str | Path, flags: int = os.O_RDONLY):
    """Open a plain regular file only (no symlink, no extra hard link)."""
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        os.close(fd)
        raise OSError(f"not a plain file: {path}")
    return os.fdopen(fd, "rb" if flags == os.O_RDONLY else "r+b")


def read_plain(path: str | Path) -> bytes:
    with plain(path) as f:
        return f.read()


def write_plain(path: str | Path, data: bytes) -> None:
    p = Path(path)
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return
    with plain(p, os.O_RDWR) as f:
        f.truncate(0)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _is_allowed_job_path(job_path: str) -> bool:
    resolved = Path(job_path).resolve()
    allowed_roots = (ROOT.resolve(), WORK_ROOT.resolve())
    return any(resolved == r or r in resolved.parents for r in allowed_roots)


class Runner:
    """JSON RPC over one SSH connection to winbox; remote owns exclusive lock until EOF."""

    def __init__(self, script_bytes: bytes) -> None:
        code = "import base64,sys;exec(base64.b64decode(sys.stdin.readline()))"
        self.proc = subprocess.Popen(
            ["ssh", "winbox", f'{PYTHON} -u -c "{code}"'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        self.proc.stdin.write(base64.b64encode(script_bytes).decode() + "\n")
        self.proc.stdin.flush()

    def call(self, verb: str, on_output=None, **args):
        self.proc.stdin.write(json.dumps(dict(verb=verb, **args)) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("remote connection lost")
            reply = json.loads(line)
            if "output" in reply:
                out_line = reply["output"]
                if on_output is not None:
                    on_output(out_line)
                print(out_line, flush=True)
                # Send ACK for a reserve row ONLY AFTER on_output succeeded (local ledger fsynced).
                if out_line.startswith("LEDGER_ROW "):
                    try:
                        row = json.loads(out_line[len("LEDGER_ROW "):].strip())
                    except Exception:
                        row = None
                    if isinstance(row, dict) and row.get("event") == "reserve":
                        self.proc.stdin.write(f"ACK {row.get('output', '')}\n")
                        self.proc.stdin.flush()
                continue
            if "error" in reply:
                raise RuntimeError(reply["error"])
            return reply["result"]

    def kill(self, folder: str) -> None:
        script = (
            f"$file = '{folder}\\pid'\n"
            "$end = (Get-Date).AddSeconds(20)\n"
            "while (!(Test-Path $file) -and (Get-Date) -lt $end) { Start-Sleep -Milliseconds 100 }\n"
            "$p = Get-Content $file -ErrorAction Stop\n& taskkill /PID $p /T /F\n\n"
        )
        try:
            subprocess.run(
                ["ssh", "winbox", "powershell -NoProfile -NonInteractive -Command -"],
                input=script, text=True, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass

    def close(self) -> None:
        self.proc.stdin.close()
        self.proc.wait(timeout=30)


def main(argv: list[str] | None = None, runner=None, live_path: Path = LIVE_LEDGER) -> int:
    a = parse(argv)
    if not _is_allowed_job_path(a.job):
        print(f"refused: job path outside repo or {WORK_ROOT}: {a.job}")
        return 4
    try:
        job_bytes = read_plain(a.job)
    except OSError as exc:
        print(f"refused: {exc}")
        return 4
    actual_job_sha = digest(job_bytes)
    if actual_job_sha.lower() != a.job_sha256.lower():
        print(f"refused: job sha256 mismatch: {actual_job_sha} != {a.job_sha256.lower()}")
        return 4
    try:
        job = flow_edit.parse_job_dict(json.loads(job_bytes.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        print(f"refused: invalid job file: {exc}")
        return 4

    ledger_path = Path(a.ledger)
    if ledger_path.exists():
        try:
            original_ledger = read_plain(ledger_path)
        except OSError as exc:
            print(f"refused: {exc}")
            return 4
    else:
        original_ledger = b""

    with Path(live_path).open("r+"):
        pass

    script_bytes = (ROOT / "tools/flow_edit.py").read_bytes()
    script_sha = digest(script_bytes)
    r = runner or Runner(script_bytes)
    folder: str | None = None
    old_handlers: dict[int, Any] = {}
    interrupted = [0]

    def stop(signum, frame):
        interrupted[0] = 128 + signum
        if folder:
            r.kill(folder)

    try:
        if not r.call("lock"):
            print("busy: another Flow card or flow_edit/flow_shoot run is using winbox 9226")
            return 5
        folder = REMOTE + "\\edit-" + script_sha[:12] + "\\" + uuid.uuid4().hex
        if r.call("put", folder=folder, name="tools/flow_edit.py",
                  data=base64.b64encode(script_bytes).decode()) != script_sha:
            print("refused: flow_edit.py sha256 mismatch after upload")
            return 2
        if r.call("put", folder=folder, name="job.json",
                  data=base64.b64encode(job_bytes).decode()) != actual_job_sha:
            print("refused: job.json sha256 mismatch after upload")
            return 2
        if original_ledger:
            if r.call("put", folder=folder, name="edit_ledger.jsonl",
                      data=base64.b64encode(original_ledger).decode()) != digest(original_ledger):
                print("refused: edit_ledger.jsonl sha256 mismatch after upload")
                return 2

        for sig in (signal.SIGTERM, signal.SIGINT):
            old_handlers[sig] = signal.signal(sig, stop)

        # Stream LEDGER_ROW lines directly to the local ledger (fsync) as they arrive,
        # so a dropped connection or killed card never loses a pre-click reserve row.
        live_reserved = [0]
        streamed_rows: list[bytes] = []
        streamed_bal_before: list[int | None] = [None]
        streamed_bal_after: list[int | None] = [None]

        def _append_local_row(raw_line: str) -> None:
            if not raw_line.startswith("LEDGER_ROW "):
                return
            payload = raw_line[len("LEDGER_ROW "):].strip()
            row = json.loads(payload)
            encoded = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
            ledger_path.parent.mkdir(parents=True, exist_ok=True)
            with ledger_path.open("ab") as lf:
                lf.write(encoded)
                lf.flush()
                os.fsync(lf.fileno())
            streamed_rows.append(encoded)
            if row.get("event") == "reserve":
                p = row.get("price")
                if isinstance(p, int) and p > 0:
                    live_reserved[0] += p
                bb = row.get("balance_before")
                if streamed_bal_before[0] is None and isinstance(bb, int):
                    streamed_bal_before[0] = bb
                # Any new click resets known balance_after until re-read.
                streamed_bal_after[0] = None
            elif row.get("event") == "aborted":
                # Aborted before click: subtract the matching reserve so it is not logged as spent.
                p = row.get("price")
                if isinstance(p, int) and p > 0:
                    live_reserved[0] = max(0, live_reserved[0] - p)
            elif row.get("event") in ("done", "failed", "unknown") and "balance_after" in row:
                ba = row.get("balance_after")
                streamed_bal_after[0] = ba if isinstance(ba, int) else None

        summary: dict[str, Any] = {}
        new_ledger: bytes | None = None
        pull_error: str | None = None
        run_error: str | None = None
        code = 2
        try:
            # Forward ONLY parsed, validated values; never forward card argv.
            # Exactly one run call (no TypeError fallback).
            code = int(r.call(
                "run",
                on_output=_append_local_row,
                folder=folder,
                script_sha256=script_sha,
                max_credits=a.max_credits,
                resolution=a.resolution,
                dry_run=bool(a.dry_run),
                input_dir=a.input_dir,
            ))
            pulled = r.call("list", folder=folder)
            for entry in pulled:
                name = entry["name"]
                if name not in ("edit_ledger.jsonl", "summary.json") and not re.fullmatch(r"out/[A-Za-z0-9_.-]+", name):
                    raise RuntimeError("unsafe output filename")
                data = base64.b64decode(r.call("get", folder=folder, name=name))
                valid = len(data) == entry["size"] and digest(data) == entry["sha256"]
                if not valid:
                    pull_error = f"pull hash mismatch: {name}"
                    continue
                if name == "edit_ledger.jsonl":
                    # Save a valid ledger regardless of whether pulling any clip failed.
                    new_ledger = data
                    continue
                if name == "summary.json":
                    summary = json.loads(data.decode("utf-8"))
                    continue
                Path(a.dest).mkdir(parents=True, exist_ok=True)
                target = Path(a.dest) / Path(name).name
                if not target.exists():
                    with target.open("xb") as f:
                        f.write(data)
                elif digest(read_plain(target)) != entry["sha256"]:
                    pull_error = f"different existing clip: {target}"
        except Exception as exc:
            run_error = str(exc)
            print(f"remote error: {run_error}", flush=True)
            code = 2

        if new_ledger is not None:
            write_plain(ledger_path, new_ledger)
        if pull_error is not None:
            print(pull_error)

        before = summary.get("balance_before") if summary else streamed_bal_before[0]
        after = summary.get("balance_after") if summary else streamed_bal_after[0]
        if summary and "run_reserved" in summary:
            run_reserved = int(summary.get("run_reserved") or 0)
        else:
            run_reserved = live_reserved[0]
        note = summary.get("stop_reason") or run_error or ""
        if a.dry_run:
            spent = 0
        elif isinstance(before, int) and isinstance(after, int) and after <= before:
            spent = before - after
        else:
            spent = run_reserved
            note = (note + "; " if note else "") + "used run_reserved estimate"

        from tools import credit_ledger
        credit_ledger.add(
            argparse.Namespace(
                who=a.who,
                engine="flow",
                unit="credits",
                credits=spent,
                channel=a.channel,
                purpose=a.purpose,
                task=a.task,
                kind="test" if a.dry_run else a.kind,
                before=before,
                after=after,
                when=None,
                note=note,
                include_balances=True,
            ),
            path=Path(live_path),
        )
        final_code = interrupted[0] or (2 if (pull_error or run_error) else code)
        if spent > a.max_credits:
            print(f"OVER CAP by {spent - a.max_credits}")
            final_code = 6
        print(
            f"SUMMARY clips={len(job.clips)} balance_before={before} balance_after={after} "
            f"spent={spent} cap={a.max_credits} exit={final_code}"
        )
        return final_code
    finally:
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        r.close()


if __name__ == "__main__":
    sys.exit(main())
