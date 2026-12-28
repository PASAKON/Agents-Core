#!/usr/bin/env python3
"""Host-only URL -> video_grab -> faster-whisper turbo (th, int8, vad off) -> Drive REST -> md5 verify -> delete mp4.

Non-root rooms (e.g. sompong/coo) MUST NEVER call this module directly or hold Drive tokens;
they enqueue a `type=transcribe` job via `tools/g2_queue.py add --by coo --url <url>`.

Safety invariants:
  - Allowed URLs: HTTPS on YouTube / TikTok domains only (no userinfo, IPs, or arbitrary paths).
  - Free disk space < min_free_gb (default 5.0 GB) refuses to download.
  - Drive folder ID comes from config/video-transcripts.yaml; empty stops BEFORE upload.
  - Drive REST OAuth helper (ilag_rest) is lazy-imported ONLY inside upload_and_verify_drive().
  - Local downloaded .mp4 is deleted ONLY AFTER every uploaded file's md5Checksum read back
    directly by Drive file ID matches the local MD5, and ONLY if the file lives inside this
    job's download folder. On any mismatch, keep the .mp4 and exit non-zero (FAILED).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_CONFIG_PATH = Path(os.environ.get("VIDEO_TRANSCRIPTS_CONFIG", str(REPO_ROOT / "config" / "video-transcripts.yaml")))
DEFAULT_ALLOWED_DOMAINS = ("youtube.com", "youtu.be", "tiktok.com")
LOCAL_LOCK = "/opt/MoonieXHQ/Work/video-breakdown-g2/heavy.lock"
LOCAL_MAX_MEM = "2500M"


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load config/video-transcripts.yaml (safe defaults if YAML missing only for non-upload fields)."""
    cfg_path = path or DEFAULT_CONFIG_PATH
    cfg: dict[str, Any] = {
        "drive_folder_id": "",
        "min_free_gb": 5.0,
        "allowed_domains": list(DEFAULT_ALLOWED_DOMAINS),
        "whisper_model": "turbo",
        "whisper_compute_type": "int8",
        "whisper_language": "th",
        "whisper_cpu_threads": 3,
        "whisper_beam_size": 1,
    }
    if not cfg_path.is_file():
        return cfg
    import yaml

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"config must be a YAML mapping: {cfg_path}")
    cfg.update(raw)
    cfg["drive_folder_id"] = str(cfg.get("drive_folder_id") or "").strip()
    cfg["min_free_gb"] = float(cfg.get("min_free_gb") if cfg.get("min_free_gb") is not None else 5.0)
    domains = cfg.get("allowed_domains") or DEFAULT_ALLOWED_DOMAINS
    cfg["allowed_domains"] = [str(d).strip().lower().lstrip(".") for d in domains if str(d).strip()]
    return cfg


def validate_transcribe_url(url: str, allowed_domains: tuple[str, ...] | list[str] = DEFAULT_ALLOWED_DOMAINS) -> str:
    """Strictly validate an HTTPS YouTube/TikTok URL without touching Drive tokens or network."""
    u = (url or "").strip()
    if not u:
        raise ValueError("empty URL")
    if any(ch.isspace() or ord(ch) < 32 for ch in u):
        raise ValueError("URL contains whitespace or control characters")
    parsed = urlsplit(u)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"only https:// URLs are allowed (got {parsed.scheme!r})")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain userinfo")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL has no hostname")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError(f"IP literal URLs are not allowed: {host}")

    norm_allowed = tuple(str(d).strip().lower().lstrip(".") for d in allowed_domains if str(d).strip())
    if not any(host == d or host.endswith("." + d) for d in norm_allowed):
        raise ValueError(f"domain not allowed ({host}); allowed: {', '.join(norm_allowed)}")
    if not parsed.path or parsed.path == "/":
        raise ValueError("URL must point to a video, not a site root")
    return u


def check_free_disk_gb(target_dir: Path, min_free_gb: float = 5.0) -> float:
    """Return free GB on target_dir's filesystem; raise RuntimeError if below min_free_gb."""
    probe = target_dir
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    free_gb = usage.free / float(1024 ** 3)
    if free_gb < min_free_gb:
        raise RuntimeError(f"insufficient disk space: {free_gb:.2f} GB free < {min_free_gb:.2f} GB required")
    return free_gb


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fmt_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    m, s = divmod(sec, 60.0)
    return f"{int(m):02d}:{s:04.1f}"


_VTT_CUE_RE = re.compile(
    r"(?:(\d+):)?(\d{2}):(\d{2})\.(\d{3})\s*-->\s*(?:(\d+):)?(\d{2}):(\d{2})\.(\d{3})"
)
_VTT_TAG_RE = re.compile(r"<[^>]+>")


def _vtt_sec(h: str | None, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_vtt(text: str) -> list[dict[str, Any]]:
    """Parse WebVTT cues (HH:MM:SS.mmm or MM:SS.mmm), stripping tags and rolling duplicates."""
    segs: list[dict[str, Any]] = []
    last_txt = ""
    for block in re.split(r"\r?\n\r?\n+", text or ""):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        cue_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if cue_idx is None:
            continue
        m = _VTT_CUE_RE.search(lines[cue_idx])
        if not m:
            continue
        t0 = _vtt_sec(m.group(1), m.group(2), m.group(3), m.group(4))
        t1 = _vtt_sec(m.group(5), m.group(6), m.group(7), m.group(8))
        raw_txt = " ".join(lines[cue_idx + 1 :])
        clean = re.sub(r"\s+", " ", _VTT_TAG_RE.sub("", raw_txt)).strip()
        if not clean or clean == last_txt:
            continue
        segs.append({"start_s": round(t0, 3), "end_s": round(t1, 3), "text": clean})
        last_txt = clean
    return segs


def _pick_best_vtt(vtt_files: list[Path], preferred_lang: str = "th") -> Path | None:
    if not vtt_files:
        return None
    pref = (preferred_lang or "th").lower()

    def _rank(p: Path) -> tuple[int, str]:
        name = p.name.lower()
        if f".{pref}-" in name or f".{pref}." in name or ".tha-th." in name:
            return (0, name)
        if "-orig." in name:
            return (1, name)
        if ".en." in name or ".en-" in name:
            return (2, name)
        return (3, name)

    for cand in sorted(vtt_files, key=_rank):
        if parse_vtt(cand.read_text(encoding="utf-8", errors="replace")):
            return cand
    return None


def _lang_from_vtt(path: Path) -> str:
    parts = path.stem.split(".")
    return parts[-1] if len(parts) >= 2 else "unknown"


def fetch_platform_subs(
    url: str,
    sub_dir: Path,
    *,
    preferred_lang: str = "th",
    runner: Callable[..., Any] = subprocess.run,
    timeout_s: int = 90,
) -> dict[str, Any] | None:
    """Try creator/manual subs first, then auto-subs (YouTube/TikTok) via yt-dlp. Returns None if absent."""
    sub_dir.mkdir(parents=True, exist_ok=True)
    for sub_kind, flag in (("manual", "--write-subs"), ("auto", "--write-auto-subs")):
        for old in sub_dir.glob("*.vtt"):
            old.unlink(missing_ok=True)
        cmd = [
            "yt-dlp", "--no-update", "--restrict-filenames", "--skip-download",
            "--no-playlist", "--no-progress",
            flag, "--sub-langs", "all", "--sub-format", "vtt",
            "-P", str(sub_dir), "-o", "%(id)s.%(ext)s", url,
        ]
        try:
            proc = runner(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        best = _pick_best_vtt(list(sub_dir.glob("*.vtt")), preferred_lang=preferred_lang)
        if best is not None:
            segs = parse_vtt(best.read_text(encoding="utf-8", errors="replace"))
            if segs:
                return {
                    "source": "platform_subs",
                    "sub_kind": sub_kind,
                    "sub_lang": _lang_from_vtt(best),
                    "vtt_path": best,
                    "segs": segs,
                }
    return None


def render_transcript_md(meta: dict[str, Any], segs: list[dict[str, Any]]) -> str:
    src = meta.get("source") or "whisper"
    engine_line = (
        f"`platform_subs` (`{meta.get('sub_kind') or 'unknown'}`, `lang={meta.get('sub_lang') or 'unknown'}`)"
        if src == "platform_subs"
        else f"`whisper` (`{meta.get('model') or 'turbo'}`, `{meta.get('compute_type') or 'int8'}`, `vad_filter=False`, `lang={meta.get('language') or 'th'}`)"
    )
    lines = [
        f"# Transcript — {meta.get('name') or meta.get('video_id') or 'video'}",
        "",
        f"- **URL:** {meta.get('url') or ''}",
        f"- **Uploader:** {meta.get('uploader') or 'unknown'}",
        f"- **Upload date:** {meta.get('upload_date') or 'unknown'}",
        f"- **Duration (s):** {meta.get('duration_s') if meta.get('duration_s') is not None else 'unknown'}",
        f"- **Source:** {engine_line}",
    ]
    if meta.get("caption"):
        cap_line = " ".join(str(meta["caption"]).splitlines()).strip()
        lines.append(f"- **Caption:** {cap_line}")
    lines += ["", "## Segments", ""]
    if not segs:
        lines.append("(no speech segments detected)")
    else:
        for seg in segs:
            t0 = _fmt_ts(seg.get("start_s", 0.0))
            t1 = _fmt_ts(seg.get("end_s", 0.0))
            txt = str(seg.get("text") or "").strip()
            lines.append(f"- `[{t0} - {t1}]` {txt}")
    return "\n".join(lines) + "\n"


def _run_local_guarded(cmd: list[str], *, timeout: int = 3600) -> None:
    wrapped = [
        "flock", LOCAL_LOCK,
        "systemd-run", "--scope", "--quiet",
        "-p", f"MemoryMax={LOCAL_MAX_MEM}",
        "-p", "MemorySwapMax=0",
        "-p", "CPUQuota=200%",
        "--", "nice", "-n", "15",
        *cmd,
    ]
    r = subprocess.run(wrapped, check=False, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"guarded transcribe command failed rc={r.returncode}")


def transcribe_video_turbo(
    video_path: Path,
    dst_json: Path,
    *,
    model: str = "turbo",
    compute_type: str = "int8",
    language: str = "th",
    cpu_threads: int = 3,
    beam_size: int = 1,
) -> dict[str, Any]:
    """Run faster-whisper turbo int8 vad_filter=False under shared lock + MemoryMax=2500M."""
    code = (
        "import json, subprocess, sys, time, numpy as np\n"
        "from pathlib import Path\n"
        "from faster_whisper import WhisperModel\n"
        "clip, out, model, ctype, lang, threads, beam = (\n"
        "    Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], int(sys.argv[6]), int(sys.argv[7])\n"
        ")\n"
        "dur = float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=noprint_wrappers=1:nokey=1',str(clip)], text=True).strip())\n"
        "raw = subprocess.run(['ffmpeg','-v','error','-nostdin','-threads','1','-i',str(clip),'-vn','-ac','1','-ar','16000','-f','f32le','-'], capture_output=True, check=True).stdout\n"
        "audio = np.frombuffer(raw, dtype=np.float32).copy()\n"
        "t0 = time.monotonic()\n"
        "m = WhisperModel(model, device='cpu', compute_type=ctype, cpu_threads=threads)\n"
        "segs, _ = m.transcribe(audio, language=lang, vad_filter=False, beam_size=beam, temperature=0.0, condition_on_previous_text=False, word_timestamps=False)\n"
        "items = [{'start_s': round(float(s.start),3), 'end_s': round(float(s.end),3), 'text': (s.text or '').strip()} for s in segs]\n"
        "res = {'ok': True, 'model': model, 'compute_type': ctype, 'language': lang, 'vad_filter': False, 'duration_s': round(dur,3), 'segs': items, 'runtime_min': round((time.monotonic()-t0)/60.0,3)}\n"
        "out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + '\\n', encoding='utf-8')\n"
    )
    _run_local_guarded(
        [sys.executable, "-c", code, str(video_path), str(dst_json), model, compute_type, language, str(cpu_threads), str(beam_size)],
        timeout=3600,
    )
    return json.loads(dst_json.read_text(encoding="utf-8"))


def _load_ilag_rest() -> Any:
    """Lazy-import scripts/gdrive-bridge/ilag_rest.py (host only; never called when enqueueing)."""
    path = REPO_ROOT / "scripts" / "gdrive-bridge" / "ilag_rest.py"
    spec = importlib.util.spec_from_file_location("ilag_rest", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load Drive REST helper: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def upload_and_verify_drive(
    files: list[Path],
    *,
    root_folder_id: str,
    month_str: str,
    job_folder_name: str = "",
    name_prefix: str = "",
    rest_mod: Any | None = None,
) -> dict[str, Any]:
    """Upload files (including downloaded mp4) into <root_folder_id>/<YYYY-MM>/[<job_folder_name>/]
    and verify every file's md5Checksum + parents by Drive file ID before caller unlinks local mp4."""
    fid_root = (root_folder_id or "").strip()
    if not fid_root:
        raise RuntimeError("drive_folder_id is empty in config; refusing to upload or create a root folder")
    if not month_str or len(month_str) != 7 or month_str[4] != "-":
        raise ValueError(f"month_str must be YYYY-MM (got {month_str!r})")

    rest = rest_mod if rest_mod is not None else _load_ilag_rest()
    month_id, created = rest.mkfolder(fid_root, month_str)
    target_id = month_id
    job_folder_created = False
    if job_folder_name:
        target_id, job_folder_created = rest.mkfolder(month_id, job_folder_name)

    uploaded: list[dict[str, Any]] = []
    for local_path in files:
        local_md5 = md5_file(local_path)
        remote_name = f"{name_prefix}{local_path.name}" if name_prefix else local_path.name
        uploader = getattr(rest, "upload_stream", None) if local_path.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv") else None
        if uploader is None:
            uploader = rest.upload
        try:
            info, was_created = uploader(local_path, remote_name, target_id)
        except SystemExit as exc:
            raise RuntimeError(f"Drive upload/md5 check failed for {remote_name}: {exc}") from exc
        file_id = str(info.get("id") or "")
        if not file_id:
            raise RuntimeError(f"Drive upload returned no file id for {remote_name}")
        # Always read md5Checksum + parents back directly by file ID (rule 12 + arch.py).
        readback = rest.s.api(rest.s.DRIVE_FILES + "/" + file_id, params={"fields": "id,name,size,md5Checksum,parents"})
        remote_md5 = str(readback.get("md5Checksum") or "")
        if remote_md5 != local_md5:
            raise RuntimeError(f"MD5 mismatch for {remote_name} (id={file_id}): drive={remote_md5!r} local={local_md5!r}")
        parents = readback.get("parents")
        if isinstance(parents, list) and target_id not in parents:
            raise RuntimeError(f"Parent mismatch for {remote_name} (id={file_id}): expected {target_id} in {parents}")
        uploaded.append({
            "name": remote_name,
            "id": file_id,
            "md5": remote_md5,
            "created": bool(was_created),
        })
    return {
        "month_folder": month_str,
        "month_folder_id": month_id,
        "month_created": bool(created),
        "job_folder": job_folder_name or month_str,
        "job_folder_id": target_id,
        "job_folder_created": bool(job_folder_created),
        "files": uploaded,
    }


def run_transcribe_job(
    *,
    url: str,
    out_dir: Path,
    name: str,
    config_path: Path | None = None,
    grab_fn: Callable[..., dict[str, Any]] | None = None,
    subs_fn: Callable[..., dict[str, Any] | None] | None = None,
    transcribe_fn: Callable[..., dict[str, Any]] | None = None,
    rest_mod: Any | None = None,
    now_utc: dt.datetime | None = None,
) -> dict[str, Any]:
    """Run the complete host-side transcribe pipeline safely (platform_subs first, Whisper fallback)."""
    cfg = load_config(config_path)
    safe_url = validate_transcribe_url(url, cfg["allowed_domains"])
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dl_dir = out_dir / "dl"
    sub_dir = out_dir / "subs"

    # 1. Free-disk guard BEFORE downloading anything.
    free_gb = check_free_disk_gb(out_dir, min_free_gb=float(cfg["min_free_gb"]))

    # 2. Download via lib/video_grab.py into this job's dedicated dl/ folder.
    dl_dir.mkdir(parents=True, exist_ok=True)
    if grab_fn is None:
        from lib.video_grab import grab_video

        grab_fn = grab_video
    dl_res = grab_fn(safe_url, dl_dir)
    if dl_res.get("status") != "ok":
        raise RuntimeError(f"video_grab failed ({dl_res.get('reason_kind')}): {dl_res.get('reason')}")
    downloaded_mp4 = Path(dl_res["path"]).resolve()
    if not downloaded_mp4.is_file() or not downloaded_mp4.is_relative_to(dl_dir.resolve()):
        raise RuntimeError(f"downloaded file path outside job dl dir: {downloaded_mp4}")

    # 3. Try creator/platform subtitles FIRST (instant & more accurate); Whisper ONLY as fallback.
    transcript_json = out_dir / "transcript.json"
    transcript_md = out_dir / "transcript.md"
    meta_json = out_dir / "meta.json"
    if subs_fn is None:
        subs_fn = fetch_platform_subs
    subs_res = subs_fn(safe_url, sub_dir, preferred_lang=str(cfg["whisper_language"]))
    upload_files = [transcript_md, transcript_json, meta_json]
    sub_kind: str | None = None
    sub_lang: str | None = None
    if subs_res and subs_res.get("segs"):
        source = "platform_subs"
        sub_kind = str(subs_res.get("sub_kind") or "unknown")
        sub_lang = str(subs_res.get("sub_lang") or "unknown")
        segs = list(subs_res["segs"])
        tx_res: dict[str, Any] = {
            "ok": True,
            "source": source,
            "sub_kind": sub_kind,
            "sub_lang": sub_lang,
            "segs": segs,
        }
        transcript_json.write_text(json.dumps(tx_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        vtt_path = subs_res.get("vtt_path")
        if vtt_path and Path(vtt_path).is_file():
            upload_files.append(Path(vtt_path))
    else:
        source = "whisper"
        if transcribe_fn is None:
            transcribe_fn = transcribe_video_turbo
        tx_res = transcribe_fn(
            downloaded_mp4,
            transcript_json,
            model=str(cfg["whisper_model"]),
            compute_type=str(cfg["whisper_compute_type"]),
            language=str(cfg["whisper_language"]),
            cpu_threads=int(cfg["whisper_cpu_threads"]),
            beam_size=int(cfg["whisper_beam_size"]),
        )
        tx_res = dict(tx_res)
        tx_res.setdefault("source", source)
        segs = list(tx_res.get("segs") or [])
        transcript_json.write_text(json.dumps(tx_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 4. Write meta.json + transcript.md.
    dl_meta = dl_res.get("meta") if isinstance(dl_res.get("meta"), dict) else {}
    ref_now = now_utc or dt.datetime.now(dt.timezone.utc)
    meta = {
        "name": name,
        "url": safe_url,
        "source": source,
        "sub_kind": sub_kind,
        "sub_lang": sub_lang,
        "via": dl_res.get("via"),
        "uploader": dl_res.get("uploader") or dl_meta.get("uploader") or dl_meta.get("channel"),
        "caption": dl_res.get("caption") or dl_meta.get("caption") or dl_meta.get("title"),
        "upload_date": dl_meta.get("upload_date"),
        "duration_s": dl_res.get("duration_s") if dl_res.get("duration_s") is not None else (dl_meta.get("duration") if dl_meta.get("duration") is not None else tx_res.get("duration_s")),
        "model": str(cfg["whisper_model"]) if source == "whisper" else None,
        "compute_type": str(cfg["whisper_compute_type"]) if source == "whisper" else None,
        "language": str(cfg["whisper_language"]) if source == "whisper" else sub_lang,
        "vad_filter": False if source == "whisper" else None,
        "seg_count": len(segs),
        "free_disk_gb_before": round(free_gb, 2),
        "created_at_utc": ref_now.isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    meta_json.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    transcript_md.write_text(render_transcript_md(meta, segs), encoding="utf-8")

    # 5. Upload downloaded_mp4 + transcript files to Drive (<YYYY-MM>/<YYYY-MM-DD>_<name>/).
    # Stops cleanly if drive_folder_id is empty (never creates root folder, never deletes mp4).
    month_str = ref_now.strftime("%Y-%m")
    job_folder_name = f"{ref_now.strftime('%Y-%m-%d')}_{name}"
    upload_res = upload_and_verify_drive(
        [downloaded_mp4, *upload_files],
        root_folder_id=str(cfg["drive_folder_id"]),
        month_str=month_str,
        job_folder_name=job_folder_name,
        rest_mod=rest_mod,
    )

    # 6. Delete ONLY this job's downloaded mp4 AFTER all MD5 + parent read-backs matched.
    downloaded_mp4.unlink()
    try:
        dl_dir.rmdir()
    except OSError:
        pass

    return {
        "status": "ok",
        "source": source,
        "name": name,
        "out_dir": str(out_dir),
        "deleted_mp4": str(downloaded_mp4),
        "drive": upload_res,
        "seg_count": len(segs),
    }


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="HTTPS YouTube or TikTok URL")
    ap.add_argument("--out", type=Path, required=True, help="Output directory")
    ap.add_argument("--name", required=True, help="Safe job name prefix")
    ap.add_argument("--config", type=Path, default=None, help="Override config/video-transcripts.yaml")
    args = ap.parse_args(argv)
    try:
        res = run_transcribe_job(url=args.url, out_dir=args.out, name=args.name, config_path=args.config)
    except Exception as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
