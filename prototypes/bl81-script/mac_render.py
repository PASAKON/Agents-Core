"""EP81 full render on the Mac: fetch inputs from Drive (md5), render, upload results (md5)."""
import argparse, hashlib, subprocess, sys, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts/gdrive-bridge"))
import ilag_rest as d  # noqa: E402

ASSETS = Path.home() / "MoonieXHQ/Assets/BlackLiquidity"
CLIPS = "wipe against ladder history big formula size compare news recap quiz".split()


def md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


def fetch(folder: str, name: str, dest: Path) -> None:
    f = d.child(folder, name)
    if not f:
        raise SystemExit(f"not on Drive: {name}")
    if not (dest.exists() and md5(dest) == f["md5Checksum"]):
        req = urllib.request.Request(d.s.DRIVE_FILES + "/" + f["id"] + "?alt=media",
                                     headers={"Authorization": "Bearer " + d.s.access_token()})
        dest.write_bytes(urllib.request.urlopen(req, timeout=600).read())
    if md5(dest) != f["md5Checksum"]:
        raise SystemExit(f"MD5 MISMATCH on download: {name}")


def find(default: Path, pattern: str) -> Path:
    if default.exists():
        return default
    hits = sorted(ASSETS.rglob(pattern))
    if not hits:
        raise SystemExit(f"not found on this Mac: {pattern}")
    return hits[0]


ap = argparse.ArgumentParser()
ap.add_argument("--work", type=Path, required=True)
ap.add_argument("--audio-folder", required=True)
ap.add_argument("--kit-folder", required=True)
ap.add_argument("--finals-folder", required=True)
ap.add_argument("--suffix", default="v2")
a = ap.parse_args()

inp, out = a.work / "inputs", a.work / "out"
(inp / "footage").mkdir(parents=True, exist_ok=True)
fetch(a.audio_folder, "ep81_voice_master_48k.wav", inp / "voice.wav")
fetch(a.kit_folder, "ep81_esma.png", inp / "esma.png")
for c in CLIPS:
    fetch(a.kit_folder, f"ep81_cut_{c}.mp4", inp / "footage" / f"{c}.mp4")
print("inputs OK", flush=True)

bgm = find(ASSETS / "channel-music-10/full_tracks_m4a/BL10_Obsidian_Gold_Signature_Full.m4a", "BL10_Obsidian_Gold_Signature_Full*")
sfx = find(ASSETS / "sfx-mass-pack/curated-48k", "curated-48k")
subprocess.run([sys.executable, str(HERE / "render_v2.py"),
                "--kit", str(ROOT / ".claude/skills/CMO_Procedure_BlackLiquidity_Cut/template"),
                "--footage", str(inp / "footage"), "--voice", str(inp / "voice.wav"), "--esma", str(inp / "esma.png"),
                "--out", str(out), "--bgm", str(bgm), "--sfx-dir", str(sfx)], check=True)

for src, name in [("EP81_BL_lot-size.mp4", f"EP81_BL_lot-size_{a.suffix}.mp4"),
                  ("EP81_cover.jpg", f"EP81_cover_{a.suffix}.jpg"), ("EP81_qc.jpg", f"EP81_qc_{a.suffix}.jpg")]:
    info, _ = d.upload_stream(str(out / src), name, a.finals_folder)
    if info["md5Checksum"] != md5(out / src):
        raise SystemExit(f"MD5 MISMATCH after upload (name already on Drive?): {name}")
    print(f"UPLOADED {name} {info['md5Checksum']}", flush=True)
