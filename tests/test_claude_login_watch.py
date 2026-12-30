"""Offline tests for tools/claude_login_watch.py (strict 2-field privacy allowlist + 48h once-per-login alert)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import claude_login_watch as clw  # noqa: E402


def _write_creds(path: Path, *, refresh_ms: int | None, login_ended: bool = False) -> None:
    payload: dict = {
        "claudeAiOauth": {
            "accessToken": "sk-ant-oat01-CANARY-SECRET-NEVER-LEAK",
            "refreshToken": "sk-ant-ort01-CANARY-REFRESH-NEVER-LEAK",
            "subscriptionType": "max",
        },
        "email": "canary@example.invalid",
    }
    if refresh_ms is not None:
        payload["claudeAiOauth"]["refreshTokenExpiresAt"] = refresh_ms
    if login_ended:
        payload["loginEnded"] = True
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_read_login_meta_only_exposes_allowed_fields_and_redacts_errors(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    exp_dt = datetime(2027, 1, 4, 20, 51, 0, tzinfo=timezone.utc)
    _write_creds(good, refresh_ms=int(exp_dt.timestamp() * 1000))
    meta = clw.read_login_meta(good, "root")
    assert set(meta.keys()) == {"user", "exists", "refresh_token_expires_at", "login_ended", "error"}
    assert meta["refresh_token_expires_at"] == exp_dt
    assert meta["login_ended"] is False
    assert "CANARY" not in repr(meta)
    assert "email" not in repr(meta)

    bad = tmp_path / "bad.json"
    bad.write_text('{"accessToken": "CANARY_BROKEN_JSON"', encoding="utf-8")
    bad_meta = clw.read_login_meta(bad, "root")
    assert bad_meta["error"] == "JSONDecodeError"
    assert "CANARY" not in repr(bad_meta)


def test_tick_warns_at_48h_once_per_login_and_respects_daily_interval(tmp_path: Path) -> None:
    root_cred = tmp_path / "root.json"
    somp_cred = tmp_path / "sompong.json"
    state_path = tmp_path / "state.json"

    now = datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)
    exp_root = datetime(2027, 1, 4, 20, 51, 0, tzinfo=timezone.utc)  # 56.85h left -> silent
    exp_somp = datetime(2027, 1, 4, 0, 0, 0, tzinfo=timezone.utc)   # 36.00h left -> warn
    _write_creds(root_cred, refresh_ms=int(exp_root.timestamp() * 1000))
    _write_creds(somp_cred, refresh_ms=int(exp_somp.timestamp() * 1000))

    sent: list[tuple[str, str]] = []
    paths = {"root": root_cred, "sompong": somp_cred}
    res1 = clw.tick(paths=paths, state_path=state_path, sender_fn=lambda s, b: sent.append((s, b)) or True, now=now)
    assert res1["ok"] is True and res1["skipped"] is False and res1["alerted"] == 1
    assert len(sent) == 1
    assert "sompong" in sent[0][0]
    assert "RUN-20261230-1754-a35d" in sent[0][1]
    assert "CANARY" not in json.dumps(res1) and "CANARY" not in sent[0][1]

    # Within 24h -> skipped
    res_skip = clw.tick(
        paths=paths,
        state_path=state_path,
        sender_fn=lambda s, b: sent.append((s, b)) or True,
        now=datetime(2027, 1, 2, 18, 0, 0, tzinfo=timezone.utc),
    )
    assert res_skip["skipped"] is True and len(sent) == 1

    # Next day (24h+ later): sompong same login deduped, root now <= 48h -> alerts root once
    res2 = clw.tick(
        paths=paths,
        state_path=state_path,
        sender_fn=lambda s, b: sent.append((s, b)) or True,
        now=datetime(2027, 1, 3, 12, 5, 0, tzinfo=timezone.utc),
    )
    assert res2["alerted"] == 1 and len(sent) == 2
    assert "root" in sent[1][0]

    # Next login with new refreshTokenExpiresAt arms a fresh alert
    new_exp = datetime(2027, 1, 5, 1, 0, 0, tzinfo=timezone.utc)
    _write_creds(somp_cred, refresh_ms=int(new_exp.timestamp() * 1000))
    res3 = clw.tick(
        paths=paths,
        state_path=state_path,
        sender_fn=lambda s, b: sent.append((s, b)) or True,
        force=True,
        now=datetime(2027, 1, 3, 13, 0, 0, tzinfo=timezone.utc),
    )
    assert res3["alerted"] == 1 and len(sent) == 3
    assert "sompong" in sent[2][0]


def test_login_ended_alerts_even_if_future_expiry(tmp_path: Path) -> None:
    cred = tmp_path / "sompong.json"
    future = datetime(2027, 2, 1, 0, 0, 0, tzinfo=timezone.utc)
    _write_creds(cred, refresh_ms=int(future.timestamp() * 1000), login_ended=True)
    sent: list[tuple[str, str]] = []
    res = clw.tick(
        users=("sompong",),
        paths={"sompong": cred},
        state_path=tmp_path / "state.json",
        sender_fn=lambda s, b: sent.append((s, b)) or True,
        now=datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
    )
    assert res["alerted"] == 1
    assert "ended" in sent[0][0]
    assert "CANARY" not in sent[0][1]
