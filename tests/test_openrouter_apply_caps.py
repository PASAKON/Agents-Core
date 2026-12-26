"""Offline unit tests for tools/openrouter_apply_caps.py (zero live HTTP calls)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tools import openrouter_apply_caps as mod


FAKE_ADMIN_KEY = "sk-or-admin-secret-never-print"
FAKE_LABEL_FRAGMENT = "sk-or-v1-abc...xyz"

EIGHT_KEYS = [
    ("MoonieX", "hash0001fullsecret", 10.0, "daily"),
    ("agents-core-prod-dsworker-exp2027-01-16", "hash0002fullsecret", 10.0, "monthly"),
    ("agents-core-prod-rw-exp2027-06-16", "hash0003fullsecret", 10.0, "monthly"),
    ("mooniex-claudeflow-prod-rw-exp2027-06-16", "hash0004fullsecret", 10.0, "monthly"),
    ("mooniex-option-prod-rw-exp2027-06-16", "hash0005fullsecret", 2.0, "monthly"),
    ("LungNote", "hash0006fullsecret", 10.0, "daily"),
    ("WarpClip", "hash0007fullsecret", None, None),
    ("NO-HUNMAN", "hash0008fullsecret", None, None),
]


def _make_fake_http(
    rows_seed: list[tuple[str, str, float | None, str | None]],
    *,
    extra_rows: list[dict[str, Any]] = (),
    ignore_limit_reset_names: set[str] = frozenset(),
):
    state: dict[str, dict[str, Any]] = {}
    for name, hsh, lim, rst in rows_seed:
        state[hsh] = {
            "name": name,
            "label": FAKE_LABEL_FRAGMENT,
            "hash": hsh,
            "disabled": False,
            "limit": lim,
            "limit_reset": rst,
        }
    for er in extra_rows:
        state[er["hash"]] = dict(er)

    calls: list[tuple[str, str, Any]] = []

    def fake_http(method: str, url: str, _headers: dict[str, str], body: Any) -> tuple[int, Any]:
        calls.append((method, url, body))
        if method == "GET" and "/keys" in url:
            return 200, {"data": [dict(v) for v in state.values()]}
        if method == "PATCH" and "/keys/" in url:
            hsh = url.rsplit("/", 1)[-1]
            row = state[hsh]
            if isinstance(body, dict):
                if "limit" in body:
                    row["limit"] = body["limit"]
                if "limit_reset" in body and row["name"] not in ignore_limit_reset_names:
                    row["limit_reset"] = body["limit_reset"]
            return 200, {"data": dict(row)}
        return 404, {}

    return fake_http, calls, state


def test_real_config_totals_75_usd_and_under_80_ceiling() -> None:
    total, caps = mod.load_caps_config()
    assert len(caps) == 8
    assert total == 75.0
    assert total <= 80.0
    assert all(v["limit_reset"] == "monthly" for v in caps.values())


def test_config_rejects_sum_over_80_usd(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "max_total_monthly_usd: 80.0\nkeys:\n  A:\n    limit_usd: 50\n    limit_reset: monthly\n  B:\n    limit_usd: 35\n    limit_reset: monthly\n",
        encoding="utf-8",
    )
    with pytest.raises(mod.CapError, match="exceeds ceiling"):
        mod.load_caps_config(bad)


def test_missing_admin_env_refuses_cleanly() -> None:
    code, out = mod.run_apply_caps(env={}, apply=False)
    assert code == mod.EXIT_CONFIG_OR_ENV
    assert out["ok"] is False
    assert "OPENROUTER_API_KEY_ADMIN" in out["error"]


def test_dry_run_makes_no_patch_and_leaks_no_secrets_or_labels() -> None:
    fake_http, calls, _ = _make_fake_http(EIGHT_KEYS)
    code, out = mod.run_apply_caps(
        apply=False,
        env={mod.ADMIN_ENV: FAKE_ADMIN_KEY},
        http=fake_http,
    )
    assert code == mod.EXIT_OK
    assert out["mode"] == "dry_run"
    assert out["matched_count"] == 8
    assert out["total_configured_usd"] == 75.0
    assert all(m == "GET" for m, _u, _b in calls)
    rendered = json.dumps(out)
    assert FAKE_ADMIN_KEY not in rendered
    assert FAKE_LABEL_FRAGMENT not in rendered
    assert "hash0001fullsecret" not in rendered


def test_unlisted_active_key_fails_closed_unless_allowed() -> None:
    rogue = {
        "name": "rogue-key",
        "label": FAKE_LABEL_FRAGMENT,
        "hash": "hash9999roguesecret",
        "disabled": False,
        "limit": None,
        "limit_reset": None,
    }
    fake_http, calls, _ = _make_fake_http(EIGHT_KEYS, extra_rows=[rogue])
    code, out = mod.run_apply_caps(apply=True, env={mod.ADMIN_ENV: FAKE_ADMIN_KEY}, http=fake_http)
    assert code == mod.EXIT_UNLISTED
    assert out["ok"] is False
    assert out["unlisted_active"] == [{"name": "rogue-key", "hash8": "hash9999"}]
    assert all(m == "GET" for m, _u, _b in calls)

    code2, out2 = mod.run_apply_caps(
        apply=False,
        allow_unlisted=True,
        env={mod.ADMIN_ENV: FAKE_ADMIN_KEY},
        http=fake_http,
    )
    assert code2 == mod.EXIT_OK
    assert out2["ok"] is True


def test_apply_patches_all_8_keys_never_disables_and_verifies_readback() -> None:
    fake_http, calls, state = _make_fake_http(EIGHT_KEYS)
    code, out = mod.run_apply_caps(apply=True, env={mod.ADMIN_ENV: FAKE_ADMIN_KEY}, http=fake_http)
    assert code == mod.EXIT_OK
    assert out["ok"] is True
    assert out["patched_count"] == 8
    assert out["needs_ui_reset_window"] == []
    assert out["limit_mismatch"] == []

    patches = [(u, b) for m, u, b in calls if m == "PATCH"]
    assert len(patches) == 8
    for _url, body in patches:
        assert "disabled" not in body
        assert body["limit_reset"] == "monthly"
    assert all(v["disabled"] is False for v in state.values())
    assert round(sum(v["limit"] for v in state.values()), 2) == 75.0


def test_apply_flags_needs_ui_reset_window_when_api_ignores_limit_reset() -> None:
    fake_http, _calls, _state = _make_fake_http(
        EIGHT_KEYS,
        ignore_limit_reset_names={"MoonieX", "LungNote"},
    )
    code, out = mod.run_apply_caps(apply=True, env={mod.ADMIN_ENV: FAKE_ADMIN_KEY}, http=fake_http)
    assert code == mod.EXIT_VERIFY_FAILED
    assert out["ok"] is False
    assert set(out["needs_ui_reset_window"]) == {"MoonieX", "LungNote"}
    assert out["limit_mismatch"] == []
    rendered = json.dumps(out)
    assert FAKE_LABEL_FRAGMENT not in rendered
    assert "hash0001fullsecret" not in rendered
