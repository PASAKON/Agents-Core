"""Tests for declared spend tool tools/elevenlabs_tts.py (offline, stdlib-only)."""
from __future__ import annotations

import ast
import hashlib
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import ask_run, elevenlabs_tts as el  # noqa: E402


REAL_SPEC = {
    "model": "eleven_v4_turbo",
    "voice_name": "Golf Pasakon - MYPASAKON (Rawcut 48kHz)",
    "voice_id": "JsGBqUZeHzHwzdyan0af",
    "voice_settings": {"stability": 0.40, "similarity_boost": 0.85, "speed": 1.02},
    "max_chars_per_chunk": 650,
    "chunks": [
        {"id": "c01", "text": "a" * 78},
        {"id": "c02", "text": "b" * 245},
        {"id": "c03", "text": "c" * 311},
        {"id": "c04", "text": "d" * 192},
        {"id": "c05", "text": "e" * 219},
    ],
}


def _make_job(tmp_path: Path, monkeypatch, spec: dict | None = None) -> tuple[Path, str, Path]:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    monkeypatch.setattr(el, "WORK", work)
    job = work / "tts_chunks.json"
    raw = json.dumps(spec or REAL_SPEC, ensure_ascii=False).encode("utf-8")
    job.write_bytes(raw)
    out_dir = work / "audio"
    return job, hashlib.sha256(raw).hexdigest(), out_dir


class _FakeResp:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None):
        self._buf = io.BytesIO(body)
        self.headers = headers or {"Content-Length": str(len(body))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def test_spend_tools_lists_elevenlabs_tts_and_stdlib_only():
    root = Path(el.__file__).resolve().parent.parent
    pairs = [
        line.split()
        for line in (root / "config/spend-tools.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert ["tools/elevenlabs_tts.py", "--max-credits"] in pairs

    tree = ast.parse((root / "tools/elevenlabs_tts.py").read_text(encoding="utf-8"))
    mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {
        n.module.split(".")[0]
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) and n.module and n.level == 0
    }
    assert mods - set(sys.stdlib_module_names) - {"tools", "__future__"} == set()


def test_allow_abbrev_false_and_cap_flag_check():
    ap = el._build_parser()
    assert ap.allow_abbrev is False
    # Control proof: abbreviated --max-cred must be rejected.
    with pytest.raises(SystemExit):
        ap.parse_args(["--job", "/opt/MoonieXHQ/Work/j.json", "--job-sha256", "a" * 64, "--max-cred", "100"])
    # Console / ask_run cap_flag_check integration (takes command string).
    cmd = (
        "python3 tools/elevenlabs_tts.py "
        "--job /opt/MoonieXHQ/Work/j.json "
        "--job-sha256 " + "a" * 64 + " "
        "--max-credits 1200"
    )
    assert ask_run.cap_flag_check(cmd, "credits", 1200) is None
    # Control proof: rejecting a second --max* flag.
    with pytest.raises(SystemExit):
        el.main([
            "--job", "/opt/MoonieXHQ/Work/j.json",
            "--job-sha256", "a" * 64,
            "--max-credits", "1200",
            "--max-chars", "1200",
        ])


def test_dry_run_prices_1045_chars_writes_nothing(tmp_path: Path, monkeypatch, capsys):
    job, sha, out_dir = _make_job(tmp_path, monkeypatch)
    rc = el.main([
        "--job", str(job),
        "--job-sha256", sha,
        "--out-dir", str(out_dir),
        "--max-credits", "1200",
        "--dry-run",
    ])
    assert rc == el.EXIT_OK
    out = capsys.readouterr().out
    assert "1045 chars (= credits)" in out
    assert "DRY_RUN_OK: total 1045 of 1200 credits" in out
    assert not out_dir.exists()
    assert not el.ledger_path(job).exists()


def test_sha256_mismatch_exits_2(tmp_path: Path, monkeypatch):
    job, _sha, out_dir = _make_job(tmp_path, monkeypatch)
    rc = el.main([
        "--job", str(job),
        "--job-sha256", "0" * 64,
        "--out-dir", str(out_dir),
        "--max-credits", "1200",
        "--dry-run",
    ])
    assert rc == el.EXIT_BAD


def test_cap_stops_before_exceeding_max_credits(tmp_path: Path, monkeypatch, capsys):
    job, sha, out_dir = _make_job(tmp_path, monkeypatch)
    monkeypatch.setenv(el.KEY_NAME, "sk_test_secret_key_value_12345")
    called: list[str] = []

    def fake_open(req, timeout=120):
        called.append(req.full_url)
        return _FakeResp(b"ID3mp3data", {"Content-Length": "10", "character-cost": "78"})

    monkeypatch.setattr(el, "_http_open", fake_open)
    # Cap 200 admits c01 (78), stops BEFORE c02 (245) since 78 + 245 = 323 > 200.
    rc = el.main([
        "--job", str(job),
        "--job-sha256", sha,
        "--out-dir", str(out_dir),
        "--max-credits", "200",
    ])
    assert rc == el.EXIT_CAP
    assert len(called) == 1
    out = capsys.readouterr().out
    assert "spend cap reached: spent 78 of 200 credits" in out
    assert (out_dir / "c01.mp3").read_bytes() == b"ID3mp3data"
    assert not (out_dir / "c02.sent").exists()


def test_sent_orphan_refuses_double_bill(tmp_path: Path, monkeypatch):
    job, sha, out_dir = _make_job(tmp_path, monkeypatch)
    out_dir.mkdir(parents=True)
    (out_dir / "c01.sent").write_text("sent\n", encoding="utf-8")
    monkeypatch.setenv(el.KEY_NAME, "sk_test_secret_key_value_12345")
    called = False

    def fake_open(*_a, **_kw):
        nonlocal called
        called = True
        return _FakeResp(b"x")

    monkeypatch.setattr(el, "_http_open", fake_open)
    rc = el.main([
        "--job", str(job),
        "--job-sha256", sha,
        "--out-dir", str(out_dir),
        "--max-credits", "1200",
    ])
    assert rc == el.EXIT_FAIL
    assert called is False


def test_key_redacted_on_http_error(tmp_path: Path, monkeypatch, capsys):
    job, sha, out_dir = _make_job(tmp_path, monkeypatch)
    secret = "sk_super_secret_eleven_key_99999"
    monkeypatch.setenv(el.KEY_NAME, secret)

    def fake_open(req, timeout=120):
        raise urllib.error.HTTPError(
            req.full_url, 401, "Unauthorized", {},
            io.BytesIO(f"bad key {secret}".encode("utf-8")),
        )

    monkeypatch.setattr(el, "_http_open", fake_open)
    rc = el.main([
        "--job", str(job),
        "--job-sha256", sha,
        "--out-dir", str(out_dir),
        "--max-credits", "1200",
    ])
    assert rc == el.EXIT_FAIL
    out = capsys.readouterr().out + capsys.readouterr().err
    assert secret not in out
    assert "<redacted>" in out
