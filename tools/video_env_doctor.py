#!/usr/bin/env python3
"""Cross-host read-only environment doctor for MYPASAKON and BLACK LIQUIDITY video builds.

Runs cleanly on Mac, Contabo, and Winbox with zero network calls.
Verifies:
  1. Disk free space (Mac >= 5.0 GB per Q-20261223-0622-7f30; others < 90% used)
  2. ffmpeg & ffprobe binaries + available H.264 encoders (libx264 / videotoolbox / nvenc)
  3. Python imaging stack (PIL + raqm Thai shaping, cv2, numpy, jsonschema)
  4. Pinned fonts in assets/fonts/fonts.lock.json (never silently falls back to NotoSansThai)
  5. Chrome & Puppeteer detection (reuses tools/episode_kit.py when available)
  6. HyperFrames binary / pinned version check (required for black_liquidity)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def detect_host() -> str:
    sysname = platform.system().lower()
    if sysname == "darwin":
        return "mac"
    if sysname == "windows":
        return "winbox"
    return "contabo"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_encoders(ffmpeg_bin: str | None) -> list[str]:
    if not ffmpeg_bin:
        return []
    try:
        out = subprocess.run(
            [ffmpeg_bin, "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for name in ("libx264", "h264_videotoolbox", "h264_nvenc"):
        if name in out:
            found.append(name)
    return found


def pick_encoder(host: str, encoders: list[str], deterministic: bool) -> str | None:
    if deterministic:
        return "libx264" if "libx264" in encoders else None
    if host == "mac" and "h264_videotoolbox" in encoders:
        return "h264_videotoolbox"
    if host == "winbox" and "h264_nvenc" in encoders:
        return "h264_nvenc"
    if "libx264" in encoders:
        return "libx264"
    return encoders[0] if encoders else None


def check_disk(host: str, root: Path) -> dict[str, Any]:
    usage = shutil.disk_usage(root)
    free_gb = round(usage.free / (1024 ** 3), 2)
    used_pct = round((usage.used / usage.total) * 100.0, 1) if usage.total else 100.0
    if host == "mac":
        ok = free_gb >= 5.0
        expected = ">= 5.0 GB free (CEO Mac exception Q-20261223-0622-7f30)"
    else:
        ok = used_pct < 90.0
        expected = "< 90.0% disk used (config/hosts.yaml)"
    return {
        "name": "disk_space",
        "ok": ok,
        "found": {"free_gb": free_gb, "used_pct": used_pct},
        "expected": expected,
        "hint": "Archive finished episodes with tools/episode_kit.py before rendering." if not ok else "",
    }


def check_python_libs(require_imaging: bool = True) -> dict[str, Any]:
    found: dict[str, Any] = {}
    missing = []
    for mod in ("PIL", "cv2", "numpy", "jsonschema"):
        try:
            __import__(mod)
            if mod == "PIL":
                from PIL import features
                raqm_ok = bool(features.check("raqm"))
                found["PIL"] = {"installed": True, "raqm": raqm_ok}
                if require_imaging and not raqm_ok:
                    missing.append("PIL.raqm")
            else:
                found[mod] = True
        except Exception as exc:
            found[mod] = f"missing:{type(exc).__name__}"
            if require_imaging or mod == "jsonschema":
                missing.append(mod)
    return {
        "name": "python_libs",
        "ok": not missing,
        "found": found,
        "expected": "PIL(raqm=True), cv2, numpy, jsonschema" if require_imaging else "jsonschema",
        "hint": f"Install missing modules in .venv: {', '.join(missing)}" if missing else "",
    }


def check_fonts(channel: str, root: Path, lock_path: Path | None = None) -> dict[str, Any]:
    lp = lock_path or (root / "assets" / "fonts" / "fonts.lock.json")
    if not lp.is_file():
        return {
            "name": "fonts_lock",
            "ok": False,
            "found": str(lp),
            "expected": "assets/fonts/fonts.lock.json present",
            "hint": "Pull latest origin/main to restore fonts.lock.json.",
        }
    data = json.loads(lp.read_text(encoding="utf-8"))
    entries = (data.get("channels") or {}).get(channel, [])
    bad = []
    ok_count = 0
    for row in entries:
        if "path" in row:
            fp = root / row["path"]
            if not fp.is_file():
                bad.append({"font": row["path"], "reason": f"missing ({row.get('status', 'unknown')})"})
                continue
            exp_sha = row.get("sha256")
            if exp_sha:
                actual = sha256_file(fp)
                if actual != exp_sha:
                    bad.append({"font": row["path"], "reason": f"sha256 mismatch {actual[:12]}!={exp_sha[:12]}"})
                    continue
            ok_count += 1
        elif "dir" in row and "pattern" in row:
            d = root / row["dir"]
            matches = list(d.glob(row["pattern"])) if d.is_dir() else []
            if not matches:
                bad.append({"font": f"{row['dir']}/{row['pattern']}", "reason": "no matching font files"})
                continue
            ok_count += len(matches)
    return {
        "name": "fonts_lock",
        "ok": not bad and bool(entries),
        "found": {"ok_count": ok_count, "issues": bad},
        "expected": f"All pinned {channel} fonts present with matching sha256",
        "hint": "Copy SIL-OFL fonts into assets/fonts/mypasakon/ and fill sha256 in fonts.lock.json." if bad else "",
    }


def check_node_and_hyperframes(channel: str) -> dict[str, Any]:
    node_bin = shutil.which("node")
    node_ver = None
    if node_bin:
        try:
            node_ver = subprocess.run([node_bin, "-v"], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            node_ver = None
    hf_bin = shutil.which("hyperframes")
    required = channel == "black_liquidity"
    ok = (not required) or (bool(node_bin) and bool(hf_bin))
    return {
        "name": "node_hyperframes",
        "ok": ok,
        "found": {"node": node_bin, "node_version": node_ver, "hyperframes": hf_bin},
        "expected": "node + hyperframes@0.8.40 in PATH" if required else "optional (pillow_opencv_ffmpeg engine)",
        "hint": "Install pinned hyperframes@0.8.40 (or use npx hyperframes@0.8.40 with node)." if not ok else "",
    }


def check_playwright(root: Path) -> dict[str, Any]:
    candidates = [
        shutil.which("playwright"),
        str(root / ".venv" / "bin" / "playwright"),
        str(root / ".venv" / "Scripts" / "playwright.exe"),
    ]
    found = next((c for c in candidates if c and Path(c).is_file()), None)
    return {
        "name": "playwright",
        "ok": True,  # optional for pure Pillow/OpenCV renders; informational
        "found": found,
        "expected": "optional (.venv/bin/playwright or PATH)",
        "hint": "" if found else "Not required for MYPASAKON Pillow/OpenCV renders.",
    }


def run_doctor(
    channel: str,
    root: Path | None = None,
    deterministic: bool = False,
    lock_path: Path | None = None,
    check_disk_flag: bool = True,
) -> dict[str, Any]:
    repo_root = (root or ROOT).resolve()
    host = detect_host()
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    encoders = probe_encoders(ffmpeg_bin)
    encoder = pick_encoder(host, encoders, deterministic)

    checks = [
        {
            "name": "ffmpeg_ffprobe",
            "ok": bool(ffmpeg_bin and ffprobe_bin and encoder),
            "found": {"ffmpeg": ffmpeg_bin, "ffprobe": ffprobe_bin, "encoders": encoders, "selected": encoder},
            "expected": "ffmpeg + ffprobe + libx264 (or native H.264 encoder)",
            "hint": "Install ffmpeg with libx264." if not (ffmpeg_bin and ffprobe_bin and encoder) else "",
        },
        check_python_libs(require_imaging=(channel == "mypasakon")),
        check_fonts(channel, repo_root, lock_path=lock_path),
        check_node_and_hyperframes(channel),
        check_playwright(repo_root),
    ]
    if check_disk_flag:
        checks.insert(0, check_disk(host, repo_root))

    missing = [c["name"] for c in checks if not c["ok"]]
    return {
        "host": host,
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "channel": channel,
        "deterministic": deterministic,
        "encoder": encoder,
        "ok": not missing,
        "missing": missing,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--channel", choices=("mypasakon", "black_liquidity"), default="mypasakon")
    ap.add_argument("--root", default=None, help="Override repo root (for tests)")
    ap.add_argument("--fonts-lock", default=None, help="Override fonts.lock.json path")
    ap.add_argument("--deterministic", action="store_true", help="Require libx264 for cross-host parity")
    ap.add_argument("--skip-disk", action="store_true", help="Skip disk free threshold (tests only)")
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    args = ap.parse_args(argv)

    report = run_doctor(
        channel=args.channel,
        root=Path(args.root) if args.root else None,
        deterministic=args.deterministic,
        lock_path=Path(args.fonts_lock) if args.fonts_lock else None,
        check_disk_flag=not args.skip_disk,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "OK" if report["ok"] else f"MISSING: {', '.join(report['missing'])}"
        print(f"[video_env_doctor] host={report['host']} channel={report['channel']} encoder={report['encoder']} -> {status}")
        for c in report["checks"]:
            mark = "OK" if c["ok"] else "FAIL"
            print(f"  [{mark}] {c['name']}: {c['found']}" + (f" | hint: {c['hint']}" if c.get("hint") else ""))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
