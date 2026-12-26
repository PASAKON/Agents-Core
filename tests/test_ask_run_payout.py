"""Tests for Dedicated Payout RunCard (`ask_run.py payout` & `ask_run.py slip`)
and slip URL surfacing in `agy_card_run.py` / `scripts/hook-inbox.py`."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import struct
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from lib import mailbox
from tools import agy_card_run, ask_run

REPO = Path(__file__).resolve().parent.parent
_HOOK_SPEC = importlib.util.spec_from_file_location("hook_inbox_payout", REPO / "scripts" / "hook-inbox.py")
hook_inbox = importlib.util.module_from_spec(_HOOK_SPEC)
_HOOK_SPEC.loader.exec_module(hook_inbox)


def _make_png(width: int = 3000, height: int = 3000) -> bytes:
    """Create a valid minimal 1-bit grayscale PNG (even >2048px so normal ask --media would JPEG-shrink it)."""
    sig = b"\x89PNG\r\n\x1a\n"

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    # Use a tiny valid 4x4 image when testing large dimensions is unnecessary, or exact scanlines for small ones
    row = b"\x00" + (b"\xff" * width)
    idat = zlib.compress(row * height, level=1)
    return sig + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = ask_run.main(argv)
    return rc, out.getvalue(), err.getvalue()


def test_payout_dry_run_allows_thb_amounts_and_builds_structured_payout_payload(monkeypatch):
    monkeypatch.setenv("CXO_ROLE", "project_head")
    monkeypatch.setenv("CXO_SESSION_ID", "164a50c1")
    monkeypatch.setenv("ORG_HOST", "mac")

    rc, out, err = _run_cli([
        "payout",
        "--dry-run",
        "--project", "SomPong",
        "--lane", "coo",
        "--session", "project_head-164a50c1",
        "--payee", "I'NA RD' · MT5 420794379",
        "--amount-thb", "15.00",
        "--bank", "SCB ไทยพาณิชย์",
        "--account-name", "ศิริวรรณ ราวเด็ง",
        "--account-no", "1932481417",
        "--no-qr", "ลูกค้าส่งแต่เลขบัญชี",
        "--ref", "รีเบตย้อนหลัง 0.45 USD · อนุมัติแล้ว RUN-20261207-0903-bc0f",
    ])
    assert rc == 0, err
    body = json.loads(out)
    assert body["payout"] == {
        "payee": "I'NA RD' · MT5 420794379",
        "amount_thb": "15.00",
        "qr_mode": False,
        "bank": "SCB ไทยพาณิชย์",
        "account_name": "ศิริวรรณ ราวเด็ง",
        "account_no": "1932481417",
        "ref": "รีเบตย้อนหลัง 0.45 USD · อนุมัติแล้ว RUN-20261207-0903-bc0f",
    }
    assert body["options"] == [
        {"label": "โอนแล้ว", "recommended": True},
        {"label": "ยังไม่โอนตอนนี้"},
    ]
    assert "15.00 บาท" in body["question"]
    assert body["requester"]["session"] == "project_head-164a50c1"
    assert body["requester"]["project"] == "SomPong"
    assert body["requester"]["lane"] == "coo"


def test_payout_uploads_high_res_qr_png_losslessly_without_jpeg_transcode(tmp_path, monkeypatch):
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "164a50c1")
    monkeypatch.setenv("ORG_HOST", "mac")

    # 2400x2400 PNG (> IMAGE_EDGE 2048px): standard `ask --media` shrinks >2048px PNGs to lossy JPEG,
    # whereas `payout --qr` MUST keep raw PNG bytes 100% lossless!
    png_bytes = _make_png(2400, 2400)
    png_sha = hashlib.sha256(png_bytes).hexdigest()
    qr_file = tmp_path / "pxus_qr_clean.png"
    qr_file.write_bytes(png_bytes)

    uploaded: list[dict] = []
    submitted: list[dict] = []

    def fake_upload_staged(path: Path, size: int, sha256: str, name: str, session: str) -> str:
        uploaded.append({
            "bytes": path.read_bytes(),
            "size": size,
            "sha256": sha256,
            "name": name,
            "session": session,
        })
        return "M-" + "a" * 24

    def fake_submit_question(payload: dict) -> dict:
        submitted.append(payload)
        return {
            "id": "Q-20261214-0815-abcd",
            "url": "https://terminal.mooniex.com/run#Q-20261214-0815-abcd",
            "status": "pending",
            "expires_at": "2026-12-15T01:15:00Z",
        }

    monkeypatch.setattr(ask_run, "upload_staged", fake_upload_staged)
    monkeypatch.setattr(ask_run, "submit_question", fake_submit_question)

    rc, out, err = _run_cli([
        "payout",
        "--project", "SomPong",
        "--lane", "coo",
        "--session", "project_head-164a50c1",
        "--payee", "PxÚś · MT5 322033891",
        "--amount-thb", "37.64",
        "--bank", "พร้อมเพย์ K+ กสิกรไทย",
        "--account-name", "นาย กรพิพัฒน์ กิ่งก้าน",
        "--account-no", "xxx-x-x9975-x",
        "--ref", "รีเบตย้อนหลัง 1.13 USD · อนุมัติแล้ว RUN-20261207-0903-bc0f",
        "--qr", str(qr_file),
    ])
    assert rc == 0, err
    assert "Q-20261214-0815-abcd" in out
    assert len(uploaded) == 1
    assert uploaded[0]["sha256"] == png_sha
    assert uploaded[0]["bytes"] == png_bytes
    assert uploaded[0]["session"] == "project_head-164a50c1"
    assert len(submitted) == 1
    assert submitted[0]["payout"]["qr_mode"] is True
    assert submitted[0]["media"] == [{"id": "M-" + "a" * 24}]


def test_payout_in_usd_shows_dollars_and_no_baht(monkeypatch):
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "164a50c1")
    monkeypatch.setenv("ORG_HOST", "contabo")
    base = ["payout", "--dry-run", "--payee", "Synth", "--account-no", "990011223",
            "--bank", "Exness internal transfer", "--account-name", "synth@example.com"]

    rc, out, err = _run_cli([*base, "--amount-usd", "3.94"])
    assert rc == 0, err
    body = json.loads(out)
    assert body["payout"]["amount_usd"] == "3.94" and "amount_thb" not in body["payout"]
    assert "3.94 USD" in body["question"] and "บาท" not in out

    rc, _out, err = _run_cli([*base, "--amount-usd", "3.9"])
    assert rc == ask_run.EXIT_REFUSED and "--amount-usd" in err
    for both_or_none in (["--amount-usd", "3.94", "--amount-thb", "134.00"], []):
        with pytest.raises(SystemExit):
            _run_cli([*base, *both_or_none])


@pytest.mark.parametrize("bad_amount", ["0.00", "-5.00", "37.6", "37", "abc", ""])
def test_payout_rejects_invalid_amount_thb(monkeypatch, bad_amount):
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "164a50c1")
    monkeypatch.setenv("ORG_HOST", "mac")

    rc, _out, err = _run_cli([
        "payout",
        "--dry-run",
        "--payee", "PxÚś",
        "--amount-thb", bad_amount,
    ])
    assert rc == ask_run.EXIT_REFUSED
    assert "invalid_payout" in err


def test_payout_enforces_c_level_gate_command_shape_and_secret_shape(monkeypatch):
    # 1. Worker role refused
    monkeypatch.delenv("CXO_ROLE", raising=False)
    monkeypatch.delenv("CXO_SESSION_ID", raising=False)
    monkeypatch.setenv("WORKER_TASK_ID", "task-12345678")
    monkeypatch.setenv("WORKER_ROLE", "dev")
    monkeypatch.setenv("ORG_HOST", "contabo")

    rc, _out, err = _run_cli([
        "payout", "--dry-run", "--payee", "PxÚś", "--amount-thb", "37.64",
        "--no-qr", "test", "--account-no", "990011223",
    ])
    assert rc == ask_run.EXIT_REFUSED
    assert "question_needs_c_level" in err or "worker" in err.lower()

    # 2. Command-shaped payee refused
    monkeypatch.delenv("WORKER_TASK_ID", raising=False)
    monkeypatch.delenv("WORKER_ROLE", raising=False)
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "164a50c1")

    rc2, _out2, err2 = _run_cli([
        "payout", "--dry-run", "--payee", "rm -rf /tmp/x", "--amount-thb", "37.64",
        "--no-qr", "test", "--account-no", "990011223",
    ])
    assert rc2 == ask_run.EXIT_REFUSED
    assert "command_shaped" in err2

    # 3. Secret-shaped ref refused
    fake_tok = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    rc3, _out3, err3 = _run_cli([
        "payout", "--dry-run", "--payee", "PxÚś", "--amount-thb", "37.64", "--ref", fake_tok,
        "--no-qr", "test", "--account-no", "990011223",
    ])
    assert rc3 == ask_run.EXIT_REFUSED
    assert "secret_shaped_value" in err3


def test_slip_cli_downloads_image_and_print_question_result_shows_slip(tmp_path, monkeypatch):
    png_bytes = _make_png(32, 32)
    dest = tmp_path / "slips" / "pxus_slip.png"

    class FakeHeaders:
        def get(self, key, default=None):
            return "image/png" if key.lower() == "content-type" else default

    class FakeResp:
        headers = FakeHeaders()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, _n=-1):
            return png_bytes

    called = {}

    def fake_request(method, path, **kwargs):
        called["method"] = method
        called["path"] = path
        return FakeResp()

    monkeypatch.setattr(ask_run, "_request", fake_request)

    rc, out, err = _run_cli([
        "slip", "https://terminal.mooniex.com/run#Q-20261214-0815-abcd", "--out", str(dest), "--json",
    ])
    assert rc == 0, err
    assert called == {"method": "GET", "path": "/api/run/questions/Q-20261214-0815-abcd/slip"}
    info = json.loads(out)
    assert info["id"] == "Q-20261214-0815-abcd"
    assert info["bytes"] == len(png_bytes)
    assert dest.read_bytes() == png_bytes

    # Also verify print_question_result and record_to_letter include slip URL
    rec = {
        "id": "Q-20261214-0815-abcd",
        "status": "answered",
        "question": "โอนเงิน 37.64 บาท ให้ PxÚś",
        "payout": {"payee": "PxÚś", "amount_thb": "37.64", "qr_mode": True},
        "answer": {
            "choice": 0,
            "label": "โอนแล้ว",
            "text": "โอนจาก K+ เรียบร้อย",
            "answered_by": "ceo",
            "answered_at": "2026-12-14T01:20:00Z",
            "via": ask_run.ANSWER_VIA,
            "slip": {
                "url": "/api/run/questions/Q-20261214-0815-abcd/slip",
                "display_name": "IMG_9912.PNG",
                "bytes": len(png_bytes),
            },
        },
        "sha256": "f" * 64,
    }
    buf = io.StringIO()
    with redirect_stdout(buf):
        ask_run.print_question_result(rec)
    rendered = buf.getvalue()
    assert "slip: /api/run/questions/Q-20261214-0815-abcd/slip (IMG_9912.PNG" in rendered

    inbox_root = tmp_path / "inbox"
    letter_path = agy_card_run.record_to_letter("Q-20261214-0815-abcd", rec, "project_head-164a50c1", inbox_root=inbox_root)
    assert letter_path is not None
    letter_data = json.loads(letter_path.read_text(encoding="utf-8"))
    assert "[slip: /api/run/questions/Q-20261214-0815-abcd/slip]" in letter_data["body"]
    assert letter_data["payout"]["amount_thb"] == "37.64"

    # Verify hook-inbox surfaces transfer slip URL when body was hidden in envelope mode
    notes = hook_inbox._ceo_notes(letter_data)
    assert ("transfer slip", "Q-20261214-0815-abcd", "/api/run/questions/Q-20261214-0815-abcd/slip") in notes


def test_payout_baht_needs_a_qr_and_every_card_needs_something_to_copy(monkeypatch):
    monkeypatch.setenv("CXO_ROLE", "coo")
    monkeypatch.setenv("CXO_SESSION_ID", "164a50c1")
    monkeypatch.setenv("ORG_HOST", "contabo")
    base = ["payout", "--dry-run", "--payee", "Synth"]

    rc, _out, err = _run_cli([*base, "--amount-thb", "37.64", "--account-no", "990011223"])
    assert rc == ask_run.EXIT_REFUSED and "payout_needs_qr" in err
    rc, _out, err = _run_cli([*base, "--amount-thb", "37.64", "--no-qr", "no app"])
    assert rc == ask_run.EXIT_REFUSED and "payout_needs_account" in err
    rc, out, err = _run_cli([*base, "--amount-thb", "37.64", "--no-qr", "no app", "--account-no", "990011223"])
    assert rc == 0, err
    assert "ไม่มี QR: no app" in json.loads(out)["why"]

    rc, _out, err = _run_cli([*base, "--amount-usd", "3.94"])
    assert rc == ask_run.EXIT_REFUSED and "payout_needs_account" in err
    rc, _out, err = _run_cli([*base, "--amount-usd", "3.94", "--account-name", "synth@example.com"])
    assert rc == 0, err


def test_the_payout_template_points_to_the_payout_command():
    with pytest.raises(ask_run.Refused, match="payout_needs_question"):
        ask_run.validate_card_template("payout", {"amount": "1", "unit": "THB", "recipient": "A", "account": "1"})
