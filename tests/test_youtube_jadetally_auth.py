"""Unit tests for scripts/youtube-jadetally-auth.py (offline, zero network, zero secret echo)."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "youtube_jadetally_auth", ROOT / "scripts" / "youtube-jadetally-auth.py"
)
assert spec and spec.loader
auth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auth)

FAKE_ENV = {
    "YOUTUBE_JADETALLY_CLIENT_ID_RW": "cid-public-jadetally",
    "YOUTUBE_JADETALLY_CLIENT_SECRET_RW": "csec-secret-never-print",
}
FAKE_REFRESH = "1//0gFakeRefreshTokenNeverPrint9999"
FAKE_ACCESS = "ya29.FakeAccessTokenNeverPrint8888"


def test_consent_url_includes_pkce_offline_and_select_account() -> None:
    url = auth.consent_url("cid-public-jadetally", "st123", "ver456")
    q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
    assert q["client_id"] == "cid-public-jadetally"
    assert q["redirect_uri"] == "http://localhost:8765/"
    assert q["code_challenge_method"] == "S256"
    want = base64.urlsafe_b64encode(hashlib.sha256(b"ver456").digest()).rstrip(b"=").decode()
    assert q["code_challenge"] == want
    assert q["access_type"] == "offline"
    assert q["prompt"] == "select_account consent"
    assert "https://www.googleapis.com/auth/youtube.upload" in q["scope"].split()
    assert "https://www.googleapis.com/auth/youtube.force-ssl" in q["scope"].split()
    assert "https://www.googleapis.com/auth/yt-analytics.readonly" in q["scope"].split()


@pytest.mark.parametrize(
    "pasted, expected_msg",
    [
        ("http://localhost:8765/?state=wrong&code=abc", "state differs"),
        ("http://localhost:8765/?error=access_denied&state=st", "access_denied"),
        ("http://localhost:8765/?state=st", "no code"),
    ],
)
def test_bad_redirect_url_is_rejected_without_echoing_secrets(pasted: str, expected_msg: str) -> None:
    with pytest.raises(SystemExit) as exc:
        auth.code_from_redirect(pasted, "st")
    assert expected_msg in str(exc.value)


def test_good_redirect_extracts_code() -> None:
    assert auth.code_from_redirect(" http://localhost:8765/?state=st&code=4%2Fxyz \n", "st") == "4/xyz"


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch):
    seen: dict = {"http": [], "runs": []}
    for k, v in FAKE_ENV.items():
        monkeypatch.setenv(k, v)

    token_resp = {
        "access_token": FAKE_ACCESS,
        "refresh_token": FAKE_REFRESH,
        "scope": " ".join(auth.SCOPES),
    }
    channel_resp = {
        "items": [
            {
                "id": auth.JADETALLY_CHANNEL_ID,
                "snippet": {"title": "Jade Tally", "customUrl": "@JadeTally"},
                "statistics": {"subscriberCount": "1200", "videoCount": "14", "viewCount": "85000"},
            }
        ]
    }
    seen["token"] = token_resp
    seen["channel"] = channel_resp

    def fake_http_json(method: str, url: str, *, data=None, headers=None):
        seen["http"].append((method, url))
        if url == auth.TOKEN_URL:
            return seen["token"]
        if url == auth.CHANNELS_MINE_URL:
            return seen["channel"]
        return {"rows": []}

    class Done:
        returncode = 0

    def fake_run(cmd, **kw):
        seen["runs"].append((list(cmd), kw.get("input")))
        return Done()

    monkeypatch.setattr(auth, "http_json", fake_http_json)
    monkeypatch.setattr(auth.subprocess, "run", fake_run)
    monkeypatch.setattr(auth.secrets, "token_urlsafe", lambda n=16: "st")
    monkeypatch.setattr(auth, "read_redirect_line", lambda prompt="": "http://localhost:8765/?state=st&code=ok")
    return seen


def test_consent_verifies_channel_mints_and_revokes_writer_and_prints_no_secrets(
    wired, capsys: pytest.CaptureFixture[str]
) -> None:
    auth.consent()
    out = capsys.readouterr().out
    assert len(wired["runs"]) == 3
    mint_cmd, mint_in = wired["runs"][0]
    put_cmd, put_in = wired["runs"][1]
    rev_cmd, rev_in = wired["runs"][2]

    assert "--ttl-days" in mint_cmd and mint_in is None
    assert put_cmd[2:8] == [
        "put",
        "Agents-Core",
        "prod",
        "YOUTUBE_JADETALLY_REFRESH_TOKEN_RW",
        "--as",
        "keyfetch-writer",
    ]
    assert "--stdin" in put_cmd
    assert put_in == FAKE_REFRESH + "\n"
    assert FAKE_REFRESH not in " ".join(put_cmd)
    assert "--revoke" in rev_cmd and rev_in is None

    for secret_val in (FAKE_REFRESH, FAKE_ACCESS, FAKE_ENV["YOUTUBE_JADETALLY_CLIENT_SECRET_RW"]):
        assert secret_val not in out
    assert "Jade Tally" in out and auth.JADETALLY_CHANNEL_ID in out


def test_wrong_channel_aborts_before_touching_infisical(wired) -> None:
    wired["channel"] = {
        "items": [
            {
                "id": "UC_WRONG_PERSONAL_CHANNEL",
                "snippet": {"title": "Personal Account", "customUrl": "@personal"},
                "statistics": {},
            }
        ]
    }
    with pytest.raises(SystemExit, match="เลือกผิดช่อง"):
        auth.consent()
    assert wired["runs"] == []


def test_missing_scope_aborts_before_touching_infisical(wired) -> None:
    wired["token"]["scope"] = "https://www.googleapis.com/auth/youtube.upload"
    with pytest.raises(SystemExit, match="required scopes"):
        auth.consent()
    assert wired["runs"] == []
