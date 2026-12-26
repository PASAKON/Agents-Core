"""Video upscale on fal (topaz/upscale/video/generative and topaz/upscale/video/precision) that stops at its own
spend cap: a declared spend tool for Run Inbox script cards (Console docs/run.md §Spend label, config/spend-tools.txt).
CMO Ging, 2026-12-13.

A job file lists one or more upscale calls against one local MP4/MOV input video. Before each call the tool reads the
input video's duration and frame rate from its ISO BMFF (moov/mvhd + video trak mdhd/stts) headers, prices the call at
the model's conservative 4K per-second rate (doubled when input FPS > 30.5, refused above 60.5 FPS; target_fps is not
accepted so frame interpolation cannot increase billed frames), and stops if the running total would pass --max-usd.
The total starts from the attempts already in the job's ledger, so every run of one job shares one cap. Every attempt
counts as spent, failed or not, so two server errors (HTTP 5xx) in a row stop the job. A call whose output video file
already exists is skipped and costs nothing.

The fal key comes from FAL_MEDIA_API_KEY_RW in the environment, or, on a Run card, from Infisical
(Agents-Core prod /cmo-media) as this host's machine identity. It is never printed, and it goes only to
queue.fal.run and rest.alpha.fal.ai (to initiate a fal storage upload), never to the file host the media
comes from or goes to, and never through a redirect. Standard library only: a script card runs this file with python3.

Job file (JSON). Every path is absolute and under /opt/MoonieXHQ/Work/ (or the host checkout's Work/ root):
  {"video_file": "/opt/MoonieXHQ/Work/<job>/in/clip.mp4",
   "out_dir": "/opt/MoonieXHQ/Work/<job>/out",
   "calls": [
     {"name": "starlight_fast2", "model": "Starlight Fast 2", "upscale_factor": 4, "H264_output": true},
     {"name": "precision_iris", "model": "Iris", "upscale_factor": 4, "H264_output": true}
   ]}

Usage: python3 tools/fal_upscale.py --job /opt/MoonieXHQ/Work/<job>/job.json --max-usd 3.20 [--dry-run]
Exit: 0 every call saved or skipped · 1 a call failed · 2 bad job, ledger or arguments ·
      3 stopped before the cap · 4 no key
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import http.client
import json
import math
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = Path("/opt/MoonieXHQ/Work")

EP_GEN = "topaz/upscale/video/generative"
EP_PREC = "topaz/upscale/video/precision"

# Conservative 4K @ <=30 fps USD/s rates from official fal.ai model pricing pages ($2.60/10s, $1.30/10s, $0.60/10s).
# Input videos with 30.5 < fps <= 60.5 double the per-second rate; fps > 60.5 is refused.
MODELS: dict[str, tuple[str, float, float]] = {
    # model_name: (endpoint, usd_per_s_4k_30fps, max_factor)
    "Starlight Precise 2.6": (EP_GEN, 0.26, 4.0),
    "Starlight HQ": (EP_GEN, 0.26, 4.0),
    "Starlight Mini": (EP_GEN, 0.26, 4.0),
    "Starlight Sharp": (EP_GEN, 0.26, 4.0),
    "Starlight Fast 2": (EP_GEN, 0.13, 4.0),
    "Proteus": (EP_PREC, 0.06, 4.0),
    "Iris": (EP_PREC, 0.06, 4.0),
    "Iris Low Quality": (EP_PREC, 0.06, 4.0),
    "Artemis High Quality": (EP_PREC, 0.06, 4.0),
    "Artemis Medium Quality": (EP_PREC, 0.06, 4.0),
    "Artemis Low Quality": (EP_PREC, 0.06, 4.0),
    "Gaia HQ": (EP_PREC, 0.06, 4.0),
    "Gaia CG": (EP_PREC, 0.06, 4.0),
    "Rhea": (EP_PREC, 0.06, 4.0),
    "Proteus Natural": (EP_PREC, 0.05, 2.0),
    "Gaia 2": (EP_PREC, 0.03, 2.0),
}

JOB_KEYS = {"video_file", "out_dir", "calls"}
CALL_KEYS = {"name", "model", "upscale_factor", "H264_output"}
QUEUE = "https://queue.fal.run/"
UPLOAD_URL = "https://rest.alpha.fal.ai/storage/upload/initiate?storage_type=fal-cdn-v3"
STORAGE_HOSTS = ("https://v3.fal.media/", "https://v3b.fal.media/", "https://fal.media/")
KEY_NAME = "FAL_MEDIA_API_KEY_RW"
KEY_PROJECT, KEY_ENV, KEY_PATH = "Agents-Core", "prod", "/cmo-media"
KEY_RE = re.compile(r"^[!-~]{8,1024}$")
MAX_ANSWER = 1 << 20
MAX_IN_VIDEO = 128 << 20
MAX_OUT_VIDEO = 512 << 20
MAX_CALLS = 16
MAX_SECONDS = 300.0
MAX_FPS = 60.5
POLL_S, POLL_N = 5, 360
MAX_SERVER_ERRORS = 2
VIDEO_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime"}
VIDEO_EXT = {"video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm"}
VIDEO_EXTS = sorted(set(VIDEO_EXT.values()))
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
CAP_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")
EXIT_FAIL, EXIT_BAD, EXIT_CAP, EXIT_KEY = 1, 2, 3, 4


class JobError(ValueError):
    """The job file, a path in it or its ledger is not usable; nothing was spent."""


class FalError(Exception):
    def __init__(self, code: int, text: str) -> None:
        super().__init__(f"HTTP {code}: {text}")
        self.code = code


class _Redirects(urllib.request.HTTPRedirectHandler):
    follow = True

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.follow or not newurl.startswith("https://"):
            return None
        fp.close()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirects(_Redirects):
    follow = False


_queue_open = urllib.request.build_opener(_NoRedirects).open
_file_open = urllib.request.build_opener(_Redirects).open


def under_work(p: object, what: str) -> Path:
    if not isinstance(p, str) or not os.path.isabs(p):
        raise JobError(f"{what} must be an absolute path")
    real = Path(os.path.realpath(p))
    if Path(os.path.realpath(WORK)) not in real.parents:
        raise JobError(f"{what} must be under {WORK}")
    return real


def _media_file(p: object, what: str) -> Path:
    real = under_work(p, what)
    if real.suffix.lower() not in VIDEO_TYPES:
        raise JobError(f"{what} must be one of {sorted(VIDEO_TYPES)}")
    try:
        st = real.stat()
    except OSError as e:
        raise JobError(f"cannot read {what} ({e.__class__.__name__})") from None
    if not os.path.isfile(real) or not 1 <= st.st_size <= MAX_IN_VIDEO:
        raise JobError(f"{what} must be a regular file of 1 to {MAX_IN_VIDEO} bytes")
    return real


def _iter_boxes(buf: memoryview, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        sz = struct.unpack_from(">I", buf, pos)[0]
        btype = bytes(buf[pos + 4 : pos + 8])
        hdr = 8
        if sz == 1:
            if pos + 16 > end:
                break
            sz = struct.unpack_from(">Q", buf, pos + 8)[0]
            hdr = 16
        elif sz == 0:
            sz = end - pos
        if sz < hdr or pos + sz > end:
            break
        yield btype, pos + hdr, pos + sz
        pos += sz


def _box_duration(buf: memoryview, start: int, end: int) -> float | None:
    if start + 4 > end:
        return None
    ver = buf[start]
    if ver == 0 and start + 20 <= end:
        ts, dur = struct.unpack_from(">II", buf, start + 12)
    elif ver == 1 and start + 32 <= end:
        ts, dur = struct.unpack_from(">IQ", buf, start + 20)
    else:
        return None
    if ts <= 0 or dur <= 0:
        return None
    return dur / ts


def _stts_frames(buf: memoryview, start: int, end: int) -> int:
    if start + 8 > end:
        return 0
    count = struct.unpack_from(">I", buf, start + 4)[0]
    if start + 8 + count * 8 > end:
        return 0
    total = 0
    for i in range(count):
        sc, _delta = struct.unpack_from(">II", buf, start + 8 + i * 8)
        total += sc
    return total


def video_timing(path: Path) -> tuple[float, float]:
    """Return (seconds, fps) parsed from ISO BMFF moov/mvhd and video trak mdia/mdhd + stbl/stts."""
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise JobError(f"cannot read {path.name} ({e.__class__.__name__})") from None
    mv = memoryview(raw)
    mvhd_sec: float | None = None
    vid_sec: float | None = None
    vid_frames = 0
    for btype, bstart, bend in _iter_boxes(mv, 0, len(mv)):
        if btype != b"moov":
            continue
        for ctype, cstart, cend in _iter_boxes(mv, bstart, bend):
            if ctype == b"mvhd":
                mvhd_sec = _box_duration(mv, cstart, cend)
            elif ctype == b"trak":
                is_vide = False
                t_sec: float | None = None
                t_frames = 0
                for tktype, tkstart, tkend in _iter_boxes(mv, cstart, cend):
                    if tktype != b"mdia":
                        continue
                    for mdtype, mdstart, mdend in _iter_boxes(mv, tkstart, tkend):
                        if mdtype == b"mdhd":
                            t_sec = _box_duration(mv, mdstart, mdend)
                        elif mdtype == b"hdlr" and mdstart + 12 <= mdend:
                            if bytes(mv[mdstart + 8 : mdstart + 12]) == b"vide":
                                is_vide = True
                        elif mdtype == b"minf":
                            for mntype, mnstart, mnend in _iter_boxes(mv, mdstart, mdend):
                                if mntype == b"stbl":
                                    for sttype, ststart, stend in _iter_boxes(mv, mnstart, mnend):
                                        if sttype == b"stts":
                                            t_frames = _stts_frames(mv, ststart, stend)
                if is_vide and t_sec and t_frames > 0:
                    vid_sec = t_sec
                    vid_frames = t_frames
    sec = max(s for s in (mvhd_sec, vid_sec) if s is not None) if (mvhd_sec or vid_sec) else 0.0
    if not 0 < sec <= MAX_SECONDS or not vid_sec or vid_frames <= 0:
        raise JobError(f"cannot read valid video duration/frames of {path.name} (<= {MAX_SECONDS:g} s)")
    fps = vid_frames / vid_sec
    if not 0 < fps <= MAX_FPS:
        raise JobError(f"{path.name}: video FPS ({fps:.2f}) must be > 0 and at most {MAX_FPS:g}")
    return sec, fps


def load_job(job_path: Path) -> dict:
    try:
        job = json.loads(job_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise JobError(f"cannot read the job file ({e.__class__.__name__})") from None
    if not isinstance(job, dict) or set(job) != JOB_KEYS:
        raise JobError(f"the job file must hold one object with {sorted(JOB_KEYS)}")
    video_path = _media_file(job.get("video_file"), "video_file")
    seconds, fps = video_timing(video_path)
    fps_mult = 2.0 if fps > 30.5 else 1.0
    out_dir = under_work(job.get("out_dir"), "out_dir")
    calls = job.get("calls")
    if not isinstance(calls, list) or not 1 <= len(calls) <= MAX_CALLS:
        raise JobError(f"calls must be a list of 1 to {MAX_CALLS} calls")
    seen: set[str] = set()
    out = []
    for i, c in enumerate(calls, 1):
        if not isinstance(c, dict) or set(c) - CALL_KEYS or "name" not in c or "model" not in c:
            raise JobError(f"call {i} must be an object with name, model and optional upscale_factor, H264_output")
        name = c.get("name")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name) or name in seen:
            raise JobError(f"call {i}: name must be unique and match {NAME_RE.pattern}")
        seen.add(name)
        model = c.get("model")
        if not isinstance(model, str) or model not in MODELS:
            raise JobError(f"call {i}: model must be one of {sorted(MODELS)}")
        endpoint, base_rate, max_factor = MODELS[model]
        factor = c.get("upscale_factor", 2.0)
        if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not math.isfinite(factor):
            raise JobError(f"call {i}: upscale_factor must be a number")
        factor_f = float(factor)
        if not 1.0 <= factor_f <= max_factor:
            raise JobError(f"call {i}: upscale_factor for {model} must be 1 to {max_factor:g}")
        h264 = c.get("H264_output", True)
        if not isinstance(h264, bool):
            raise JobError(f"call {i}: H264_output must be a boolean")
        rate = base_rate * fps_mult
        body = {"model": model, "upscale_factor": factor_f, "H264_output": h264}
        out.append({"name": name, "endpoint": endpoint, "model": model, "rate": rate, "body": body})
    return {"video": video_path, "seconds": seconds, "fps": fps, "out_dir": out_dir, "calls": out}


def ledger_path(job_path: Path) -> Path:
    return job_path.with_name(job_path.name.removesuffix(".json") + ".ledger.jsonl")


def ledger_spent(lf) -> float:
    lf.seek(0)
    total = 0.0
    for n, line in enumerate(lf, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if row["what"] == "attempt":
                usd = float(row["usd"])
                if not (math.isfinite(usd) and usd >= 0):
                    raise ValueError
                total += usd
        except (ValueError, KeyError, TypeError):
            raise JobError(f"ledger row {n} is unreadable; fix the ledger by hand before spending") from None
    return total


def write_row(lf, row: dict) -> None:
    lf.seek(0, os.SEEK_END)
    lf.write(json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **row},
                        ensure_ascii=False) + "\n")
    lf.flush()
    os.fsync(lf.fileno())


def fetch_key() -> str | None:
    key = os.environ.get(KEY_NAME, "").strip()
    if not key:
        try:
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from tools import infisical_setup as inf
            org = inf.Org(inf.self_host())
            secret = inf._get_secret(org, inf._project(org, KEY_PROJECT)["id"], KEY_ENV, KEY_NAME, KEY_PATH)
        except (Exception, SystemExit) as e:
            print(f"no key: Infisical lookup failed ({e.__class__.__name__})", file=sys.stderr)
            return None
        value = (secret or {}).get("secretValue")
        key = value.strip() if isinstance(value, str) else ""
    if not key:
        print(f"no key: {KEY_NAME} is empty", file=sys.stderr)
        return None
    if not KEY_RE.fullmatch(key):
        print("no key: the stored key is not one line of printable ASCII", file=sys.stderr)
        return None
    return key


def http_json(url: object, key: str, body: dict | None = None) -> dict:
    if not isinstance(url, str) or not (url.startswith(QUEUE) or url == UPLOAD_URL):
        raise FalError(0, "refusing to send the key off queue.fal.run")
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"},
                                 method="GET" if body is None else "POST")
    req.add_unredirected_header("Authorization", f"Key {key}")
    try:
        with _queue_open(req, timeout=120) as f:
            raw = f.read(MAX_ANSWER + 1)
    except urllib.error.HTTPError as e:
        text = e.read(MAX_ANSWER).decode(errors="replace").replace(key, "<redacted>")
        raise FalError(e.code, text[:300]) from None
    if len(raw) > MAX_ANSWER:
        raise FalError(0, f"the answer is larger than {MAX_ANSWER} bytes")
    res = json.loads(raw)
    if not isinstance(res, dict):
        raise FalError(0, "the answer is not a JSON object")
    return res


def upload(path: Path, key: str) -> str:
    suffix = path.suffix.lower()
    ct = VIDEO_TYPES.get(suffix)
    if not ct:
        raise FalError(0, f"unsupported media file type {path.suffix}")
    data = path.read_bytes()
    if not 1 <= len(data) <= MAX_IN_VIDEO:
        raise FalError(0, f"{path.name} must be 1 to {MAX_IN_VIDEO} bytes")
    ini = http_json(UPLOAD_URL, key, {"content_type": ct, "file_name": path.name})
    up, file_url = ini.get("upload_url"), ini.get("file_url")
    if (not isinstance(up, str) or not up.startswith(STORAGE_HOSTS)
            or not isinstance(file_url, str) or not file_url.startswith(STORAGE_HOSTS)):
        raise FalError(0, "refusing to upload off fal storage")
    req = urllib.request.Request(up, data=data, headers={"Content-Type": ct}, method="PUT")
    try:
        with _queue_open(req, timeout=300) as f:
            f.read(MAX_ANSWER)
    except urllib.error.HTTPError as e:
        text = e.read(MAX_ANSWER).decode(errors="replace").replace(key, "<redacted>")
        raise FalError(e.code, text[:300]) from None
    return file_url


def download(url: object, dest: Path) -> None:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise FalError(0, "the video URL is not https")
    with _file_open(url, timeout=600) as f:
        want = None if getattr(f, "chunked", False) else str(f.headers.get("Content-Length") or "").strip()
        data = f.read(MAX_OUT_VIDEO + 1)
    if len(data) > MAX_OUT_VIDEO:
        raise FalError(0, f"the video file is larger than {MAX_OUT_VIDEO} bytes")
    if not data or (want and want.isdigit() and int(want) != len(data)):
        raise FalError(0, f"the video file arrived empty or cut off ({len(data)} of {want or '?'} bytes)")
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(dest)


def video_ext(video: object) -> str:
    if not isinstance(video, dict):
        raise ValueError("fal's answer holds no video file")
    ext = VIDEO_EXT.get(str(video.get("content_type") or "").split(";")[0].strip().lower())
    if ext:
        return ext
    suffix = urllib.parse.urlsplit(str(video.get("url") or "")).path.rpartition(".")[2].lower()
    return suffix if suffix in VIDEO_EXTS else "mp4"


def one_call(key: str, endpoint: str, body: dict) -> tuple[str | None, dict]:
    sub = http_json(QUEUE + endpoint, key, body)
    for _ in range(POLL_N):
        st = http_json(sub["status_url"], key).get("status")
        if st == "COMPLETED":
            break
        if st in ("FAILED", "CANCELLED"):
            raise FalError(0, f"queue job ended with status {st}, request {sub.get('request_id')}")
        time.sleep(POLL_S)
    else:
        raise FalError(0, f"not COMPLETED after {POLL_S * POLL_N} s, request {sub.get('request_id')}")
    return sub.get("request_id"), http_json(sub["response_url"], key)


def cap_number(s: str) -> float:
    if not CAP_RE.fullmatch(s):
        raise argparse.ArgumentTypeError("a plain number such as 3.20")
    return float(s)


def _open_spend_reservation(amount: float, episode_id: str | None = None):
    try:
        import importlib
        root = Path(__file__).resolve().parent.parent
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        mod = importlib.import_module("lib.spend_gate")
    except ImportError:
        return None
    res = mod.PipeSpendReservation(provider="fal", unit="usd", amount=amount, episode_id=episode_id)
    res.reserve()
    return res


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    ap.add_argument("--job", required=True, help="the job file, an absolute path under /opt/MoonieXHQ/Work/")
    ap.add_argument("--max-usd", required=True, type=cap_number, help="never spend more than this, in USD")
    ap.add_argument("--dry-run", action="store_true", help="price the job; call nothing, write nothing")
    a = ap.parse_args(raw_argv)
    if sum(v == "--max-usd" or v.startswith("--max-usd=") for v in raw_argv) != 1:
        ap.error("--max-usd must occur exactly once")
    try:
        job_path = under_work(a.job, "--job")
        job = load_job(job_path)
    except JobError as e:
        print(f"bad job: {e}", file=sys.stderr)
        return EXIT_BAD
    video_path, seconds, fps, out_dir = job["video"], job["seconds"], job["fps"], job["out_dir"]
    led = ledger_path(job_path)
    if a.dry_run and not led.exists():
        lf = None
        spent = 0.0
    else:
        lf = open(led, "a+", encoding="utf-8")
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another run of this job holds its ledger", file=sys.stderr)
            lf.close()
            return EXIT_BAD
        try:
            spent = ledger_spent(lf)
        except JobError as e:
            print(f"bad ledger: {e}", file=sys.stderr)
            lf.close()
            return EXIT_BAD
    print(f"fal_upscale: {len(job['calls'])} calls on {video_path.name} ({seconds:.2f} s @ {fps:.2f} fps); "
          f"ledger ${spent:.4f}; cap ${a.max_usd:g}", flush=True)
    key = None
    if not a.dry_run:
        key = fetch_key()
        if not key:
            if lf:
                lf.close()
            return EXIT_KEY
    redact = (lambda s: s.replace(key, "<redacted>")) if key else (lambda s: s)
    saved = skipped = fails = server_errors = 0
    uploaded: dict[Path, str] = {}
    try:
        for c in job["calls"]:
            name = c["name"]
            have = [p for p in (out_dir / f"{name}.{x}" for x in VIDEO_EXTS) if p.exists()]
            if have:
                skipped += 1
                print(f"skip {name}: {have[0].name} exists", flush=True)
                continue
            cost = seconds * c["rate"]
            if spent + cost > a.max_usd + 1e-12:
                print(f"STOP before {name}: ${spent + cost:.4f} would pass the cap ${a.max_usd:g}", flush=True)
                return EXIT_CAP
            spent += cost
            if a.dry_run:
                print(f"dry run: {name} ({c['model']}) {seconds:.2f} s ${cost:.4f}, total ${spent:.4f}", flush=True)
                continue
            try:
                spend_res = _open_spend_reservation(cost, episode_id=job_path.stem)
            except Exception as exc:
                print(f"spend gate refused {name}: {exc}", flush=True)
                return EXIT_CAP
            write_row(lf, {"what": "attempt", "name": name, "endpoint": c["endpoint"], "model": c["model"],
                           "seconds": round(seconds, 3), "fps": round(fps, 3), "usd": round(cost, 6)})
            called_api = False
            try:
                if video_path not in uploaded:
                    uploaded[video_path] = upload(video_path, key)
                body = {**c["body"], "video_url": uploaded[video_path]}
                called_api = True
                rid, res = one_call(key, c["endpoint"], body)
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"{name}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                                      encoding="utf-8")
                video_out = out_dir / f"{name}.{video_ext(res.get('video') if isinstance(res, dict) else None)}"
                download(res["video"]["url"], video_out)
            except FalError as e:
                if spend_res is not None:
                    spend_res.settle(cost) if called_api else spend_res.release()
                write_row(lf, {"what": "result", "name": name, "ok": False, "code": e.code})
                print(f"FAIL {name}: {redact(str(e))}", flush=True)
                fails += 1
                if e.code in (401, 403):
                    print("the key or the account was refused; stopping the job", flush=True)
                    return EXIT_FAIL
                server_errors = server_errors + 1 if e.code >= 500 else 0
                if server_errors >= MAX_SERVER_ERRORS:
                    print(f"{server_errors} server errors in a row: the model looks down; stopping the job",
                          flush=True)
                    return EXIT_FAIL
                continue
            except (OSError, ValueError, KeyError, TypeError, RecursionError, http.client.HTTPException) as e:
                if spend_res is not None:
                    spend_res.settle(cost) if called_api else spend_res.release()
                write_row(lf, {"what": "result", "name": name, "ok": False, "code": e.__class__.__name__})
                print(f"FAIL {name}: {e.__class__.__name__}: {redact(str(e))[:200]}", flush=True)
                fails += 1
                server_errors = 0
                continue
            if spend_res is not None:
                spend_res.settle(cost)
            write_row(lf, {"what": "result", "name": name, "ok": True, "request_id": rid})
            saved += 1
            server_errors = 0
            print(f"saved {video_out.name}: {c['model']} {seconds:.2f} s ${cost:.4f}, request {rid}", flush=True)
    finally:
        print(f"done: {saved} saved, {skipped} skipped, {fails} failed; job ${spent:.4f} of cap "
              f"${a.max_usd:g}{' (dry run)' if a.dry_run else ''}; ledger {led}", flush=True)
        if lf:
            lf.close()
    return EXIT_FAIL if fails else 0


if __name__ == "__main__":
    sys.exit(main())
