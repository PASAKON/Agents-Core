#!/usr/bin/env python3
"""XM Partner Area, READ-ONLY: for one MT4/MT5 account and a date range, print
  (a) the account's plan row from #/auto-rebate/report (plan, added-to-plan date, lots, commission, trader rebate)
  (b) per-close-day sums from #/reports/traders-trades (lots, affiliate commission, trader rebate).
Needs: Chrome 'xm-partners' Browser Home on CDP 127.0.0.1:9286 (winbox), already signed in. Never logs in.
Usage: python scripts/browser/xm_account_rebate.py <mt_id> <D1 DD/MM/YYYY> <D2 DD/MM/YYYY>
Output is JSON on stdout; amounts are USD. Does not write a file. Treat output as client data.
Measured 2026-12-09 task-f7d2815a. Tested only for D1/D2 in the current year, D2 in the current month.
"""
import sys, json, re, collections
from playwright.sync_api import sync_playwright
CDP = "http://127.0.0.1:9286"; BASE = "https://mypartners.xm.com/"
TH = ["ม.ค.","ก.พ.","มี.ค.","เม.ย.","พ.ค.","มิ.ย.","ก.ค.","ส.ค.","ก.ย.","ต.ค.","พ.ย.","ธ.ค."]
ROWS = r"""()=>[...document.querySelectorAll('tbody tr')].map(r=>[...r.querySelectorAll('td')].map(c=>c.innerText.replace(/[\u202a\u202c]/g,'').trim().replace(/\s+/g,' ')))"""
usd = lambda s: float(s.replace('$','').replace(',','') or 0)

def wake_page(pg) -> None:
    """Wake a stalled/backgrounded Chrome tab before navigating or querying."""
    cdp = None
    try:
        cdp = pg.context.new_cdp_session(pg)
    except Exception:
        return
    try:
        for method in ("Page.enable", "Runtime.runIfWaitingForDebugger", "Page.bringToFront"):
            try:
                cdp.send(method)
            except Exception:
                pass
    finally:
        try:
            cdp.detach()
        except Exception:
            pass


def goto(pg, route, wait=3000):
    pg.goto(BASE + route, wait_until="domcontentloaded"); pg.wait_for_timeout(wait)

def pick_range(pg, custom, d1, d2):
    """custom = option value of 'กำหนดเอง' (6 on auto-rebate/report, 3 on traders-trades)."""
    (a, am, ay), (b, bm, by) = [tuple(map(int, x.split('/'))) for x in (d1, d2)]
    pg.select_option("select.period-picker-filter__display", custom); pg.wait_for_timeout(600)
    pg.locator("ux-dialog input").click(); pg.wait_for_timeout(600)
    cont = pg.locator(".date-picker__calendar-container")
    cont.nth(0).locator("select").nth(0).select_option(label=TH[am-1] + " ")
    cell = lambda c, d: cont.nth(c).locator("td.date-picker__calendar-day-number:not(.date-picker__calendar-day-number--not-in-month)").filter(has_text=re.compile(r"^\s*%d\s*$" % d)).first
    cell(0, a).click(force=True); pg.wait_for_timeout(300)
    if (bm, by) == (am, ay):
        cell(0, b).click(force=True)
    else:
        for _ in range(14):
            cur = cont.nth(1).locator("select").nth(0).evaluate("e=>e.selectedOptions[0].text.trim()")
            if cur == TH[bm-1]: break
            cont.nth(1).locator("button.date-picker__arrow-button").last.click(force=True); pg.wait_for_timeout(200)
        cell(1, b).click(force=True)
    pg.wait_for_timeout(300)
    pg.locator("button.date-picker__button.btn-red").click(force=True); pg.wait_for_timeout(500)
    pg.locator("button.period-modal-decision-holder__button--confirm").click(force=True); pg.wait_for_timeout(800)

def main(acc, d1, d2):
    out = {}
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(CDP); pg = b.contexts[0].new_page()
        try:
            wake_page(pg)
            # cold load first and wait: the SPA bounces a cold hash route back to '#/'
            pg.goto(BASE + "#/reports/trader-list/real", wait_until="domcontentloaded"); pg.wait_for_timeout(8000)
            if "login" in pg.evaluate("location.hash"): sys.exit("SIGNED OUT - open a relay-login request, never type credentials")
            goto(pg, "#/auto-rebate/report")
            pick_range(pg, "6", d1, d2); pg.fill("#labeled-element3", acc)
            pg.click('button:has-text("สร้างรายงาน")'); pg.wait_for_timeout(4500)
            r = pg.evaluate(ROWS)
            keys = ["client_id","mt_id","plan","campaign","country","added_to_plan","registered","activated","account_type","lots","affiliate_comm","trader_rebate","total_comm"]
            out["plan_row"] = dict(zip(keys, r[0][1:])) if r else None
            goto(pg, "#/reports/traders-trades")
            pick_range(pg, "3", d1, d2); pg.fill("#mt4IdSelect", acc)
            pg.click('button:has-text("สร้างรายงาน")'); pg.wait_for_timeout(6000)
            day = collections.OrderedDict()
            for t in pg.evaluate(ROWS):
                if len(t) < 16: continue
                k = t[7][:10]  # close time (EET) dd/mm/yyyy
                d = day.setdefault(k, {"trades": 0, "lots": 0.0, "affiliate_comm": 0.0, "campaign_rebate": 0.0, "trader_rebate": 0.0})
                d["trades"] += 1; d["lots"] += float(t[12]); d["affiliate_comm"] += usd(t[13]); d["campaign_rebate"] += usd(t[14]); d["trader_rebate"] += usd(t[15])
            out["per_close_day_eet"] = day
        finally:
            pg.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    if len(sys.argv) != 4: sys.exit(__doc__)
    main(*sys.argv[1:])
