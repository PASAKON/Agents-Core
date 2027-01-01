"""Queue for the clip breakdown tool: a boxed room adds a clip, one runner on the host does the work.

  add:    python3 tools/g2_queue.py add --by cmo --clip /opt/MoonieXHQ/Work/x/clip.mp4 [--name ep12] [--channel mypasakon --video-id 123] [--speech] [--text]
  add:    python3 tools/g2_queue.py add --by coo --url https://www.youtube.com/watch?v=... [--name vid12]
  status: python3 tools/g2_queue.py status
  run:    bash scripts/hub/org-python.sh tools/g2_queue.py run [--loop --max-minutes 110]     (host only)

Results go to <work>/<name>/; the room that asked gets a letter when its clip is done or has failed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from urllib.parse import parse_qs, urlsplit

from lib.roles import c_level_roles  # noqa: E402
from tools.g2_transcribe import (  # noqa: E402
    SLIDES_MODES,
    is_youtube_url,
    load_config as load_transcribe_config,
    normalize_slides_mode,
    validate_transcribe_clip,
    validate_transcribe_url,
)

REPO = Path(__file__).resolve().parent.parent
WORK = Path(os.environ.get("G2_WORK", "/opt/MoonieXHQ/Work/video-breakdown-g2"))
CLIP_ROOTS = [Path(p) for p in os.environ.get("G2_CLIP_ROOTS", "/opt/MoonieXHQ/Work:/opt/MoonieXHQ/Assets").split(":")]
RETENTION_DIRS = [Path("/opt/MoonieXHQ/Agents/Core/state/cgo/mpk"), Path("/opt/MoonieXHQ/Agents/Core/state/cgo/bl")]
ROLES = c_level_roles()
CHANNELS = ("external", "mypasakon", "black_liquidity", "jadetally")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,59}")
JOB_TIMEOUT_S = 7200


def _ensure_dir_mode(path: Path, mode: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, mode)
    except PermissionError:
        pass


def _read(p: Path) -> dict:
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(p), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"not a regular file: {p}")
    except Exception:
        os.close(fd)
        raise
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        return json.loads(fh.read())


def _write(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp_name = f".{p.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    dir_fd = os.open(str(p.parent), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    replaced = False
    try:
        fd = os.open(
            tmp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o644,
            dir_fd=dir_fd,
        )
        try:
            os.fchmod(fd, 0o644)
        except Exception:
            os.close(fd)
            raise
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
        os.replace(tmp_name, p.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        replaced = True
    finally:
        if not replaced:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
        os.close(dir_fd)


def _name_from_url(url: str) -> str:
    parsed = urlsplit(url)
    qs = parse_qs(parsed.query)
    raw = (qs.get("v") or [""])[0] or parsed.path.rstrip("/").rsplit("/", 1)[-1] or "video"
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-._")[:60]
    return clean if clean and NAME.fullmatch(clean) else f"vid-{dt.datetime.now():%Y%m%d%H%M%S}"


def check(job: dict) -> dict:
    """Validate a job. The runner calls this too: a room can write any file into the queue folder."""
    if job.get("by") not in ROLES:
        raise ValueError(f"by must be one of {ROLES}")
    jtype = str(job.get("type") or ("transcribe" if job.get("url") else "breakdown"))
    slides = normalize_slides_mode(job.get("slides"))
    if jtype == "transcribe":
        has_url = bool(str(job.get("url") or "").strip())
        has_clip = bool(str(job.get("clip") or "").strip())
        if has_url and has_clip:
            raise ValueError("transcribe jobs accept either --url or --clip, not both")
        if not has_url and not has_clip:
            raise ValueError("transcribe jobs require --url or --clip")
        if has_clip:
            if slides != "off":
                raise ValueError("--slides is only supported for YouTube URLs (youtube.com / youtu.be)")
            safe_clip = validate_transcribe_clip(str(job.get("clip") or ""))
            name = str(job.get("name") or re.sub(r"[^A-Za-z0-9._-]+", "-", safe_clip.stem).strip("-._")[:60])
            if not NAME.fullmatch(name):
                raise ValueError(f"bad name {name!r}: use letters, digits, '-', '_' or '.'")
            return {"type": "transcribe", "clip": str(safe_clip), "name": name, "by": job["by"]}
        cfg = load_transcribe_config()
        safe_url = validate_transcribe_url(str(job.get("url") or ""), cfg["allowed_domains"])
        if slides != "off" and not is_youtube_url(safe_url):
            raise ValueError("--slides is only supported for YouTube URLs (youtube.com / youtu.be)")
        name = str(job.get("name") or _name_from_url(safe_url))
        if not NAME.fullmatch(name):
            raise ValueError(f"bad name {name!r}: use letters, digits, '-', '_' or '.'")
        result = {"type": "transcribe", "url": safe_url, "name": name, "by": job["by"]}
        if slides != "off":
            result["slides"] = slides
        return result
    if jtype != "breakdown":
        raise ValueError(f"unknown job type {jtype!r}")
    if slides != "off":
        raise ValueError("--slides is only supported for YouTube URLs (youtube.com / youtu.be)")
    if job.get("url"):
        raise ValueError("breakdown jobs take --clip, not --url")

    clip = Path(str(job.get("clip", ""))).resolve()
    if not any(clip.is_relative_to(r.resolve()) for r in CLIP_ROOTS):
        raise ValueError(f"the clip must be under {' or '.join(map(str, CLIP_ROOTS))}: {clip}")
    if clip.suffix.lower() not in (".mp4", ".mov", ".webm", ".mkv") or not clip.is_file():
        raise ValueError(f"no such video file: {clip}")
    name = str(job.get("name") or re.sub(r"[^A-Za-z0-9._-]+", "-", clip.stem).strip("-._")[:60])
    if not NAME.fullmatch(name):
        raise ValueError(f"bad name {name!r}: use letters, digits, '-', '_' or '.'")
    if job.get("channel", "external") not in CHANNELS:
        raise ValueError(f"channel must be one of {CHANNELS}")
    vid = str(job.get("video_id") or "")
    if vid and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,39}", vid):
        raise ValueError(f"bad video id {vid!r}")
    return {"type": "breakdown", "clip": str(clip), "name": name, "by": job["by"], "channel": job.get("channel", "external"),
            "video_id": vid, "text": bool(job.get("text")), "speech": bool(job.get("speech"))}


def find_pull(video_id: str) -> Path | None:
    """Newest pull file that holds a curve for this video."""
    if not video_id:
        return None
    for p in sorted((p for d in RETENTION_DIRS for p in d.glob("pull-*.json")), key=lambda p: p.name, reverse=True):
        vids = _read(p).get("videos") or []
        if any(str(v.get("video_id") or v.get("id") or "") == video_id for v in vids):
            return p
    return None


def command(job: dict) -> list[str]:
    if job.get("type") == "transcribe":
        out = str(WORK / "transcripts" / job["name"])
        if job.get("clip"):
            return [sys.executable, str(REPO / "tools" / "g2_transcribe.py"),
                    "--clip", job["clip"], "--out", out, "--name", job["name"]]
        cmd = [sys.executable, str(REPO / "tools" / "g2_transcribe.py"),
               "--url", job["url"], "--out", out, "--name", job["name"]]
        slides_mode = normalize_slides_mode(job.get("slides"))
        if slides_mode != "off":
            cmd += ["--slides", slides_mode]
        return cmd
    cmd = [sys.executable, str(REPO / "tools" / "video_breakdown_g2.py"), job["clip"], "--out", str(WORK / job["name"]),
           "--clip-id", job["name"], "--channel", job["channel"], "--local"]
    pull = find_pull(job["video_id"])
    if pull:
        cmd += ["--video-id", job["video_id"], "--retention-pull", str(pull)]
    else:
        cmd += ["--retention-source", "none_external"]
    return cmd + ([] if job["speech"] else ["--skip-speech"]) + ([] if job["text"] else ["--skip-ocr"])


def notify(by: str, subject: str, text: str) -> None:
    r = subprocess.run([sys.executable, "-m", "tools.send_to_cxo", "--from", "cto", "--prio", "normal",
                        "--subject", subject, by, text], cwd=REPO, capture_output=True, text=True, timeout=90)
    if r.returncode:
        print(f"letter to {by} failed: {(r.stderr or r.stdout)[-300:]}", flush=True)


def _grant_coo_read_acl(out_dir: Path, acl_runner=subprocess.run, label: str = "") -> bool:
    """Grant read-only recursive ACL to sompong after a --by coo job succeeds; never fails the job."""
    prefix = f"{label}: " if label else ""
    try:
        if out_dir.is_symlink() or not out_dir.is_dir():
            print(f"{prefix}ACL skipped (not a regular directory): {out_dir}", flush=True)
            return False
        if not out_dir.resolve().is_relative_to(WORK.resolve()):
            print(f"{prefix}ACL skipped (outside WORK): {out_dir}", flush=True)
            return False
        r = acl_runner(
            ["setfacl", "-R", "-m", "u:sompong:rX", str(out_dir)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if r.returncode != 0:
            detail = (r.stderr or r.stdout or f"rc={r.returncode}").strip()[:200]
            print(f"{prefix}ACL grant failed for {out_dir}: {detail}", flush=True)
            return False
        return True
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"{prefix}ACL grant failed for {out_dir}: {type(exc).__name__}: {exc}", flush=True)
        return False


def run_one(path: Path, send=notify, runner=subprocess.run, acl_runner=subprocess.run) -> bool:
    raw: dict = {}
    t0 = time.monotonic()
    log = WORK / "queue" / "logs" / f"{path.stem}.log"
    _ensure_dir_mode(log.parent, 0o2755)
    try:
        raw = _read(path)
        job = check(raw)
        with log.open("w", encoding="utf-8") as f:
            r = runner(command(job), cwd=REPO, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, timeout=JOB_TIMEOUT_S)
        error = "" if r.returncode == 0 else f"exit {r.returncode}: " + " | ".join(log.read_text(encoding="utf-8").splitlines()[-3:])
    except (ValueError, OSError, AttributeError, subprocess.TimeoutExpired) as e:
        job, error = raw if isinstance(raw, dict) else {}, str(e)
    mins = round((time.monotonic() - t0) / 60, 1)
    dest_dir = WORK / "queue" / ("failed" if error else "done")
    _ensure_dir_mode(dest_dir, 0o2755)
    _write(dest_dir / path.name, {**job, "minutes": mins, "error": error[:1500]})
    path.unlink()
    if job.get("by") in ROLES:
        name = str(job.get("name") or "")
        if job.get("type") == "transcribe":
            out = WORK / "transcripts" / name
            if not error and job.get("by") == "coo" and name:
                _grant_coo_read_acl(out, acl_runner=acl_runner, label=path.stem)
            if error:
                send(job["by"], f"transcript failed: {job.get('name')}", f"{error[:600]}\nLog: {log}")
            else:
                tail_note = (
                    "Files uploaded and md5-verified on Drive; source clip left untouched."
                    if job.get("clip")
                    else "Files uploaded and md5-verified on Drive; downloaded mp4 removed."
                )
                send(job["by"], f"transcript ready: {job.get('name')}",
                     f"Folder: {out}\n{tail_note} Took {mins} min.")
        else:
            out = WORK / name
            if not error and job.get("by") == "coo" and name:
                _grant_coo_read_acl(out, acl_runner=acl_runner, label=path.stem)
            if error:
                send(job["by"], f"clip breakdown failed: {job.get('name')}", f"{error[:600]}\nLog: {log}")
            else:
                send(job["by"], f"clip breakdown ready: {job['name']}",
                     f"Folder: {out}\nRead EDIT-BRIEF.md first, then sheets/. Took {mins} min. How to use it: {WORK}/HOWTO.md")
    print(f"{path.stem}: {'FAILED ' + error[:200] if error else 'done'} ({mins} min)", flush=True)
    return not error


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("--by", required=True, choices=ROLES)
    a.add_argument("--clip", default="")
    a.add_argument("--url", default="", help="HTTPS YouTube or TikTok URL (transcribe job; no local path allowed)")
    a.add_argument("--name", default="")
    a.add_argument("--channel", default="external", choices=CHANNELS)
    a.add_argument("--video-id", default="")
    a.add_argument("--speech", action="store_true", help="also write down the speech (very slow on Contabo)")
    a.add_argument("--text", action="store_true", help="also read on-screen text (slow, about half right; the sheets are better)")
    a.add_argument(
        "--slides",
        nargs="?",
        const="auto",
        default="off",
        choices=SLIDES_MODES,
        help="YouTube-only 2-stage slide extraction: auto (4-frame probe -> conditional slide extract) or force (YouTube-only, bypass probe)",
    )
    sub.add_parser("status")
    r = sub.add_parser("run")
    r.add_argument("--loop", action="store_true")
    r.add_argument("--max-minutes", type=float, default=110)
    args = ap.parse_args(argv)
    inbox = WORK / "queue" / "inbox"
    _ensure_dir_mode(inbox, 0o3775)
    for sub_name in ("done", "failed", "logs"):
        _ensure_dir_mode(WORK / "queue" / sub_name, 0o2755)

    if args.cmd == "add":
        try:
            job = check(vars(args))
        except ValueError as e:
            print(f"REFUSED: {e}", file=sys.stderr)
            return 2
        if args.video_id and not find_pull(args.video_id):
            print(f"note: no retention data for video {args.video_id}; the breakdown runs without it")
        _write(inbox / f"{dt.datetime.now():%Y%m%d-%H%M%S}-{job['name']}.json", job)
        print(f"queued {job['name']}; {len(list(inbox.glob('*.json')))} waiting. Result: {WORK / job['name']}")
        return 0
    if args.cmd == "status":
        for state in ("inbox", "done", "failed"):
            for p in sorted((WORK / "queue" / state).glob("*.json"))[-10:]:
                d = _read(p)
                print(f"{state:7} {p.stem}  by={d.get('by')} min={d.get('minutes', '-')} {d.get('error', '')[:160]}")
        return 0

    with (WORK / "queue" / "runner.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another runner is active")
            return 0
        end = time.monotonic() + args.max_minutes * 60
        while True:
            jobs = sorted(inbox.glob("*.json"))
            if jobs:
                run_one(jobs[0])
            elif not args.loop:
                return 0
            else:
                time.sleep(10)
            if time.monotonic() > end:
                return 0


if __name__ == "__main__":
    raise SystemExit(main())
