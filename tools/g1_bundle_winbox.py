#!/usr/bin/env python3
"""ONE bundled free ($0) Winbox CPU runner for G1 follow-up (Q-20261227-1840-31bb + COS fixes).

Runs strictly sequentially (one job at a time), BELOW_NORMAL priority, OMP_NUM_THREADS=4,
with host RAM (>=3.0 GB) and disk (<=88.0%) gates before every step.
  - NEVER touches terminal64.exe, ea-live, or mt5-bt.
  - NEVER deletes C:\\Users\\passg\\g1-cpu-proof.
  - Runs Candidate B (JuneYaooo/rea-video) and Candidate C (kunchenguid/reav) in their
    OWN isolated folders/venvs under C:\\Users\\passg\\g1-bc-proof, pinned to exact
    audited commit SHAs, with a stripped environment (zero secrets / zero API keys /
    zero org repos in reach).
  - Steps (each saves output immediately; one failing third-party install never discards
    earlier results):
      1. TransNetV2 on winbox CPU (g1-cpu-proof venv): S2, then S1 (dissolves), zero setting changes.
      2. Whisper large-v3 int8 vad=False with Thai trading glossary initial_prompt on S2 + untouched S3.
      3. Candidate B (rea-video @ 00bd88621d248bbef7660c76bf4b9f902ab3140e), local offline flags only.
      4. Candidate C (reav @ 47d114553590e635e307c5e730adf52bfeeb77f6), local fetch.py + measure.py only.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

WINBOX_HOST = "winbox"
WINBOX_CPU_PY = r"C:\Users\passg\g1-cpu-proof\venv\Scripts\python.exe"
WINBOX_BC_ROOT = r"C:\Users\passg\g1-bc-proof"

REA_VIDEO_REPO = "https://github.com/JuneYaooo/rea-video.git"
REA_VIDEO_SHA = "00bd88621d248bbef7660c76bf4b9f902ab3140e"
REAV_REPO = "https://github.com/kunchenguid/reav.git"
REAV_SHA = "47d114553590e635e307c5e730adf52bfeeb77f6"
GLOSSARY = "รีเบต, พอร์ตแตก, สเปรด, ต้นทุนในตลาด, XM, Exness, MT5, Stop Loss, Drawdown, Lot, Copy Trade, EA, โบรกเกอร์"

REMOTE_BC_WORKER = r'''
import ctypes, json, os, shutil, subprocess, sys, time
from pathlib import Path

BC = Path(r"C:\Users\passg\g1-bc-proof")
CPU_ROOT = Path(r"C:\Users\passg\g1-cpu-proof")
LOW = 0x00004000  # BELOW_NORMAL_PRIORITY_CLASS

try:
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), LOW)
except Exception:
    pass


class MEM(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
        (n, ctypes.c_ulonglong) for n in ("tot", "avail", "tp", "ap", "tv", "av", "ae")
    ]


def gate(label, min_ram_gb=3.0, max_disk_pct=88.0):
    m = MEM()
    m.len = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    d = shutil.disk_usage(BC)
    ram_gb = m.avail / 2**30
    disk_pct = 100.0 * d.used / d.total
    print(f"[gate {label}] ram_free={ram_gb:.2f} GB disk={disk_pct:.1f}%", flush=True)
    if ram_gb < min_ram_gb or disk_pct > max_disk_pct:
        return False, f"ram_free={ram_gb:.2f} GB disk={disk_pct:.1f}%"
    return True, f"ram_free={ram_gb:.2f} GB disk={disk_pct:.1f}%"


def stripped_env(home_dir: Path) -> dict:
    keep = ("SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PATH", "PATHEXT")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    # Ensure ffmpeg from g1-cpu-proof venv/Scripts is reachable if not already on PATH
    ff_scripts = str(CPU_ROOT / "venv" / "Scripts")
    if ff_scripts.lower() not in env.get("PATH", "").lower():
        env["PATH"] = ff_scripts + os.pathsep + env.get("PATH", "")
    env.update({
        "USERPROFILE": str(home_dir),
        "HOME": str(home_dir),
        "APPDATA": str(home_dir / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home_dir / "AppData" / "Local"),
        "PYTHONUTF8": "1",
        "PYTHONNOUSERSITE": "1",
        "OMP_NUM_THREADS": "4",
        "MKL_NUM_THREADS": "4",
    })
    return env


def run_cmd(cmd, *, cwd=None, env=None, timeout=1200):
    return subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout, creationflags=LOW)


def clone_pinned(repo_url: str, dest: Path, sha: str, env: dict):
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    r = run_cmd(["git", "clone", "--no-recurse-submodules", "--filter=blob:none", repo_url, str(dest)], env=env, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"git clone failed: {r.stderr[-400:]}")
    r2 = run_cmd(["git", "-C", str(dest), "checkout", "--detach", sha], env=env, timeout=120)
    if r2.returncode != 0:
        raise RuntimeError(f"git checkout {sha} failed: {r2.stderr[-400:]}")
    got = run_cmd(["git", "-C", str(dest), "rev-parse", "HEAD"], env=env, timeout=30).stdout.strip()
    if got != sha:
        raise RuntimeError(f"SHA mismatch: got {got} want {sha}")
    return got


def run_candidate_b(sha: str, repo_url: str):
    out = {"candidate": "B_rea_video", "pinned_sha": sha, "ok": False, "clips": {}}
    ok, note = gate("B_install")
    if not ok:
        out["error"] = f"gate_blocked: {note}"
        return out
    work = BC / "rea_video_work"
    home = work / "home"
    repo = work / "repo"
    venv = work / "venv"
    for d in (home / "AppData" / "Roaming", home / "AppData" / "Local"):
        d.mkdir(parents=True, exist_ok=True)
    env = stripped_env(home)
    try:
        clone_pinned(repo_url, repo, sha, env)
        print(f"[B] cloned pinned {sha}", flush=True)
        # Create isolated venv using base python from system (or g1-cpu-proof's base python)
        base_py = getattr(sys, "_base_executable", sys.executable)
        if not (venv / "Scripts" / "python.exe").is_file():
            rv = run_cmd([base_py, "-m", "venv", "--without-pip", str(venv)], env=env, timeout=180)
            if rv.returncode != 0:
                rv = run_cmd([base_py, "-m", "venv", str(venv)], env=env, timeout=180)
                if rv.returncode != 0:
                    raise RuntimeError(f"venv failed: {rv.stderr[-400:]}")
            else:
                run_cmd([str(venv / "Scripts" / "python.exe"), "-m", "ensurepip", "--default-pip"], env=env, timeout=180)
        vpy = str(venv / "Scripts" / "python.exe")
        ri = run_cmd(
            [vpy, "-m", "pip", "install", "-q", "--no-input",
             "numpy>=1.24,<3", "opencv-python-headless>=4.8,<5", "Pillow>=9.0", "PyYAML>=6.0", "videomd>=1.2", "onnxruntime>=1.16"],
            env=env, timeout=480,
        )
        if ri.returncode != 0:
            raise RuntimeError(f"pip deps failed: {ri.stderr[-500:]}")
        ri2 = run_cmd([vpy, "-m", "pip", "install", "-q", "--no-input", "--no-deps", "-e", str(repo)], env=env, timeout=180)
        if ri2.returncode != 0:
            raise RuntimeError(f"pip install rea-video failed: {ri2.stderr[-500:]}")
        print("[B] isolated venv ready (zero secrets, no VLM/API key)", flush=True)

        for cid in ("S2", "S1"):
            ok_c, note_c = gate(f"B_{cid}")
            if not ok_c:
                out["clips"][cid] = {"ok": False, "error": f"gate_blocked: {note_c}"}
                continue
            clip = BC / f"{cid}.mp4"
            cout = work / f"out_{cid}"
            if cout.exists():
                shutil.rmtree(cout, ignore_errors=True)
            t0 = time.monotonic()
            # Offline/deterministic flags only: no VLM, no API key, no SenseVoice/RapidOCR (no Thai), no external stem weights
            rc = run_cmd(
                [vpy, "-m", "rea_video", "decompose", str(clip), "-o", str(cout),
                 "--no-vlm", "--no-asr", "--no-speakers", "--no-ocr", "--no-survey", "--no-moments", "--no-stems",
                 "--lang", "en"],
                cwd=str(work), env=env, timeout=900,
            )
            elapsed_min = round((time.monotonic() - t0) / 60.0, 3)
            if rc.returncode != 0:
                out["clips"][cid] = {"ok": False, "runtime_min": elapsed_min, "error": (rc.stderr or rc.stdout)[-800:]}
                print(f"[B {cid}] FAILED rc={rc.returncode} ({elapsed_min}m)", flush=True)
                continue
            b_json = cout / "breakdown.json"
            cuts = []
            shots_n = 0
            raw_summary = {}
            if b_json.is_file():
                data = json.loads(b_json.read_text(encoding="utf-8"))
                shots = data.get("shots") or []
                shots_n = len(shots)
                cuts = [round(float(s["start"]), 3) for s in shots[1:] if "start" in s]
                raw_summary = data.get("summary") or {}
            out["clips"][cid] = {
                "ok": True,
                "runtime_min": elapsed_min,
                "shots_count": shots_n,
                "cuts": cuts,
                "summary": raw_summary,
                "files": sorted(str(p.relative_to(cout)) for p in cout.rglob("*") if p.is_file())[:30],
            }
            print(f"[B {cid}] OK shots={shots_n} cuts={len(cuts)} min={elapsed_min}", flush=True)
        out["ok"] = any(v.get("ok") for v in out["clips"].values())
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        print(f"[B] ERROR {out['error']}", flush=True)
    return out


def run_candidate_c(sha: str, repo_url: str):
    out = {"candidate": "C_reav", "pinned_sha": sha, "ok": False, "clips": {}}
    ok, note = gate("C_install")
    if not ok:
        out["error"] = f"gate_blocked: {note}"
        return out
    work = BC / "reav_work"
    home = work / "home"
    repo = work / "repo"
    venv = work / "venv"
    for d in (home / "AppData" / "Roaming", home / "AppData" / "Local"):
        d.mkdir(parents=True, exist_ok=True)
    env = stripped_env(home)
    try:
        clone_pinned(repo_url, repo, sha, env)
        print(f"[C] cloned pinned {sha}", flush=True)
        base_py = getattr(sys, "_base_executable", sys.executable)
        if not (venv / "Scripts" / "python.exe").is_file():
            rv = run_cmd([base_py, "-m", "venv", str(venv)], env=env, timeout=180)
            if rv.returncode != 0:
                raise RuntimeError(f"venv failed: {rv.stderr[-400:]}")
        vpy = str(venv / "Scripts" / "python.exe")
        ri = run_cmd([vpy, "-m", "pip", "install", "-q", "--no-input", "numpy>=2", "pillow>=10.1", "yt-dlp>=2025.11.12"], env=env, timeout=360)
        if ri.returncode != 0:
            raise RuntimeError(f"pip deps failed: {ri.stderr[-500:]}")
        scripts = repo / "skills" / "reav" / "scripts"
        print("[C] isolated venv ready (zero secrets, no API key)", flush=True)

        for cid in ("S2", "S1"):
            ok_c, note_c = gate(f"C_{cid}")
            if not ok_c:
                out["clips"][cid] = {"ok": False, "error": f"gate_blocked: {note_c}"}
                continue
            clip = BC / f"{cid}.mp4"
            ev = work / f"ev_{cid}"
            if ev.exists():
                shutil.rmtree(ev, ignore_errors=True)
            t0 = time.monotonic()
            rf = run_cmd([vpy, str(scripts / "fetch.py"), str(ev), str(clip)], cwd=str(work), env=env, timeout=300)
            if rf.returncode != 0:
                out["clips"][cid] = {"ok": False, "stage": "fetch", "error": (rf.stderr or rf.stdout)[-600:]}
                print(f"[C {cid}] fetch FAILED rc={rf.returncode}", flush=True)
                continue
            rm = run_cmd([vpy, str(scripts / "measure.py"), str(ev)], cwd=str(work), env=env, timeout=900)
            elapsed_min = round((time.monotonic() - t0) / 60.0, 3)
            if rm.returncode != 0:
                out["clips"][cid] = {"ok": False, "stage": "measure", "runtime_min": elapsed_min, "error": (rm.stderr or rm.stdout)[-800:]}
                print(f"[C {cid}] measure FAILED rc={rm.returncode} ({elapsed_min}m)", flush=True)
                continue
            edits = json.loads((ev / "measures" / "edits.json").read_text(encoding="utf-8")) if (ev / "measures" / "edits.json").is_file() else {}
            audio = json.loads((ev / "measures" / "audio.json").read_text(encoding="utf-8")) if (ev / "measures" / "audio.json").is_file() else {}
            boundaries = edits.get("boundaries") or []
            cuts = [round(float(b["time"]), 3) for b in boundaries if "time" in b]
            out["clips"][cid] = {
                "ok": True,
                "runtime_min": elapsed_min,
                "boundary_count": len(boundaries),
                "kinds": edits.get("kinds"),
                "cuts": cuts,
                "audio": {k: v for k, v in audio.items() if not isinstance(v, list)},
                "beats_s": audio.get("beats", [])[:500] if isinstance(audio.get("beats"), list) else [],
                "speech_method": None,
            }
            print(f"[C {cid}] OK boundaries={len(boundaries)} min={elapsed_min}", flush=True)
        out["ok"] = any(v.get("ok") for v in out["clips"].values())
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        print(f"[C] ERROR {out['error']}", flush=True)
    return out


def main():
    b_sha, b_repo, c_sha, c_repo = sys.argv[1:5]
    mode = sys.argv[5] if len(sys.argv) > 5 else "all"
    if mode != "c_only":
        res_b = run_candidate_b(b_sha, b_repo)
        (BC / "res_b.json").write_text(json.dumps(res_b, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    res_c = run_candidate_c(c_sha, c_repo)
    (BC / "res_c.json").write_text(json.dumps(res_c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[saved] mode={mode}", flush=True)


if __name__ == "__main__":
    main()
'''


def _run_ssh(cmd: str, *, timeout: int = 2400) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["ssh", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30", WINBOX_HOST, cmd],
        text=True, check=False, timeout=timeout,
    )


def _run_scp(src: str, dst: str, *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["scp", "-q", src, dst], text=True, check=False, timeout=timeout)


def _run_step(name: str, cmd: list[str]) -> bool:
    print(f"\n========== STEP: {name} ==========", flush=True)
    r = subprocess.run(cmd, text=True, check=False)
    print(f"========== STEP DONE: {name} rc={r.returncode} ==========", flush=True)
    return r.returncode == 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work-dir", type=Path, default=Path("/opt/MoonieXHQ/Work/video-breakdown-g1"))
    ap.add_argument("--c-only", action="store_true", help="Rerun only Candidate C (reav) S2/S1 cuts and clean g1-bc-proof after saving res_c.json")
    ap.add_argument("--cleanup-bc", action="store_true", help="Delete C:\\Users\\passg\\g1-bc-proof after res_c.json is verified locally")
    args = ap.parse_args(argv)

    s1 = args.work_dir / "raw" / "S1" / "MYPASAKON_BITUNIX7_V14_Full_1080p.mp4"
    s2 = args.work_dir / "raw" / "S2" / "BL-EP83-V5-Final.mp4"
    s3 = args.work_dir / "raw" / "S3" / "noob_editor100-7705453712654765333.mp4"
    s2_tsv = args.work_dir / "raw" / "S2" / "SCRIPT_v2.tsv"
    need = (s1, s2) if args.c_only else (s1, s2, s3, s2_tsv)
    for p in need:
        if not p.is_file():
            sys.exit(f"STOP: missing input {p}")

    tools_dir = Path(__file__).resolve().parent
    py = sys.executable

    if not args.c_only:
        # Step 1: TransNetV2 on winbox CPU (S2, then S1 dissolves) — zero setting changes
        _run_step("1_transnetv2_s2_s1", [
            py, str(tools_dir / "g1_transnet_winbox.py"),
            "--s2", str(s2), "--s1", str(s1),
            "--out", str(args.work_dir / "runs" / "winbox_transnet"),
        ])

        # Step 2: Whisper large-v3 int8 vad=False with Thai trading glossary prompt (S2 + untouched S3)
        _run_step("2_whisper_glossary_s2_s3", [
            py, str(tools_dir / "g1_whisper_winbox.py"),
            "--s2", str(s2), "--s3", str(s3),
            "--script-tsv", str(s2_tsv),
            "--out", str(args.work_dir / "runs" / "winbox_whisper"),
            "--initial-prompt", GLOSSARY,
            "--glossary-only",
        ])

    # Step 3 & 4: Candidates B and C (or C only) in isolated folders/venvs under g1-bc-proof, stripped env, pinned SHAs
    mode = "c_only" if args.c_only else "all"
    print(f"\n========== STEP: candidates ({mode}) ==========", flush=True)
    bc_out = args.work_dir / "runs" / "bc_isolated"
    bc_out.mkdir(parents=True, exist_ok=True)
    saved_c = False
    with tempfile.TemporaryDirectory() as td:
        worker_py = Path(td) / "bc_worker.py"
        worker_py.write_text(REMOTE_BC_WORKER, encoding="utf-8")
        if _run_ssh(f'if not exist "{WINBOX_BC_ROOT}" mkdir "{WINBOX_BC_ROOT}"', timeout=60).returncode != 0:
            print("STOP: mkdir g1-bc-proof failed", flush=True)
            return 1
        win_dir_scp = f"{WINBOX_HOST}:C:/Users/passg/g1-bc-proof/"
        for src, name in [(worker_py, "bc_worker.py"), (s2, "S2.mp4"), (s1, "S1.mp4")]:
            if _run_scp(str(src), win_dir_scp + name).returncode != 0:
                print(f"STOP: scp {name} failed", flush=True)
                _run_ssh(f'del /Q "{WINBOX_BC_ROOT}\\S2.mp4" "{WINBOX_BC_ROOT}\\S1.mp4" 2>nul', timeout=60)
                return 1
        try:
            r = _run_ssh(
                f'set PYTHONUTF8=1&& "{WINBOX_CPU_PY}" "{WINBOX_BC_ROOT}\\bc_worker.py" '
                f'{REA_VIDEO_SHA} {REA_VIDEO_REPO} {REAV_SHA} {REAV_REPO} {mode}',
                timeout=2400,
            )
            print(f"bc_worker rc={r.returncode}", flush=True)
            fetch_names = ("res_c.json",) if args.c_only else ("res_b.json", "res_c.json")
            for fname in fetch_names:
                _run_scp(win_dir_scp + fname, str(bc_out / fname))
            rc_path = bc_out / "res_c.json"
            if rc_path.is_file() and rc_path.stat().st_size > 10:
                json.loads(rc_path.read_text(encoding="utf-8"))
                saved_c = True
        finally:
            _run_ssh(f'del /Q "{WINBOX_BC_ROOT}\\S2.mp4" "{WINBOX_BC_ROOT}\\S1.mp4" 2>nul', timeout=60)
            if args.cleanup_bc and saved_c:
                # Only remove our own throwaway g1-bc-proof AFTER res_c.json is verified on Contabo.
                # NEVER touch C:\Users\passg\g1-cpu-proof.
                _run_ssh(f'rmdir /S /Q "{WINBOX_BC_ROOT}" 2>nul', timeout=120)
                print("[cleanup] removed C:\\Users\\passg\\g1-bc-proof (g1-cpu-proof kept)", flush=True)
    print("========== BUNDLE COMPLETE ==========", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
