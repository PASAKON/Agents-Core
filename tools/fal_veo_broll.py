"""Render ten 6-second portrait B-roll shots with fal's Veo 3.1 Lite.

Dry-run is the default. Safe to resume with the same batch and cap. A
submission whose outcome is unknown is reserved and never retried here.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from uuid import UUID

# The Contabo Run Inbox executor supplies the repository tools on sys.path.
if __package__:
    from tools import fal_lipsync as fal
else:
    import fal_lipsync as fal

ENDPOINT = "fal-ai/veo3.1/lite/image-to-video"
QUEUE_APP = fal.QUEUE + "fal-ai/veo3.1"
SETTINGS = {"aspect_ratio": "9:16", "duration": "6s", "resolution": "720p", "generate_audio": False}
# https://fal.ai/models/fal-ai/veo3.1/lite/image-to-video
SHOT_USD = Decimal("0.03") * 6
DISK_MIN = 6 * 1024**3
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
FRAME_MAX = 3 * 1024**2
FFPROBE = shutil.which("ffprobe", path="/usr/bin:/opt/homebrew/bin")


def parse_cap(value):
    if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,2})?", value):
        raise argparse.ArgumentTypeError("use a USD cap with at most two decimal places")
    return Decimal(value)


def read_batch(path):
    rows = []
    with path.open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            name = row["clip_id"]
            prompt = row["motion_prompt"].strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) or not 1 <= len(prompt) <= 1800:
                raise ValueError("invalid clip ID or prompt")
            frame_path = (path.parent / row["first_frame"]).resolve()
            if frame_path.parent != path.parent or frame_path.suffix != ".png":
                raise ValueError(f"{name}: expected a PNG next to the CSV")
            with frame_path.open("rb") as image:
                frame = image.read(FRAME_MAX + 1)
            digest = hashlib.sha256(frame).hexdigest()
            if not frame.startswith(PNG_SIGNATURE) or len(frame) > FRAME_MAX or digest != row["reference_sha256"]:
                raise ValueError(f"{name}: invalid frame or SHA-256 mismatch")
            rows.append((name, prompt, digest, frame))
    if len(rows) != 10 or len({row[0] for row in rows}) != 10 or len({row[2] for row in rows}) != 10:
        raise ValueError("expected ten distinct clip IDs and first frames")
    return rows


def batch_fingerprint(rows):
    manifest = [ENDPOINT, SETTINGS, str(SHOT_USD), [row[:3] for row in rows]]
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


def valid_video(path):
    if not path.is_file() or not path.stat().st_size:
        return False
    result = subprocess.run(
        [FFPROBE, "-v", "error", "-count_frames", "-show_entries",
         "stream=codec_type,width,height,nb_frames,nb_read_frames,duration:format=format_name",
         "-of", "json", str(path)],
        capture_output=True, timeout=20, check=False,
    )
    if result.returncode or result.stderr:
        return False
    try:
        info = json.loads(result.stdout)
        streams = info["streams"]
        return (len(streams) == 1
                and streams[0]["codec_type"] == "video"
                and [streams[0]["width"], streams[0]["height"]] == [720, 1280]
                and int(streams[0]["nb_read_frames"]) == int(streams[0]["nb_frames"]) >= 100
                and 5.8 <= float(streams[0]["duration"]) <= 6.2
                and "mp4" in info["format"]["format_name"].split(","))
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def run(batch, cap, fire, expected_fingerprint=None):
    rows = read_batch(batch)
    fingerprint = batch_fingerprint(rows)
    estimate = SHOT_USD * len(rows)
    print(f"{len(rows)} verified PNG frames | 6s each | 9:16 | 720p | no audio | USD {estimate}", flush=True)
    print(f"Batch SHA-256: {fingerprint}", flush=True)
    if estimate > cap:
        print("Batch exceeds the spending cap before any paid request.", file=sys.stderr)
        return 3
    if not fire:
        return 0
    if expected_fingerprint != fingerprint:
        raise ValueError("batch SHA-256 differs from the approved fingerprint")
    if shutil.disk_usage(batch.parent).free < DISK_MIN:
        print("Less than 6 GiB available at the Contabo output location.", file=sys.stderr)
        return 3
    if not FFPROBE:
        raise ValueError("ffprobe is required before rendering")
    key = fal.fetch_key()
    if not key:
        return 4
    out = batch.parent / "renders"
    out.mkdir(exist_ok=True)
    if out.resolve() != out:
        raise ValueError("output directory must not be a symlink")
    with (out / ".runner.lock").open("a") as lock:
        fal.fcntl.flock(lock.fileno(), fal.fcntl.LOCK_EX | fal.fcntl.LOCK_NB)
        with sqlite3.connect(out / "requests.sqlite3") as db:
            return render(db, rows, out, key, fingerprint, cap)


def render(db, rows, out, key, fingerprint, cap):
    db.execute("CREATE TABLE IF NOT EXISTS batch (fingerprint TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS requests (clip TEXT PRIMARY KEY, request_id TEXT)")
    previous = db.execute("SELECT fingerprint FROM batch").fetchall()
    if previous and previous != [(fingerprint,)]:
        raise ValueError("this output directory belongs to a different batch")
    db.execute("INSERT OR IGNORE INTO batch VALUES (?)", (fingerprint,))
    db.commit()
    started = dict(db.execute("SELECT clip, request_id FROM requests"))
    if not set(started) <= {row[0] for row in rows}:
        raise ValueError("unexpected clip in request ledger")
    if None in started.values():
        raise ValueError("unresolved paid request in ledger; reconcile it before submitting again")

    for name, prompt, _, frame in rows:
        if name in started:
            continue
        if (out / f"{name}.mp4").exists():
            raise ValueError(f"{name}: output exists without a recorded request")
        if (len(started) + 1) * SHOT_USD > cap or shutil.disk_usage(out).free < DISK_MIN:
            print("Cap or available disk would be exceeded before the next submission.", file=sys.stderr)
            return 3
        body = {**SETTINGS, "prompt": prompt,
                "image_url": "data:image/png;base64," + base64.b64encode(frame).decode("ascii")}
        db.execute("INSERT INTO requests VALUES (?, NULL)", (name,))
        db.commit()
        result = fal.http_json(fal.QUEUE + ENDPOINT, key, body)
        request_id = str(UUID(result["request_id"]))
        db.execute("UPDATE requests SET request_id = ? WHERE clip = ?", (request_id, name))
        db.commit()
        started[name] = request_id
        print(f"{name} queued as {request_id}", flush=True)

    deadline = time.monotonic() + 900
    remaining = set(started)
    while remaining and time.monotonic() < deadline:
        for name in sorted(remaining):
            destination = out / f"{name}.mp4"
            if valid_video(destination):
                remaining.remove(name)
                continue
            route = f"{QUEUE_APP}/requests/{UUID(started[name])}"
            status = fal.http_json(route + "/status", key)
            if status.get("status") != "COMPLETED":
                continue
            video = fal.http_json(route, key)["video"]
            temp = destination.with_suffix(".download")
            fal.download(video["url"], temp)
            if not valid_video(temp):
                temp.unlink()
                raise ValueError(f"{name}: result is not a usable 6s portrait MP4")
            temp.replace(destination)
            remaining.remove(name)
            print(f"{name} downloaded", flush=True)
        if remaining:
            time.sleep(6)
    if remaining:
        print(f"Still pending: {', '.join(sorted(remaining))}. Existing requests can be resumed.", file=sys.stderr)
    return int(bool(remaining))


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--max-usd", type=parse_cap, required=True)
    parser.add_argument("--fingerprint", help="approved batch SHA-256, required with --fire")
    parser.add_argument("--fire", action="store_true")
    args = parser.parse_args()
    try:
        batch = args.batch.resolve(strict=True)
        if args.fire:
            batch = fal.under_work(str(batch), "batch")
        return run(batch, args.max_usd, args.fire, args.fingerprint)
    except fal.FalError as exc:
        print(f"fal request failed (HTTP {exc.code}). Inspect the request ledger before resuming.", file=sys.stderr)
        return 1
    except (KeyError, OSError, TypeError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"Stopped: {exc.__class__.__name__}.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
