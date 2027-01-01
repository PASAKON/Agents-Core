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
<html><head><title>Trader Transactions</title></head><body>
  <div>Client Name: Somchai SecretPerson</div>
  <div>MT5 ID: 99887766</div>
  <div data-metric="period">01/12/2026 - 31/12/2026</div>
  <table>
    <tr><td>แอฟฟิลิเอตคอมฯ</td><td>$1,234.56</td></tr>
    <tr><td>ค่าคอมรีเบตสำหรับนักเทรด</td><td>$234.56</td></tr>
    <tr><td>คอมมิชชั่นสุทธิ</td><td>$1,000.00</td></tr>
    <tr><td>ข้อมูล ณ วันที่</td><td>2026-12-27</td></tr>
  </table>
</body></html>
"""

XM_WRONG_MONTH_HTML = """
<html><head><title>Trader Transactions</title></head><body>
  <input class="form-control" value="01/12/2026 - 31/12/2026" />
  <div data-metric="period">01/11/2026 - 30/11/2026</div>
  <table>
    <tr><td>แอฟฟิลิเอตคอมฯ</td><td>$9,999.00</td></tr>
    <tr><td>ค่าคอมรีเบตสำหรับนักเทรด</td><td>$999.00</td></tr>
    <tr><td>ข้อมูล ณ วันที่</td><td>2026-12-01</td></tr>
  </table>
</body></html>
"""

XM_INPUT_RIGHT_ROWS_WRONG_HTML = """
<html><head><title>Trader Transactions</title></head><body>
  <input class="form-control" value="01/12/2026 - 31/12/2026" />
  <table>
    <tr><td>แอฟฟิลิเอตคอมฯ</td><td>$9,999.00</td></tr>
    <tr><td>ค่าคอมรีเบตสำหรับนักเทรด</td><td>$999.00</td></tr>
    <tr><td>Trade Close</td><td>15/11/2026</td></tr>
    <tr><td>ข้อมูล ณ วันที่</td><td>2026-12-01</td></tr>
  </table>
</body></html>
"""

XM_ROWS_INSIDE_MONTH_HTML = """
<html><head><title>Trader Transactions</title></head><body>
  <table>
    <tr><td>แอฟฟิลิเอตคอมฯ</td><td>$400.00</td></tr>
    <tr><td>ค่าคอมรีเบตสำหรับนักเทรด</td><td>$100.00</td></tr>
    <tr><td>Trade Close</td><td>05/12/2026</td></tr>
    <tr><td>Trade Close</td><td>20/12/2026</td></tr>
    <tr><td>ข้อมูล ณ วันที่</td><td>2026-12-27</td></tr>
  </table>
</body></html>
"""

EXNESS_MISMATCH_HTML = """
<html><head><title>Partner Rewards</title></head><body>
  <dl>
    <dt>Period</dt><dd>2026-12-01 - 2026-12-31</dd>
    <dt>Gross Commission</dt><dd>$500.00</dd>
    <dt>Rebate Paid</dt><dd>$100.00</dd>
    <dt>Net After Rebate</dt><dd>$390.00</dd>
    <dt>Data as of</dt><dd>27/12/2026</dd>
  </dl>
  <span>Account: 1234567890</span>
</body></html>
"""

EXNESS_BARE_LABELS_HTML = """
<html><head><title>Partner Rewards</title></head><body>
  <dl>
    <dt>Period</dt><dd>2026-12-01 - 2026-12-31</dd>
    <dt>Commission</dt><dd>$999.00</dd>
    <dt>Reward</dt><dd>$888.00</dd>
    <dt>Rebate</dt><dd>$777.00</dd>
    <dt>Net</dt><dd>$111.00</dd>
  </dl>
</body></html>
"""

XM_PARTIAL_HTML = """
<html><head><title>Report</title></head><body>
  <div data-metric="period">01/12/2026 - 31/12/2026</div>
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
    res = br.parse_broker_html(
        "xm",
        XM_OK_HTML,
        url="https://mypartners.xm.com/#/reports/traders-trades",
        month="2026-12",
    )
    assert res == {
        "gross_commission_usd": 1234.56,
        "rebate_paid_usd": 234.56,
        "net_after_rebate_usd": 1000.0,
        "data_as_of": "2026-12-27",
        "period_from": "2026-12-01",
        "period_to": "2026-12-31",
        "page_net_usd": 1000.0,
        "net_matches_page": True,
    }
    dump = json.dumps(res)
    assert "Somchai" not in dump
    assert "SecretPerson" not in dump
    assert "99887766" not in dump


def test_wrong_month_returns_null_with_period_mismatch():
    res = br.parse_broker_html(
        "xm",
        XM_WRONG_MONTH_HTML,
        url="https://mypartners.xm.com/#/reports/traders-trades",
        month="2026-12",
    )
    assert res["gross_commission_usd"] is None
    assert res["rebate_paid_usd"] is None
    assert res["net_after_rebate_usd"] is None
    assert res["period_from"] == "2026-11-01"
    assert res["period_to"] == "2026-11-30"
    assert res["reasons"] == {
        "gross_commission_usd": "period_mismatch",
        "rebate_paid_usd": "period_mismatch",
        "net_after_rebate_usd": "period_mismatch",
    }

    # Missing period on page fails closed too
    no_period = br.parse_broker_html(
        "xm",
        "<html><body><table><tr><td>Affiliate Commission</td><td>$100.00</td></tr></table></body></html>",
        url="https://mypartners.xm.com/#/reports/traders-trades",
        month="2026-12",
    )
    assert no_period["gross_commission_usd"] is None
    assert no_period["reasons"]["gross_commission_usd"] == "period_not_found"


def test_input_holds_right_month_but_report_rows_wrong_month_returns_null():
    # Filled input says Dec, but table row date is Nov -> must return null with period_mismatch
    res = br.parse_broker_html(
        "xm",
        XM_INPUT_RIGHT_ROWS_WRONG_HTML,
        url="https://mypartners.xm.com/#/reports/traders-trades",
        month="2026-12",
    )
    assert res["gross_commission_usd"] is None
    assert res["rebate_paid_usd"] is None
    assert res["net_after_rebate_usd"] is None
    assert res["period_from"] == "2026-11-15"
    assert res["period_to"] == "2026-11-15"
    assert res["reasons"]["gross_commission_usd"] == "period_mismatch"

    # When no banner exists and all row dates fall inside the month -> accepted
    ok = br.parse_broker_html(
        "xm",
        XM_ROWS_INSIDE_MONTH_HTML,
        url="https://mypartners.xm.com/#/reports/traders-trades",
        month="2026-12",
    )
    assert ok["gross_commission_usd"] == 400.0
    assert ok["rebate_paid_usd"] == 100.0
    assert ok["net_after_rebate_usd"] == 300.0
    assert ok["period_from"] == "2026-12-05"
    assert ok["period_to"] == "2026-12-20"


def test_xm_missing_generate_or_confirm_button_returns_period_not_applied():
    class _FakeLoc:
        def __init__(self, n: int, on_click=None):
            self._n = n
            self._on_click = on_click
            self.first = self

        def count(self) -> int:
            return self._n

        def fill(self, value: str) -> None:
            pass

        def click(self, force: bool = False) -> None:
            if self._on_click:
                self._on_click()

        def inner_text(self) -> str:
            return ""

        def nth(self, idx: int) -> "_FakeLoc":
            return self

        def locator(self, sel: str) -> "_FakeLoc":
            return _FakeLoc(1)

        def filter(self, has_text=None) -> "_FakeLoc":
            return self

        def select_option(self, label: str = "", value: str = "") -> None:
            pass

    class _FakePage:
        def __init__(self, *, confirm_count: int = 1, gen_count: int = 1, apply_count: int = 1):
            self._confirm = confirm_count
            self._gen = gen_count
            self._apply = apply_count
            self._snap = "before"

        def select_option(self, sel: str, val: str) -> None:
            pass

        def wait_for_timeout(self, ms: int) -> None:
            pass

        def evaluate(self, js: str) -> str:
            return self._snap

        def locator(self, sel: str) -> _FakeLoc:
            if "btn-red" in sel:
                return _FakeLoc(self._apply)
            if "confirm" in sel:
                return _FakeLoc(self._confirm)
            if "สร้างรายงาน" in sel:
                return _FakeLoc(self._gen, on_click=lambda: setattr(self, "_snap", "after"))
            return _FakeLoc(1)

    with pytest.raises(br.PeriodNotApplied, match="period_apply_button_missing"):
        br._apply_xm_period(_FakePage(apply_count=0), {"custom_period_value": "6"}, "2026-12-01", "2026-12-31")
    with pytest.raises(br.PeriodNotApplied, match="period_confirm_button_missing"):
        br._apply_xm_period(_FakePage(confirm_count=0), {"custom_period_value": "6"}, "2026-12-01", "2026-12-31")
    with pytest.raises(br.PeriodNotApplied, match="period_not_applied"):
        br._apply_xm_period(_FakePage(gen_count=0), {"custom_period_value": "6"}, "2026-12-01", "2026-12-31")

    # End-to-end through collect_broker -> null money fields with 'period_not_applied'
    @contextmanager
    def fake_lock(key, purpose):
        yield

    def fake_raise(broker, cfg, month):
        raise br.PeriodNotApplied("period_not_applied")

    out = br.collect_broker(
        "xm",
        br.load_config()["brokers"]["xm"],
        "2026-12",
        lock_factory=fake_lock,
        browser_fetcher=fake_raise,
    )
    assert out["gross_commission_usd"] is None
    assert out["rebate_paid_usd"] is None
    assert out["net_after_rebate_usd"] is None
    assert out["reasons"]["gross_commission_usd"] == "period_not_applied"


def test_xm_english_portal_parses_same_as_thai():
    # Real header row of the English portal (2027-01-01), with made-up amounts.
    headers = [
        "", "Period", "Ads Served", "Clicks", "sub-aff reg", "Real Account", "No. of Profiles", "NDAs", "NCR",
        "UNDC", "TNCR", "VTNCR", "TNDC", "Conversion%", "APC Rate", "Active Traders", "Active Clients", "Lots",
        "Traders Rebate Comm.", "Sub Aff. Comm.", "Adjustments", "Total Comm.",
    ]
    pad = ["7"] * 11 + ["-", "0%", "5", "4"]
    body = [["", f"{d:02d}/12/2026", *pad, "1.50000", "$3.00000", "$0.50000", "$0.00", "$10.00000"] for d in range(1, 32)]
    footer = [["Total", "", *pad, "46.50000", "$93.00000", "$15.50000", "$0.00", "$310.00000"]]
    res = br.parse_xm_lot_rebate_stats_table(headers, body, footer, period_from="2026-12-01", period_to="2026-12-31")
    assert (res["gross_commission_usd"], res["rebate_paid_usd"], res["net_after_rebate_usd"]) == (310.0, 93.0, 217.0)
    assert res["portal_lot_stats"]["sub_affiliate_commission_usd"] == 15.5
    assert res["portal_lot_stats"]["footer_match"] is True
    assert "Run report" in br._XM_RUN_REPORT_SEL and "สร้างรายงาน" in br._XM_RUN_REPORT_SEL


def test_xm_calendar_month_picks_label_in_either_language():
    class _Sel:
        def __init__(self, labels):
            self.labels, self.picked = labels, None

        def evaluate(self, js):
            return self.labels

        def select_option(self, label=""):
            self.picked = label

    for labels, want in ((["Nov", "Dec"], "Dec"), (["พ.ย. ", "ธ.ค. "], "ธ.ค. ")):
        sel = _Sel(labels)
        br._select_calendar_month(sel, 12)
        assert sel.picked == want
    with pytest.raises(br.PeriodNotApplied, match="period_month_not_offered"):
        br._select_calendar_month(_Sel(["Jan"]), 12)


def test_parse_exness_computes_net_and_flags_mismatch():
    res = br.parse_broker_html(
        "exness",
        EXNESS_MISMATCH_HTML,
        url="https://my.exnessaffiliates.com/reports/rewards",
        month="2026-12",
    )
    assert res["gross_commission_usd"] == 500.0
    assert res["rebate_paid_usd"] == 100.0
    assert res["net_after_rebate_usd"] == 400.0
    assert res["page_net_usd"] == 390.0
    assert res["net_matches_page"] is False
    assert res["net_diff_usd"] == 10.0
    assert res["data_as_of"] == "2026-12-27"
    assert res["period_from"] == "2026-12-01"
    assert res["period_to"] == "2026-12-31"
    assert "1234567890" not in json.dumps(res)


def test_exness_rejects_bare_labels():
    res = br.parse_broker_html(
        "exness",
        EXNESS_BARE_LABELS_HTML,
        url="https://my.exnessaffiliates.com/reports/rewards",
        month="2026-12",
    )
    assert res["gross_commission_usd"] is None
    assert res["rebate_paid_usd"] is None
    assert res["net_after_rebate_usd"] is None
    assert "page_net_usd" not in res


def test_missing_number_is_null_with_reason_never_zero():
    res = br.parse_broker_html(
        "xm",
        XM_PARTIAL_HTML,
        url="https://mypartners.xm.com/#/reports/traders-trades",
        month="2026-12",
    )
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
    assert br.validate_route("xm", "https://mypartners.xm.com/#/reports/traders-trades", cfg["xm"]) == "#/reports/traders-trades"
    assert br.validate_route("exness", "https://my.exnessaffiliates.com/reports/rewards?from=2026-12-01&to=2026-12-31", cfg["exness"]) == "/reports/rewards"

    for bad_url in (
        "http://mypartners.xm.com/#/reports/traders-trades",
        "https://evil.example/#/reports/traders-trades",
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
        "https://my.exnessaffiliates.com/payments/retry",
        "https://my.exnessaffiliates.com/api/v2/autorebates/approvals/history/",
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
        return "https://mypartners.xm.com/#/reports/traders-trades", XM_OK_HTML

    out = br.collect_month("2026-12", lock_factory=fake_lock, browser_fetcher=fake_fetch_ok)
    assert events == [("acquire", "home:winbox:9286"), ("release", "home:winbox:9286")]
    assert out["xm"]["net_after_rebate_usd"] == 1000.0
    assert out["xm"]["period_from"] == "2026-12-01"
    assert out["xm"]["period_to"] == "2026-12-31"
    assert out["exness"]["gross_commission_usd"] is None
    assert out["exness"]["reasons"]["gross_commission_usd"] == "exness_home_not_configured"

    events.clear()
    monkeypatch.setattr(br, "_collect_xm_api_range", lambda *a, **kw: None)
    monkeypatch.setattr(br, "_collect_exness_api_range", lambda *a, **kw: None)
    monkeypatch.setattr(br, "_default_lock_ctx", fake_lock)
    monkeypatch.setattr(
        br,
        "_default_browser_fetcher",
        lambda broker, cfg, p_from, **kw: ("https://mypartners.xm.com/#/login", XM_LOGIN_HTML),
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


def test_org_pipes_has_cfo_broker_revenue_building():
    pipes = {p["id"]: p for p in org_pipes.load_registry(ROOT / "config" / "org-pipes.yaml")}
    row = pipes["cfo-broker-revenue"]
    assert row["owner_lane"] == "cfo"
    assert row["tool"] == "tools/broker_revenue.py"
    assert row["status"] == "building"


# --- Partner REST API tests (Q-20261229-1735-c246) ---


def test_load_partner_env_explicit_and_dotenv_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("EXNESS_PARTNER_EMAIL", raising=False)
    monkeypatch.delenv("EXNESS_PARTNER_PASSWORD", raising=False)
    monkeypatch.delenv("XM_API_TOKEN", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# comment\n"
        "EXNESS_PARTNER_EMAIL='partner@example.invalid'\n"
        "EXNESS_PARTNER_PASSWORD=test-pass-val\n"
        "XM_API_TOKEN=\"test-xm-val\"\n"
        "UNRELATED_KEY=ignored\n",
        encoding="utf-8",
    )
    loaded = br._load_partner_env(env=None, env_files=[dotenv])
    assert loaded == {
        "EXNESS_PARTNER_EMAIL": "partner@example.invalid",
        "EXNESS_PARTNER_PASSWORD": "test-pass-val",
        "XM_API_TOKEN": "test-xm-val",
    }
    # Explicit env does NOT fall back to files on disk.
    explicit = br._load_partner_env(env={"XM_API_TOKEN": "only-this"}, env_files=[dotenv])
    assert explicit == {"XM_API_TOKEN": "only-this"}


def test_exness_api_pagination_date_filter_no_pii_and_fail_closed():
    calls: list[str] = []

    def fake_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=25.0):
        calls.append(f"{method} {url}")
        assert "approvals/history" not in url
        assert "payments/retry" not in url
        if url.endswith("/api/auth/"):
            assert json_body == {"login": "p@example.invalid", "password": "pw"}
            return 200, {"token": "jwt-test-val"}
        if "/api/reports/rewards/" in url:
            assert headers == {"Authorization": "JWT jwt-test-val"}
            if "offset=0" in url:
                page1 = [
                    {
                        "reward_date": "2026-12-05",
                        "reward_usd": 10.50,
                        "client_account": "99887766",
                        "client_uid": "deadbeef",
                        "partner_code": "secret_code",
                    }
                ] * 500
                page1[0] = {
                    "reward_date": "2026-11-30",
                    "reward_usd": 999.00,
                    "client_account": "11112222",
                }
                return 200, {"data": page1, "totals": {"count": 501}}
            return 200, {
                "data": [
                    {"reward_date": "2026-12-28", "reward_usd": 20.25, "client_account": "55443322"}
                ],
                "totals": {"count": 501},
            }
        if "/api/v2/autorebates/groups/" in url:
            return 200, {"data": [{"group_id": 1, "group_title": "Tier A", "group_type": "AUTO", "rebate_period": "DAILY", "rebate_percent": 0}]}
        if "/api/v2/autorebates/clients/" in url:
            # MUST filter with date_from/date_to, never reward_date_from/to!
            assert "date_from=2026-12-01" in url and "date_to=2026-12-31" in url
            assert "reward_date_from=" not in url
            if "offset=0" in url:
                return 200, {
                    "data": [
                        {
                            "group_id": 1,
                            "group_title": "Tier A",
                            "rebate_percent": 0,
                            "rebate_size": {"min": 30, "max": 30},
                            "client_account_type": "Standard",
                            "client_account": "99887766",
                            "reward_usd": 10.0,
                            "processed_rebate_usd": 3.0,
                        }
                    ] * 500,
                    "totals": {"count": 501},
                }
            return 200, {
                "data": [
                    {
                        "group_id": 1,
                        "group_title": "Tier A",
                        "rebate_percent": 0,
                        "rebate_size": {"min": 50, "max": 50},
                        "client_account_type": "Pro",
                        "client_account": "55443322",
                        "reward_usd": 20.0,
                        "processed_rebate_usd": None,  # missing rebate -> fail closed!
                    }
                ],
                "totals": {"count": 501},
            }
        raise AssertionError(url)

    res = br.collect_exness_api(
        "2026-12",
        env={"EXNESS_PARTNER_EMAIL": "p@example.invalid", "EXNESS_PARTNER_PASSWORD": "pw"},
        http_json=fake_http,
    )
    assert res is not None
    assert res["gross_commission_usd"] == 5259.75
    assert res["rebate_paid_usd"] is None
    assert res["net_after_rebate_usd"] is None
    assert res["data_as_of"] == "2026-12-28"
    assert res["source"] == "exness_partner_api"
    assert res["checks"]["clients_rows_read"] == 501
    assert res["checks"]["clients_missing_rebate_rows"] == 1
    assert res["reasons"] == {
        "rebate_paid_usd": "exness_clients_missing_rebate_amount",
        "net_after_rebate_usd": "missing_component",
    }
    assert res["clock_and_basis"]["broker_clock"] == "UTC"
    blob = json.dumps(res)
    for leaked in ("99887766", "11112222", "55443322", "deadbeef", "secret_code", "p@example.invalid"):
        assert leaked not in blob


def test_exness_api_computes_net_from_clients_tiers_and_raises_on_401():
    def fake_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=25.0):
        assert "approvals/history" not in url
        if url.endswith("/api/auth/"):
            return 200, {"token": "jwt-ok"}
        if "/api/reports/rewards/" in url:
            return 200, {
                "data": [
                    {"reward_date": "2026-12-10", "reward_usd": 200.0},
                    {"reward_date": "2026-12-11", "reward_usd": 100.0},
                ],
                "totals": {"count": 2, "reward_usd": 300.0},
            }
        if "/api/v2/autorebates/groups/" in url:
            return 200, {
                "data": [
                    {"group_id": 10, "group_title": "Auto 30", "group_type": "AUTO", "rebate_period": "DAILY", "rebate_percent": 0},
                    {"group_id": 20, "group_title": "Manual 10", "group_type": "MANUAL", "rebate_period": "DAILY", "rebate_percent": 0},
                ]
            }
        if "/api/v2/autorebates/clients/" in url:
            return 200, {
                "data": [
                    {"group_id": 10, "group_title": "Auto 30", "rebate_percent": 0, "rebate_size": {"min": 30, "max": 30}, "reward_usd": 150.0, "processed_rebate_usd": 45.0},
                    {"group_id": 20, "group_title": "Manual 10", "rebate_percent": 0, "rebate_size": {"min": 10, "max": 10}, "reward_usd": 100.0, "processed_rebate_usd": 10.0},
                ],
                "totals": {"count": 2},
            }
        raise AssertionError(url)

    res = br.collect_exness_api(
        "2026-12",
        env={"EXNESS_PARTNER_EMAIL": "p@example.invalid", "EXNESS_PARTNER_PASSWORD": "pw"},
        http_json=fake_http,
    )
    assert res["gross_commission_usd"] == 300.0
    assert res["rebate_paid_usd"] == 55.0
    assert res["net_after_rebate_usd"] == 245.0
    assert "reasons" not in res
    assert res["checks"]["tiers_match_total"] is True
    assert res["checks"]["rewards_minus_clients_gross_usd"] == 50.0
    assert res["gross_without_rebate_group_usd"] == 50.0
    assert res["by_rebate_size"]["30%"]["rebate_paid_usd"] == 45.0
    assert res["by_rebate_size"]["10%"]["rebate_paid_usd"] == 10.0
    assert res["by_group_type"]["AUTO"]["rebate_paid_usd"] == 45.0
    assert res["by_group_type"]["MANUAL"]["rebate_paid_usd"] == 10.0

    # Auth 401 -> LoginNeeded
    with pytest.raises(br.LoginNeeded):
        br.collect_exness_api(
            "2026-12",
            env={"EXNESS_PARTNER_EMAIL": "p@example.invalid", "EXNESS_PARTNER_PASSWORD": "bad"},
            http_json=lambda m, u, **kw: (401, {"detail": "unauthorized"}),
        )


def test_exness_api_zero_rows_and_missing_creds():
    assert br.collect_exness_api("2026-12", env={}) is None
    res = br.collect_exness_api(
        "2026-12",
        env={"EXNESS_PARTNER_EMAIL": "p@example.invalid", "EXNESS_PARTNER_PASSWORD": "pw"},
        http_json=lambda m, u, **kw: (
            (200, {"token": "jwt-0"}) if u.endswith("/api/auth/")
            else (200, {"data": [], "totals": {"count": 0}})
        ),
    )
    assert res["gross_commission_usd"] == 0.0
    assert res["rebate_paid_usd"] == 0.0
    assert res["net_after_rebate_usd"] == 0.0
    assert res["source"] == "exness_partner_api"


def test_xm_api_tier1a_summary_and_tier1b_direct_fallback():
    # Tier-1a localhost summary with unavailable paid_rebate object -> rebate None
    def t1a_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=15.0):
        assert "/internal/sompong/partner/summary?" in url
        assert headers == {"Authorization": "Bearer test-internal"}
        return 200, {"broker": "xm", "commission": 412.75, "paid_rebate": {"value": None, "note": "not in the API"}}

    r1 = br.collect_xm_api(
        "2026-12",
        env={"SOMPONG_INTERNAL_KEY": "test-internal", "LUNAR_PARTNER_API_URL": "http://127.0.0.1:3011"},
        http_json=t1a_http,
    )
    assert r1["gross_commission_usd"] == 412.75
    assert r1["rebate_paid_usd"] is None
    assert r1["net_after_rebate_usd"] is None
    assert r1["source"] == "xm_partner_api"
    assert r1["reasons"]["rebate_paid_usd"] == "rebate_not_in_xm_api"

    # Tier-1a unreachable -> falls back to Tier-1b direct XM_API_TOKEN
    def t1b_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=15.0):
        if "127.0.0.1:3011" in url:
            raise OSError("partner_http_error")
        assert "/trader-statistics/trades?" in url
        assert headers == {"Authorization": "Bearer test-xm"}
        return 200, [
            {"commission": 15.25, "closeTime": "2026-12-03T12:00:00"},
            {"commission": 24.75, "closeTime": "2026-12-20T18:00:00"},
        ]

    r2 = br.collect_xm_api(
        "2026-12",
        env={"SOMPONG_INTERNAL_KEY": "test-internal", "XM_API_TOKEN": "test-xm"},
        http_json=t1b_http,
    )
    assert r2["gross_commission_usd"] == 40.0
    assert r2["rebate_paid_usd"] is None
    assert r2["data_as_of"] == "2026-12-20"
    assert r2["source"] == "xm_partner_api"


def test_xm_tier1_preserved_when_tier2_browser_needs_login_and_api_only_flag(monkeypatch, capsys):
    cfg = br.load_config()["brokers"]["xm"]
    api_xm = {
        "gross_commission_usd": 200.0,
        "rebate_paid_usd": None,
        "net_after_rebate_usd": None,
        "data_as_of": "2026-12-28",
        "period_from": "2026-12-01",
        "period_to": "2026-12-31",
        "source": "xm_partner_api",
        "reasons": {"rebate_paid_usd": "rebate_not_in_xm_api", "net_after_rebate_usd": "missing_component"},
    }

    @contextmanager
    def ok_lock(key, purpose):
        yield

    # Tier-2 LoginNeeded must NOT abort Tier-1 REST output!
    def login_browser(broker, broker_cfg, month):
        raise br.LoginNeeded("login_needed")

    merged_fail = br.collect_broker(
        "xm",
        cfg,
        "2026-12",
        lock_factory=ok_lock,
        browser_fetcher=login_browser,
        api_fetcher=lambda b, m: dict(api_xm),
        api_only=False,
    )
    assert merged_fail["gross_commission_usd"] == 200.0
    assert merged_fail["rebate_paid_usd"] is None
    assert merged_fail["portal_reason"] == "login_needed"
    assert merged_fail["reasons"]["rebate_paid_usd"] == "rebate_not_in_xm_api_and_portal_login_needed"

    # Tier-2 specific failure reason (e.g. lock_held / period_not_applied) is preserved too!
    class HomeLockHeld(Exception):
        pass

    @contextmanager
    def busy_lock(key, purpose):
        raise HomeLockHeld("busy")
        yield  # pragma: no cover

    merged_busy = br.collect_broker(
        "xm",
        cfg,
        "2026-12",
        lock_factory=busy_lock,
        browser_fetcher=lambda *a: None,
        api_fetcher=lambda b, m: dict(api_xm),
        api_only=False,
    )
    assert merged_busy["portal_reason"] == "lock_held"
    assert merged_busy["reasons"]["rebate_paid_usd"] == "rebate_not_in_xm_api_and_portal_lock_held"

    # Tier-2 succeeds -> merges rebate_paid_usd and computes net_after_rebate_usd!
    merged_ok = br.collect_broker(
        "xm",
        cfg,
        "2026-12",
        lock_factory=ok_lock,
        browser_fetcher=lambda b, c, m: ("https://mypartners.xm.com/#/reports/traders-trades", XM_OK_HTML),
        api_fetcher=lambda b, m: dict(api_xm),
        api_only=False,
    )
    assert merged_ok["gross_commission_usd"] == 200.0
    assert merged_ok["rebate_paid_usd"] == 234.56  # from XM_OK_HTML
    assert merged_ok["net_after_rebate_usd"] == -34.56
    assert "reasons" not in merged_ok

    # CLI --api-only never touches browser and returns API result
    monkeypatch.setattr(br, "_collect_exness_api_range", lambda *a, **kw: {
        "gross_commission_usd": 88.0,
        "rebate_paid_usd": None,
        "net_after_rebate_usd": None,
        "data_as_of": "2026-12-28",
        "period_from": "2026-12-01",
        "period_to": "2026-12-31",
        "source": "exness_partner_api",
        "reasons": {"rebate_paid_usd": "rebate_not_in_exness_api", "net_after_rebate_usd": "missing_component"},
    })
    monkeypatch.setattr(br, "_default_browser_fetcher", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("browser called")))
    rc = br.main(["--month", "2026-12", "--broker", "exness", "--api-only"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["exness"]["gross_commission_usd"] == 88.0
    assert out["exness"]["source"] == "exness_partner_api"


def test_exness_api_never_returns_early_on_summary_without_rebate():
    # Direct API MUST run even when 127.0.0.1:3011 summary is configured!
    seen_urls: list[str] = []

    def direct_wins_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=25.0):
        seen_urls.append(url)
        if url.endswith("/api/auth/"):
            return 200, {"token": "jwt-ok"}
        if "/api/reports/rewards/" in url:
            return 200, {"data": [{"reward_date": "2026-12-10", "reward_usd": 100.0}], "totals": {"count": 1, "reward_usd": 100.0}}
        if "/api/v2/autorebates/groups/" in url:
            return 200, {"data": [{"group_id": 1, "group_title": "Auto 30", "group_type": "AUTO", "rebate_period": "DAILY", "rebate_percent": 0}]}
        if "/api/v2/autorebates/clients/" in url:
            return 200, {"data": [{"group_id": 1, "group_title": "Auto 30", "rebate_percent": 0, "rebate_size": {"min": 30, "max": 30}, "reward_usd": 100.0, "processed_rebate_usd": 30.0}], "totals": {"count": 1}}
        raise AssertionError(url)

    r1 = br.collect_exness_api(
        "2026-12",
        env={
            "SOMPONG_INTERNAL_KEY": "test-internal",
            "LUNAR_PARTNER_API_URL": "http://127.0.0.1:3011",
            "EXNESS_PARTNER_EMAIL": "p@example.invalid",
            "EXNESS_PARTNER_PASSWORD": "pw",
        },
        http_json=direct_wins_http,
    )
    assert r1["gross_commission_usd"] == 100.0
    assert r1["rebate_paid_usd"] == 30.0
    assert r1["net_after_rebate_usd"] == 70.0
    assert all("127.0.0.1:3011" not in u for u in seen_urls)

    # When direct API fails, summary acts as gross-only fallback carrying the direct error reason.
    def direct_fail_summary_ok(method: str, url: str, *, headers=None, json_body=None, timeout_s=25.0):
        if "/api/auth/" in url:
            raise OSError("partner_http_error")
        if "/internal/sompong/partner/summary?" in url:
            return 200, {"broker": "exness", "commission": 321.5}
        raise AssertionError(url)

    r2 = br.collect_exness_api(
        "2026-12",
        env={
            "SOMPONG_INTERNAL_KEY": "test-internal",
            "EXNESS_PARTNER_EMAIL": "p@example.invalid",
            "EXNESS_PARTNER_PASSWORD": "pw",
        },
        http_json=direct_fail_summary_ok,
    )
    assert r2["gross_commission_usd"] == 321.5
    assert r2["rebate_paid_usd"] is None
    assert r2["direct_api_reason"] == "exness_api_unreachable"
    assert r2["reasons"]["rebate_paid_usd"] == "rebate_not_in_exness_api_and_exness_api_unreachable"


def test_exness_daily_sum_equals_month_and_tiers_sum_to_total():
    # 100% synthetic data spanning all 6 tiers (0/10/20/30/35/50%) across 31 December days.
    tier_defs = [
        (1, "G0", "MANUAL", 0, 10.0, 0.0),
        (2, "G10", "MANUAL", 10, 20.0, 2.0),
        (3, "G20", "AUTO", 20, 30.0, 6.0),
        (4, "G30", "AUTO", 30, 40.0, 12.0),
        (5, "G35", "AUTO", 35, 20.0, 7.0),
        (6, "G50", "AUTO", 50, 10.0, 5.0),
    ]
    groups = [
        {"group_id": gid, "group_title": title, "group_type": gtype, "rebate_period": "DAILY", "rebate_percent": 0}
        for gid, title, gtype, _pct, _g, _r in tier_defs
    ]
    by_day_rewards: dict[str, list[dict]] = {}
    by_day_clients: dict[str, list[dict]] = {}
    for d in range(1, 32):
        day = f"2026-12-{d:02d}"
        by_day_rewards[day] = [{"reward_date": day, "reward_usd": 130.0}]
        by_day_clients[day] = [
            {"group_id": gid, "group_title": title, "rebate_percent": 0, "rebate_size": {"min": pct, "max": pct}, "reward_usd": g, "processed_rebate_usd": r}
            for gid, title, _gtype, pct, g, r in tier_defs
        ]

    def fake_docker(p_from: str, p_to: str) -> dict:
        r_rows = [r for day, rows in by_day_rewards.items() if p_from <= day <= p_to for r in rows]
        c_rows = [c for day, rows in by_day_clients.items() if p_from <= day <= p_to for c in rows]
        r_sum = round(sum(r["reward_usd"] for r in r_rows), 2)
        return {
            "ok": True,
            "rewards_rows": r_rows,
            "rewards_totals": {"count": len(r_rows), "reward_usd": r_sum},
            "rewards_complete": True,
            "groups_ok": True,
            "groups_status": 200,
            "groups_rows": groups,
            "clients_rows": c_rows,
            "clients_totals": {"count": len(c_rows)},
            "clients_complete": True,
        }

    month_res = br._collect_exness_api_range("2026-12-01", "2026-12-31", docker_fetcher=fake_docker)
    assert month_res["gross_commission_usd"] == 4030.0  # 31 * 130
    assert month_res["rebate_paid_usd"] == 992.0  # 31 * 32
    assert month_res["net_after_rebate_usd"] == 3038.0
    assert month_res["checks"]["tiers_match_total"] is True
    assert month_res["checks"]["rewards_count_match"] is True
    assert month_res["checks"]["clients_count_match"] is True
    assert month_res["gross_without_rebate_group_usd"] == month_res["checks"]["rewards_minus_clients_gross_usd"]
    assert month_res["gross_without_rebate_group_usd"] == 0.0
    assert round(sum(t["rebate_paid_usd"] for t in month_res["tiers"]), 2) == month_res["rebate_paid_usd"]
    assert round(sum(v["rebate_paid_usd"] for v in month_res["by_rebate_size"].values()), 2) == month_res["rebate_paid_usd"]
    assert set(month_res["by_rebate_size"].keys()) == {"0%", "10%", "20%", "30%", "35%", "50%"}

    daily_gross = 0.0
    daily_rebate = 0.0
    daily_net = 0.0
    for d in range(1, 32):
        day = f"2026-12-{d:02d}"
        dr = br._collect_exness_api_range(day, day, docker_fetcher=fake_docker)
        daily_gross += dr["gross_commission_usd"]
        daily_rebate += dr["rebate_paid_usd"]
        daily_net += dr["net_after_rebate_usd"]
    assert round(daily_gross, 2) == month_res["gross_commission_usd"]
    assert round(daily_rebate, 2) == month_res["rebate_paid_usd"]
    assert round(daily_net, 2) == month_res["net_after_rebate_usd"]


def test_exness_fail_closed_on_truncated_mismatch_and_empty_with_gross():
    trunc = br._exness_aggregate_direct(
        "2026-12-01", "2026-12-31",
        [{"reward_date": "2026-12-01", "reward_usd": 100.0}], {"count": 1, "reward_usd": 100.0},
        [], [{"group_id": 1, "rebate_size": {"min": 30, "max": 30}, "reward_usd": 100.0, "processed_rebate_usd": 30.0}],
        {"count": 2},
        clients_complete=True,
    )
    assert trunc["rebate_paid_usd"] is None
    assert trunc["net_after_rebate_usd"] is None
    assert trunc["reasons"]["rebate_paid_usd"] == "exness_clients_truncated_or_count_mismatch"

    empty_with_gross = br._exness_aggregate_direct(
        "2026-12-01", "2026-12-31",
        [{"reward_date": "2026-12-01", "reward_usd": 100.0}], {"count": 1, "reward_usd": 100.0},
        [], [], {"count": 0},
    )
    assert empty_with_gross["rebate_paid_usd"] is None
    assert empty_with_gross["reasons"]["rebate_paid_usd"] == "exness_clients_empty_with_nonzero_gross"

    reward_mismatch = br._exness_aggregate_direct(
        "2026-12-01", "2026-12-31",
        [{"reward_date": "2026-12-01", "reward_usd": 90.0}], {"count": 1, "reward_usd": 100.0},
        [], [], {"count": 0},
    )
    assert reward_mismatch["gross_commission_usd"] is None
    assert reward_mismatch["reasons"]["gross_commission_usd"] == "exness_rewards_total_mismatch"


def test_xm_lot_rebate_stats_daily_equals_month_and_campaign_reconcile():
    # Include integer columns (active traders/clients) to prove they stay out of the sum check.
    headers = [
        "ช่วงเวลา", "นักเทรดที่ใช้งาน", "ลูกค้าที่ใช้งาน",
        "Lots", "ค่าคอมรีเบตสำหรับนักเทรด", "คอมมิชชั่นซับแอฟฟิลิเอท", "การปรับค่า", "คอมมิชชั่นรวม",
    ]
    body = []
    for d in range(1, 32):
        # 5-decimal rows; raw sum matches 2-decimal footer within 0.005 * 31 + 0.005 = 0.16
        body.append([f"{d:02d}/12/2026", "5", "4", "1.50032", "3.00064", "0.50000", "0.00000", "9.99968"])
    # Intentional real-world rounding drift: lots diff +0.01, rebate diff +0.02, total diff -0.01
    footer = [["รวม", "12", "10", "46.50", "93.00", "15.50", "0.00", "310.00"]]

    month_stats = br.parse_xm_lot_rebate_stats_table(headers, body, footer, period_from="2026-12-01", period_to="2026-12-31")
    assert month_stats["gross_commission_usd"] == 310.0
    assert month_stats["rebate_paid_usd"] == 93.0
    assert month_stats["net_after_rebate_usd"] == 217.0
    assert month_stats["gross_source"] == "xm_portal_lot_rebate_statistics"
    assert month_stats["portal_lot_stats"]["footer_match"] is True
    assert month_stats["portal_lot_stats"]["daily_count"] == 31
    assert month_stats["checks"]["tolerance_usd"] == 0.16
    assert month_stats["clock_and_basis"]["broker_clock"] == "EET"
    # Month figures come from the broker's footer (not rounded sum of rounded rows).
    assert month_stats["portal_lot_stats"]["lots"] == 46.5
    assert month_stats["portal_lot_stats"]["rebate_paid_usd"] == 93.0
    assert month_stats["portal_lot_stats"]["total_commission_usd"] == 310.0

    # Exact 2-decimal daily rows equal month cleanly.
    exact_body = [[f"{d:02d}/12/2026", "5", "4", "1.50", "3.00", "0.50", "0.00", "10.00"] for d in range(1, 32)]
    exact_month = br.parse_xm_lot_rebate_stats_table(headers, exact_body, footer, period_from="2026-12-01", period_to="2026-12-31")
    daily_rebate = 0.0
    daily_total = 0.0
    for d in range(1, 32):
        day = f"2026-12-{d:02d}"
        row = exact_body[d - 1]
        ds = br.parse_xm_lot_rebate_stats_table(headers, [row], [["รวม", "5", "4", *row[3:]]], period_from=day, period_to=day)
        daily_rebate += ds["rebate_paid_usd"]
        daily_total += ds["portal_lot_stats"]["total_commission_usd"]
    assert round(daily_rebate, 2) == exact_month["rebate_paid_usd"]
    assert round(daily_total, 2) == exact_month["portal_lot_stats"]["total_commission_usd"]

    # Footer off by 1.00 MUST still fail closed (well outside 0.16 tolerance).
    bad_footer = br.parse_xm_lot_rebate_stats_table(
        headers, body, [["รวม", "12", "10", "46.50", "92.00", "15.50", "0.00", "310.00"]],
        period_from="2026-12-01", period_to="2026-12-31",
    )
    assert bad_footer["rebate_paid_usd"] is None
    assert bad_footer["gross_commission_usd"] is None
    assert bad_footer["reasons"]["rebate_paid_usd"] == "daily_sum_mismatch_footer"

    # traders-trades: คอมมิชชั่นรวม = GROSS, ค่าคอมรีเบตสำหรับนักเทรด = REBATE, แอฟฟิลิเอตคอมฯ = NET!
    tt_headers = ["แคมเปญ", "เวลาปิด", "Lots", "แอฟฟิลิเอตคอมฯ", "ค่าคอมรีเบตสำหรับนักเทรด", "คอมมิชชั่นรวม"]
    tt_rows = [
        ["Camp A", "05/12/2026 10:00", "1.0", "14.00", "6.00", "20.00"],
        ["Camp B", "06/12/2026 11:00", "2.0", "28.00", "12.00", "40.00"],
    ]
    tt_ok = br.parse_xm_traders_trades_rows(
        tt_headers, tt_rows, [["รวม", "", "3.0", "42.00", "18.00", "60.00"]],
        period_from="2026-12-01", period_to="2026-12-31", complete=True, reported_total_rows=2,
    )
    assert tt_ok["ok"] is True
    assert tt_ok["gross_commission_usd"] == 60.0
    assert tt_ok["rebate_paid_usd"] == 18.0
    assert tt_ok["net_after_rebate_usd"] == 42.0
    assert tt_ok["identity_check_ok"] is True
    assert tt_ok["tiers_match_total"] is True
    assert tt_ok["by_campaign"]["Camp A"]["gross_commission_usd"] == 20.0
    assert tt_ok["by_campaign"]["Camp A"]["rebate_paid_usd"] == 6.0
    assert tt_ok["by_campaign"]["Camp A"]["net_after_rebate_usd"] == 14.0
    assert tt_ok["by_campaign"]["Camp B"]["net_after_rebate_usd"] == 28.0

    # Broken gross - rebate != net fails closed.
    tt_bad_id = br.parse_xm_traders_trades_rows(
        tt_headers, [["Camp A", "05/12/2026 10:00", "1.0", "10.00", "6.00", "20.00"]], [],
        period_from="2026-12-01", period_to="2026-12-31", complete=True, reported_total_rows=1,
    )
    assert tt_bad_id["ok"] is False and tt_bad_id["reason"] == "traders_trades_identity_mismatch"

    disabled_cfg = br.load_config()["brokers"]["xm"]
    assert disabled_cfg["fetch_campaign_breakdown"] is False

    # End-to-end merge: matching API gross (310.01 vs 310.00 <= 0.16) gives exact net.
    @contextmanager
    def ok_lock(key, purpose):
        yield

    tt_disabled = {"ok": False, "reason": "disabled_too_many_pages", "by_campaign": None, "by_date": None}
    merged_ok = br.collect_broker(
        "xm",
        disabled_cfg,
        "2026-12",
        lock_factory=ok_lock,
        browser_fetcher=lambda b, c, m: {"kind": "xm_portal_v2", "url": "https://mypartners.xm.com/#/reports/lot-rebate-statistics", "lot_stats": month_stats, "traders_trades": tt_disabled},
        api_fetcher=lambda b, m: {"gross_commission_usd": 310.01, "rebate_paid_usd": None, "net_after_rebate_usd": None, "data_as_of": "2026-12-31", "period_from": "2026-12-01", "period_to": "2026-12-31", "source": "xm_partner_api"},
    )
    assert merged_ok["gross_commission_usd"] == 310.01
    assert merged_ok["rebate_paid_usd"] == 93.0
    assert merged_ok["net_after_rebate_usd"] == 217.01
    assert merged_ok["portal_reconciliation"]["matches_portal_total_vs_gross"] is True
    assert merged_ok["by_campaign"] is None
    assert merged_ok["by_campaign_reason"] == "disabled_too_many_pages"

    # API gross differing from portal total beyond tolerance -> net MUST be null!
    merged_mismatch = br.collect_broker(
        "xm",
        disabled_cfg,
        "2026-12",
        lock_factory=ok_lock,
        browser_fetcher=lambda b, c, m: {"kind": "xm_portal_v2", "url": "https://mypartners.xm.com/#/reports/lot-rebate-statistics", "lot_stats": month_stats, "traders_trades": tt_disabled},
        api_fetcher=lambda b, m: {"gross_commission_usd": 403.0, "rebate_paid_usd": None, "net_after_rebate_usd": None, "data_as_of": "2026-12-31", "period_from": "2026-12-01", "period_to": "2026-12-31", "source": "xm_partner_api"},
    )
    assert merged_mismatch["net_after_rebate_usd"] is None
    assert merged_mismatch["portal_reconciliation"]["matches_portal_total_vs_gross"] is False
    assert merged_mismatch["reasons"]["net_after_rebate_usd"] == "xm_api_gross_mismatch_portal_total"


def test_xm_report_snapshot_ignores_period_select_before_table():
    # Prove _report_snapshot JS only inspects <table> with >=1 tbody row, ignoring a preceding <select>.
    class _FakeDomPage:
        def __init__(self, has_table: bool, row_count: int, text: str = ""):
            self.has_table = has_table
            self.row_count = row_count
            self.text = text
            self.last_js = ""

        def evaluate(self, js: str) -> str:
            self.last_js = js
            assert "period-picker-filter__display" not in js
            assert "report-summary" not in js
            assert "querySelector('table')" in js
            assert "tbody tr" in js
            if not self.has_table or self.row_count == 0:
                return ""
            return self.text

    # Before button pressed: select exists before table, no table yet -> ""
    before_page = _FakeDomPage(has_table=False, row_count=0)
    assert br._report_snapshot(before_page) == ""
    # Empty table header only (0 tbody rows) -> still ""
    empty_tbl_page = _FakeDomPage(has_table=True, row_count=0, text="header")
    assert br._report_snapshot(empty_tbl_page) == ""
    # After report renders (tbody tr present) -> table text, triggers _wait_for_report_change True!
    after_page = _FakeDomPage(has_table=True, row_count=31, text="01/12/2026 1.50 3.00")
    assert br._report_snapshot(after_page) == "01/12/2026 1.50 3.00"
    assert br._report_snapshot(after_page) != br._report_snapshot(before_page)


def test_xm_period_option_and_cli_from_to_validation(monkeypatch, capsys):
    from datetime import date as _date

    assert br._xm_period_option("2026-12-01", "2026-12-31", custom_val="6", today_eet=_date(2027, 1, 1)) == ("preset", "2")
    assert br._xm_period_option("2027-01-01", "2027-01-31", custom_val="6", today_eet=_date(2027, 1, 1)) == ("preset", "1")
    assert br._xm_period_option("2026-12-15", "2026-12-15", custom_val="6", today_eet=_date(2027, 1, 1)) == ("custom", "6")

    assert br.main([]) == 2
    assert br.main(["--from", "2026-12-01"]) == 2
    assert br.main(["--month", "2026-12", "--from", "2026-12-01", "--to", "2026-12-02"]) == 2
    assert br.main(["--from", "2026-12-10", "--to", "2026-12-05"]) == 2

    monkeypatch.setattr(br, "_collect_exness_api_range", lambda pf, pt, **kw: {
        "gross_commission_usd": 50.0,
        "rebate_paid_usd": 15.0,
        "net_after_rebate_usd": 35.0,
        "data_as_of": pt,
        "period_from": pf,
        "period_to": pt,
        "source": "exness_partner_api",
    })
    assert br.main(["--from", "2026-12-05", "--to", "2026-12-05", "--broker", "exness", "--api-only"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["exness"]["period_from"] == "2026-12-05"
    assert out["exness"]["net_after_rebate_usd"] == 35.0


def test_collect_month_api_only_partial_login_needed_and_all_login_needed():
    def partial_fetcher(broker: str, month: str):
        if broker == "xm":
            raise br.LoginNeeded("login_needed")
        return {
            "gross_commission_usd": 77.0,
            "rebate_paid_usd": None,
            "net_after_rebate_usd": None,
            "data_as_of": "2026-12-28",
            "period_from": "2026-12-01",
            "period_to": "2026-12-31",
            "source": "exness_partner_api",
            "reasons": {"rebate_paid_usd": "rebate_not_in_exness_api", "net_after_rebate_usd": "missing_component"},
        }

    partial = br.collect_month("2026-12", brokers=("xm", "exness"), api_fetcher=partial_fetcher, api_only=True)
    assert partial["exness"]["gross_commission_usd"] == 77.0
    assert partial["xm"]["gross_commission_usd"] is None
    assert partial["xm"]["reasons"]["gross_commission_usd"] == "login_needed"

    def all_fail(broker: str, month: str):
        raise br.LoginNeeded("login_needed")

    with pytest.raises(br.LoginNeeded):
        br.collect_month("2026-12", brokers=("xm", "exness"), api_fetcher=all_fail, api_only=True)
