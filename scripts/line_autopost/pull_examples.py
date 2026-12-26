#!/usr/bin/env python3
"""Pull the last N days of approved LINE post texts from the Windows posting box into a local folder.

gen_week.py reads them with --examples-dir: they are the voice examples and last week's posts. The real ones live
on winbox at C:/Users/passg/MoonieXHQ/Projects/MoonieX/LineAutomation/state/scheduled/<YYYY-MM-DD>/assets/
(vip_1_morning.txt, tt_2_prenews.txt, ...; one file per slot, one line per bubble). Contabo's queue.db is stale.

Read-only on the box: one ssh lists the date folders, then one scp per day copies that day's assets/*.txt. Nothing
is written, moved or deleted over there. The texts land OUTSIDE the repo (this repo is public) and are never
printed: the destination is refused when git would track it. Counts only on stdout.

Usage: python3 scripts/line_autopost/pull_examples.py [--days 28] [--dest /opt/MoonieXHQ/Work/line-autopost-examples]
Exit: 0 pulled something, 1 pulled nothing, 2 bad arguments or a destination git would track, 3 the box did not answer.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TH = timezone(timedelta(hours=7))  # Thailand has no DST
HOST = "winbox"
REMOTE_DIR = "C:/Users/passg/MoonieXHQ/Projects/MoonieX/LineAutomation/state/scheduled"
DEST = Path("/opt/MoonieXHQ/Work/line-autopost-examples")
DAYS = 28
DATE_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SAFE_HOST = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SAFE_REMOTE = re.compile(r"^[A-Za-z0-9:/_.-]{1,300}$")  # reaches a remote shell, so no quote, space or $ at all
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]
SCP = ["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]


class PullError(Exception):
    def __init__(self, msg: str, code: int):
        super().__init__(msg)
        self.code = code


def run(cmd: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def today_th() -> date:
    return datetime.now(TH).date()


def refuse_tracked(dest: Path) -> None:
    """Post text must not reach a public repo: refuse a destination inside a git work tree that does not ignore it."""
    probe = dest
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    inside = run(["git", "-C", str(probe), "rev-parse", "--is-inside-work-tree"])
    if inside.returncode == 0 and inside.stdout.strip() == "true":
        if run(["git", "-C", str(probe), "check-ignore", "-q", str(dest / "2000-01-01" / "assets" / "x.txt")]).returncode != 0:
            raise PullError(f"{dest} is inside a git work tree and git would track it: post text must stay out of repos", 2)


def remote_dates(host: str, remote_dir: str) -> list[date]:
    r = run([*SSH, host, f'powershell -NoProfile -Command "Get-ChildItem -Directory -Name \'{remote_dir}\'"'])
    if r.returncode != 0:
        raise PullError(f"cannot list {remote_dir} on {host} (ssh exit {r.returncode})", 3)
    days = []
    for line in r.stdout.splitlines():
        if DATE_DIR.match(line.strip()):
            try:
                days.append(date.fromisoformat(line.strip()))
            except ValueError:
                pass
    return sorted(days)


def pull_day(host: str, remote_dir: str, day: date, dest: Path) -> int:
    """Copy one day's assets/*.txt; returns how many files that day's folder now holds. A day without an
    assets folder is not an error (the box keeps logs-only days)."""
    target = dest / day.isoformat() / "assets"
    target.mkdir(parents=True, exist_ok=True)
    r = run([*SCP, f"{host}:{remote_dir}/{day.isoformat()}/assets/*.txt", str(target) + "/"], timeout=300)
    n = len(list(target.glob("*.txt")))
    if not n:
        print(f"pull_examples: no text files for {day} (scp exit {r.returncode})", file=sys.stderr)
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("--days", type=int, default=DAYS, help="how many days back to pull (default 28)")
    ap.add_argument("--dest", default=str(DEST), help="local folder, outside every repo")
    ap.add_argument("--host", default=HOST, help="ssh host name of the posting box")
    ap.add_argument("--remote-dir", default=REMOTE_DIR, help="the box's state/scheduled folder")
    a = ap.parse_args(argv)
    if not 1 <= a.days <= 90:
        ap.error("--days must be 1 to 90")
    if not SAFE_HOST.match(a.host) or not SAFE_REMOTE.match(a.remote_dir):
        ap.error("--host or --remote-dir has a character that is not allowed (letters, digits, : / _ . - only)")
    dest = Path(a.dest)
    try:
        refuse_tracked(dest)
        os.umask(0o077)  # the pulled texts are readable by this user only (scp inherits the mask)
        dest.mkdir(parents=True, exist_ok=True)
        since = today_th() - timedelta(a.days)
        days = [d for d in remote_dates(a.host, a.remote_dir) if since <= d <= today_th()]
        counts = {d.isoformat(): pull_day(a.host, a.remote_dir, d, dest) for d in days}
    except (PullError, OSError, subprocess.SubprocessError) as e:
        print(f"pull_examples: {e}", file=sys.stderr)
        return e.code if isinstance(e, PullError) else 3
    total = sum(counts.values())
    print(f"pull_examples: {len(days)} day folders since {since} on {a.host}, {total} text files in {dest}"
          + (": " + ", ".join(f"{k} {v}" for k, v in counts.items()) if counts else ""))
    return 0 if total else 1


if __name__ == "__main__":
    sys.exit(main())
