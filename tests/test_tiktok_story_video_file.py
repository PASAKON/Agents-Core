"""Tests for `#94` TikTok Story `VIDEO_FILE_UPLOAD` lane, `review` card, and `--approved-card` gate."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from tools import tiktok_post, tiktok_story as ts


def _make_real_png(tmp_path: Path, name: str = "slide.png", *, size: str = "720x1280", color: str = "navy") -> str:
    out = tmp_path / name
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        out.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        return str(out)
    proc = subprocess.run(
        [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:d=0.1",
            "-frames:v", "1",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return str(out)


def test_render_story_images_to_mp4_single_and_multi(tmp_path: Path) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe unavailable")
    img1 = _make_real_png(tmp_path, "s1.png", size="720x1280", color="navy")
    img2 = _make_real_png(tmp_path, "s2.png", size="1080x1080", color="darkgreen")

    one_mp4 = ts.render_story_images_to_mp4([img1], tmp_path / "one.mp4", duration_per_image_s=5.0)
    assert one_mp4.is_file() and one_mp4.stat().st_size > 0
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(one_mp4)],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    info = json.loads(probe.stdout)
    streams = info["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    a = next(s for s in streams if s["codec_type"] == "audio")
    assert v["width"] == 1080 and v["height"] == 1920
    assert v["r_frame_rate"] == "30/1"
    assert a["codec_name"] == "aac"
    assert 4.7 <= float(info["format"]["duration"]) <= 5.3

    # Multi-image slide concat clamps duration_per_image_s to 3.0..15.0
    multi_mp4 = ts.render_story_images_to_mp4([img1, img2], tmp_path / "multi.mp4", duration_per_image_s=1.0)
    assert multi_mp4.is_file() and multi_mp4.stat().st_size > 0
    probe2 = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-of", "json", str(multi_mp4)],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    info2 = json.loads(probe2.stdout)
    assert 5.7 <= float(info2["format"]["duration"]) <= 6.3


def _stub_render(_images, out_mp4: Path, *, duration_per_image_s: float = 5.0) -> Path:
    p = Path(out_mp4)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
    return p


def test_image_video_file_default_cli_and_draft_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ts, "render_story_images_to_mp4", _stub_render)
    parser = ts.build_parser()
    parsed = parser.parse_args(["image", "--account", "black_liquidity", "--images", "a.png"])
    assert parsed.transport == "video_file"
    assert parsed.duration_s == 5.0

    img = _make_real_png(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    seen: list[dict] = []

    def fake_video(account, file_path, *, caption="", draft=False):
        seen.append({"account": account, "size": Path(file_path).stat().st_size, "caption": caption, "draft": draft})
        return "vpub-1", {"status": "PUBLISH_COMPLETE"}

    t0 = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    for i in range(3):
        out = ts.cmd_image(
            account="black_liquidity",
            images=[img],
            title=f"Story {i + 1}",
            go=True,
            transport="video_file",
            ledger_path=ledger,
            post_video_fn=fake_video,
            clock_fn=lambda: t0,
        )
        assert out["sent"] is True
        assert out["mode"] == "VIDEO_FILE_UPLOAD"
        assert out["used_today"] == i + 1
        assert seen[-1]["draft"] is True
        assert seen[-1]["size"] > 0

    rows = ts._collapse_entries(ts._read_ledger(ledger))
    assert len(rows) == 3
    assert all(r["post_mode"] == "VIDEO_FILE_UPLOAD" and r["status"] == "draft_sent" for r in rows)

    with pytest.raises(ts.Refused, match="daily cap reached"):
        ts.cmd_image(
            account="black_liquidity",
            images=[img],
            go=True,
            transport="video_file",
            ledger_path=ledger,
            post_video_fn=fake_video,
            clock_fn=lambda: t0,
        )


def test_image_auto_unverified_prefix_and_url_ownership_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ts, "render_story_images_to_mp4", _stub_render)
    img = _make_real_png(tmp_path)
    cfg = tmp_path / "story.yaml"
    cfg.write_text("verified_url_prefixes: []\n", encoding="utf-8")
    ledger = tmp_path / "ledger.jsonl"
    t0 = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    video_calls = []

    def fake_video(account, file_path, *, caption="", draft=False):
        video_calls.append((account, draft, Path(file_path).stat().st_size))
        return "vpub-fb", {"status": "SEND_TO_USER_INBOX"}

    # 1. Unverified prefix with post_photo_fn=None skips photo_pull straight to VIDEO_FILE_UPLOAD
    out1 = ts.cmd_image(
        account="mypasakon",
        images=[img],
        go=True,
        transport="auto",
        config_path=cfg,
        ledger_path=ledger,
        post_video_fn=fake_video,
        clock_fn=lambda: t0,
    )
    assert out1["mode"] == "VIDEO_FILE_UPLOAD"
    assert out1["sent"] is True
    assert len(video_calls) == 1 and video_calls[0][1] is True

    # 2. photo_pull raises TikTokUrlOwnershipError -> auto falls back to VIDEO_FILE_UPLOAD without double counting
    def photo_403(*_a, **_kw):
        raise tiktok_post.TikTokUrlOwnershipError("HTTP 403 url_ownership_unverified", status_code=403)

    out2 = ts.cmd_image(
        account="mypasakon",
        images=[img],
        go=True,
        transport="auto",
        config_path=cfg,
        ledger_path=ledger,
        post_photo_fn=photo_403,
        post_video_fn=fake_video,
        clock_fn=lambda: t0,
    )
    assert out2["mode"] == "VIDEO_FILE_UPLOAD"
    assert out2["fallback_from"] == "MEDIA_UPLOAD"
    assert out2["used_today"] == 2
    assert len(video_calls) == 2


def test_approved_card_gate_refuses_unanswered_redo_wrong_via_and_allows_choice_0(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ts, "render_story_images_to_mp4", _stub_render)
    img = _make_real_png(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    t0 = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    qid = "Q-20261230-1920-abcd"

    bad_records = [
        ("", None, "--approved-card"),
        (qid, {"status": "pending"}, "not answered"),
        (qid, {"status": "answered", "answer": {"via": "api", "choice": 0}}, "answer.via"),
        (qid, {"status": "answered", "answer": {"via": "operator_passkey_session", "choice": 0, "redo": True}}, "redo"),
        (qid, {"status": "answered", "answer": {"via": "operator_passkey_session", "choice": 1}}, "not approved"),
    ]
    for card_arg, rec, match in bad_records:
        with pytest.raises(ts.Refused, match=match):
            ts.cmd_image(
                account="black_liquidity",
                images=[img],
                go=True,
                transport="video_file",
                approved_card=card_arg,
                ledger_path=ledger,
                post_video_fn=lambda *_a, **_kw: pytest.fail("should not upload"),
                fetch_question_fn=lambda _q, _r=rec: _r,
                clock_fn=lambda: t0,
            )
    assert not ledger.exists()

    ok = ts.cmd_image(
        account="black_liquidity",
        images=[img],
        go=True,
        transport="video_file",
        approved_card=qid,
        ledger_path=ledger,
        post_video_fn=lambda *_a, **_kw: ("vpub-ok", {"status": "SEND_TO_USER_INBOX"}),
        fetch_question_fn=lambda _q: {
            "status": "answered",
            "answer": {"via": "operator_passkey_session", "choice": 0},
        },
        clock_fn=lambda: t0,
    )
    assert ok["sent"] is True
    assert ok["approved_card_id"] == qid


def test_cmd_review_raises_card_and_does_not_consume_daily_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ts, "render_story_images_to_mp4", _stub_render)
    img = _make_real_png(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    t0 = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    seen = []

    def fake_review(acc, imgs, entry_id, *, title="", description=""):
        seen.append((acc, imgs, entry_id, title, description))
        return {"id": "Q-20261230-1925-1234", "url": "https://terminal.mooniex.com/run#Q-20261230-1925-1234"}

    out = ts.cmd_review(
        account="black_liquidity",
        images=[img],
        title="Story Title",
        description="Story Desc",
        ledger_path=ledger,
        review_ask_fn=fake_review,
        clock_fn=lambda: t0,
    )
    assert out["review_card_id"] == "Q-20261230-1925-1234"
    assert out["url"] == "https://terminal.mooniex.com/run#Q-20261230-1925-1234"
    assert out["used_today"] == 0
    assert out["status"] == "review_requested"
    assert len(seen) == 1

    # Review requests do NOT count against today's 3/day cap
    assert ts._count_today(ts._read_ledger(ledger), "black_liquidity", "2026-12-30") == 0

    # When 3/3 sent cap IS full, cmd_review refuses so we don't bother the CEO
    for _ in range(3):
        ts.cmd_image(
            account="black_liquidity",
            images=[img],
            go=True,
            transport="video_file",
            ledger_path=ledger,
            post_video_fn=lambda *_a, **_kw: ("vpub", {"status": "SEND_TO_USER_INBOX"}),
            clock_fn=lambda: t0,
        )
    with pytest.raises(ts.Refused, match="daily cap reached"):
        ts.cmd_review(
            account="black_liquidity",
            images=[img],
            ledger_path=ledger,
            review_ask_fn=fake_review,
            clock_fn=lambda: t0,
        )


def test_default_review_card_passes_ask_run_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify `_default_review_card` invokes ask_run with single `--media` for both 1 and 2+ images."""
    import subprocess as sp

    img1 = _make_real_png(tmp_path, "r1.png")
    img2 = _make_real_png(tmp_path, "r2.png", color="darkgreen")
    captured: list[list[str]] = []
    render_calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        captured.append(cmd)
        return sp.CompletedProcess(cmd, 0, stdout='{"id": "Q-20261230-1930-beef"}\n', stderr="")

    def fake_render(images, out_mp4: Path, *, duration_per_image_s: float = 5.0) -> Path:
        render_calls.append(list(images))
        return _stub_render(images, out_mp4, duration_per_image_s=duration_per_image_s)

    monkeypatch.setattr(ts.subprocess, "run", fake_run)
    monkeypatch.setattr(ts, "render_story_images_to_mp4", fake_render)
    monkeypatch.setenv("CXO_ROLE", "cmo")
    monkeypatch.setenv("CXO_SESSION_ID", "12345678")

    from tools import ask_run

    # Single image -> passes image directly as one --media item.
    res1 = ts._default_review_card("black_liquidity", [img1], "story-20261230-abc123", title="T1", description="D1")
    assert res1["id"] == "Q-20261230-1930-beef"
    assert render_calls == []
    cmd1 = captured[-1]
    assert cmd1.count("--media") == 1
    assert cmd1[cmd1.index("--media") + 1] == img1
    fields1 = json.loads(cmd1[cmd1.index("--fields") + 1])
    assert set(fields1.keys()) == {"title", "duration", "checks"}
    assert "--recommended" in cmd1 and cmd1[cmd1.index("--recommended") + 1] == "1"
    args1 = ask_run._parser().parse_args(cmd1[2:])
    body1 = ask_run.prepare_question(args1, env={"CXO_ROLE": "cmo", "CXO_SESSION_ID": "12345678"})
    assert body1["template"] == "review"
    assert len(body1["media"]) == 1

    # 2 images -> renders concatenated MP4 preview and passes ONE --media item (no argparse/picker conflict).
    res2 = ts._default_review_card("black_liquidity", [img1, img2], "story-20261230-def456", title="T2", description="D2")
    assert res2["id"] == "Q-20261230-1930-beef"
    assert render_calls == [[img1, img2]]
    cmd2 = captured[-1]
    assert cmd2.count("--media") == 1
    assert cmd2[cmd2.index("--media") + 1].endswith("story-20261230-def456.mp4")
    args2 = ask_run._parser().parse_args(cmd2[2:])
    body2 = ask_run.prepare_question(args2, env={"CXO_ROLE": "cmo", "CXO_SESSION_ID": "12345678"})
    assert body2["template"] == "review"
    assert len(body2["media"]) == 1
    assert len(body2["options"]) == 2
