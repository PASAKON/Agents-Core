"""Tests for `#162 v2` QG-... multi-card upgrade (`GROUP_MAX=20` + per-item media/template/fields/delivery)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import ask_run


def _make_png(path: Path) -> Path:
    from PIL import Image

    img = Image.new("RGB", (64, 64), (20, 40, 60))
    img.save(path, format="PNG")
    return path


def _item(q: str, img: Path | None = None) -> dict:
    out: dict = {
        "question": q,
        "why": "Daily 08:35 TH voice audit (#162 v2)",
        "options": ["ผ่านดี", "ต้องปรับ"],
        "recommended": 1,
        "template": "review",
        "fields": {"title": "Audit item", "duration": "1 item", "checks": ["ok"]},
        "delivery": "quiet",
    }
    if img is not None:
        out["media"] = [{"path": str(img), "caption": "@black_liquidity (message)"}]
    return out


def test_group_max_is_20_and_21_is_refused(tmp_path: Path) -> None:
    assert ask_run.GROUP_MAX == 20
    args = ask_run._parser().parse_args(
        ["ask", "--batch", "-", "--quiet", "--session", "cto-t", "--role", "cto", "--host", "contabo"]
    )
    ok_payload = ask_run.prepare_question_group([_item(f"Q {i}?") for i in range(20)], args)
    assert len(ok_payload["questions"]) == 20
    assert ok_payload["delivery"] == "quiet"
    assert ok_payload["questions"][0]["template"] == "review"
    assert ok_payload["questions"][0]["delivery"] == "quiet"

    with pytest.raises(ask_run.Refused, match="1 to 20"):
        ask_run.prepare_question_group([_item(f"Q {i}?") for i in range(21)], args)


def test_group_item_rejects_multiple_media_and_uploads_single_media(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p1 = _make_png(tmp_path / "m1.png")
    p2 = _make_png(tmp_path / "m2.png")
    args = ask_run._parser().parse_args(
        ["ask", "--batch", "-", "--quiet", "--session", "cto-t", "--role", "cto", "--host", "contabo"]
    )
    bad = _item("Two images?")
    bad["media"] = [{"path": str(p1)}, {"path": str(p2)}]
    with pytest.raises(ask_run.Refused, match="at most 1 media"):
        ask_run.prepare_question_group([bad], args)

    # Dry-run stages 1 media item per question and puts PENDING_MEDIA_ID placeholder with no network call.
    body_dry, resp_dry, lines_dry = ask_run.prepare_and_upload_question_group(
        [_item("Item 1?", p1), _item("Item 2?", p2)],
        args,
        dry_run=True,
    )
    assert resp_dry is None
    assert len(lines_dry) == 2
    assert body_dry["questions"][0]["media"][0]["id"] == ask_run.PENDING_MEDIA_ID
    assert body_dry["questions"][1]["media"][0]["id"] == ask_run.PENDING_MEDIA_ID

    # Live path uploads each item's media once and submits ONE POST /api/run/question-groups.
    uploaded: list[str] = []
    submitted: list[dict] = []

    def fake_upload(path, size, sha256, name, session):
        uploaded.append(name)
        return f"m_{len(uploaded):02d}abcdef123456"

    def fake_submit(payload):
        submitted.append(payload)
        return {
            "group_id": "QG-20261230-0835-aaaa",
            "url": "https://terminal.mooniex.com/run#QG-20261230-0835-aaaa",
            "questions": [
                {"id": "Q-20261230-0835-0001", "url": "https://terminal.mooniex.com/run#Q-20261230-0835-0001"},
                {"id": "Q-20261230-0835-0002", "url": "https://terminal.mooniex.com/run#Q-20261230-0835-0002"},
            ],
        }

    monkeypatch.setattr(ask_run, "upload_staged", fake_upload)
    monkeypatch.setattr(ask_run, "submit_question_group", fake_submit)
    monkeypatch.setattr(ask_run, "_MEDIA_ID_RE", ask_run.re.compile(r"^m_[0-9a-z_]+$"))
    body_live, resp_live, _lines = ask_run.prepare_and_upload_question_group(
        [_item("Item 1?", p1), _item("Item 2?", p2)],
        args,
        dry_run=False,
    )
    assert len(uploaded) == 2
    assert len(submitted) == 1
    assert resp_live is not None and resp_live["group_id"] == "QG-20261230-0835-aaaa"
    assert body_live["questions"][0]["media"][0]["id"] == "m_01abcdef123456"
    assert body_live["questions"][1]["media"][0]["id"] == "m_02abcdef123456"
    assert json.loads(json.dumps(submitted[0]))["delivery"] == "quiet"
