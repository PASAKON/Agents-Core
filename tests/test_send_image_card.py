"""Regression tests for tools/send_image_card.py, ask_run stdlib image fallback, and winbox agy_permit."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import struct
import sys
import zlib

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import agy_permit, ask_run, send_image_card  # noqa: E402


def _make_png(w: int, h: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def _make_gif(w: int, h: int) -> bytes:
    return b"GIF89a" + struct.pack("<HH", w, h) + b"\x00\x00\x00;"


def _make_jpeg(w: int, h: int) -> bytes:
    # Minimal SOI + APP0 + SOF0 + EOI
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof0 = b"\xff\xc0" + struct.pack(">H", 11) + b"\x08" + struct.pack(">HH", h, w) + b"\x01\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof0 + b"\xff\xd9"


def _make_webp_vp8x(w: int, h: int) -> bytes:
    payload = b"\x00\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    body = b"WEBP" + b"VP8X" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _make_webp_vp8l(w: int, h: int) -> bytes:
    bits = ((w - 1) & 0x3FFF) | (((h - 1) & 0x3FFF) << 14)
    payload = b"\x2f" + struct.pack("<I", bits) + b"\x00"
    body = b"WEBP" + b"VP8L" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _make_webp_vp8(w: int, h: int) -> bytes:
    payload = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", w & 0x3FFF, h & 0x3FFF) + b"\x00\x00"
    body = b"WEBP" + b"VP8 " + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", len(body)) + body


def test_stdlib_image_dimensions_and_stage_media_without_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    samples = [
        ("sample.png", _make_png(640, 360), "png", (640, 360)),
        ("sample.gif", _make_gif(320, 200), "gif", (320, 200)),
        ("sample.jpg", _make_jpeg(800, 600), "jpeg", (800, 600)),
        ("vp8x.webp", _make_webp_vp8x(1024, 512), "webp", (1024, 512)),
        ("vp8l.webp", _make_webp_vp8l(500, 250), "webp", (500, 250)),
        ("vp8.webp", _make_webp_vp8(777, 333), "webp", (777, 333)),
    ]
    paths: list[str] = []
    for fname, raw, fmt, expected in samples:
        p = tmp_path / fname
        p.write_bytes(raw)
        assert ask_run._image_dimensions(p, fmt) == expected
        paths.append(str(p))

    work = tmp_path / "stage"
    work.mkdir()
    staged = ask_run.stage_media(paths, work, lossless_image=False)
    assert len(staged) == len(samples)
    assert all("stdlib check (no ffmpeg)" in s.note for s in staged)

    oversized = tmp_path / "big.png"
    oversized.write_bytes(_make_png(ask_run.IMAGE_EDGE + 1, 100))
    with pytest.raises(ask_run.Refused, match="ffmpeg_missing"):
        ask_run.stage_media([str(oversized)], work, lossless_image=False)


def test_send_image_card_dry_run_single_and_multi(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    p1 = tmp_path / "masked_equity_20261231.png"
    p2 = tmp_path / "masked_dd_20261231.jpg"
    p1.write_bytes(_make_png(400, 300))
    p2.write_bytes(_make_jpeg(400, 300))

    rc1 = send_image_card.main([
        "--image", str(p1),
        "--title", "EA Status 20261231",
        "--why", "Masked summary chart",
        "--caption", "Equity curve",
        "--host", "winbox",
        "--role", "project_head",
        "--session", "project_head-7d219706",
        "--dry-run",
    ])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["options"] == [{"label": "รับทราบ"}, {"label": "ขอแก้ไข"}]
    assert out1["delivery"] == "quiet"
    assert len(out1["media"]) == 1
    assert out1["media"][0]["caption"] == "Equity curve"

    rc2 = send_image_card.main([
        "--image", str(p1),
        "--image", str(p2),
        "--title", "EA Charts",
        "--wake",
        "--host", "winbox",
        "--role", "project_head",
        "--session", "project_head-7d219706",
        "--dry-run",
    ])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["pick"] == "many"
    assert "options" not in out2 or out2["options"] == []
    assert out2["delivery"] == "wake"
    assert len(out2["media"]) == 2


def test_send_image_card_refuses_digits_secrets_symlinks_and_live_mt5_paths(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    good = tmp_path / "masked_equity.png"
    good.write_bytes(_make_png(200, 100))

    # Raw 7..12 digit account ID refused in title, why, caption, and filename.
    assert send_image_card.main(["--image", str(good), "--title", "Acct 12345678", "--dry-run"]) == 2
    assert send_image_card.main(["--image", str(good), "--title", "EA", "--why", "login 987654321", "--dry-run"]) == 2
    assert send_image_card.main(["--image", str(good), "--title", "EA", "--caption", "id 1234567", "--dry-run"]) == 2
    raw_name = tmp_path / "acct_12345678.png"
    raw_name.write_bytes(_make_png(200, 100))
    assert send_image_card.main(["--image", str(raw_name), "--title", "EA", "--dry-run"]) == 2

    # Secret shape refused.
    assert send_image_card.main(["--image", str(good), "--title", "Key sk-proj-1234567890abcdefghijklmnop", "--dry-run"]) == 2

    # Caption over CAPTION_MAX (60) refused.
    assert send_image_card.main(["--image", str(good), "--title", "EA", "--caption", "x" * 61, "--dry-run"]) == 2

    # Live MT5 / EA paths refused.
    for bad_path in (
        "C:/Users/passg/mt5-xm-micro/raw.png",
        "C:/Program Files/MetaTrader 5/raw.png",
        "C:/Users/passg/mt5-bt/raw.png",
        "/tmp/ea-live-capture/raw.png",
    ):
        assert send_image_card.main(["--image", bad_path, "--title", "EA", "--dry-run"]) == 2

    # Symlink refused.
    link = tmp_path / "link.png"
    os.symlink(good, link)
    assert send_image_card.main(["--image", str(link), "--title", "EA", "--dry-run"]) == 2


def test_winbox_agy_permit_allows_7d219706_masked_png_and_blocks_raw_and_python_c(monkeypatch) -> None:
    monkeypatch.setattr(agy_permit, "_is_nt", lambda: True)
    cwd = "C:/Users/passg/mooniex/org"

    # PH#7d219706 on winbox CAN invoke python tools/send_image_card.py and venv python.exe -m tools.send_image_card
    agy_permit.command(
        "python tools/send_image_card.py --image C:/Users/passg/ea-v846/reports/masked_equity.png --title 'EA Status'",
        cwd,
        role="project_head",
        session_id="7d219706",
        host="winbox",
    )
    agy_permit.command(
        "C:/Users/passg/mooniex/org/.venv/Scripts/python.exe -m tools.send_image_card --image C:/Users/passg/ea-v846/reports/masked_equity.png --title 'EA Status'",
        cwd,
        role="project_head",
        session_id="7d219706",
        host="winbox",
    )

    # mt5-xm-micro raw PNG MUST stay blocked even for 7d219706.
    with pytest.raises(agy_permit.No):
        agy_permit.command(
            "python tools/send_image_card.py --image C:/Users/passg/mt5-xm-micro/raw.png --title 'EA Status'",
            cwd,
            role="project_head",
            session_id="7d219706",
            host="winbox",
        )

    # python -c and scripts outside tools/ MUST stay blocked.
    with pytest.raises(agy_permit.No):
        agy_permit.command(
            "python -c 'print(1)'",
            cwd,
            role="project_head",
            session_id="7d219706",
            host="winbox",
        )
    with pytest.raises(agy_permit.No):
        agy_permit.command(
            "python C:/Users/passg/tmp/evil.py",
            cwd,
            role="project_head",
            session_id="7d219706",
            host="winbox",
        )

    # Non-7d219706 session reading ea-v846 MUST stay blocked.
    with pytest.raises(agy_permit.No):
        agy_permit.command(
            "python tools/send_image_card.py --image C:/Users/passg/ea-v846/reports/masked_equity.png --title 'EA Status'",
            cwd,
            role="project_head",
            session_id="19240a71",
            host="winbox",
        )

    # ask_run --out / --out-dir MUST check writable() so read-only repo dirs stay protected.
    with pytest.raises(agy_permit.No):
        agy_permit.command(
            "python tools/ask_run.py comment-images Q-20261230-2105-bbc0 --out-dir C:/Users/passg/mooniex/org/roles",
            cwd,
            role="cto",
            session_id="c93d9ff5",
            host="winbox",
        )
    agy_permit.command(
        "python tools/ask_run.py comment-images Q-20261230-2105-bbc0 --out-dir C:/Users/passg/mooniex/org/worktrees/wt1/imgs",
        cwd,
        role="cto",
        session_id="c93d9ff5",
        host="winbox",
    )
