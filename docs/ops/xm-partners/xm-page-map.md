# XM Partner Area — what the report pages show (task-f7d2815a, 2026-12-09)

Read-only run on winbox, Chrome "xm-partners" Browser Home, CDP **127.0.0.1:9286** (9224 did not answer; it is the ChatGPT Chrome, see skill field note 2026-11-22). Signed in as the partner; no login typed. Describes columns, not data. No client data in this file.
Test account: one only (details in the private file `xm-ina-<acct>.md`, not in git). Times on every page are **EET** (UTC+2 in winter, so TH = EET + 5 h now; +4 h in summer).

## The short answer (for the care agent)

"For MT account X between D1 and D2, how much rebate did XM credit the client, and on which plan?"

1. `#/auto-rebate/report` -> period `กำหนดเอง` D1–D2, type X into `ค้นหาลูกค้า/หมายเลข MT`, `สร้างรายงาน`. One row. Read:
   `แผนรีเบตสำหรับนักเทรด` (plan now), `เทรดเดอร์ได้ถูกเพิ่ม` (date the account was added to that plan), `Lots`, `แอฟฟิลิเอตคอมฯ` (what XM paid us), **`ค่าคอมรีเบตสำหรับนักเทรด` (what XM credited the client to MyWallet in D1–D2)**.
2. `#/reports/traders-trades` -> same range, `MT4/MT5 ID` = X. One row per closed trade with its own `ค่าคอมรีเบตสำหรับนักเทรด`. Sum by close date for the per-day view; compare each trade's close date with the `เทรดเดอร์ได้ถูกเพิ่ม` date from step 1.
3. Classify (rule below is inferred from ONE account, see Limits):
   - **A (auto, paid by XM)**: plan = `MNVIP30`, and trades closed on/after the added-to-plan date have `ค่าคอมรีเบตสำหรับนักเทรด` > 0.
   - **B (owed manual back-pay)**: plan is not `MNVIP30` (other plan names: `VIP`, `Event`, `เริ่มต้น`), OR trades closed **before** the added-to-plan date (rebate column $0 while `แอฟฟิลิเอตคอมฯ` > 0). Those lots earned us commission but the client got $0 from XM.

`./scripts/browser/xm_account_rebate.py <acct> <D1> <D2>` does steps 1–2 without a model (CDP 9286) and prints plan row + per-close-day sums.

## 1. `#/auto-rebate/report` — นักเทรดต่อแผนรีเบต (most important)

- Purpose: one row per trader (MT account) under our auto-rebate plans, with plan, the plan-add date and period totals of lots / commission / rebate.
- Filters:
  - `กรอบระยะเวลา` `select.period-picker-filter__display`: 0 วันนี้ (default), 1 เดือนนี้, 2 เดือนที่ผ่านมา, 3 เดือนนี้และเดือนที่ผ่านมา, 4 ปีนี้, 5 ปีนี้และปีที่ผ่านมา, 6 กำหนดเอง.
  - **Period does NOT filter which rows show; it sets the window for the sums.** The test account stayed in the list for "today" with Lots 0 and $0.
  - `แคมเปญ` `#labeled-element2`: ทั้งหมด (default) + AR campaigns (Main, Demo Campaign, Event, Funds).
  - `ประเทศของเทรดเดอร์` (≈240 countries), default ทั้งหมด.
  - `แผนรีเบตสำหรับนักเทรด` `#autoRebatePlanFilter`: ทั้งหมด (default), VIP, MNVIP30, Event, เริ่มต้น.
  - `ค้นหาลูกค้า/หมายเลข MT` `input#labeled-element3` (client or MT number).
  - `สร้างรายงาน` button; `ส่งออก` export (not used).
- Columns (all on by default; picker `เพิ่มหรือลบแถว` offers the same 13): Client ID; MT4/MT5 ID; แผนรีเบตสำหรับนักเทรด (plan now); แคมเปญ; ประเทศ; **เทรดเดอร์ได้ถูกเพิ่ม** (date added to the plan — can be days after registration); วันที่ลงทะเบียน; วันที่เริ่มใช้งาน; ประเภทบัญชี; Lots (closed lots in window); แอฟฟิลิเอตคอมฯ (commission to us); **ค่าคอมรีเบตสำหรับนักเทรด** (rebate credited to the client); ค่าคอมฯ รวม.
- Per-day rows: **no** — one row per account, totals for the window.
- Shows rebate credited to the client: **yes**, total for the window only.
- Custom range: choose `กำหนดเอง`, a modal opens with a two-calendar picker (left has month/year selects). Typing in its text box does not set the range; click day cells, then the red apply button in the picker, then `ใช้` in the modal. The text input in the modal is not enough. A modal left open blocks `สร้างรายงาน`.

## 2. `#/reports/traders-trades` — ธุรกรรมของเทรดเดอร์

- Purpose: one row per **closed trade** (lots, commission to us, campaign rebate, rebate to the trader).
- Filters: period (0 วันนี้ default, 1 เดือนนี้, 2 เดือนที่ผ่านมา, **3 กำหนดเอง** — values differ from page 1); `แคมเปญ` `#labeled-element2` (AR campaigns plus the `คปร.` handler campaigns); `MT4/MT5 ID` `input#mt4IdSelect`; `สร้างรายงาน`.
- Columns on by default: ประเภทบัญชี, สกุลเงินของบัญชี, แบรนด์ของบัญชี, กระเป๋าเงิน, แคมเปญ, เวลาเปิด, **เวลาปิด**, ประเภทของการซื้อขาย, ประเภทของการเทรด, ตราสาร, กลุ่มของตราสาร, Lots, แอฟฟิลิเอตคอมฯ, แคมเปญ รีเบต คอมมิชชั่น, **ค่าคอมรีเบตสำหรับนักเทรด**. Picker offers also MT4/MT5 ID, คอมมิชชั่นรวม, เทรด #, ราคาปิด, ราคาเปิด (I could not switch them on in the run; not verified — the MT ID filter works without the column).
- Per-day rows: no, but per-trade rows with close time, so group by close date (EET) yourself.
- Shows rebate credited to the client: yes, per trade.
- The window follows the trade **close** time (test trades closed 28–29 Oct appear in a 1 Oct–today window; the page-1 sum equals the sum of these rows).

## 3. `#/reports/trader-list/real` — เทรดเดอร์ลิสต์

- Purpose: look up whether an account is under us; registration data. **No amounts, no plan-add date.**
- Filters: report type (new registrations default / new depositing clients), period (0..6, default 0 — use 5 for lookups), `แบรนด์ของเทรดเดอร์` `#brandPicker`, `แคมเปญ` `#labeled-element1`, country, `MT4/MT5 ID` `#mt4IdSelect`.
- Columns: หมายเลขลูกค้า, MT4/MT5 ID, แพลตฟอร์มซื้อขาย, ประเภทบัญชี, เวลาที่เริ่มสมัคร (EET), ได้รับการยืนยันเรียบร้อยแล้ว, เวลาที่เปิดใช้งาน (EET), ประเทศ, แคมเปญ, รหัสพันธมิตร (link code, e.g. MNVIP30), แบรนด์ของเทรดเดอร์, URL สำหรับอ้างอิง, **แผนรีเบตสำหรับนักเทรด**, โมบายแอป, TNCR, สถานะคลับนักเทรด, แท็ก, เวลาที่คลิก (EET), ประเภท Social Trading.
- Careful: `รหัสพันธมิตร` (link the client came in through) and `แผนรีเบตสำหรับนักเทรด` (plan now) are different things; in the test both said MNVIP30 yet the client had $0 rebate because of the add date (page 1).

## 4. One-liners

- `#/reports/lot-rebate-statistics` (สถิติ Lot รีเบต): our whole-partner stats by period/campaign (clicks, NCR/TNCR, Lots, ค่าคอมรีเบตสำหรับนักเทรด, commission, adjustments, total). No per-account rows.
- `#/all-time-earnings-breakdown`: cumulative earnings and commission received; no filters, no per-account data.
- `#/reports/adjustments`: ledger of adjustments (change #, transaction date, issue date, brand, type, text, amount); filter by period only; not per account in the columns (the text may mention one).
- `#/campaign-rebate/reporting/campaign-handler-traders-report` (handler list by campaign), `.../campaign-handler-performance-report` (handler results by period, search box), `.../concentrate-affiliate-report` (handler levels CH L1–L5, commission, campaign rebate paid, rebate paid to traders, net). These are the `คปร.` handler-campaign rebates, not the MNVIP30 auto-rebate.
- `#/auto-fund-support`: static explanation of the funding programme; no data.
- `#/glossary`: XM's own wording. Auto Rebate = the partner's commission share that "the system transfers directly into the client's MyWallet" (Thai: `โดยระบบจะโอนเงินรีเบตเข้าบัญชี "MyWallet" ของลูกค้าโดยตรง`). Cap = max USD per lot.

## Time of day

Not answerable from this run: the test account earned $0, and no page shows a credit timestamp (only trade open/close times in EET). The glossary says the credit goes straight to MyWallet but gives no hour. To find it, compare the trade-close time of a rebate-bearing trade today with when its row first shows a non-zero `ค่าคอมรีเบตสำหรับนักเทรด` — needs an account other than the test one (CEO/COO call; I held to one account).

## How a non-MNVIP30 account looks

Not tested (one-account limit). What the pages offer: the plan column carries the plan name (`VIP`, `Event`, `เริ่มต้น` besides `MNVIP30`); the plan filter lists those four. The account with plan MNVIP30 but trades before the add date looks like: plan = MNVIP30, added date later than all trade close dates, Lots > 0, affiliate commission > 0, trader rebate $0.

## Limits / not verified

- Classification rule is inferred from one account (all its trades pre-dated the plan-add date and paid $0). Whether a trade on/after the add date always pays in full, and whether XM pays any rebate for earlier trades, was not seen.
- Credit hour (above); optional columns on page 2; the "today" values for the account were 0 simply because there were no trades.
- No page changed, no forbidden route opened (only the menu hrefs were read).
