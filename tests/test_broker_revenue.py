"""Offline tests for tools/broker_revenue.py and config/org-pipes.yaml row (fake HTML only)."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path

import pytest

from tools import broker_revenue as br
from tools import org_pipes

ROOT = Path(__file__).resolve().parent.parent

XM_OK_HTML = """
<html><head><title>Lot Rebate Statistics</title></head><body>
  <div>Client Name: Somchai SecretPerson</div>
  <div>MT5 ID: 99887766</div>
  <table>
    <tr><td>แอฟฟิลิเอตคอมฯ</td><td>$1,234.56</td></tr>
    <tr><td>ค่าคอมรีเบตสำหรับนักเทรด</td><td>$234.56</td></tr>
    <tr><td>คอมมิชชั่นสุทธิ</td><td>$1,000.00</td></tr>
    <tr><td>ข้อมูล ณ วันที่</td><td>2026-12-27</td></tr>
  </table>
</body></html>
"""

EXNESS_MISMATCH_HTML = """
<html><head><title>Partner Rewards</title></head><body>
  <dl>
    <dt>Gross Commission</dt><dd>$500.00</dd>
    <dt>Rebate Paid</dt><dd>$100.00</dd>
    <dt>Net After Rebate</dt><dd>$390.00</dd>
    <dt>Data as of</dt><dd>27/12/2026</dd>
  </dl>
  <span>Account: 1234567890</span>
</body></html>
"""

XM_PARTIAL_HTML = """
<html><head><title>Report</title></head><body>
  <table>
    <tr><td>Affiliate Commission</td><td>$250.00</td></tr>
    <tr><td>Trader Rebate</td><td></td></tr>
  </table>
</body></html>
"""

XM_LOGIN_HTML = """
<html><head><title>login | Affiliate Platform</title></head><body>
  <form><input name="partner" /><input type="password" name="pw" /></form>
</body></html>
"""


def test_parse_xm_and_no_pii_leak():
    res = br.parse_broker_html("xm", XM_OK_HTML, url="https://mypartners.xm.com/#/reports/lot-rebate-statistics")
    assert res == {
        "gross_commission_usd": 1234.56,
        "rebate_paid_usd": 234.56,
        "net_after_rebate_usd": 1000.0,
        "data_as_of": "2026-12-27",
        "page_net_usd": 1000.0,
        "net_matches_page": True,
    }
    dump = json.dumps(res)
    assert "Somchai" not in dump
    assert "SecretPerson" not in dump
    assert "99887766" not in dump


def test_parse_exness_computes_net_and_flags_mismatch():
    res = br.parse_broker_html("exness", EXNESS_MISMATCH_HTML, url="https://my.exnessaffiliates.com/reports/rewards")
    assert res["gross_commission_usd"] == 500.0
    assert res["rebate_paid_usd"] == 100.0
    assert res["net_after_rebate_usd"] == 400.0
    assert res["page_net_usd"] == 390.0
    assert res["net_matches_page"] is False
    assert res["net_diff_usd"] == 10.0
    assert res["data_as_of"] == "2026-12-27"
    assert "1234567890" not in json.dumps(res)


def test_missing_number_is_null_with_reason_never_zero():
    res = br.parse_broker_html("xm", XM_PARTIAL_HTML, url="https://mypartners.xm.com/#/reports/traders-trades")
    assert res["gross_commission_usd"] == 250.0
    assert res["rebate_paid_usd"] is None
    assert res["net_after_rebate_usd"] is None
    assert res["data_as_of"] is None
    assert res["reasons"] == {
        "rebate_paid_usd": "rebate_not_found",
        "net_after_rebate_usd": "missing_component",
        "data_as_of": "as_of_not_found",
    }


def test_route_allowlist_and_forbidden_refusals():
    cfg = br.load_config()["brokers"]
    assert br.validate_route("xm", "https://mypartners.xm.com/#/reports/lot-rebate-statistics", cfg["xm"]) == "#/reports/lot-rebate-statistics"
    assert br.validate_route("exness", "https://my.exnessaffiliates.com/reports/rewards", cfg["exness"]) == "/reports/rewards"

    for bad_url in (
        "http://mypartners.xm.com/#/reports/lot-rebate-statistics",
        "https://evil.example/#/reports/lot-rebate-statistics",
        "https://mypartners.xm.com/#/payments/request-payments",
        "https://mypartners.xm.com/#/auto-rebate/editV2",
        "https://mypartners.xm.com/#/auto-rebate/addV2",
        "https://mypartners.xm.com/#/settings/security",
        "https://mypartners.xm.com/#/unknown/route",
    ):
        with pytest.raises(br.RouteRefused):
            br.validate_route("xm", bad_url, cfg["xm"])

    for bad_exness in (
        "https://my.exnessaffiliates.com/payout",
        "https://my.exnessaffiliates.com/rebates/groups/123/edit",
        "https://my.exnessaffiliates.com/settings",
        "https://my.exnessaffiliates.com/unknown",
    ):
        with pytest.raises(br.RouteRefused):
            br.validate_route("exness", bad_exness, cfg["exness"])


def test_lock_acquired_and_released_on_success_and_login_needed(monkeypatch, capsys):
    events = []

    @contextmanager
    def fake_lock(key, purpose):
        events.append(("acquire", key))
        try:
            yield
        finally:
            events.append(("release", key))

    def fake_fetch_ok(broker, cfg, month):
        assert broker == "xm"
        return "https://mypartners.xm.com/#/reports/lot-rebate-statistics", XM_OK_HTML

    out = br.collect_month("2026-12", lock_factory=fake_lock, browser_fetcher=fake_fetch_ok)
    assert events == [("acquire", "home:winbox:9286"), ("release", "home:winbox:9286")]
    assert out["xm"]["net_after_rebate_usd"] == 1000.0
    # Exness port is unconfigured -> null with reason, no lock touched
    assert out["exness"]["gross_commission_usd"] is None
    assert out["exness"]["reasons"]["gross_commission_usd"] == "exness_home_not_configured"

    # Login page -> lock still released, CLI prints 'login_needed' and nothing else, exit 3
    events.clear()
    monkeypatch.setattr(br, "_default_lock_ctx", fake_lock)
    monkeypatch.setattr(
        br,
        "_default_browser_fetcher",
        lambda broker, cfg, month: ("https://mypartners.xm.com/#/login", XM_LOGIN_HTML),
    )
    rc = br.main(["--month", "2026-12"])
    captured = capsys.readouterr()
    assert rc == 3
    assert captured.out.strip() == "login_needed"
    assert captured.err == ""
    assert events == [("acquire", "home:winbox:9286"), ("release", "home:winbox:9286")]


def test_lock_held_never_calls_fetcher():
    class HomeLockHeld(Exception):
        pass

    @contextmanager
    def held_lock(key, purpose):
        raise HomeLockHeld("busy")
        yield  # pragma: no cover

    called = []
    res = br.collect_broker(
        "xm",
        br.load_config()["brokers"]["xm"],
        "2026-12",
        lock_factory=held_lock,
        browser_fetcher=lambda *a: called.append(1),
    )
    assert called == []
    assert res["gross_commission_usd"] is None
    assert res["reasons"]["gross_commission_usd"] == "lock_held"


def test_bad_month_rejected(capsys):
    assert br.main(["--month", "2026-13"]) == 2
    assert "invalid_month" in capsys.readouterr().err


def test_org_pipes_has_cfo_broker_revenue():
    pipes = {p["id"]: p for p in org_pipes.load_registry(ROOT / "config" / "org-pipes.yaml")}
    row = pipes["cfo-broker-revenue"]
    assert row["owner_lane"] == "cfo"
    assert row["tool"] == "tools/broker_revenue.py"
    assert row["status"] == "working"
