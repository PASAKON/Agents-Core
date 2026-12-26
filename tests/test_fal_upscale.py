"""tools/fal_upscale.py: priced per second at conservative 4K ceiling from MP4 headers; stops at cap; no network."""
import ast
import fcntl
import json
import struct
import sys
from pathlib import Path

import pytest

from tools import fal_upscale

KEY = "fal-test-upscale-not-real-0123456789"


def _box(btype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


def write_mp4(path: Path, seconds: float = 15.0, fps: int = 30, v1: bool = False) -> Path:
    """Build a minimal valid ISO BMFF MP4 with moov/mvhd + video trak (mdhd, hdlr=vide, minf/stbl/stts)."""
    ts = 1000
    dur = round(seconds * ts)
    frames = max(1, round(seconds * fps))
    if v1:
        mvhd_body = bytes([1, 0, 0, 0]) + struct.pack(">QQIQ", 0, 0, ts, dur) + b"\x00" * 80
        mdhd_body = bytes([1, 0, 0, 0]) + struct.pack(">QQIQ", 0, 0, ts, dur) + b"\x00" * 4
    else:
        mvhd_body = bytes([0, 0, 0, 0]) + struct.pack(">IIII", 0, 0, ts, dur) + b"\x00" * 80
        mdhd_body = bytes([0, 0, 0, 0]) + struct.pack(">IIII", 0, 0, ts, dur) + b"\x00" * 4
    hdlr_body = b"\x00" * 8 + b"vide" + b"\x00" * 12
    stts_body = b"\x00" * 4 + struct.pack(">III", 1, frames, max(1, dur // frames))
    stbl = _box(b"stbl", _box(b"stts", stts_body))
    minf = _box(b"minf", stbl)
    mdia = _box(b"mdia", _box(b"mdhd", mdhd_body) + _box(b"hdlr", hdlr_body) + minf)
    trak = _box(b"trak", mdia)
    moov = _box(b"moov", _box(b"mvhd", mvhd_body) + trak)
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isommp41")
    path.write_bytes(ftyp + moov)
    return path


class FakeFal:
    def __init__(self, fail=None):
        self.fail = fail or (lambda body: None)
        self.submits = []
        self.keyed_urls = []
        self.uploads = []
        self.downloads = []

    def http_json(self, url, key, body=None):
        assert key == KEY
        self.keyed_urls.append(url)
        if body is not None:
            self.submits.append((url, dict(body)))
            code = self.fail(body)
            if code:
                raise fal_upscale.FalError(code, f"refused, echoing {key}")
            return {
                "request_id": f"r{len(self.submits)}",
                "status_url": fal_upscale.QUEUE + "x/status",
                "response_url": fal_upscale.QUEUE + "x",
            }
        if url.endswith("/status"):
            return {"status": "COMPLETED"}
        return {"video": {"url": "https://v3.fal.media/files/out4k.mp4", "content_type": "video/mp4"}}

    def upload(self, path, key):
        assert key == KEY
        self.uploads.append(path)
        return f"https://v3.fal.media/files/{path.name}"

    def download(self, url, dest):
        self.downloads.append(url)
        dest.write_bytes(b"\x00\x00\x00\x18ftypmp42")


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(fal_upscale, "WORK", tmp_path)
    monkeypatch.setattr(fal_upscale, "fetch_key", lambda: KEY)
    return tmp_path


@pytest.fixture
def fal(monkeypatch):
    fake = FakeFal()
    monkeypatch.setattr(fal_upscale, "http_json", fake.http_json)
    monkeypatch.setattr(fal_upscale, "upload", fake.upload)
    monkeypatch.setattr(fal_upscale, "download", fake.download)
    return fake


def make_dual_job(work: Path, seconds: float = 15.0, fps: int = 30) -> Path:
    vid = write_mp4(work / "clip.mp4", seconds=seconds, fps=fps)
    job = {
        "video_file": str(vid),
        "out_dir": str(work / "out"),
        "calls": [
            {"name": "starlight_fast2", "model": "Starlight Fast 2", "upscale_factor": 4, "H264_output": True},
            {"name": "precision_iris", "model": "Iris", "upscale_factor": 4, "H264_output": True},
        ],
    }
    p = work / "job.json"
    p.write_text(json.dumps(job), encoding="utf-8")
    return p


def attempts(work: Path):
    led = work / "job.ledger.jsonl"
    rows = [json.loads(line) for line in led.read_text().splitlines()] if led.exists() else []
    return [r for r in rows if r["what"] == "attempt"]


def test_dual_models_price_from_mp4_headers_upload_once_and_stop_before_cap(work, fal):
    # 15.0 s @ 30 fps: Starlight Fast 2 = $1.95, Iris = $0.90 -> total $2.85
    job = make_dual_job(work, seconds=15.0, fps=30)
    assert fal_upscale.main(["--job", str(job), "--max-usd", "2.50"]) == fal_upscale.EXIT_CAP
    assert len(fal.submits) == 1 and len(fal.uploads) == 1
    assert attempts(work)[0]["usd"] == 1.95
    assert fal.submits[0][0] == fal_upscale.QUEUE + "topaz/upscale/video/generative"

    # Raising the cap to 2.90 skips the already-saved first output and runs only Iris ($0.90; ledger $1.95 + $0.90 = $2.85)
    assert fal_upscale.main(["--job", str(job), "--max-usd", "2.90"]) == 0
    assert len(fal.submits) == 2
    assert fal.submits[1][0] == fal_upscale.QUEUE + "topaz/upscale/video/precision"
    assert attempts(work)[1]["usd"] == 0.90
    assert sorted(p.name for p in (work / "out").glob("*.mp4")) == ["precision_iris.mp4", "starlight_fast2.mp4"]


def test_60fps_doubles_price_and_over_60fps_refuses(work, fal):
    job60 = make_dual_job(work, seconds=10.0, fps=60)
    # 10 s @ 60 fps: Starlight Fast 2 = $2.60, Iris = $1.20 -> $3.80
    assert fal_upscale.main(["--job", str(job60), "--max-usd", "3.00", "--dry-run"]) == fal_upscale.EXIT_CAP
    assert fal_upscale.main(["--job", str(job60), "--max-usd", "3.85", "--dry-run"]) == 0

    bad90 = write_mp4(work / "clip90.mp4", seconds=5.0, fps=90, v1=True)
    with pytest.raises(fal_upscale.JobError):
        fal_upscale.video_timing(bad90)


def test_dry_run_calls_nothing_and_writes_nothing(work, fal, monkeypatch):
    monkeypatch.setattr(fal_upscale, "fetch_key", lambda: pytest.fail("a dry run must not fetch the key"))
    job = make_dual_job(work)
    assert fal_upscale.main(["--job", str(job), "--max-usd", "3.20", "--dry-run"]) == 0
    assert not fal.uploads and not fal.submits and not (work / "job.ledger.jsonl").exists()


def test_refused_key_redacts_and_stops_and_server_errors_stop(work, fal, capsys):
    fal.fail = lambda body: 403
    job = make_dual_job(work)
    assert fal_upscale.main(["--job", str(job), "--max-usd", "5"]) == fal_upscale.EXIT_FAIL
    out = capsys.readouterr()
    assert len(fal.submits) == 1 and KEY not in out.out + out.err and "<redacted>" in out.out


@pytest.mark.parametrize("args", [
    ["--max", "3"], ["--max-u", "3"], ["--max-usd", "1e2"],
    ["--max-usd", "nan"], ["--max-usd", "-1"], ["--max-usd", "3 "],
    ["--max-usd", "3", "--max-usd", "4"],
])
def test_only_exact_cap_flag_with_plain_number(work, fal, args):
    job = make_dual_job(work)
    with pytest.raises(SystemExit) as e:
        fal_upscale.main(["--job", str(job), *args])
    assert e.value.code == 2 and not fal.submits


def test_paths_stay_under_work_and_bad_calls_spend_nothing(work, fal, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    write_mp4(outside / "out.mp4", seconds=5.0)
    job = make_dual_job(work)
    base = json.loads(job.read_text())

    for patch in (
        {"video_file": str(outside / "out.mp4")},
        {"out_dir": str(outside)},
        {"extra": 1},
    ):
        job.write_text(json.dumps({**base, **patch}))
        assert fal_upscale.main(["--job", str(job), "--max-usd", "5"]) == fal_upscale.EXIT_BAD

    for bad_call in (
        {"name": "../escape", "model": "Iris"},
        {"name": "ok", "model": "UnknownModel"},
        {"name": "ok", "model": "Proteus Natural", "upscale_factor": 4},  # 2x max model
        {"name": "ok", "model": "Iris", "target_fps": 60},  # forbidden FPS inflation key
    ):
        bad = json.loads(json.dumps(base))
        bad["calls"] = [bad_call]
        job.write_text(json.dumps(bad))
        assert fal_upscale.main(["--job", str(job), "--max-usd", "5"]) == fal_upscale.EXIT_BAD
    assert not fal.uploads and not fal.submits


def test_locked_or_corrupt_ledger_refuses(work, fal):
    job = make_dual_job(work)
    with open(work / "job.ledger.jsonl", "a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert fal_upscale.main(["--job", str(job), "--max-usd", "5"]) == fal_upscale.EXIT_BAD
    (work / "job.ledger.jsonl").write_text('{"what": "attempt", "usd": "nan"}\n')
    assert fal_upscale.main(["--job", str(job), "--max-usd", "5"]) == fal_upscale.EXIT_BAD


def test_spend_tools_lists_fal_upscale_and_stdlib_only():
    root = Path(fal_upscale.__file__).resolve().parent.parent
    pairs = [
        line.split()
        for line in (root / "config/spend-tools.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert ["tools/fal_upscale.py", "--max-usd"] in pairs

    tree = ast.parse((root / "tools/fal_upscale.py").read_text(encoding="utf-8"))
    mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {
        n.module.split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and n.module and n.level == 0
    }
    assert mods - set(sys.stdlib_module_names) - {"tools", "__future__"} == set()
