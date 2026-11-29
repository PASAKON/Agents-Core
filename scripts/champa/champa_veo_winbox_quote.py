"""Read Frame prices or run the explicitly approved MYPASAKON Winbox batch."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess

RUNNER = Path(__file__).with_name("champa_veo.py")
WINBOX_PYTHON = r"C:\mooniex\pwvenv\Scripts\python.exe"
WINBOX_ENTRY = "import base64,sys;exec(base64.b64decode(sys.stdin.readline()))"

# Use one SSH connection: Winbox closes this Browser Home when SSH exits.
REMOTE = r'''
import base64
import hashlib
import importlib.util
import json
import msvcrt
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

console = r"C:\Users\passg\MoonieXHQ\Projects\MoonieX\Console"
work = Path(r"C:\mooniex\mypasakon_broll")
batch = work / "Champa_Veo31_Approved_Frames.csv"
settings = dict(tier="Lite", ratio="9:16", duration="6s", resolution="720p")
request = json.loads(sys.stdin.readline())
source = base64.b64decode(request["source"], validate=True)
if hashlib.sha256(source).hexdigest() != request["sha256"]:
    sys.exit("Champa runner SHA-256 mismatch on Winbox")
if shutil.disk_usage(work).free < 30_000_000_000:
    sys.exit("Winbox has less than 30 GB free")
# Quote and any future render entrypoint use the same Home-level lock.
home_lock = Path(console) / "data" / "browser-homes" / "champa" / ".champa-work.lock"
with home_lock.open("a+b") as lock:
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        sys.exit("Champa Browser Home lock is busy or unavailable")
    with tempfile.TemporaryDirectory(prefix="mypasakon-champa-quote-") as folder:
        pinned = Path(folder) / "champa_veo.py"
        pinned.write_bytes(source)
        spec = importlib.util.spec_from_file_location("champa_veo_pinned", pinned)
        runner = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = runner
        spec.loader.exec_module(runner)
        shots, digest = runner.load_batch(batch, settings)
        if len(shots) != 10 or not all(s.reference for s in shots.values()) or digest != request["manifest"]:
            sys.exit("Champa Frame manifest on Winbox does not match the approved batch")
        print("Verified pinned runner and approved Frame manifest on Winbox", flush=True)
        subprocess.run(["node.exe", "scripts/relay-home.mjs", "launch", "champa"],
                       cwd=console, check=True, timeout=30)
        args = ["--prompts", str(batch), "--out", str(work / "renders"),
                "--cdp", "http://127.0.0.1:9287", "--manifest-sha256", digest]
        if request["mode"] == "pilot":
            if request["cap"] != 7:
                sys.exit("The single-shot pilot requires a cap of exactly 7")
            args += ["--pilot", "--max-credits", "7"]
        elif request["mode"] == "finish":
            if request["cap"] != 63:
                sys.exit("The remainder requires a cap of exactly 63")
            args += ["--finish-approved", "--max-credits", "63", "--max-jobs", "1",
                     "--wait-seconds", "570"]
        else:
            args += ["--quote"]
        status = runner.main(args)
sys.exit(status)
'''


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--manifest-sha256", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pilot", action="store_true")
    mode.add_argument("--finish-approved", action="store_true")
    parser.add_argument("--max-credits", type=int)
    args = parser.parse_args(argv)
    expected_cap = 63 if args.finish_approved else 7 if args.pilot else None
    if args.max_credits != expected_cap:
        parser.error("use an exact cap of 7 for the pilot or 63 for the remainder; quote takes no cap")
    if not re.fullmatch(r"[0-9a-f]{64}", args.manifest_sha256):
        parser.error("--manifest-sha256 must be a SHA-256 digest")

    source = RUNNER.read_bytes()
    request = {
        "manifest": args.manifest_sha256,
        "mode": "finish" if args.finish_approved else "pilot" if args.pilot else "quote",
        "cap": args.max_credits,
        "sha256": hashlib.sha256(source).hexdigest(),
        "source": base64.b64encode(source).decode("ascii"),
    }
    payload = base64.b64encode(REMOTE.encode()).decode("ascii") + "\n" + json.dumps(request) + "\n"
    command = f'{WINBOX_PYTHON} -X utf8 -u -c "{WINBOX_ENTRY}"'
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "winbox", command],
        input=payload, text=True, timeout=660 if args.finish_approved else 240, check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
