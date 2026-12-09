# REPORT task-f7d2815a

## Summary
Mapped the XM Partner Area report pages read-only for the care agent's A/B rebate question. `#/auto-rebate/report` gives plan, plan-add date and window totals including the rebate credited to the client; `#/reports/traders-trades` gives it per trade. The test account is on MNVIP30 but was added on 2 Nov, after all 14 of its trades (28–29 Oct), so XM credited $0 rebate against $0.98 commission to us. Credit time of day and how a non-MNVIP30 account looks were NOT established (one-account limit).

## What I Observed
- XM Chrome is the "xm-partners" Browser Home on winbox CDP 9286, signed in. 9224 did not answer (the skill's own field note says 9224 is ChatGPT).
- `#/auto-rebate/report`: one row per account; period only sets the window for Lots / commission / rebate; columns include `เทรดเดอร์ได้ถูกเพิ่ม` (plan-add date) and `ค่าคอมรีเบตสำหรับนักเทรด`. No per-day rows.
- `#/reports/traders-trades`: one row per closed trade with close time (EET) and per-trade trader rebate; window follows close time. Sum matches page 1.
- `#/reports/trader-list/real`: plan name and partner code, no amounts, no plan-add date.
- Test account, 1 Oct–9 Dec: 0.14 lots, $0.98 affiliate commission, $0 trader rebate, plan MNVIP30 added 02/11/2026, trades closed 28 and 29 Oct.
- Glossary: auto rebate is transferred by the system straight into the client's MyWallet; no hour given.
- Full per-page detail: `docs/ops/xm-partners/xm-page-map.md`. Account values: private file (not in git).
- A cold load of a hash route bounces to `#/`; load any route first, wait ~8 s, then goto the target. The custom date range needs the picker clicked (typing is ignored).

## Browser Actions
- route: step 5 (text) via CDP/Playwright script on 9286, not claude-in-chrome — the only Chrome connected to that tool was the Mac's (list_connected_browsers showed one macOS browser), which I must not drive; the skill gave the hash routes and selectors.
- steps_used: about 20 scripted runs (no budget given; all read-only, no click on any submit-type control other than `สร้างรายงาน`/apply for filters)
- screenshots_taken: 1 saved to scratchpad (viewport 1264x805), never viewed; the rest read as text via DOM
- pages_visited: #/auto-rebate/report, #/reports/traders-trades, #/reports/trader-list/real, #/reports/lot-rebate-statistics, #/all-time-earnings-breakdown, #/reports/adjustments, #/auto-fund-support, #/campaign-rebate/reporting/{campaign-handler-traders-report,campaign-handler-performance-report,concentrate-affiliate-report}, #/glossary, #/ (menu hrefs read only). No forbidden route opened.

## Replay Script
- path: scripts/browser/xm_account_rebate.py
- covers: plan row + per-close-day sums for one MT id and D1–D2 (DD/MM/YYYY); needs CDP 9286 signed in; stops with "SIGNED OUT" if on login
- brittle: date-picker class names (`date-picker__*`, `period-modal-decision-holder__button--confirm`), `#labeled-element3`, `#mt4IdSelect`, option values 6 vs 3 for custom range; the first run of the combined script returned no row once and worked on the rerun (timing after cold load)

## Files Changed
- docs/ops/xm-partners/xm-page-map.md — page map for the report pages (no client data)
- scripts/browser/xm_account_rebate.py — replay script (read-only)
- REPORT.md — this report
- Outside git, on winbox `C:\Users\passg\mooniex\Work\MoonieXCare\check-2026-12-03\`: `xm-page-map.md` (copy) and `xm-ina-420794379.md` (test-account values). `/opt/MoonieXHQ/Work/...` and `/home/sompong/private/` do not exist on winbox; copy to Contabo and chmod 0600 there. Windows has no 0600.

## Commits
- see `git log` on branch agent/browser_operator-task-f7d2815a (one commit: xm: page map + replay script)

## Issues / Blockers
- Not answered: what TH hour a day's auto-rebate appears; how a non-MNVIP30 account looks; whether an account with trades after the add date shows a non-zero rebate. All need a second account (outside the one-account brief) — COO/CEO to decide.
- The A/B rule in the map is inferred from one account.
- Optional columns on traders-trades (MT4/MT5 ID, คอมมิชชั่นรวม) not switched on; the MT ID filter works without them.
- XM stores times in EET; TH = EET + 5 h now.
- SKILL-OVERRIDE: BROWSER_OPERATOR_Knowledge_XmPartners :: port 9224 :: used 9286 :: 9224 gave no response, 9286 is the xm-partners home (skill field note 2026-11-22).

## Notes for Reviewer
- Page-map file contains no account numbers or amounts; the private file does. Check neither reaches git.
- Tool claude-in-chrome was not used for XM since only the Mac browser was connected.

## Not checked / risk
- Credit timing and non-MNVIP30 look (above); behaviour of the date picker when D1 and D2 are in different years or D1 is more than 12 months back (script tested once, Oct→Dec 2026).
- The classification rule may mislabel an account if XM pays partial rebate for pre-add trades in other cases.

## Skill learning
- WRONG   [BROWSER_OPERATOR_Knowledge_XmPartners §1] : says winbox:9224 is the XM Chrome; 9224 gave no JSON, the XM home answers on 9286 (its own 2026-11-22 field note says so) · evidence: task-f7d2815a curl 127.0.0.1:9224 empty, 9286 lists mypartners.xm.com · fix: put 9286 in §1 and the task template
- MISSING [BROWSER_OPERATOR_Knowledge_XmPartners §3/§4] : `#/auto-rebate/report` is the page for plan, plan-add date (`เทรดเดอร์ได้ถูกเพิ่ม`) and client rebate; custom date range on it is value 6, on traders-trades value 3, and needs the two-calendar picker clicked (typing ignored; red apply, then `ใช้`); period never hides rows · evidence: task-f7d2815a scripts/browser/xm_account_rebate.py
- MISSING [BROWSER_OPERATOR_Knowledge_XmPartners §1] : a fresh tab's first hash goto bounces to `#/`; load one route, wait ~8 s, then goto the target · evidence: task-f7d2815a (4 probes returned the overview)
- COSTLY  [no owner] : claude-in-chrome lists only the Mac Chrome on winbox sessions, so the role's browser tools were unusable; Playwright over CDP worked · prevented by: a line in the playbook "if list_connected_browsers shows no local browser, use CDP script on the Browser Home port"
