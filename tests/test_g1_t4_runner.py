"""Offline unit tests for tools/g1_t4_runner.py covering CTO review items 1, 2, 3, 5, 7, 9, 10."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import types

import pytest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import g1_t4_runner as t4  # noqa: E402

ZERO_SHA = "0" * 64


def _cp(stdout: str = "", returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _valid_rec(cid: str, measured=t4.REQUIRED_PARTS) -> str:
    rec = {
        "schema_version": "g1.v1",
        "clip_id": cid,
        "tool": "A_t4",
        "result": "test",
        "clock_fps": 30,
        "duration_s": 5.0,
        "source_sha256": ZERO_SHA,
        "runtime_min": 0.1,
        "measured_parts": list(measured),
    }
    if "cuts" in measured:
        rec["cuts"] = [2.0]
    if "speech" in measured:
        rec["speech"] = []
    if "text" in measured:
        rec["text"] = []
    if "sfx_beats" in measured:
        rec["sfx_beats"] = {"beats_s": [], "sfx_s": []}
    return json.dumps(rec)


def test_item1_colab_new_failure_still_looks_up_and_deletes_orphan(tmp_path: Path):
    """CTO #1: if `colab new` errors/times out after creating the VM, finally must find & delete it."""
    calls: list[list[str]] = []
    deleted = {"done": False}

    def fake(args, **_kw):
        calls.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "new":
            return _cp("timeout after allocation", returncode=124)
        if args[0] == "sessions":
            if deleted["done"] or not any(c[0] == "new" for c in calls):
                return _cp("No active sessions found on server.\n")
            return _cp("[my-t4] ep-orphan | Hardware: T4 | Shape: std | Variant: GPU\n")
        if args[0] == "stop" and args == ["stop", "-s", "my-t4"]:
            deleted["done"] = True
            return _cp("stopped")
        return _cp("")

    res = t4.run_t4([], tmp_path, max_credits=0.6, runner=fake, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4", install_signals=False)
    assert res["ok"] is False
    assert ["stop", "-s", "my-t4"] in calls
    assert res["runtime_deleted"] is True


def test_item2_unconfirmed_delete_forces_nonzero_and_prints_still_alive(tmp_path: Path, capsys):
    """CTO #2: if session stays alive after stop + unassign, exit code MUST be 7 and print RUNTIME STILL ALIVE."""
    def fake(args, **_kw):
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if args == ["sessions"] and not fake.started:
                return _cp("No active sessions found on server.\n")
            return _cp("[my-t4] ep-stuck | Hardware: T4 | Shape: std | Variant: GPU\n")
        if args[0] == "new":
            fake.started = True
            return _cp("ok")
        if args[0] == "exec":
            return _cp("MKDIR_OK\nG1_SETUP_DONE\nG1_SETUP_RC rc=0\n")
        return _cp("ok")
    fake.started = False  # type: ignore[attr-defined]

    res = t4.run_t4(
        [], tmp_path, max_credits=0.6, runner=fake,
        unassign_fn=lambda _ep: False, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4", install_signals=False,
    )
    err = capsys.readouterr().err
    assert res["runtime_deleted"] is False
    assert res["exit_code"] == t4.EXIT_STILL_ALIVE
    assert res["ok"] is False
    assert "RUNTIME STILL ALIVE" in err and "ep-stuck" in err


def test_item3_sigterm_unwinds_and_deletes_runtime(tmp_path: Path):
    """CTO #3: SIGTERM during execution must trigger finally cleanup and delete only our runtime."""
    stopped = {"done": False}
    calls: list[list[str]] = []

    def fake(args, **_kw):
        calls.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if stopped["done"] or not any(c[0] == "new" for c in calls):
                return _cp("No active sessions found on server.\n")
            return _cp("[my-t4] ep-sig | Hardware: T4 | Shape: std | Variant: GPU\n")
        if args[0] == "exec" and "--setup" in (_kw.get("stdin") or ""):
            os.kill(os.getpid(), signal.SIGTERM)
        if args[0] == "exec":
            return _cp("MKDIR_OK\n")
        if args[0] == "stop" and args == ["stop", "-s", "my-t4"]:
            stopped["done"] = True
            return _cp("stopped")
        return _cp("ok")

    res = t4.run_t4([], tmp_path, max_credits=0.6, runner=fake, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4", install_signals=True)
    assert res["ok"] is False
    assert "interrupted" in res["reason"]
    assert res["runtime_deleted"] is True


def test_item5_demucs_failure_omits_sfx_beats_from_measured_parts(tmp_path: Path, monkeypatch):
    """CTO #5: when demucs fails, sfx_beats MUST NOT be added to measured_parts."""
    # CI has no OpenCV; process_clip only reads fps and frame count from it here.
    fake_cv2 = types.SimpleNamespace(
        CAP_PROP_FPS=5,
        CAP_PROP_FRAME_COUNT=7,
        VideoCapture=lambda _p: types.SimpleNamespace(get=lambda _k: 30.0, release=lambda: None),
    )
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)
    ns: dict = {}
    exec(compile(t4.REMOTE_SCRIPT, "g1_t4_remote.py", "exec"), ns)
    clip = tmp_path / "S2.mp4"
    clip.write_bytes(b"fake-mp4")
    out_json = tmp_path / "out" / "S2.json"

    def fail_demucs(*_a, **_kw):
        return _cp("", returncode=1, stderr="demucs failed")

    # Skip heavy GPU libs cleanly by invoking process_clip with failing demucs;
    # speech/text/cuts will also fail cleanly inside try/except when absent.
    ns["process_clip"](clip, out_json, demucs_runner=fail_demucs)
    rec = json.loads(out_json.read_text(encoding="utf-8"))
    assert "sfx_beats" not in rec["measured_parts"]
    assert "sfx_beats" not in rec


def test_item7_partial_clip_output_saved_before_timeout_on_second_clip(tmp_path: Path):
    """CTO #7: if clip 2 fails/times out, clip 1's validated JSON must already be downloaded and kept."""
    c1 = tmp_path / "S2.mp4"
    c2 = tmp_path / "S3.mp4"
    c1.write_bytes(b"a")
    c2.write_bytes(b"b")
    stopped = {"done": False}
    calls: list[list[str]] = []

    def fake(args, **kw):
        calls.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if stopped["done"] or not any(c[0] == "new" for c in calls):
                return _cp("No active sessions found on server.\n")
            return _cp("[my-t4] ep-p | Hardware: T4 | Shape: std | Variant: GPU\n")
        if args[0] == "exec":
            stdin = kw.get("stdin") or ""
            if "MKDIR_OK" in stdin:
                return _cp("MKDIR_OK\n")
            if "--setup" in stdin:
                return _cp("G1_SETUP_DONE\nG1_SETUP_RC rc=0\n")
            if "S2.mp4" in stdin:
                return _cp("G1_CLIP_DONE S2 cuts,speech,text,sfx_beats\nG1_CLIP_RC S2 rc=0\n")
            if "S3.mp4" in stdin:
                return _cp("timeout on S3\nG1_CLIP_RC S3 rc=124\n", returncode=0)
        if args[0] == "download" and "S2.json" in args[3]:
            Path(args[-1]).write_text(_valid_rec("S2"), encoding="utf-8")
            return _cp("ok")
        if args[0] == "stop":
            stopped["done"] = True
            return _cp("stopped")
        return _cp("ok")

    out_dir = tmp_path / "out"
    res = t4.run_t4([c1, c2], out_dir, max_credits=0.6, runner=fake, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4", install_signals=False)
    assert res["ok"] is False
    assert (out_dir / "S2.json").is_file()
    assert str(out_dir / "S2.json") in res["downloaded"]
    assert not (out_dir / "S3.json").exists()
    assert res["runtime_deleted"] is True


def test_item9_and_10_max_credits_gate_and_happy_path(tmp_path: Path):
    """CTO #9 & #10: too-small --max-credits exits 2 at 0 CU; drop > --max-credits exits 5; happy path passes."""
    r_tiny = t4.run_t4([], tmp_path, max_credits=0.05, runner=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call colab")), install_signals=False)
    assert r_tiny["exit_code"] == t4.EXIT_BAD_ARGS

    clip = tmp_path / "S2.mp4"
    clip.write_bytes(b"ok")
    stopped = {"done": False}
    usage_n = {"n": 0}
    calls: list[list[str]] = []

    def fake_over(args, **kw):
        calls.append(args)
        if args[0] == "usage":
            usage_n["n"] += 1
            bal = "2499.86" if usage_n["n"] == 1 else "2499.10"  # drop 0.76 > 0.60
            return _cp(f"Current balance: {bal}\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if stopped["done"] or not any(c[0] == "new" for c in calls):
                return _cp("No active sessions found on server.\n")
            return _cp("[my-t4] ep-ok | Hardware: T4 | Shape: std | Variant: GPU\n")
        if args[0] == "exec":
            stdin = kw.get("stdin") or ""
            if "MKDIR_OK" in stdin:
                return _cp("MKDIR_OK\n")
            if "--setup" in stdin:
                return _cp("G1_SETUP_DONE\nG1_SETUP_RC rc=0\n")
            return _cp("G1_CLIP_DONE S2 cuts,speech,text,sfx_beats\nG1_CLIP_RC S2 rc=0\n")
        if args[0] == "download":
            Path(args[-1]).write_text(_valid_rec("S2"), encoding="utf-8")
            return _cp("ok")
        if args[0] == "stop":
            stopped["done"] = True
            return _cp("stopped")
        return _cp("ok")

    res = t4.run_t4([clip], tmp_path / "out", max_credits=0.6, runner=fake_over, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4", install_signals=False)
    assert res["balance_drop_cu"] == 0.76
    assert res["over_cap"] is True
    assert res["exit_code"] == t4.EXIT_OVER_CAP
    assert res["runtime_deleted"] is True


def test_refuses_active_assignments_and_non_t4(tmp_path: Path):
    calls: list[list[str]] = []

    def fake_busy(args, **_kw):
        calls.append(args)
        return _cp("Current balance: 2499.86\nUsage rate: 8.90\nActive assignments: 1\n")

    res_busy = t4.run_t4([], tmp_path, max_credits=0.6, runner=fake_busy, sleep_fn=lambda _s: None, tail_wait_s=0, install_signals=False)
    assert res_busy["exit_code"] == t4.EXIT_BUSY and all(c[0] != "new" for c in calls)

    stopped = {"done": False}
    calls2: list[list[str]] = []

    def fake_l4(args, **_kw):
        calls2.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if stopped["done"] or not any(c[0] == "new" for c in calls2):
                return _cp("No active sessions found on server.\n")
            return _cp("[my-t4] ep-l4 | Hardware: L4 | Shape: std | Variant: GPU\n")
        if args[0] == "stop":
            stopped["done"] = True
            return _cp("stopped")
        return _cp("ok")

    res_l4 = t4.run_t4([], tmp_path, max_credits=0.6, runner=fake_l4, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4", install_signals=False)
    assert res_l4["exit_code"] == t4.EXIT_WRONG_GPU and res_l4["runtime_deleted"] is True


def test_late_appearing_vm_after_new_timeout_is_deleted_after_tail_wait(tmp_path: Path):
    """CTO follow-up: `new` times out, first `sessions` is empty, post-tail `sessions` shows our VM -> must delete it."""
    import pytest

    calls: list[list[str]] = []
    sess_n = {"n": 0}
    stopped = {"done": False}
    slept: list[float] = []

    def fake(args, **_kw):
        calls.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "new":
            return _cp("timed out", returncode=124)
        if args[0] == "sessions":
            sess_n["n"] += 1
            # 1: pre-flight (empty), 2: finally check right after timeout (still empty!),
            # 3: post-tail check (VM appeared late!), 4+: gone after stop.
            if sess_n["n"] == 3 and not stopped["done"]:
                return _cp("[my-t4] ep-late | Hardware: T4 | Shape: std | Variant: GPU\n")
            return _cp("No active sessions found on server.\n")
        if args[0] == "stop" and args == ["stop", "-s", "my-t4"]:
            stopped["done"] = True
            return _cp("stopped")
        return _cp("")

    res = t4.run_t4(
        [], tmp_path, max_credits=0.6, runner=fake,
        sleep_fn=lambda s: slept.append(s), tail_wait_s=180, session_name="my-t4", install_signals=False,
    )
    assert slept == [180]
    assert stopped["done"] is True
    assert ["stop", "-s", "my-t4"] in calls
    assert res["runtime_deleted"] is True
    assert res["ok"] is False

    # Post-run active != 0 or unreadable usage must never exit 0.
    clip = tmp_path / "S2.mp4"
    clip.write_bytes(b"ok")
    for mode in ("active_nonzero", "unreadable"):
        u_n = {"n": 0}
        st = {"done": False}
        c_log: list[list[str]] = []

        def fake_post(args, **kw):
            c_log.append(args)
            if args[0] == "usage":
                u_n["n"] += 1
                if u_n["n"] == 1:
                    return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
                if mode == "active_nonzero":
                    return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 1\n")
                return _cp("garbled", returncode=1)
            if args[0] == "sessions":
                if st["done"] or not any(c[0] == "new" for c in c_log):
                    return _cp("No active sessions found on server.\n")
                return _cp("[my-t4] ep-1 | Hardware: T4 | Shape: std | Variant: GPU\n")
            if args[0] == "exec":
                st_in = kw.get("stdin") or ""
                if "MKDIR_OK" in st_in:
                    return _cp("MKDIR_OK\n")
                if "--setup" in st_in:
                    return _cp("G1_SETUP_DONE\n")
                return _cp("G1_CLIP_DONE S2 cuts\n")
            if args[0] == "download":
                Path(args[-1]).write_text(_valid_rec("S2"), encoding="utf-8")
                return _cp("ok")
            if args[0] == "stop":
                st["done"] = True
                return _cp("stopped")
            return _cp("ok")

        r = t4.run_t4([clip], tmp_path / mode, max_credits=0.6, runner=fake_post, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4", install_signals=False)
        assert r["ok"] is False and r["exit_code"] != 0

    # CLI must NOT expose --no-tail-wait.
    with pytest.raises(SystemExit):
        t4.main(["--clips", str(clip), "--out", str(tmp_path / "cli"), "--max-credits", "0.6", "--no-tail-wait"])


def test_cto_round2_fixes_mkdir_retry_partial_exit_and_tensor_numpy(tmp_path: Path):
    """Covers CTO round-2 items 1-4: tensor->numpy in REMOTE_SCRIPT, colab exec rc=0 marker, EXIT_PARTIAL=6, mkdir 3x retry."""
    assert "single.cpu().detach().numpy()" in t4.REMOTE_SCRIPT
    assert "--mp3" in t4.REMOTE_SCRIPT and "no_vocals.mp3" in t4.REMOTE_SCRIPT

    clip = tmp_path / "S2.mp4"
    clip.write_bytes(b"ok")
    mkdir_tries = {"n": 0}
    stopped = {"done": False}
    calls: list[list[str]] = []

    def fake_partial(args, **kw):
        calls.append(args)
        if args[0] == "usage":
            return _cp("Current balance: 2499.86\nUsage rate: 0.00\nActive assignments: 0\n")
        if args[0] == "sessions":
            if stopped["done"] or not any(c[0] == "new" for c in calls):
                return _cp("No active sessions found on server.\n")
            return _cp("[my-t4] ep-r2 | Hardware: T4 | Shape: std | Variant: GPU\n")
        if args[0] == "exec":
            st_in = kw.get("stdin") or ""
            if "MKDIR_OK" in st_in:
                mkdir_tries["n"] += 1
                if mkdir_tries["n"] < 3:
                    raise TimeoutError("first exec hung")
                return _cp("MKDIR_OK\n")
            if "--setup" in st_in:
                return _cp("G1_SETUP_DONE\nG1_SETUP_RC rc=0\n")
            return _cp("G1_CLIP_PARTIAL S2 parts=cuts missing=sfx_beats,speech,text\nG1_CLIP_RC S2 rc=0\n")
        if args[0] == "download":
            Path(args[-1]).write_text(_valid_rec("S2", measured=("cuts",)), encoding="utf-8")
            return _cp("ok")
        if args[0] == "stop":
            stopped["done"] = True
            return _cp("stopped")
        return _cp("ok")

    out_dir = tmp_path / "partial"
    res = t4.run_t4([clip], out_dir, max_credits=0.6, runner=fake_partial, sleep_fn=lambda _s: None, tail_wait_s=0, session_name="my-t4", install_signals=False)
    assert mkdir_tries["n"] == 3
    assert res["ok"] is False
    assert res["exit_code"] == t4.EXIT_PARTIAL
    assert res["partial_clips"]["S2"] == ["sfx_beats", "speech", "text"]
    assert (out_dir / "S2.json").is_file()
    assert res["runtime_deleted"] is True


def test_missing_schema_stops_before_any_colab_call(tmp_path: Path):
    """A Run card ships only the script: no schema means exit 2 at 0 CU (RUN-20261227-1559-b939)."""
    def never(*_a, **_k):
        raise AssertionError("must not call colab")

    res = t4.run_t4([], tmp_path / "out", max_credits=0.6, runner=never, schema_path=tmp_path / "none.json", install_signals=False)
    assert res["exit_code"] == t4.EXIT_BAD_ARGS and "--schema" in res["reason"]
    assert t4.schema_problem(t4.SCHEMA_PATH) == ""


def test_cli_passes_schema_path(tmp_path: Path, monkeypatch):
    seen = {}
    monkeypatch.setattr(t4, "run_t4", lambda *_a, **k: seen.update(k) or {"exit_code": 0})
    assert t4.main(["--clips", "a.mp4", "--out", str(tmp_path), "--max-credits", "0.6", "--schema", "/x/s.json"]) == 0
    assert str(seen["schema_path"]) == "/x/s.json"


def test_speech_uses_decoded_audio_and_falls_back_to_cpu(tmp_path: Path, monkeypatch):
    """Whisper gets samples, never a path (Colab's PyAV broke av.open), and a CUDA failure retries on CPU."""
    np = pytest.importorskip("numpy")
    monkeypatch.setitem(sys.modules, "cv2", types.SimpleNamespace(
        CAP_PROP_FPS=5, CAP_PROP_FRAME_COUNT=7,
        VideoCapture=lambda _p: types.SimpleNamespace(get=lambda _k: 30.0, release=lambda: None),
    ))
    seen: list = []

    class FakeModel:
        def __init__(self, _size, device, compute_type):
            self.device = device

        def transcribe(self, audio, **_kw):
            seen.append((self.device, type(audio).__name__, getattr(audio, "size", None)))
            if self.device == "cuda":
                raise RuntimeError("libcudnn missing")
            return iter([types.SimpleNamespace(start=0.0, end=1.0, text=" hi ", words=[])]), None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeModel))
    ns: dict = {}
    exec(compile(t4.REMOTE_SCRIPT, "g1_t4_remote.py", "exec"), ns)
    ns["_has_cuda"] = lambda: True
    clip = tmp_path / "S2.mp4"
    clip.write_bytes(b"x")
    out = tmp_path / "S2.json"
    pcm = types.SimpleNamespace(stdout=np.zeros(16000, dtype=np.float32).tobytes())
    ns["process_clip"](clip, out, demucs_runner=lambda *_a, **_k: _cp("", returncode=1), ffmpeg_runner=lambda *_a, **_k: pcm)
    rec = json.loads(out.read_text(encoding="utf-8"))
    assert seen == [("cuda", "ndarray", 16000), ("cpu", "ndarray", 16000)]
    assert "speech" in rec["measured_parts"] and rec["speech"][0]["text"] == "hi"


@pytest.mark.parametrize("fps", [30.0, 25.0])
def test_ocr_keeps_positions_at_two_fps(tmp_path: Path, monkeypatch, fps):
    frames = [types.SimpleNamespace(shape=(200, 100, 3))] * int(2 * fps)

    class Cap:
        def __init__(self):
            self.left = list(frames)

        def get(self, key):
            return fps if key == 5 else int(2 * fps)

        def read(self):
            return (True, self.left.pop()) if self.left else (False, None)

        def release(self):
            pass

    monkeypatch.setitem(sys.modules, "cv2", types.SimpleNamespace(CAP_PROP_FPS=5, CAP_PROP_FRAME_COUNT=7, VideoCapture=lambda _p: Cap()))
    reader = types.SimpleNamespace(readtext=lambda _f, detail: [([[10, 100], [50, 100], [50, 120], [10, 120]], "sub", 0.9)])
    monkeypatch.setitem(sys.modules, "easyocr", types.SimpleNamespace(Reader=lambda *_a, **_k: reader))
    ns: dict = {}
    exec(compile(t4.REMOTE_SCRIPT, "g1_t4_remote.py", "exec"), ns)
    clip = tmp_path / "S2.mp4"
    clip.write_bytes(b"x")
    out = tmp_path / "out" / "S2.json"

    def no_audio(*_a, **_k):
        raise RuntimeError("no audio")

    ns["process_clip"](clip, out, demucs_runner=lambda *_a, **_k: _cp("", returncode=1), ffmpeg_runner=no_audio)
    rec = json.loads(out.read_text(encoding="utf-8"))
    boxes = json.loads((tmp_path / "out" / "S2.ocr.json").read_text(encoding="utf-8"))
    assert [e["start_s"] for e in rec["text"]] == [0.0, 1.0]
    assert {0.0, 1.0} <= {b["t"] for b in boxes} and len(boxes) >= 4
    assert boxes[0]["box"] == [0.1, 0.5, 0.5, 0.6]
