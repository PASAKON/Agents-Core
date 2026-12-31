"""Regression tests for tools/mooniex_poster.py and tools/g2_local_worker.py HEVC fix."""
from __future__ import annotations

import io
import json
from pathlib import Path
import re
import sys
import types

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import g2_local_worker as glw  # noqa: E402
from tools import mooniex_poster as mp  # noqa: E402


def test_build_tiktok_caption_no_double_hashtags():
    desc_inline_end = "สรุปข่าวสำคัญวันนี้ #blackliquidity #forex #gold #trading\nรายละเอียดเพิ่มเติม"
    cap = mp._build_tiktok_caption(desc_inline_end)
    assert cap == "สรุปข่าวสำคัญวันนี้ #blackliquidity #forex #gold #trading"
    assert len(re.findall(r"#[A-Za-z0-9_\u0E00-\u0E7F]+", cap)) == 4

    desc_separate = "สรุปข่าวสำคัญวันนี้\nรายละเอียด\n#blackliquidity #forex"
    assert mp._build_tiktok_caption(desc_separate) == "สรุปข่าวสำคัญวันนี้ #blackliquidity #forex"

    desc_only_tags = "#blackliquidity #forex\nบรรทัดสอง"
    assert mp._build_tiktok_caption(desc_only_tags) == "#blackliquidity #forex"

    assert mp._build_tiktok_caption(desc_inline_end, "override #blackliquidity") == "override #blackliquidity"


def test_api_call_uses_360s_timeout_on_contabo(monkeypatch):
    seen: list[float] = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            pass

        def read(self):
            return json.dumps({"ok": True}).encode("utf-8")

    monkeypatch.setattr(mp, "_is_on_contabo", lambda: True)

    def fake_urlopen(_req, timeout=0):
        seen.append(timeout)
        return _FakeResp()

    monkeypatch.setattr(mp.urllib.request, "urlopen", fake_urlopen)
    assert mp._api_call("POST", "enqueue", {"ep": "EP1"}) == {"ok": True}
    assert seen == [360]


def test_g2_local_worker_run_cuts_uses_single_thread_ffmpeg(monkeypatch, tmp_path: Path):
    seen_cmd: list[str] = []

    class _FakeCap:
        def release(self):
            pass

    monkeypatch.setattr(glw, "open_clip", lambda _p: (_FakeCap(), 30.0, 2))

    # Stub heavy ML imports so the test runs offline in milliseconds.
    fake_np = types.ModuleType("numpy")
    fake_np.uint8 = "uint8"
    fake_np.frombuffer = lambda _b, _dt: types.SimpleNamespace(
        reshape=lambda _s: types.SimpleNamespace(copy=lambda: b"")
    )
    fake_torch = types.ModuleType("torch")
    fake_torch.set_num_threads = lambda _n: None
    fake_torch.from_numpy = lambda x: x
    fake_torch.inference_mode = lambda: io.StringIO()  # supports context manager

    class _FakeTN:
        def cpu(self):
            return self

        def eval(self):
            return self

        def predict_frames(self, _frames, quiet=True):
            return [0.0, 0.0], None

        def predictions_to_scenes(self, _pred):
            return [[0, 1], [1, 2]]

    fake_tn_mod = types.ModuleType("transnetv2_pytorch")
    fake_tn_mod.TransNetV2 = _FakeTN

    monkeypatch.setitem(sys.modules, "numpy", fake_np)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "transnetv2_pytorch", fake_tn_mod)

    def fake_run(cmd, **_kw):
        seen_cmd.extend(cmd)
        return types.SimpleNamespace(stdout=b"\x00" * (27 * 48 * 3 * 2))

    monkeypatch.setattr(glw.subprocess, "run", fake_run)
    out = tmp_path / "cuts.json"
    glw.run_cuts(tmp_path / "hevc.mp4", out, threads=3)
    assert out.is_file()
    i_th = seen_cmd.index("-threads")
    assert seen_cmd[i_th + 1] == "1"
    i_ft = seen_cmd.index("-filter_threads")
    assert seen_cmd[i_ft + 1] == "1"


def test_validate_caption_blocks_internal_tags():
    import pytest

    mp._validate_caption_no_internal_leaks("อย่าให้ใครกินเงียบ #blackliquidity #forex #gold #trading")
    for bad in (
        "เปิดโปงโบรกสายมืด (Arm A + BL Grid Cover) #blackliquidity",
        "EP85 (Draft v2) #blackliquidity",
        "[INTERNAL] สรุปข่าวทอง #blackliquidity",
    ):
        with pytest.raises(ValueError, match="E_CAPTION_INTERNAL_LEAK"):
            mp._validate_caption_no_internal_leaks(bad)


def test_submit_refuses_internal_note_in_title_before_copying_files(monkeypatch, tmp_path: Path):
    """BL EP88V2 / HNY2027V2: '(V2 ...)' sat in the title, which Stage 3, YouTube and Facebook publish."""
    import argparse
    import pytest

    video, cover = tmp_path / "v.mp4", tmp_path / "c.jpg"
    video.write_bytes(b"v")
    cover.write_bytes(b"c")

    def _no_side_effect(*a, **k):
        raise AssertionError("files were copied before the title check")

    monkeypatch.setattr(mp.subprocess, "run", _no_side_effect)
    monkeypatch.setattr(mp, "_stream_file_to_contabo", _no_side_effect)

    def submit(title: str):
        return mp.cmd_submit(argparse.Namespace(
            account="black_liquidity", ep="EP88V2", video=str(video), cover=str(cover), title=title,
            description="สถิติทอง 12 ปี #blackliquidity #forex #gold #trading", description_file=None,
            tiktok_caption=None, date="1 JAN 2027",
        ))

    for bad in ("ตรุษจีนทองขึ้นทุกปี? (V2 แก้ Hook 4 จังหวะ)", "สวัสดีปีใหม่ 2027 (V2 ลิปซิงค์ 1.9)"):
        with pytest.raises(ValueError, match="Refused title.*E_CAPTION_INTERNAL_LEAK"):
            submit(bad)
    with pytest.raises(AssertionError, match="files were copied"):
        submit("ตรุษจีนทองขึ้นทุกปี? เปิดสถิติ 12 ปี")


def test_shrink_encode_is_light_on_contabo_and_full_speed_elsewhere(monkeypatch, tmp_path: Path):
    from tools import mooniex_poster as mp

    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    monkeypatch.setattr(mp, "_is_on_contabo", lambda: True)
    light = mp._shrink_command(src, out)
    assert light[:4] == ["nice", "-n", "15", "ffmpeg"]
    assert light[light.index("-threads") + 1] == "1"
    assert light.index("-threads") > light.index("-i") and light[-1] == str(out)

    monkeypatch.setattr(mp, "_is_on_contabo", lambda: False)
    full = mp._shrink_command(src, out)
    assert full[0] == "ffmpeg" and "-threads" not in full and "nice" not in full
