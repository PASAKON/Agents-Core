#!/usr/bin/env python3
"""Safe, single-shot T4-only Colab runner for G1 video breakdown (plan v3.2 §7).

All 10 CTO review guards (PR #1261-era review on @bf4546430):
  1. `might_exist = True` BEFORE `colab new`: even if `colab new` times out or returns
     non-zero after allocating a VM, `finally` looks up our session name in
     `colab sessions`, stops it, and falls back to `unassign_endpoint(endpoint)`.
  2. Deletion verification: after `stop` / `unassign_endpoint`, re-reads `colab sessions`
     strictly; if our session is still present or `colab sessions` fails/is unreadable,
     prints `RUNTIME STILL ALIVE ...` with endpoint and forces non-zero exit code 7.
  3. Catches SIGTERM and SIGINT, raising `_StopRequested` so Python unwinds through
     `finally` and deletes our runtime on card timeout or cancel.
  4. Checks returncode of `mkdir`, every `upload`, and every `exec` call.
  5. Remote script records `measured_parts` strictly per succeeding stage: if `demucs`
     fails or `no_vocals.wav` is missing, `sfx_beats` is NOT claimed as measured.
  6. Requires `G1_T4_DONE <n>` completion marker AND `len(downloaded) == len(clips)`
     for full success; on failure prints the tail of remote stdout/stderr.
  7. Processes and downloads clips one at a time inside the loop, and attempts to
     save any already-finished clip JSONs in `finally` before deleting the VM.
  8. All remote pip dependencies are pinned to exact versions.
  9. Mandatory `--max-credits N` parsed with `argparse.ArgumentParser(allow_abbrev=False)`,
     no short alias, no second cap flag. Derives hard wall time from
     `N / MAX_T4_RATE_CU_HR * 3600 - TEARDOWN_MARGIN_S`, capped at 900 s (15 min).
     Exit 2 (0 CU) if `--max-credits` is too small for at least 60 s of work + teardown.
 10. Uses `--max-credits` (not a conflicting 0.1 CU constant) as the post-run balance
     drop gate (exit 5 if `balance_drop_cu > max_credits`).

Exit codes:
  0 = all clips done, schema-valid, runtime confirmed deleted, drop <= --max-credits
  1 = remote/runner error (runtime still cleaned up)
  2 = invalid --max-credits / args (0 CU)
  3 = refused: active assignments != 0 or existing sessions on account (0 CU)
  4 = non-T4 GPU assigned (aborted and deleted immediately)
  5 = balance drop exceeded --max-credits
  7 = RUNTIME STILL ALIVE (deletion could not be confirmed via colab sessions)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "schemas" / "video_breakdown.schema.json"

COLAB_BIN = os.environ.get("COLAB_BIN") or "/root/.local/bin/colab"
MAX_WALL_S = 900.0  # 15 minutes hard ceiling
MAX_T4_RATE_CU_HR = 1.9  # conservative upper bound for Colab T4 (1.1-1.9 CU/hr)
TEARDOWN_MARGIN_S = 120.0  # reserved for stop + verify before cap
MIN_WORK_WALL_S = 60.0
TAIL_WAIT_S = 180.0  # 3 minutes billing-tail re-read
REQUIRED_GPU = "T4"

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_BAD_ARGS = 2
EXIT_BUSY = 3
EXIT_WRONG_GPU = 4
EXIT_OVER_CAP = 5
EXIT_PARTIAL = 6
EXIT_STILL_ALIVE = 7
REQUIRED_PARTS = ("sfx_beats", "speech", "text", "cuts")

PINNED_PIP_PKGS = (
    "faster-whisper==1.2.1",
    "demucs==4.0.1",
    "easyocr==1.7.2",
    "transnetv2-pytorch==1.0.5",
    "opencv-python-headless==4.10.0.84",
    "librosa==0.10.2.post1",
)

BALANCE_RE = re.compile(r"Current balance:\s*([0-9.]+)")
RATE_RE = re.compile(r"Usage rate:\s*([0-9.]+)")
ACTIVE_RE = re.compile(r"Active assignments:\s*([0-9]+)")
SESSION_RE = re.compile(
    r"^\[(?P<name>[^\]]+)\] (?P<endpoint>\S+) \| Hardware: (?P<hardware>\S+)"
    r" \| Shape: (?P<shape>.+?) \| Variant: (?P<variant>\S+)"
)
NO_SESSIONS_LINE = "No active sessions found on server."

# Self-contained remote worker (no Drive mount, no secrets, MIT/Apache-2.0 weights only, pinned pip versions).
# Auto-selects cuda vs cpu so the exact same script can be verified end-to-end on CPU before T4 spend.
# Invoked once per clip: `python /content/g1_t4_remote.py <clip_path> <out_json>`
# (or `--setup` once to install pinned dependencies before processing clips).
REMOTE_SCRIPT = f'''
import hashlib, json, subprocess, sys, time
from pathlib import Path

PINNED_PKGS = {list(PINNED_PIP_PKGS)!r}
REQUIRED_PARTS = {list(REQUIRED_PARTS)!r}

def install_once():
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", *PINNED_PKGS], check=True)
    print("G1_SETUP_DONE", flush=True)

def _has_cuda() -> bool:
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False

def _err_msg(exc: BaseException) -> str:
    return f"{{type(exc).__name__}}: {{str(exc)[:300]}}"

def process_clip(clip_path: Path, out_json: Path, *, demucs_runner=subprocess.run, ffmpeg_runner=subprocess.run):
    t0 = time.monotonic()
    cid = clip_path.stem
    measured = []
    errors = {{}}
    use_cuda = _has_cuda()
    device = "cuda" if use_cuda else "cpu"
    compute_type = "float16" if use_cuda else "int8"
    rec = {{
        "schema_version": "g1.v1",
        "clip_id": cid,
        "tool": "A_t4" if use_cuda else "A_cpu_real",
        "result": "test",
        "clock_fps": 30,
        "duration_s": 0.0,
        "source_sha256": hashlib.sha256(clip_path.read_bytes()).hexdigest(),
        "runtime_min": 0.0,
        "measured_parts": measured,
    }}

    # 1. Audio stem split via htdemucs (MIT) using --mp3 (avoids torchaudio/torchcodec wav issue);
    # ONLY mark sfx_beats measured when demucs succeeds AND no_vocals.mp3/wav exists.
    stems = out_json.parent / f"stems_{{cid}}"
    try:
        dr = demucs_runner(
            ["demucs", "--two-stems=vocals", "-n", "htdemucs", "--mp3", "-o", str(stems), str(clip_path)],
            capture_output=True, text=True, check=False,
        )
        no_voc = None
        if dr.returncode == 0 and stems.exists():
            no_voc = next(stems.rglob("no_vocals.mp3"), None) or next(stems.rglob("no_vocals.wav"), None)
        if dr.returncode == 0 and no_voc is not None and no_voc.is_file():
            import librosa
            y, sr = librosa.load(str(no_voc), sr=22050, mono=True)
            _tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
            beats_s = [round(float(t), 3) for t in librosa.frames_to_time(beat_frames, sr=sr)]
            onsets = librosa.onset.onset_detect(y=y, sr=sr, units="time")
            sfx_s = [round(float(t), 3) for t in onsets]
            rec["sfx_beats"] = {{"beats_s": beats_s, "sfx_s": sfx_s}}
            measured.append("sfx_beats")
        else:
            tail_err = ((dr.stderr or "") + " " + (dr.stdout or "")).strip()[-300:]
            errors["sfx_beats"] = f"demucs rc={{dr.returncode}} no_voc={{bool(no_voc)}} {{tail_err}}"
            print(f"sfx_beats error for {{cid}}: {{errors['sfx_beats']}}", file=sys.stderr, flush=True)
    except Exception as exc:
        errors["sfx_beats"] = _err_msg(exc)
        print(f"sfx_beats error for {{cid}}: {{errors['sfx_beats']}}", file=sys.stderr, flush=True)

    # 2. Thai speech with word timestamps via faster-whisper small (MIT).
    try:
        import numpy as np
        from faster_whisper import WhisperModel
        # Decode with ffmpeg ourselves: Colab's PyAV rejects faster-whisper's av.open(metadata_errors=...).
        pcm = ffmpeg_runner(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", str(clip_path), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
            capture_output=True, check=True,
        ).stdout
        audio = np.frombuffer(pcm, dtype=np.float32).copy()
        if audio.size == 0:
            raise RuntimeError("ffmpeg decoded no audio")

        def _segments(dev, ctype):
            wm = WhisperModel("small", device=dev, compute_type=ctype)
            segs, _info = wm.transcribe(audio, language="th", word_timestamps=True, vad_filter=True)
            return list(segs)

        try:
            seg_list = _segments(device, compute_type)
        except Exception as exc:
            if not use_cuda:
                raise
            print(f"speech on cuda failed for {{cid}}, using cpu: {{_err_msg(exc)}}", file=sys.stderr, flush=True)
            seg_list = _segments("cpu", "int8")
        speech = []
        for s in seg_list:
            words = [{{"start_s": round(w.start, 3), "end_s": round(w.end, 3), "word": w.word.strip()}} for w in (s.words or [])]
            speech.append({{"start_s": round(s.start, 3), "end_s": round(s.end, 3), "text": s.text.strip(), "lang": "th", "words": words}})
        rec["speech"] = speech
        measured.append("speech")
    except Exception as exc:
        errors["speech"] = _err_msg(exc)
        print(f"speech error for {{cid}}: {{errors['speech']}}", file=sys.stderr, flush=True)

    # 3. Full-frame OCR at 1 fps via EasyOCR (Apache-2.0).
    import cv2
    cap = cv2.VideoCapture(str(clip_path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    rec["duration_s"] = round((cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps) if fps else 0.0, 3)
    try:
        import easyocr
        ocr = easyocr.Reader(["th", "en"], gpu=use_cuda)
        step = max(1, int(round(fps)))
        half = max(1, int(round(fps / 2)))
        text_ev = []
        boxes = []
        idx = 0
        while True:
            ok, fr = cap.read()
            if not ok:
                break
            if idx % half == 0 or idx % step == 0:  # 25 fps: half=12 never meets step=25
                t = round(idx / fps, 3)
                h, w = fr.shape[:2]
                res = ocr.readtext(fr, detail=1)
                for box, x, conf in res:
                    if x.strip():
                        xs = [float(q[0]) / w for q in box]
                        ys = [float(q[1]) / h for q in box]
                        boxes.append({{"t": t, "box": [round(v, 3) for v in (min(xs), min(ys), max(xs), max(ys))], "text": x.strip()[:200], "conf": round(float(conf), 3)}})
                txt = " ".join(x.strip() for _b, x, _c in res if x.strip())
                if txt and idx % step == 0:
                    text_ev.append({{"start_s": t, "end_s": round(t + 1.0, 3), "text": txt[:200]}})
            idx += 1
        out_json.parent.mkdir(parents=True, exist_ok=True)
        # 2 fps with positions (0..1), so subtitles can be separated from charts later without a GPU.
        out_json.with_suffix(".ocr.json").write_text(json.dumps(boxes, ensure_ascii=False), encoding="utf-8")
        rec["text"] = text_ev
        measured.append("text")
    except Exception as exc:
        errors["text"] = _err_msg(exc)
        print(f"text error for {{cid}}: {{errors['text']}}", file=sys.stderr, flush=True)
    finally:
        cap.release()

    # 4. Shot cuts via TransNetV2 (MIT): convert torch.Tensor -> numpy before predictions_to_scenes!
    try:
        from transnetv2_pytorch import TransNetV2
        tn = TransNetV2()
        tn = tn.cuda().eval() if use_cuda else tn.eval()
        _, single, _ = tn.predict_video(str(clip_path))
        single_np = single.cpu().detach().numpy() if hasattr(single, "detach") else single
        scenes = tn.predictions_to_scenes(single_np)
        rec["cuts"] = [round(float(s[0]) / fps, 3) for s in scenes[1:]]
        measured.append("cuts")
    except Exception as exc:
        errors["cuts"] = _err_msg(exc)
        print(f"cuts error for {{cid}}: {{errors['cuts']}}", file=sys.stderr, flush=True)

    missing = [p for p in REQUIRED_PARTS if p not in measured]
    if errors:
        rec["notes"] = f"device={{device}} missing={{','.join(missing)}} errors=" + json.dumps(errors, ensure_ascii=False)[:600]
    else:
        rec["notes"] = f"device={{device}} all_parts_ok"
    rec["runtime_min"] = round((time.monotonic() - t0) / 60.0, 4)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
    if missing:
        print(f"G1_CLIP_PARTIAL {{cid}} parts={{','.join(measured)}} missing={{','.join(missing)}}", flush=True)
    else:
        print(f"G1_CLIP_DONE {{cid}} parts={{','.join(measured)}}", flush=True)

if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--setup":
        install_once()
    elif len(sys.argv) == 3:
        process_clip(Path(sys.argv[1]), Path(sys.argv[2]))
    else:
        print("usage: g1_t4_remote.py --setup | <clip.mp4> <out.json>", file=sys.stderr)
        sys.exit(2)
'''


class _StopRequested(BaseException):
    """Raised on SIGTERM/SIGINT so Python unwinds straight into finally and deletes the VM."""


def max_wall_for_credits(max_credits: float) -> float:
    """Derive max work wall time (seconds) from --max-credits, reserving teardown latency."""
    if not math.isfinite(max_credits) or max_credits <= 0:
        return 0.0
    raw = (max_credits / MAX_T4_RATE_CU_HR) * 3600.0 - TEARDOWN_MARGIN_S
    return max(0.0, min(MAX_WALL_S, raw))


def _tail(proc: subprocess.CompletedProcess[str] | None, n: int = 800) -> str:
    if proc is None:
        return ""
    s = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    s = re.sub(r"(ya29\.|eyJ|4/0)[A-Za-z0-9._\-]+", "<redacted>", s)
    return s[-n:]


def _validate_record(rec: dict[str, Any], schema_path: Path = SCHEMA_PATH) -> None:
    import jsonschema
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=rec, schema=schema)


def schema_problem(schema_path: Path) -> str:
    """Why records could not be validated here ('' = fine). A Run card ships this one file
    without schemas/, so this must be known before a runtime is paid for."""
    try:
        import jsonschema
        schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
        jsonschema.validators.validator_for(schema).check_schema(schema)
    except Exception as exc:  # noqa: BLE001 -- any failure means "do not rent"
        return f"schema unusable, pass --schema <path>: {type(exc).__name__}: {str(exc)[:200]}"
    return ""


def _run_colab(args: list[str], *, colab_bin: str, timeout: float = 120, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/root", "LANG": "C.UTF-8"}
    return subprocess.run(
        [colab_bin, *args],
        input=stdin,
        text=True,
        capture_output=True,
        timeout=timeout,
        env=env,
    )


def parse_usage(text: str) -> dict[str, Any]:
    m_bal = BALANCE_RE.search(text or "")
    m_act = ACTIVE_RE.search(text or "")
    m_rate = RATE_RE.search(text or "")
    if not m_bal or not m_act:
        raise RuntimeError("unreadable colab usage output (missing balance or active assignments)")
    return {
        "balance": float(m_bal.group(1)),
        "active": int(m_act.group(1)),
        "rate_per_hr": float(m_rate.group(1)) if m_rate else None,
    }


def parse_sessions(text: str, *, strict: bool = True) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for line in (text or "").splitlines():
        m = SESSION_RE.match(line.strip())
        if m:
            out.append(m.groupdict())
    if strict and not out and NO_SESSIONS_LINE not in (text or ""):
        raise RuntimeError("unreadable colab sessions output")
    return out


def _unassign_endpoint_fallback(endpoint: str) -> bool:
    colab_py = Path.home() / ".local/share/uv/tools/google-colab-cli/bin/python"
    if not colab_py.exists() or not endpoint:
        return False
    code = (
        "import sys\n"
        "from colab_cli.common import state\n"
        "from colab_cli.auth import AuthProvider\n"
        "state.auth_provider = AuthProvider()\n"
        "state.client.unassign(sys.argv[1])\n"
        "print('unassigned')\n"
    )
    try:
        r = subprocess.run([str(colab_py), "-c", code, endpoint], capture_output=True, text=True, timeout=60)
        return r.returncode == 0 and "unassigned" in r.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def _stop_and_verify(
    name: str,
    known_endpoint: str,
    *,
    runner,
    colab_bin: str,
    unassign_fn,
) -> tuple[bool, str]:
    """Delete ONLY our session by name (and endpoint fallback), then verify via strict colab sessions."""
    ep = known_endpoint
    try:
        s_pre = runner(["sessions"], colab_bin=colab_bin, timeout=60)
        if s_pre.returncode == 0:
            hits = [x for x in parse_sessions(s_pre.stdout or "", strict=True) if x["name"] == name]
            if hits:
                ep = ep or hits[0]["endpoint"]
            else:
                return True, ep
    except Exception:  # noqa: BLE001 -- proceed to blind stop by exact session name
        pass

    try:
        runner(["stop", "-s", name], colab_bin=colab_bin, timeout=120)
    except Exception:  # noqa: BLE001
        pass

    def _still_there() -> tuple[bool | None, str]:
        try:
            s_chk = runner(["sessions"], colab_bin=colab_bin, timeout=60)
            if s_chk.returncode != 0:
                return None, ep
            rows = parse_sessions(s_chk.stdout or "", strict=True)
            hits = [x for x in rows if x["name"] == name]
            if hits:
                return True, hits[0]["endpoint"] or ep
            return False, ep
        except Exception:  # noqa: BLE001
            return None, ep

    alive, ep = _still_there()
    if alive is False:
        return True, ep
    if ep:
        try:
            unassign_fn(ep)
        except Exception:  # noqa: BLE001
            pass
        alive, ep = _still_there()
        if alive is False:
            return True, ep
    return False, ep


def run_t4(
    clips: list[Path],
    out_dir: Path,
    *,
    max_credits: float,
    colab_bin: str = COLAB_BIN,
    runner=_run_colab,
    unassign_fn=_unassign_endpoint_fallback,
    sleep_fn=time.sleep,
    clock_fn=time.monotonic,
    tail_wait_s: float = TAIL_WAIT_S,
    session_name: str | None = None,
    schema_path: Path = SCHEMA_PATH,
    install_signals: bool = True,
) -> dict[str, Any]:
    max_wall_s = max_wall_for_credits(max_credits)
    if max_wall_s < MIN_WORK_WALL_S:
        return {
            "ok": False,
            "exit_code": EXIT_BAD_ARGS,
            "reason": f"--max-credits {max_credits} leaves {max_wall_s:.0f}s (< {MIN_WORK_WALL_S:.0f}s) after {TEARDOWN_MARGIN_S:.0f}s teardown margin",
        }

    problem = schema_problem(schema_path)
    if problem:
        return {"ok": False, "exit_code": EXIT_BAD_ARGS, "reason": problem}

    out_dir.mkdir(parents=True, exist_ok=True)
    name = session_name or f"g1-t4-{uuid.uuid4().hex[:8]}"
    deadline = clock_fn() + max_wall_s

    def rem() -> float:
        r = deadline - clock_fn()
        if r <= 0:
            raise TimeoutError(f"G1 T4 hard cap reached ({max_wall_s:.0f}s)")
        return r

    # Guard 1 (pre-flight): Check balance & active assignments == 0 (never collide with CMO!)
    u_before = runner(["usage"], colab_bin=colab_bin, timeout=60)
    if u_before.returncode != 0:
        raise RuntimeError(f"colab usage failed ({u_before.returncode}): {_tail(u_before)}")
    usage_start = parse_usage((u_before.stdout or "") + "\n" + (u_before.stderr or ""))
    print(f"[BEFORE] balance={usage_start['balance']:.2f} CU active={usage_start['active']} max_credits={max_credits:.2f} max_wall_s={max_wall_s:.0f}", flush=True)
    if usage_start["active"] != 0:
        return {"ok": False, "exit_code": EXIT_BUSY, "reason": f"active assignments={usage_start['active']} (must be 0)", "usage_start": usage_start}

    s_before = runner(["sessions"], colab_bin=colab_bin, timeout=60)
    if s_before.returncode != 0:
        raise RuntimeError(f"colab sessions failed ({s_before.returncode}): {_tail(s_before)}")
    existing = parse_sessions(s_before.stdout or "", strict=True)
    if existing:
        return {"ok": False, "exit_code": EXIT_BUSY, "reason": f"existing sessions present: {[x['name'] for x in existing]}", "usage_start": usage_start}

    # Guard 3: Catch SIGTERM/SIGINT so cleanup ALWAYS runs in finally.
    prev_handlers: dict[int, Any] = {}
    if install_signals:
        def _on_sig(signum, _frame):
            raise _StopRequested(f"signal {signum}")
        for sig in (signal.SIGTERM, signal.SIGINT):
            prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _on_sig)

    might_exist = False
    endpoint = ""
    completed_remote: list[str] = []
    partial_clips: dict[str, list[str]] = {}
    downloaded: list[str] = []
    result_summary: dict[str, Any] = {
        "ok": False,
        "exit_code": EXIT_FAIL,
        "session": name,
        "max_credits": max_credits,
        "max_wall_s": round(max_wall_s, 1),
        "usage_start": usage_start,
        "downloaded": downloaded,
        "partial_clips": partial_clips,
    }

    def _try_download_clip(clip: Path) -> dict[str, Any] | None:
        dst = out_dir / f"{clip.stem}.json"
        if str(dst) in downloaded and dst.is_file():
            return json.loads(dst.read_text(encoding="utf-8"))
        dl = runner(["download", "-s", name, f"/content/g1_out/{clip.stem}.json", str(dst)], colab_bin=colab_bin, timeout=90)
        if dl.returncode != 0 or not dst.is_file():
            return None
        rec = json.loads(dst.read_text(encoding="utf-8"))
        _validate_record(rec, schema_path)
        downloaded.append(str(dst))
        side = out_dir / f"{clip.stem}.ocr.json"
        try:  # optional side file: never fails the clip
            ds = runner(["download", "-s", name, f"/content/g1_out/{clip.stem}.ocr.json", str(side)], colab_bin=colab_bin, timeout=90)
            print(f"[OCR BOXES] {clip.stem} {'saved' if ds.returncode == 0 and side.is_file() else 'missing'}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[OCR BOXES] {clip.stem} {type(exc).__name__}", flush=True)
        return rec

    try:
        # Guard 1 (orphan safety): mark might_exist=True BEFORE calling `colab new`!
        might_exist = True
        rn = runner(["new", "-s", name, "--gpu", REQUIRED_GPU], colab_bin=colab_bin, timeout=min(300.0, rem()))
        if rn.returncode != 0:
            raise RuntimeError(f"colab new T4 failed ({rn.returncode}): {_tail(rn)}")

        s_now = runner(["sessions"], colab_bin=colab_bin, timeout=min(60.0, rem()))
        if s_now.returncode != 0:
            raise RuntimeError(f"colab sessions after new failed ({s_now.returncode}): {_tail(s_now)}")
        ours = [x for x in parse_sessions(s_now.stdout or "", strict=True) if x["name"] == name]
        if not ours:
            raise RuntimeError(f"created session {name} not found in colab sessions")
        endpoint = ours[0]["endpoint"]
        hw = ours[0]["hardware"].upper()
        result_summary["endpoint"] = endpoint
        result_summary["hardware"] = hw
        if hw != REQUIRED_GPU:
            result_summary.update({
                "ok": False,
                "exit_code": EXIT_WRONG_GPU,
                "reason": f"non-T4 GPU assigned ({hw}); aborting immediately",
            })
            return result_summary

        # Guard 4 (CTO #4): retry first `exec` (mkdir) up to 3 times (30s kernel + 40s grace) within rem().
        mkdir_ok = False
        last_mk = None
        for attempt in range(1, 4):
            left = rem()
            call_to = min(70.0, left)
            try:
                mk = runner(
                    ["exec", "-s", name, "--timeout", "30"],
                    colab_bin=colab_bin, timeout=call_to,
                    stdin="import pathlib; pathlib.Path('/content/g1_in').mkdir(parents=True, exist_ok=True); pathlib.Path('/content/g1_out').mkdir(parents=True, exist_ok=True); print('MKDIR_OK')",
                )
                last_mk = mk
                if mk.returncode == 0 and "MKDIR_OK" in (mk.stdout or ""):
                    mkdir_ok = True
                    break
            except Exception as exc:  # noqa: BLE001 -- retry transient first-exec hang/error
                print(f"[mkdir try {attempt}/3] {type(exc).__name__}: {exc}", flush=True)
        if not mkdir_ok:
            raise RuntimeError(f"remote mkdir failed after 3 tries: {_tail(last_mk)}")

        script_file = out_dir / "_g1_t4_remote.py"
        script_file.write_text(REMOTE_SCRIPT, encoding="utf-8")
        up_s = runner(["upload", "-s", name, str(script_file), "/content/g1_t4_remote.py"], colab_bin=colab_bin, timeout=min(120.0, rem()))
        if up_s.returncode != 0:
            raise RuntimeError(f"remote script upload failed ({up_s.returncode}): {_tail(up_s)}")

        for clip in clips:
            up_c = runner(["upload", "-s", name, str(clip), f"/content/g1_in/{clip.name}"], colab_bin=colab_bin, timeout=min(180.0, rem()))
            if up_c.returncode != 0:
                raise RuntimeError(f"clip upload failed for {clip.name} ({up_c.returncode}): {_tail(up_c)}")

        # CTO #2: capture stdout + stderr tail inside the cell and print G1_RC rc=<n> (never rely on colab exec exit code / sys.exit).
        su_code = (
            "import subprocess, sys\n"
            "r = subprocess.run([sys.executable, '/content/g1_t4_remote.py', '--setup'], capture_output=True, text=True)\n"
            "print(r.stdout or '', end='')\n"
            "if r.stderr: print('STDERR_TAIL:', r.stderr[-2000:])\n"
            "print(f'G1_SETUP_RC rc={r.returncode}', flush=True)\n"
        )
        su = runner(
            ["exec", "-s", name, "--timeout", str(int(max(30, min(300.0, rem()))))],
            colab_bin=colab_bin, timeout=max(60.0, min(330.0, rem())),
            stdin=su_code,
        )
        su_out = su.stdout or ""
        if su.returncode != 0 or "G1_SETUP_DONE" not in su_out or "G1_SETUP_RC rc=0" not in su_out:
            raise RuntimeError(f"remote setup failed ({su.returncode}): {_tail(su, 2000)}")

        # Guard 7: Run and download ONE CLIP AT A TIME so partial progress survives timeout.
        for clip in clips:
            left = rem()
            clip_code = (
                "import subprocess, sys\n"
                f"r = subprocess.run([sys.executable, '/content/g1_t4_remote.py', '/content/g1_in/{clip.name}', '/content/g1_out/{clip.stem}.json'], capture_output=True, text=True)\n"
                "print(r.stdout or '', end='')\n"
                "if r.stderr: print('STDERR_TAIL:', r.stderr[-2000:])\n"
                f"print(f'G1_CLIP_RC {clip.stem} rc={{r.returncode}}', flush=True)\n"
            )
            ex = runner(
                ["exec", "-s", name, "--timeout", str(int(max(30, left)))],
                colab_bin=colab_bin,
                timeout=max(60.0, left),
                stdin=clip_code,
            )
            ex_out = ex.stdout or ""
            rc_marker = f"G1_CLIP_RC {clip.stem} rc=0"
            done_marker = f"G1_CLIP_DONE {clip.stem}"
            part_marker = f"G1_CLIP_PARTIAL {clip.stem}"
            if ex.returncode != 0 or rc_marker not in ex_out or (done_marker not in ex_out and part_marker not in ex_out):
                raise RuntimeError(f"remote clip {clip.stem} failed ({ex.returncode}): {_tail(ex, 2000)}")
            completed_remote.append(clip.stem)
            rec = _try_download_clip(clip)
            if rec is None:
                raise RuntimeError(f"download/validation failed for {clip.stem}")
            # CTO #3: require ALL 4 parts to count as success; keep JSON and report partial otherwise.
            missing = [p for p in REQUIRED_PARTS if p not in (rec.get("measured_parts") or [])]
            if missing:
                partial_clips[clip.stem] = missing
                print(f"[PARTIAL] {clip.stem} missing={missing} notes={rec.get('notes', '')}", file=sys.stderr, flush=True)

        # Guard 6: Confirm all expected clips completed & downloaded.
        if len(downloaded) != len(clips):
            raise RuntimeError(f"incomplete outputs: downloaded {len(downloaded)} of {len(clips)}")
        if partial_clips:
            result_summary.update({
                "ok": False,
                "exit_code": EXIT_PARTIAL,
                "reason": f"partial outputs (missing parts): {partial_clips}",
                "completed_remote": completed_remote,
            })
        else:
            print(f"G1_T4_DONE {len(downloaded)}", flush=True)
            result_summary.update({"ok": True, "exit_code": EXIT_OK, "completed_remote": completed_remote})
    except _StopRequested as exc:
        result_summary.update({"ok": False, "exit_code": EXIT_FAIL, "reason": f"interrupted: {exc}", "completed_remote": completed_remote})
    except Exception as exc:  # noqa: BLE001 -- must always reach finally to clean up VM
        result_summary.update({"ok": False, "exit_code": EXIT_FAIL, "reason": f"{type(exc).__name__}: {exc}", "completed_remote": completed_remote})
    finally:
        # Best-effort salvage of any completed clip JSONs not yet downloaded (only if runtime exists).
        if might_exist and endpoint:
            for clip in clips:
                if clip.stem in completed_remote and str(out_dir / f"{clip.stem}.json") not in downloaded:
                    try:
                        _try_download_clip(clip)
                    except Exception:  # noqa: BLE001
                        pass

        # Guard 1 & 2: ALWAYS stop ONLY our session AND verify via strict colab sessions.
        if might_exist:
            deleted, ep_final = _stop_and_verify(
                name, endpoint, runner=runner, colab_bin=colab_bin, unassign_fn=unassign_fn,
            )
            result_summary["runtime_deleted"] = deleted
            result_summary["endpoint"] = ep_final
            if not deleted:
                print(f"RUNTIME STILL ALIVE session={name} endpoint={ep_final or 'unknown'}", file=sys.stderr, flush=True)
                result_summary["ok"] = False
                result_summary["exit_code"] = EXIT_STILL_ALIVE
            else:
                print(f"[STOP VERIFIED] session={name} endpoint={ep_final or '?'} deleted=True", flush=True)

        if install_signals:
            for sig, handler in prev_handlers.items():
                signal.signal(sig, handler)

    # Guard 10: Read balance after delete (+ 180s billing tail re-read), re-verify runtime is gone AFTER tail wait
    # (catches a late-appearing VM after `colab new` timeout), and refuse exit 0 if usage is unreadable or active != 0.
    if tail_wait_s > 0:
        sleep_fn(tail_wait_s)
    if might_exist:
        deleted2, ep_final2 = _stop_and_verify(
            name, endpoint, runner=runner, colab_bin=colab_bin, unassign_fn=unassign_fn,
        )
        result_summary["runtime_deleted"] = bool(result_summary.get("runtime_deleted", True) and deleted2)
        result_summary["endpoint"] = ep_final2 or endpoint
        if not deleted2:
            print(f"RUNTIME STILL ALIVE session={name} endpoint={ep_final2 or endpoint or 'unknown'}", file=sys.stderr, flush=True)
            result_summary["ok"] = False
            result_summary["exit_code"] = EXIT_STILL_ALIVE
        else:
            print(f"[POST-TAIL VERIFIED] session={name} endpoint={ep_final2 or endpoint or '?'} deleted=True", flush=True)

    try:
        u_after = runner(["usage"], colab_bin=colab_bin, timeout=60)
        if u_after.returncode != 0:
            raise RuntimeError(f"post-run colab usage failed ({u_after.returncode})")
        usage_end = parse_usage((u_after.stdout or "") + "\n" + (u_after.stderr or ""))
    except Exception as exc:  # noqa: BLE001 -- unreadable post-run usage must never exit 0
        result_summary["usage_end_error"] = f"{type(exc).__name__}: {exc}"
        result_summary["ok"] = False
        if result_summary.get("exit_code") == EXIT_OK:
            result_summary["exit_code"] = EXIT_FAIL
    else:
        drop = round(usage_start["balance"] - usage_end["balance"], 4)
        result_summary["usage_end"] = usage_end
        result_summary["balance_drop_cu"] = drop
        print(f"[AFTER] balance={usage_end['balance']:.2f} CU active={usage_end['active']} drop={drop:.4f} CU cap={max_credits:.2f}", flush=True)
        if usage_end["active"] != 0:
            result_summary["ok"] = False
            result_summary["reason_active_after"] = f"post-run active assignments={usage_end['active']}"
            if result_summary.get("exit_code") in (EXIT_OK, EXIT_OVER_CAP):
                result_summary["exit_code"] = EXIT_STILL_ALIVE
        if drop > max_credits:
            result_summary["over_cap"] = True
            if result_summary.get("exit_code") == EXIT_OK:
                result_summary["exit_code"] = EXIT_OVER_CAP
                result_summary["ok"] = False
    return result_summary


def main(argv: list[str] | None = None) -> int:
    # Guard 9: allow_abbrev=False, single mandatory --max-credits flag, no short alias, no second cap flag.
    # CLI always waits TAIL_WAIT_S before post-tail verify + balance read (no --no-tail-wait flag on CLI).
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--clips", nargs="+", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--max-credits", type=float, required=True)
    ap.add_argument("--schema", type=Path, default=SCHEMA_PATH, help="record schema; a Run card must pass it")
    ap.add_argument("--print-remote-sha256", action="store_true")
    args = ap.parse_args(argv)
    if args.print_remote_sha256:
        print(hashlib.sha256(REMOTE_SCRIPT.encode("utf-8")).hexdigest())
        return 0
    res = run_t4(
        args.clips,
        args.out,
        max_credits=args.max_credits,
        tail_wait_s=TAIL_WAIT_S,
        schema_path=args.schema,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return int(res.get("exit_code", EXIT_FAIL))


if __name__ == "__main__":
    raise SystemExit(main())
