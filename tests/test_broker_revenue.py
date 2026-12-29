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

        def click(self) -> None:
            if self._on_click:
                self._on_click()

        def inner_text(self) -> str:
            return ""

    class _FakePage:
        def __init__(self, *, confirm_count: int = 1, gen_count: int = 1):
            self._confirm = confirm_count
            self._gen = gen_count
            self._snap = "before"

        def select_option(self, sel: str, val: str) -> None:
            pass

        def wait_for_timeout(self, ms: int) -> None:
            pass

        def evaluate(self, js: str) -> str:
            return self._snap

        def locator(self, sel: str) -> _FakeLoc:
            if "confirm" in sel:
                return _FakeLoc(self._confirm)
            if "สร้างรายงาน" in sel:
                return _FakeLoc(self._gen, on_click=lambda: setattr(self, "_snap", "after"))
            return _FakeLoc(1)

    with pytest.raises(br.PeriodNotApplied):
        br._apply_xm_period(_FakePage(confirm_count=0), {"custom_period_value": "3"}, "2026-12-01", "2026-12-31")
    with pytest.raises(br.PeriodNotApplied):
        br._apply_xm_period(_FakePage(gen_count=0), {"custom_period_value": "3"}, "2026-12-01", "2026-12-31")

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
    monkeypatch.setattr(br, "collect_xm_api", lambda month: None)
    monkeypatch.setattr(br, "collect_exness_api", lambda month: None)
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


def test_exness_api_pagination_date_filter_no_pii_and_rebate_null():
    calls: list[str] = []

    def fake_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=25.0):
        calls.append(f"{method} {url}")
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
                # Out-of-month row must be filtered out defensively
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
        if "/api/v2/autorebates/approvals/history/" in url:
            return 404, {"detail": "not found"}
        raise AssertionError(url)

    res = br.collect_exness_api(
        "2026-12",
        env={"EXNESS_PARTNER_EMAIL": "p@example.invalid", "EXNESS_PARTNER_PASSWORD": "pw"},
        http_json=fake_http,
    )
    assert res is not None
    # 499 * 10.50 + 20.25 = 5239.50 + 20.25 = 5259.75
    assert res["gross_commission_usd"] == 5259.75
    assert res["rebate_paid_usd"] is None
    assert res["net_after_rebate_usd"] is None
    assert res["data_as_of"] == "2026-12-28"
    assert res["source"] == "exness_partner_api"
    assert res["reasons"] == {
        "rebate_paid_usd": "rebate_not_in_exness_api",
        "net_after_rebate_usd": "missing_component",
    }
    blob = json.dumps(res)
    for leaked in ("99887766", "11112222", "55443322", "deadbeef", "secret_code", "p@example.invalid"):
        assert leaked not in blob


def test_exness_api_computes_net_from_dated_approvals_and_raises_on_401():
    def fake_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=25.0):
        if url.endswith("/api/auth/"):
            return 200, {"token": "jwt-ok"}
        if "/api/reports/rewards/" in url:
            return 200, {"data": [{"reward_date": "2026-12-10", "reward_usd": 300.0}]}
        if "/api/v2/autorebates/approvals/history/" in url:
            return 200, {
                "data": [
                    {"approved_at": "2026-12-12T10:00:00Z", "processed_rebate_usd": 45.5},
                    {"approved_at": "2026-11-30T23:59:59Z", "processed_rebate_usd": 99.0},
                    {"approved_at": "2026-12-15T10:00:00Z"},  # no USD field
                ]
            }
        raise AssertionError(url)

    res = br.collect_exness_api(
        "2026-12",
        env={"EXNESS_PARTNER_EMAIL": "p@example.invalid", "EXNESS_PARTNER_PASSWORD": "pw"},
        http_json=fake_http,
    )
    assert res["gross_commission_usd"] == 300.0
    assert res["rebate_paid_usd"] == 45.5
    assert res["net_after_rebate_usd"] == 254.5
    assert "reasons" not in res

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
            else (200, {"data": []})
        ),
    )
    assert res["gross_commission_usd"] == 0.0
    assert res["rebate_paid_usd"] is None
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
    assert merged_fail["reasons"]["rebate_paid_usd"] == "rebate_not_in_xm_api_and_portal_unavailable"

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
    monkeypatch.setattr(br, "collect_exness_api", lambda month: {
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


def test_exness_api_tier1a_summary_and_fallback_to_direct():
    def t1a_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=15.0):
        assert "/internal/sompong/partner/summary?" in url
        assert "broker=exness" in url
        assert headers == {"Authorization": "Bearer test-internal"}
        return 200, {"broker": "exness", "commission": 321.5}

    r1 = br.collect_exness_api(
        "2026-12",
        env={
            "SOMPONG_INTERNAL_KEY": "test-internal",
            "LUNAR_PARTNER_API_URL": "http://127.0.0.1:3011",
            "EXNESS_PARTNER_EMAIL": "p@example.invalid",
            "EXNESS_PARTNER_PASSWORD": "pw",
        },
        http_json=t1a_http,
    )
    assert r1["gross_commission_usd"] == 321.5
    assert r1["rebate_paid_usd"] is None
    assert r1["source"] == "exness_partner_api"
    assert r1["reasons"]["rebate_paid_usd"] == "rebate_not_in_exness_api"

    # Unreachable Tier-1a -> falls through to direct /api/auth/
    def fallback_http(method: str, url: str, *, headers=None, json_body=None, timeout_s=25.0):
        if "127.0.0.1:3011" in url:
            raise OSError("partner_http_error")
        if url.endswith("/api/auth/"):
            return 200, {"token": "jwt-ok"}
        if "/api/reports/rewards/" in url:
            return 200, {"data": [{"reward_date": "2026-12-10", "reward_usd": 55.25}]}
        if "/api/v2/autorebates/approvals/history/" in url:
            return 404, {}
        raise AssertionError(url)

    r2 = br.collect_exness_api(
        "2026-12",
        env={
            "SOMPONG_INTERNAL_KEY": "test-internal",
            "EXNESS_PARTNER_EMAIL": "p@example.invalid",
            "EXNESS_PARTNER_PASSWORD": "pw",
        },
        http_json=fallback_http,
    )
    assert r2["gross_commission_usd"] == 55.25
    assert r2["source"] == "exness_partner_api"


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
