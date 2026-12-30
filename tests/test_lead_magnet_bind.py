"""Tests for tools/lead_magnet_bind.py, config/lead-magnets.yaml, and agy_permit (#159 §3.4)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import agy_permit, lead_magnet_bind as lmb  # noqa: E402


def test_seeded_config_is_valid_and_public_safe() -> None:
    cfg_path = ROOT / "config" / "lead-magnets.yaml"
    channels = lmb.load_config(cfg_path)
    mpk = channels["mypasakon"]
    assert len(mpk) == 1
    assert mpk[0]["keyword"] == "ชีททอง1"
    assert mpk[0]["drive_file_id"] == "1ioOTJUXGZWfKJVc1RDdmacuQd8S81IsZ"
    assert mpk[0]["md5"] == "059d33b7633fdb10eae2ca9c0ddf82ec"
    assert mpk[0]["title"] == "MYPASAKON XAUUSD 5 SL Traps Playbook 2027 v3"
    assert mpk[0]["approved_card"] == "Q-20261230-0351-2247"

    raw = cfg_path.read_text(encoding="utf-8")
    assert "http://" not in raw and "https://" not in raw


def test_bind_list_check_and_update(tmp_path: Path) -> None:
    cfg = tmp_path / "lead-magnets.yaml"
    res = lmb.bind_keyword(
        config_path=cfg,
        channel="black_liquidity",
        keyword="คู่มือเช็คโบรก1",
        drive_file_id="1AbCdEfGhIjKlMnOpQrStUvWxYz012345",
        md5="0123456789abcdef0123456789abcdef",
        approved_card="Q-20261230-1200-abcd",
        title="BL Broker Check Guide",
    )
    assert res["status"] == "ok" and res["action"] == "created"

    # Re-binding same keyword updates in place instead of duplicating.
    res2 = lmb.bind_keyword(
        config_path=cfg,
        channel="black_liquidity",
        keyword="คู่มือเช็คโบรก1",
        drive_file_id="1ZyXwVuTsRqPoNmLkJiHgFeDcBa987654",
        md5="fedcba9876543210fedcba9876543210",
        approved_card="Q-20261230-1215-beef",
        title="BL Broker Check Guide v2",
    )
    assert res2["action"] == "updated"

    loaded = lmb.load_config(cfg)
    assert len(loaded["black_liquidity"]) == 1
    assert loaded["black_liquidity"][0]["md5"] == "fedcba9876543210fedcba9876543210"
    assert lmb.main(["check", "--config", str(cfg), "--json"]) == 0


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"channel": "tiktok_other"}, "channel"),
        ({"keyword": ""}, "non-empty"),
        ({"keyword": "x" * 41}, "too long"),
        ({"keyword": "freeguide.com"}, "URL or domain"),
        ({"keyword": "https://evil.example/a"}, "URL or domain"),
        ({"drive_file_id": "short"}, "drive_file_id"),
        ({"drive_file_id": "bad/slash/12345678901234567890"}, "drive_file_id"),
        ({"md5": "ABCDEF0123456789ABCDEF0123456789"}, "md5"),
        ({"md5": "deadbeef"}, "md5"),
        ({"approved_card": "RUN-20261230-1200-abcd"}, "approved_card"),
        ({"approved_card": "Q-2026123-1200-abcd"}, "approved_card"),
    ],
)
def test_validation_rejects_bad_inputs(tmp_path: Path, kwargs: dict, match: str) -> None:
    base = {
        "config_path": tmp_path / "lm.yaml",
        "channel": "mypasakon",
        "keyword": "ชีททอง2",
        "drive_file_id": "1ioOTJUXGZWfKJVc1RDdmacuQd8S81IsZ",
        "md5": "059d33b7633fdb10eae2ca9c0ddf82ec",
        "approved_card": "Q-20261230-0351-2247",
    }
    base.update(kwargs)
    with pytest.raises(lmb.BindingError, match=match):
        lmb.bind_keyword(**base)


@pytest.mark.parametrize("role", ["cmo", "coo", "cto"])
@pytest.mark.parametrize(
    "cmd",
    [
        "bash scripts/hub/org-python.sh tools/lead_magnet_bind.py list --json",
        "bash scripts/hub/org-python.sh -m tools.lead_magnet_bind check --json",
        "bash scripts/hub/org-python.sh tools/lead_magnet_bind.py bind --channel mypasakon --keyword ชีททอง2 --drive-file-id 1ioOTJUXGZWfKJVc1RDdmacuQd8S81IsZ --md5 059d33b7633fdb10eae2ca9c0ddf82ec --approved-card Q-20261230-0351-2247",
    ],
)
def test_agy_permit_allows_cmo_coo_cto_lead_magnet_bind(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, str(agy_permit.ROOT), role=role) is None


@pytest.mark.parametrize(
    ("role", "cmd"),
    [
        ("cgo", "bash scripts/hub/org-python.sh tools/lead_magnet_bind.py list"),
        ("cfo", "bash scripts/hub/org-python.sh tools/lead_magnet_bind.py check"),
        ("project_head", "bash scripts/hub/org-python.sh tools/lead_magnet_bind.py list"),
        ("cmo", "bash scripts/hub/org-python.sh tools/lead_magnet_bind.py bind --config /etc/passwd --channel mypasakon --keyword a --drive-file-id 1ioOTJUXGZWfKJVc1RDdmacuQd8S81IsZ --md5 059d33b7633fdb10eae2ca9c0ddf82ec --approved-card Q-20261230-0351-2247"),
        ("coo", f"bash scripts/hub/org-python.sh tools/lead_magnet_bind.py list --config {agy_permit.ROOT}/.env"),
        ("cmo", "bash scripts/hub/org-python.sh tools/lead_magnet_bind.py unknown"),
    ],
)
def test_agy_permit_refuses_bad_role_or_config(role: str, cmd: str) -> None:
    assert agy_permit.refusal("run_command", {"CommandLine": cmd}, str(agy_permit.ROOT), role=role) is not None
