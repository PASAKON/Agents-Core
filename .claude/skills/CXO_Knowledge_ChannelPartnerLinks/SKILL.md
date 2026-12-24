---
name: CXO_Knowledge_ChannelPartnerLinks
kind: knowledge
description: 'KNOWLEDGE — Per-channel XM and Exness affiliate links, CodeXM codes and platform link-delivery rules for MYPASAKON, BLACKLIQUIDITY and MoonieX LINE. Trigger on /CXO_Knowledge_ChannelPartnerLinks, "ลิงก์สมัครช่อง", "ส่งลิ้งไหน Code อะไร", "CodeXM แต่ละช่อง", "ลิงก์ Exness ช่อง". Not for creating campaigns (COO_Procedure_PartnerCampaigns).'
owner: COO
audience: [all]
created_by: agent
author: {role: coo, date: "2026-12-17"}
improved_by:
  - {role: coo, date: "2026-12-18", what: "Added @black_liquidity tutorial video clip registry (7720336115638652181 & 7720301193716616468), standalone copyable CodeXM bubble rule, and pointer to COO_Standard_LunarChatClosing"}
  - {role: coo, date: "2026-12-18", what: "Registered isolated BLACK LIQUIDITY LINE Official Account (@484hmkqs / https://lin.ee/oROTLsv, 1-on-1 Chat enabled) per CEO Q-20261217-1915-89dc"}
aka: []
verified: "2026-12-18"
refresh_after: "2027-01-17"
---

# Per-Channel XM & Exness Partner Links and Codes

Verified 2026-12-17 on `mypartners.xm.com` (`winbox:9286`) and `my.exnessaffiliates.com` (`Contabo` Partner API) following CEO rulings `Q-20261217-1605-6ee1`, `Q-20261217-1626-4aa3`, and `Q-20261217-1724-9092`.

Every MoonieX channel uses its **own isolated XM Campaign (`CodeXM` + Registration URL) and Exness Campaign (`link_code` + Registration/Partner-Change URL)** so:
1. Every trader who registers via link, opens an additional trading account with `CodeXM`, or transfers partner via the channel's Exness link automatically receives that channel's configured Auto-Rebate without manual admin intervention.
2. **CGO** can measure signups, active traders, lots, and ROI per channel without cross-channel contamination.

Internal rebate percentages, plan/group IDs, and Partner Account IDs are stored strictly outside git in `/opt/MoonieXHQ/Work/coo/channel-partner-campaigns.yaml` (`chmod 600` on Contabo).

## 1 · Official Per-Channel Link & Code Table (Verified 2026-12-17)

### A. `MYPASAKON` (`@mypasakon`)

| Broker | Campaign Name | Partner Code (`CodeXM` / `link_code`) | Official URLs to Use |
|---|---|---|---|
| **XM** | `Mooniex (MYPASAKON)` (`ID 1371559`, `AR`) | **`QPHQ7`** | **สมัครเปิดบัญชีจริง:** `https://clicks.pipaffiliates.com/c?c=1371559&l=th&p=1`<br>**หน้าหลัก XM:** `https://clicks.pipaffiliates.com/c?c=1371559&l=th&p=0` |
| **Exness** | `Mooniex (MYPASAKON)` (`campaign=45775`) | **`111153708`** | **สมัครเปิดบัญชีใหม่:** `https://one.exnessonelink.com/a/111153708/?campaign=45775`<br>**ย้ายพาร์ทเนอร์ (`เปลี่ยน Partner`):** `https://one.exnessonelink.com/a/111153708` |

### B. `BLACK LIQUIDITY` (`@black_liquidity`)

| Broker | Campaign Name | Partner Code (`CodeXM` / `link_code`) | Official URLs to Use |
|---|---|---|---|
| **XM** | `Mooniex (BlackLiquidity)` (`ID 1371560`, `AR`) | **`898DY`** | **สมัครเปิดบัญชีจริง:** `https://clicks.pipaffiliates.com/c?c=1371560&l=th&p=1`<br>**หน้าหลัก XM:** `https://clicks.pipaffiliates.com/c?c=1371560&l=th&p=0` |
| **Exness** | `Mooniex (BlackLiquidity)` (`campaign=45776`) | **`111155019`** | **สมัครเปิดบัญชีใหม่:** `https://one.exnessonelink.com/a/111155019/?campaign=45776`<br>**ย้ายพาร์ทเนอร์ (`เปลี่ยน Partner`):** `https://one.exnessonelink.com/a/111155019` |
| **LINE OA (Isolated)** | `BLACK LIQUIDITY` (1-on-1 Chat ON) | **`@484hmkqs`** | **ทักแชทแอดมินช่อง BL:** `https://lin.ee/oROTLsv` *(แยกแบรนด์ 100% ห้ามส่ง `@mooniex` ในช่อง BL)* |
| **LINE OpenChat (Isolated)** | `BLACK LIQUIDITY` (`BL Admin`) | — | **เข้ากลุ่มคอมมูนิตี้ช่อง BL:** `https://line.me/ti/g2/e_hX5E5ABIEvvEUbfrtxneiuyajxVTC_E1p9Ww` |

**`@black_liquidity` Favorited Tutorial Clips for 1-on-1 DM Closing (`COO_Standard_LunarChatClosing`):**
- **เปิดพอร์ตเพิ่ม รับเงินคืนรีเบต (สำหรับคนที่มีบัญชี XM อยู่แล้ว):** `https://www.tiktok.com/@black_liquidity/video/7720336115638652181`
- **วิธีโอนเงินคืน เข้าพอร์ต MT5 (จาก XM MyWallet):** `https://www.tiktok.com/@black_liquidity/video/7720301193716616468`

### C. `MoonieX Official` (`LINE OA @mooniex` & LINE OpenChat Groups `MoonieX VIP` / `MoonieX TradeTech`)

- Managed directly under `@mooniex` Care & `ClaudeFlow` LuNar routing (`CARE_Rules_MoonieX`).
- Legacy XM codes seen in historical reports (`MOONIEX`, `MNFUNDS`, `MNVIP30`): note that **new channel traffic from `@mypasakon` or `@black_liquidity` must ALWAYS use `QPHQ7` or `898DY` above**, never `MOONIEX` or `MNFUNDS`.

## 2 · How Customers Enter Each Channel's Auto-Rebate Flow

1. **XM — New Customer (ยังไม่มีบัญชี XM):**
   - Open account via the channel's XM Registration URL (`c=1371559` for `MYPASAKON`, `c=1371560` for `BLACK LIQUIDITY`), choose `MT5 Standard`, and enter the channel's **`CodeXM`** (`QPHQ7` or `898DY`) in the Partner Code (`รหัสพันธมิตร`) field.
2. **XM — Existing XM Customer (มีบัญชี XM อยู่แล้ว):**
   - No new email needed. Log into existing XM Member Area → click **เปิดบัญชีเพิ่มเติม (Open Additional Real Account)** → choose `MT5 Standard` → enter the channel's **`CodeXM`** (`QPHQ7` for `MYPASAKON`, `898DY` for `BLACK LIQUIDITY`) → trade on that new MT5 account (daily Auto-Rebate credits directly into XM `MyWallet`).
3. **Exness — New Customer or New-Email Fast Route:**
   - Register via the channel's Exness Campaign URL (`?campaign=45775` for `MYPASAKON`, `?campaign=45776` for `BLACK LIQUIDITY`) and open an `MT5 Standard` account. *(Existing Exness users may reuse the same name, phone, and ID card with a new email address for instant activation without waiting 1–3 days for Partner Change approval.)*
4. **Exness — Existing Account Partner Change (`เปลี่ยน Partner`):**
   - Customer opens Exness Live Chat (yellow chat icon) → types `เปลี่ยน Partner` → fills Reason `รีเบท` and pastes **that channel's Exness Partner Link** (`https://one.exnessonelink.com/a/111153708` for `MYPASAKON`, `https://one.exnessonelink.com/a/111155019` for `BLACK LIQUIDITY`) into the *"New Partner's link"* field → once approved (1–3 days), opens a new `MT5` account inside the same profile.

## 3 · Rules That Exist Because of Platform & Compliance Constraints

1. **HARD — Never state a rebate percentage or dollar/baht figure in any public clip, caption, bio, comment, or customer DM (`CARE_Rules_MoonieX` §1, CEO `Q-20261217-1724-9092`).** Say only `"รับรีเบตคืนทุกออเดอร์"` / `"เรามีรีเบตคืนให้ครับ"`.
   **Why hard:** scope & trust — quoting a percentage publicly or in git creates permanent public commitments and cross-channel rate comparisons.
2. **HARD — Never send raw broker affiliate URLs (`pipaffiliates.com`, `exnessonelink.com`) inside TikTok DMs or TikTok comments (CEO `Q-20261217-1626-4aa3`).**
   - In **TikTok DM**: send the channel's **`CodeXM`** (`QPHQ7` or `898DY`) as plain text and direct the user to tap the **Bio Link on the channel's TikTok profile (`mooniex.com/...`)** or contact `LINE: @mooniex` when screenshots/links are needed.
   - Raw broker URLs above are placed **behind** the channel's own Bio Link / `mooniex.com` channel landing page, or sent inside LINE OA `@mooniex`.
   **Why hard:** safety — TikTok's anti-spam filter flags or shadow-bans accounts that send raw external Forex affiliate redirect URLs in DMs.
3. **HARD — Strip `https://` when posting any domain inside MoonieX LINE OpenChat groups (`CMO_Standard_GobAndG_LineVoice`, CEO 2026-12-14).** Write `mooniex.com/...` instead of `https://mooniex.com/...`, or type `/แอดมิน` so OpenChat expands the `@mooniex` shortcut cleanly.
   **Why hard:** platform block — MoonieX OpenChat blocks messages containing `https://`.
4. **HARD — Never mix one channel's link or `CodeXM` into another channel's content, Bio, or DM bot.** If a new channel launches without a row in §1, stop and ask **COO** to mint its campaigns first via `COO_Procedure_PartnerCampaigns`.
   **Why hard:** irreversible attribution — once a trader binds an account under another campaign's `CodeXM` or `link_code`, historical attribution and auto-rebate plan routing are permanently mixed.

## Org rules that apply here

- Approval and public-repo secrecy rules → `ALL_Rules_Approvals`, `ALL_Rules_Secrets`
- Customer Care rebate & back-pay rules → `CARE_Rules_MoonieX`
- 1-on-1 DM 3–5 turn friend-first closing, tutorial video & standalone code bubble → `COO_Standard_LunarChatClosing`
- Creating or modifying campaigns → `COO_Procedure_PartnerCampaigns`

## Field notes

- 2026-12-17 [MISSING] §1/§2 — Created dedicated XM (`Mooniex (MYPASAKON)` `QPHQ7`, `Mooniex (BlackLiquidity)` `898DY`) and Exness (`campaign=45775` / `111153708`, `campaign=45776` / `111155019`) campaigns and auto-rebate bindings after discovering legacy XM campaigns `Mooniex (Main)` (`MOONIEX`) and `Mooniex (Funds)` (`MNFUNDS`) were mapped to an inactive zero-rebate plan (`Event`) · evidence: Q-20261217-1605-6ee1, Q-20261217-1626-4aa3, Q-20261217-1724-9092 → §1, §2, §3 · status: promoted
- 2026-12-23 [MISSING] §2.4 — BL OpenChat: answer the Exness "partner link or wallet number" question with the BLACK LIQUIDITY partner link (no wallet number needed), `https://` stripped (§3.3); posted via winbox LINE as "BL Insider" behind a Run card · evidence: RUN-20261223-0706-23d8, posted 14:07 TH and checked in the room screenshot · status: pending
