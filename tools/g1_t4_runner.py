#!/usr/bin/env python3
"""Safe, single-shot T4-only Colab runner for G1 video breakdown (plan v3.2 §7).

Hard guards enforced BEFORE and DURING every run:
  1. Checks `colab usage` AND `colab sessions`: refuses immediately (exit 3, 0 CU)
     if `active != 0` or any session is live (protects CMO renders on the same account).
  2. Requests `--gpu T4` ONLY (zero fallback to L4/G4/A100/H100). After `colab new`,
     checks `colab sessions` for our exact session name and verifies `Hardware == T4`;
     otherwise immediately deletes ONLY our runtime (by name + endpoint id) and exits 4.
  3. Hard 15-minute wall clock (`MAX_WALL_S = 900`).
  4. `try ... finally:` ALWAYS deletes ONLY the runtime we created, by its exact
     session name (and endpoint id fallback via `unassign_endpoint` if `colab stop` fails).
     Never calls a global stop and never touches any other session on the account.
  5. Zero Drive mount, zero secrets uploaded. Uploads only the pinned remote script
     and the listed local clip(s); downloads only checked breakdown JSON file(s).
  6. Prints balance BEFORE, AFTER, and (unless `--no-tail-wait`) again after 180 s,
     flagging any balance drop > 0.1 CU with exit code 5.

CU estimate (list-price reference $0.10/CU):
  Colab T4 ≈ 1.1–1.9 CU/hr -> 15 min max ≈ 0.28–0.48 CU max (~$0.03–$0.05).
  Plan v3.2 stop gate: if balance drops by > 0.1 CU, STOP and raise a second card.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

COLAB_BIN = os.environ.get("COLAB_BIN") or "/root/.local/bin/colab"
MAX_WALL_S = 900  # 15 minutes hard ceiling
MAX_ALLOWED_DROP_CU = 0.1
TAIL_WAIT_S = 180  # 3 minutes billing-tail re-read
REQUIRED_GPU = "T4"

BALANCE_RE = re.compile(r"Current balance:\s*([0-9.]+)")
RATE_RE = re.compile(r"Usage rate:\s*([0-9.]+)")
ACTIVE_RE = re.compile(r"Active assignments:\s*([0-9]+)")
SESSION_RE = re.compile(
    r"^\[(?P<name>[^\]]+)\] (?P<endpoint>\S+) \| Hardware: (?P<hardware>\S+)"
    r" \| Shape: (?P<shape>.+?) \| Variant: (?P<variant>\S+)"
)
NO_SESSIONS_LINE = "No active sessions found on server."

# Minimal, self-contained remote measurement snippet for T4 (no Drive, no secrets, no AGPL/CC-BY-NC weights).
# Runs Candidate A GPU parts (TransNetV2 MIT, htdemucs MIT, faster-whisper small MIT, EasyOCR Apache-2.0)
# on uploaded clips in /content/g1_in -> /content/g1_out/<clip_id>.json.
REMOTE_SCRIPT = r'''
import json, os, subprocess, sys, time
from pathlib import Path

def install_once():
    pkgs = ["faster-whisper", "demucs", "easyocr", "transnetv2-pytorch", "opencv-python-headless", "librosa"]
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", *pkgs], check=True)

def main():
    in_dir = Path("/content/g1_in")
    out_dir = Path("/content/g1_out")
    out_dir.mkdir(parents=True, exist_ok=True)
    install_once()
    import numpy as np
    from faster_whisper import WhisperModel
    import easyocr
    import librosa
    clips = sorted(in_dir.glob("*.mp4"))
    wm = WhisperModel("small", device="cuda", compute_type="float16")
    ocr = easyocr.Reader(["th", "en"], gpu=True)
    for clip in clips:
        t0 = time.monotonic()
        cid = clip.stem
        # 1. Audio split via htdemucs (MIT) to keep Thai speech out of SFX onsets
        stems = out_dir / f"stems_{cid}"
        subprocess.run(["demucs", "--two-stems=vocals", "-n", "htdemucs", "-o", str(stems), str(clip)], check=False)
        no_voc = next(stems.rglob("no_vocals.wav"), None)
        sfx_s, beats_s, lufs = [], [], None
        if no_voc:
            y, sr = librosa.load(str(no_voc), sr=22050, mono=True)
            tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
            beats_s = [round(float(t), 3) for t in librosa.frames_to_time(beat_frames, sr=sr)]
            onsets = librosa.onset.onset_detect(y=y, sr=sr, units="time")
            sfx_s = [round(float(t), 3) for t in onsets]
        # 2. Thai speech with word times via faster-whisper small (MIT)
        segs, _info = wm.transcribe(str(clip), language="th", word_timestamps=True, vad_filter=True)
        speech = []
        for s in segs:
            words = [{"start_s": round(w.start, 3), "end_s": round(w.end, 3), "word": w.word.strip()} for w in (s.words or [])]
            speech.append({"start_s": round(s.start, 3), "end_s": round(s.end, 3), "text": s.text.strip(), "lang": "th", "words": words})
        # 3. Full-frame OCR at 1 fps via EasyOCR (Apache-2.0)
        import cv2
        cap = cv2.VideoCapture(str(clip))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        dur = (cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps) if fps else 0.0
        step = max(1, int(round(fps)))
        text_ev = []
        idx = 0
        while True:
            ok, fr = cap.read()
            if not ok:
                break
            if idx % step == 0:
                t = round(idx / fps, 3)
                res = ocr.readtext(fr, detail=0)
                txt = " ".join(x.strip() for x in res if x.strip())
                if txt:
                    text_ev.append({"start_s": t, "end_s": round(t + 1.0, 3), "text": txt[:200]})
            idx += 1
        cap.release()
        # 4. Cuts via TransNetV2 (MIT) if available
        cuts = []
        measured = ["speech", "text", "sfx_beats"]
        try:
            import torch
            from transnetv2_pytorch import TransNetV2
            tn = TransNetV2().cuda().eval()
            _, single, _ = tn.predict_video(str(clip))
            scenes = tn.predictions_to_scenes(single)
            cuts = [round(float(s[0]) / fps, 3) for s in scenes[1:]]
            measured.append("cuts")
        except Exception as exc:
            print("transnetv2 skipped:", type(exc).__name__, file=sys.stderr)
        rec = {
            "schema_version": "g1.v1",
            "clip_id": cid,
            "tool": "A_t4",
            "result": "test",
            "clock_fps": 30,
            "duration_s": round(dur, 3),
            "source_sha256": __import__("hashlib").sha256(clip.read_bytes()).hexdigest(),
            "runtime_min": round((time.monotonic() - t0) / 60.0, 4),
            "measured_parts": measured,
            "speech": speech,
            "text": text_ev,
            "sfx_beats": {"beats_s": beats_s, "sfx_s": sfx_s},
        }
        if "cuts" in measured:
            rec["cuts"] = cuts
        (out_dir / f"{cid}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("G1_T4_DONE", len(clips))

if __name__ == "__main__":
    main()
'''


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


def run_t4(
    clips: list[Path],
    out_dir: Path,
    *,
    colab_bin: str = COLAB_BIN,
    runner=_run_colab,
    unassign_fn=_unassign_endpoint_fallback,
    sleep_fn=time.sleep,
    clock_fn=time.monotonic,
    tail_wait_s: float = TAIL_WAIT_S,
    max_wall_s: float = MAX_WALL_S,
    session_name: str | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    name = session_name or f"g1-t4-{uuid.uuid4().hex[:8]}"
    deadline = clock_fn() + max_wall_s

    def rem() -> float:
        r = deadline - clock_fn()
        if r <= 0:
            raise TimeoutError(f"G1 T4 hard cap reached ({max_wall_s:.0f}s)")
        return r

    # Guard 1: Check balance & active assignments == 0 (never collide with CMO!)
    u_before = runner(["usage"], colab_bin=colab_bin, timeout=60)
    if u_before.returncode != 0:
        raise RuntimeError(f"colab usage failed ({u_before.returncode})")
    usage_start = parse_usage((u_before.stdout or "") + "\n" + (u_before.stderr or ""))
    print(f"[BEFORE] balance={usage_start['balance']:.2f} CU active={usage_start['active']} rate={usage_start['rate_per_hr']}", flush=True)
    if usage_start["active"] != 0:
        return {"ok": False, "exit_code": 3, "reason": f"active assignments={usage_start['active']} (must be 0)", "usage_start": usage_start}

    s_before = runner(["sessions"], colab_bin=colab_bin, timeout=60)
    if s_before.returncode != 0:
        raise RuntimeError(f"colab sessions failed ({s_before.returncode})")
    existing = parse_sessions(s_before.stdout or "", strict=True)
    if existing:
        return {"ok": False, "exit_code": 3, "reason": f"existing sessions present: {[x['name'] for x in existing]}", "usage_start": usage_start}

    created = False
    endpoint = ""
    result_summary: dict[str, Any] = {"ok": False, "exit_code": 1, "session": name, "usage_start": usage_start}
    try:
        # Guard 2: T4 only, no fallback
        rn = runner(["new", "-s", name, "--gpu", REQUIRED_GPU], colab_bin=colab_bin, timeout=min(300.0, rem()))
        if rn.returncode != 0:
            raise RuntimeError(f"colab new T4 failed ({rn.returncode})")
        created = True
        s_now = runner(["sessions"], colab_bin=colab_bin, timeout=min(60.0, rem()))
        ours = [x for x in parse_sessions(s_now.stdout or "", strict=False) if x["name"] == name]
        if not ours:
            raise RuntimeError(f"created session {name} not found in colab sessions")
        endpoint = ours[0]["endpoint"]
        hw = ours[0]["hardware"].upper()
        result_summary["endpoint"] = endpoint
        result_summary["hardware"] = hw
        if hw != REQUIRED_GPU:
            result_summary.update({"ok": False, "exit_code": 4, "reason": f"non-T4 GPU assigned ({hw}); aborting immediately"})
            return result_summary

        # Upload ONLY pinned script + test clips (no Drive, no secrets)
        runner(["exec", "-s", name, "--timeout", "30"], colab_bin=colab_bin, timeout=60,
               stdin="import pathlib; pathlib.Path('/content/g1_in').mkdir(parents=True, exist_ok=True); pathlib.Path('/content/g1_out').mkdir(parents=True, exist_ok=True); print('ok')")
        script_file = out_dir / "_g1_t4_remote.py"
        script_file.write_text(REMOTE_SCRIPT, encoding="utf-8")
        runner(["upload", "-s", name, str(script_file), "/content/g1_t4_remote.py"], colab_bin=colab_bin, timeout=min(120.0, rem()))
        for clip in clips:
            runner(["upload", "-s", name, str(clip), f"/content/g1_in/{clip.name}"], colab_bin=colab_bin, timeout=min(180.0, rem()))

        # Execute within remaining wall clock
        ex = runner(
            ["exec", "-s", name, "--timeout", str(int(max(30, rem() - 60)))],
            colab_bin=colab_bin,
            timeout=max(60.0, rem()),
            stdin="import subprocess, sys; r = subprocess.run([sys.executable, '/content/g1_t4_remote.py'], text=True); sys.exit(r.returncode)",
        )
        if ex.returncode != 0:
            raise RuntimeError(f"remote execution failed ({ex.returncode})")

        downloaded: list[str] = []
        for clip in clips:
            dst = out_dir / f"{clip.stem}.json"
            dl = runner(["download", "-s", name, f"/content/g1_out/{clip.stem}.json", str(dst)], colab_bin=colab_bin, timeout=min(120.0, rem()))
            if dl.returncode == 0 and dst.is_file():
                downloaded.append(str(dst))
        result_summary.update({"ok": True, "exit_code": 0, "downloaded": downloaded})
    except Exception as exc:  # noqa: BLE001 -- must always reach finally to delete runtime
        result_summary.update({"ok": False, "exit_code": 1, "reason": f"{type(exc).__name__}: {exc}"})
    finally:
        # Guard 4: ALWAYS delete ONLY the runtime we created, by its exact session name / endpoint id.
        if created:
            stopped = False
            try:
                st = runner(["stop", "-s", name], colab_bin=colab_bin, timeout=120)
                stopped = (st.returncode == 0)
            except Exception:  # noqa: BLE001
                stopped = False
            if not stopped and endpoint:
                stopped = bool(unassign_fn(endpoint))
            result_summary["runtime_deleted"] = stopped
            print(f"[STOP] session={name} endpoint={endpoint or '?'} deleted={stopped}", flush=True)

    # Guard 6: Read balance after delete (+ optional 3-minute billing tail re-read)
    if tail_wait_s > 0:
        sleep_fn(tail_wait_s)
    u_after = runner(["usage"], colab_bin=colab_bin, timeout=60)
    if u_after.returncode == 0:
        usage_end = parse_usage((u_after.stdout or "") + "\n" + (u_after.stderr or ""))
        drop = round(usage_start["balance"] - usage_end["balance"], 4)
        result_summary["usage_end"] = usage_end
        result_summary["balance_drop_cu"] = drop
        print(f"[AFTER] balance={usage_end['balance']:.2f} CU active={usage_end['active']} drop={drop:.4f} CU", flush=True)
        if drop > MAX_ALLOWED_DROP_CU:
            result_summary["stop_over_0_1_cu"] = True
            if result_summary.get("exit_code") == 0:
                result_summary["exit_code"] = 5
    return result_summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--clips", nargs="+", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--no-tail-wait", action="store_true")
    ap.add_argument("--print-remote-sha256", action="store_true")
    args = ap.parse_args(argv)
    if args.print_remote_sha256:
        print(hashlib.sha256(REMOTE_SCRIPT.encode("utf-8")).hexdigest())
        return 0
    res = run_t4(args.clips, args.out, tail_wait_s=0 if args.no_tail_wait else TAIL_WAIT_S)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return int(res.get("exit_code", 1))


if __name__ == "__main__":
    raise SystemExit(main())
