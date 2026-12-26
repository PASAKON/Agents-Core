"""Offline unit tests for RunCard comment image auto-download across ask_run, agy_card_run, card_answer_fallback, and hook-inbox."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
from contextlib import redirect_stdout

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import mailbox  # noqa: E402
from tools import agy_card_run, ask_run, card_answer_fallback as fallback  # noqa: E402

_HOOK_SPEC = importlib.util.spec_from_file_location("hook_inbox_comment_imgs", ROOT / "scripts" / "hook-inbox.py")
hook_inbox = importlib.util.module_from_spec(_HOOK_SPEC)
_HOOK_SPEC.loader.exec_module(hook_inbox)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x01" * 48
JPG_BYTES = b"\xff\xd8\xff\xe0" + b"\x02" * 52
WEBP_BYTES = b"RIFF\x24\x00\x00\x00WEBP" + b"\x03" * 44
GIF_BYTES = b"GIF89a" + b"\x04" * 42

QID = "Q-20261218-0136-4981"
RID = "RUN-20261218-0140-abcd"
CONV_UUID = "aced3034-2643-403e-ac26-42f1884593d6"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class _FakeHTTPResponse:
    def __init__(self, body: bytes, content_type: str = "image/png"):
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Type": content_type}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _sample_items(card_id: str, payloads: list[tuple[bytes, str, str]]) -> list[dict]:
    prefix = "/api/run/questions" if card_id.startswith("Q-") else "/api/run/asks"
    out = []
    for idx, (raw, mime, name) in enumerate(payloads):
        out.append({
            "index": idx,
            "id": f"M-{idx:024x}",
            "mime": mime,
            "bytes": len(raw),
            "sha256": _sha(raw),
            "display_name": name,
            "url": f"{prefix}/{card_id}/comment-images/{idx}",
            "gone": False,
        })
    return out


def test_download_card_comment_images_modes_formats_cache_and_security_guards(tmp_path, monkeypatch):
    att_dir = tmp_path / "card-attachments"
    monkeypatch.setattr(ask_run, "CARD_ATTACHMENTS_DIR", att_dir)

    payloads = [
        (PNG_BYTES, "image/png", "shot1.png"),
        (JPG_BYTES, "image/jpeg", "shot2.jpg"),
        (WEBP_BYTES, "image/webp", "shot3.webp"),
        (GIF_BYTES, "image/gif", "shot4.gif"),
        (PNG_BYTES + b"5", "image/png", "shot5.png"),
    ]
    items = _sample_items(QID, payloads)
    fetched_paths: list[str] = []

    def fake_request(method: str, api_path: str, **kw):
        assert method == "GET"
        fetched_paths.append(api_path)
        idx = int(api_path.rsplit("/", 1)[1])
        raw, mime, _ = payloads[idx]
        return _FakeHTTPResponse(raw, mime)

    monkeypatch.setattr(ask_run, "_request", fake_request)

    downloaded = ask_run.download_card_comment_images(QID, items)
    assert len(downloaded) == 5
    assert len(fetched_paths) == 5

    expected_exts = ["png", "jpg", "webp", "gif", "png"]
    for i, info in enumerate(downloaded):
        p = Path(info["path"])
        assert p.name == f"img_{i + 1}.{expected_exts[i]}"
        assert p.parent == (att_dir / QID).resolve()
        assert p.read_bytes() == payloads[i][0]
        assert stat.S_IMODE(p.stat().st_mode) == 0o600

    # Second call reuses matching sha256 files on disk with 0 extra HTTP requests
    fetched_paths.clear()
    cached = ask_run.download_card_comment_images(QID, items)
    assert len(cached) == 5
    assert fetched_paths == []

    # Security guards: out-of-range index, symlink target, non-image bytes, sha256 mismatch
    with pytest.raises(ask_run.Refused, match="invalid_index"):
        ask_run.download_card_comment_image(QID, 5, tmp_path / "bad.png")

    real_target = tmp_path / "real.png"
    real_target.write_bytes(b"secret")
    sym = tmp_path / "sym.png"
    sym.symlink_to(real_target)
    with pytest.raises(ask_run.Refused, match="symlink"):
        ask_run.download_card_comment_image(QID, 0, sym)

    monkeypatch.setattr(ask_run, "_request", lambda *a, **kw: _FakeHTTPResponse(b"<svg></svg>", "image/svg+xml"))
    with pytest.raises(ask_run.HubError, match="not a recognized image"):
        ask_run.download_card_comment_image(QID, 0, tmp_path / "svg.png")

    monkeypatch.setattr(ask_run, "_request", lambda *a, **kw: _FakeHTTPResponse(PNG_BYTES, "image/png"))
    with pytest.raises(ask_run.HubError, match="sha256 mismatch"):
        ask_run.download_card_comment_image(QID, 0, tmp_path / "tampered.png", expected_sha256="0" * 64)


def test_ask_run_wait_and_comment_images_cli_on_question_and_command_cards(tmp_path, monkeypatch, capsys):
    att_dir = tmp_path / "card-attachments"
    monkeypatch.setattr(ask_run, "CARD_ATTACHMENTS_DIR", att_dir)

    q_items = _sample_items(QID, [(PNG_BYTES, "image/png", "ui.png"), (JPG_BYTES, "image/jpeg", "mobile.jpg")])
    r_items = _sample_items(RID, [(WEBP_BYTES, "image/webp", "terminal.webp")])

    q_record = {
        "id": QID,
        "status": "answered",
        "question": "ใช้เลย์เอาต์ไหน?",
        "comment_images": q_items,
        "answer": {
            "choice": 0,
            "label": "แบบ A",
            "text": "ดูรูปที่แนบ 2 รูปนี้ประกอบ",
            "answered_by": "ceo",
            "answered_at": "2026-12-18T01:38:00Z",
            "via": ask_run.ANSWER_VIA,
            "comment_images": q_items,
        },
        "sha256": "a" * 64,
    }
    r_record = {
        "id": RID,
        "status": "done",
        "exit_code": 0,
        "duration_ms": 420,
        "host": "contabo",
        "comment": "รันเสร็จแล้วเช็คกราฟตามรูปแนบ",
        "comment_images": r_items,
        "output_tail": "deploy ok\n",
    }

    def fake_call(method: str, path: str, **kw):
        assert method == "GET"
        if QID in path:
            return q_record
        if RID in path:
            return r_record
        raise AssertionError(f"unexpected _call path {path}")

    def fake_request(method: str, api_path: str, **kw):
        if QID in api_path:
            idx = int(api_path.rsplit("/", 1)[1])
            return _FakeHTTPResponse([PNG_BYTES, JPG_BYTES][idx], ["image/png", "image/jpeg"][idx])
        if RID in api_path:
            return _FakeHTTPResponse(WEBP_BYTES, "image/webp")
        raise AssertionError(f"unexpected _request path {api_path}")

    monkeypatch.setattr(ask_run, "_call", fake_call)
    monkeypatch.setattr(ask_run, "_request", fake_request)

    # 1. ask_run.py wait Q-...
    assert ask_run.main(["wait", QID]) == 0
    q_out = capsys.readouterr().out
    assert "ดูรูปที่แนบ 2 รูปนี้ประกอบ" in q_out
    assert f"Attached images (2): {(att_dir / QID / "img_1.png").resolve()} {(att_dir / QID / "img_2.jpg").resolve()} — use read_file to inspect" in q_out

    # 2. ask_run.py wait RUN-...
    assert ask_run.main(["wait", RID]) == 0
    r_out = capsys.readouterr().out
    assert "note: รันเสร็จแล้วเช็คกราฟตามรูปแนบ" in r_out
    assert f"Attached images (1): {(att_dir / RID / "img_1.webp").resolve()} — use read_file to inspect" in r_out

    # 3. ask_run.py comment-images <id> --json
    assert ask_run.main(["comment-images", RID, "--json"]) == 0
    ci_json = json.loads(capsys.readouterr().out)
    assert len(ci_json) == 1
    assert ci_json[0]["path"] == str((att_dir / RID / "img_1.webp").resolve())


def test_agy_watch_card_mail_wake_fallback_and_hook_inbox_auto_download_and_format(tmp_path, monkeypatch):
    att_dir = tmp_path / "card-attachments"
    inbox = tmp_path / "inbox"
    sdir = tmp_path / "agy-sessions"
    monkeypatch.setattr(ask_run, "CARD_ATTACHMENTS_DIR", att_dir)
    monkeypatch.setattr(mailbox, "INBOX_ROOT", inbox)

    box = "project_head-af348bcd"
    agy_card_run.register_session(
        box=box,
        role="project_head",
        project="Console",
        lane="cto",
        conversation_id=CONV_UUID,
        sessions_dir=sdir,
        env={"ORG_HOST": "mac"},
    )

    q_items = _sample_items(QID, [(PNG_BYTES, "image/png", "ceo-note-1.png"), (GIF_BYTES, "image/gif", "ceo-note-2.gif")])
    monkeypatch.setattr(
        ask_run,
        "_request",
        lambda method, api_path, **kw: _FakeHTTPResponse(
            PNG_BYTES if api_path.endswith("/0") else GIF_BYTES,
            "image/png" if api_path.endswith("/0") else "image/gif",
        ),
    )

    # 1. Peer host watch_card -> wait_result -> record_to_letter -> wake_session
    def fake_wait_result(cid, **kw):
        rec = {
            "terminal": True,
            "id": cid,
            "status": "answered",
            "question": "แนบรูปในคอมเมนต์ได้ไหม?",
            "comment_images": [dict(x) for x in q_items],
            "answer": {
                "choice": 0,
                "label": "ทำเลย",
                "text": "สูงสุด 5 รูปต่อครั้งตามตัวอย่างนี้",
                "comment_images": [dict(x) for x in q_items],
            },
        }
        ask_run.ensure_record_comment_images(rec, best_effort=True)
        return rec

    monkeypatch.setattr(ask_run, "wait_result", fake_wait_result)
    prompts: list[str] = []
    monkeypatch.setattr(
        agy_card_run,
        "_call_agy_cli",
        lambda prompt, **kw: prompts.append(prompt) or {
            "ok": True,
            "returncode": 0,
            "model": kw["model"],
            "conversation_id": kw["conversation_id"],
            "response": "Got attached images!",
            "limit_hit": None,
        },
    )

    res = agy_card_run.watch_card(QID, box, sessions_dir=sdir, inbox_root=inbox, agy_bin="/usr/bin/agy")
    assert res["ok"] is True
    assert len(prompts) == 1
    p1 = (att_dir / QID / "img_1.png").resolve()
    p2 = (att_dir / QID / "img_2.gif").resolve()
    assert p1.is_file() and p2.is_file()
    assert stat.S_IMODE(p1.stat().st_mode) == 0o600
    assert "[RUN-INBOX CARD RESULT]" in prompts[0]
    assert f"Attached images (2): {p1} {p2} — use read_file to inspect" in prompts[0]

    # 2. Direct hub mailbox letter (Contabo mail_wake / card_answer_fallback / Claude hook-inbox) with RUN-... comment + image
    r_items = _sample_items(RID, [(JPG_BYTES, "image/jpeg", "run-attach.jpg")])
    monkeypatch.setattr(ask_run, "_request", lambda *a, **kw: _FakeHTTPResponse(JPG_BYTES, "image/jpeg"))

    hub_letter = {
        "from": {"role": "run-inbox", "session_id": "contabo"},
        "to": {"role": "project_head", "session_id": "af348bcd"},
        "sent_at": "2026-12-18T01:42:00Z",
        "id": RID,
        "status": "done",
        "exit_code": 0,
        "comment": "ตรวจ log บรรทัดที่วงสีแดงในรูปด้วย",
        "comment_images": [dict(x) for x in r_items],
        "body": f"{RID} done — exit 0 in 2s on contabo [images: 1] · echo ok",
    }

    # card_answer_fallback._format_agy_message
    fb_msg = fallback._format_agy_message(RID, box, hub_letter, hub_letter)
    rp1 = (att_dir / RID / "img_1.jpg").resolve()
    assert rp1.is_file()
    assert stat.S_IMODE(rp1.stat().st_mode) == 0o600
    assert fb_msg.startswith(f"[RUN-INBOX CARD RESULT] {RID}")
    assert "CEO Notes: ตรวจ log บรรทัดที่วงสีแดงในรูปด้วย" in fb_msg
    assert f"Attached images (1): {rp1} — use read_file to inspect" in fb_msg

    # scripts/hook-inbox.py rendering for Claude / Codex sessions
    note_lines = hook_inbox._note_lines(dict(hub_letter), hub_letter["body"])
    joined_notes = "\n".join(note_lines)
    assert "ตรวจ log บรรทัดที่วงสีแดงในรูปด้วย" in joined_notes
    assert f"Attached images (1): {rp1} — use read_file to inspect" in joined_notes
