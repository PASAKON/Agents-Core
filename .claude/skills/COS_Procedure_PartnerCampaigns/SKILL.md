---
name: COS_Procedure_PartnerCampaigns
kind: procedure
description: 'PROCEDURE — Create and bind per-channel XM and Exness partner campaigns, affiliate links, CodeXM codes and auto-rebate groups under the Mooniex (<Channel>) pattern. Trigger on /COS_Procedure_PartnerCampaigns, "สร้างแคมเปญ Rebate", "สมัครแคมเปญ Partner", "สร้างแคมเปญ XM Exness". Not for reading links (CXO_Knowledge_ChannelPartnerLinks).'
owner: COS
audience: [coo, cxo]
created_by: agent
author: {role: coo, date: "2026-12-17"}
improved_by: []
aka: [COO_Procedure_PartnerCampaigns]
---

# Per-Channel XM & Exness Partner Campaigns and Auto-Rebate Binding

Input: channel name, target XM/Exness coverage, and CEO-approved internal auto-rebate rate (`Q-...` on Run Inbox) · Output: live XM & Exness campaigns, links, `CodeXM` / `link_code` bindings, private registry entry on Contabo (`/opt/MoonieXHQ/Work/coo/channel-partner-campaigns.yaml`, `chmod 600`), and public link/code row in `CXO_Knowledge_ChannelPartnerLinks` · Lane owner: **COS** (CEO ruling 2026-12-17: COS creates and binds campaigns, hands links/codes to CMO and channel bots, and keeps the registry so CGO can measure attribution per channel).

## When to invoke / when NOT to

- Invoke when launching a new MoonieX content channel, community, or funnel that needs dedicated XM and Exness attribution and auto-rebate routing.
- Do **NOT** invoke merely to look up which link or `CodeXM` an existing channel uses — open `CXO_Knowledge_ChannelPartnerLinks` instead.
- **Refusal precondition:** if the target channel name or internal auto-rebate percentage has not been stated or confirmed by the CEO on a Run Inbox Question Card (`Q-...`), stop and raise one CardRun v2 Question Card (`tools/ask_run.py ask --project "SomPong" --lane "coo" ...`) before writing to either partner portal (`BROWSER_OPERATOR_Knowledge_XmPartners` §5, `ALL_Rules_Approvals`).

## Naming Standard (CEO Ruling 2026-12-17, `Q-20261217-1605-6ee1`)

Use the exact same naming pattern across **both XM Partner and Exness Affiliate**:

| Object | Pattern | Examples |
|---|---|---|
| **Campaign Title** (XM & Exness) | `Mooniex (<Channel>)` | `Mooniex (MYPASAKON)`, `Mooniex (BlackLiquidity)`, `Mooniex (Main)`, `Mooniex (Event)` |
| **Auto-Rebate Plan / Group Name** (XM & Exness) | `MN<SHORT><PCT>` | Matches the existing cross-broker `MNVIP...` convention; exact percentage-bearing plan/group names stay in the private `chmod 600` registry |

## Rules

1. **HARD — Never commit internal rebate percentages or Partner Account / Wallet IDs to `Agents-Core`.** `PASAKON/Agents-Core` is a public GitHub repository (`ALL_Rules_Secrets` rule 7, `CARE_Rules_MoonieX` §1, CEO `Q-20261217-1724-9092`). Public marketing links and `CodeXM` / `link_code` strings live in `CXO_Knowledge_ChannelPartnerLinks`; internal rebate percentages, Partner Account IDs, and plan/group IDs live only in `/opt/MoonieXHQ/Work/coo/channel-partner-campaigns.yaml` (`chmod 600` on Contabo).
   **Why hard:** irreversible publication — pushing internal per-channel percentages to a public repo exposes internal pricing to competitors and traders permanently.
2. **HARD — Never touch payout/withdrawal routes (`#/payments/request-payments`, `/api/exd/transfer/...`) and never mutate existing plans without a CEO Question Card (`Q-...`).**
   **Why hard:** money — changing an existing plan or group alters live daily payouts across existing clients.

## Steps

1. **Verify live sessions read-only before any write:**
   - **XM Partner (`mypartners.xm.com`):** connect via SSH tunnel to Browser Home `xm-partners` on **Winbox CDP port `9286`** (verify signed-in header; if on `#/login`, open a login relay via `relay-login`). Check existing campaigns on `#/campaigns/trader-campaigns` (`สร้างรายงาน`) and existing plans on `#/auto-rebate/campaigns` (`ค้นหา`) for idempotency.
   - **Exness Affiliate (`my.exnessaffiliates.com`):** authenticate headlessly on **Contabo** via JWT (`POST /api/auth/` using `ClaudeFlow` environment credentials through `infisical` / service env — never print email, password, or JWT). Read `GET /api/campaigns/?limit=50`, `GET /api/v2/autorebates/groups/`, and `GET /api/partner/links/?limit=50`.
2. **Create & bind on XM Partner (`winbox:9286`):**
   - Navigate to `#/auto-rebate/addV2`: enter Plan Name (`MN<SHORT><PCT>`), set the master percentage field (`ใช้ค่าเดียวกันกับทุกรายการ`) and all unlocked instrument-category percentage inputs to the approved rate, and click `เพิ่มแผน` (takes effect on trades from next `00:00 EET`).
   - Navigate to `#/campaigns/trader-campaigns`: enter `Mooniex (<Channel>)`, click `เพิ่ม`, refresh report (`สร้างรายงาน`), and click `สร้าง` (`GENERATE`) in column `รหัสพันธมิตร` to mint the campaign's 5-character **`CodeXM`**. *(Self-service mints a 5-character code immediately; vanity renames go through the XM Partner Account Manager if ever requested.)*
   - Navigate to `#/auto-rebate/campaigns`: click `ค้นหา`, click `แก้ไข` on `Mooniex (<Channel>)`, select the new `MN<SHORT><PCT>` plan, and click `บันทึก` (turns campaign type into `AR`).
   - Navigate to `#/links/affiliate-links?campaignId=<id>`: select `Mooniex (<Channel>) (AR)` + language `ไทย` (`เว็บลิงก์`) and extract:
     - Real Account Registration Link: `https://clicks.pipaffiliates.com/c?c=<campaignId>&l=th&p=1`
     - Homepage Link: `https://clicks.pipaffiliates.com/c?c=<campaignId>&l=th&p=0`
   - **Stop condition:** if `#/auto-rebate/campaigns` does not show `Mooniex (<Channel>)` mapped to the new plan, stop and fix before sharing any link or `CodeXM` (an unlinked XM campaign defaults to `0%`).
3. **Create & bind on Exness Affiliate (`Contabo` REST API):**
   - Pick a dedicated **0-client** `revenue_share` `link_code` from `GET /api/partner/links/?limit=50` (`is_blocked: false`, verified `0` clients via `GET /api/v2/autorebates/clients/?partner_code=<link_code>&limit=1`, and not bound to any existing group in `GET /api/v2/autorebates/groups/`). *(If custom code creation permission `"partner_codes": "rwx"` is unlocked on the tier, `POST /api/partner/codes/` with `≤10` lowercase chars may be used instead.)*
   - Create Campaign: `POST /api/campaigns/` (header `Accept: application/json; version=v2, */*`) with `{"title": "Mooniex (<Channel>)", "partner_code": "<link_code>", "reward_schema": "revenue_share"}` → records `campaign_code` and `base_link` (`https://one.exnessonelink.com/a/<link_code>/?campaign=<campaign_code>`).
   - Create Auto-Rebate Group: `POST /api/v2/autorebates/groups/` with `{"group_title": "MN<SHORT><PCT>"}` → returns `group_id`.
   - Set Rebate Percentage Rule: `GET /api/v2/autorebates/groups/<group_id>/rules/` → `PATCH /api/v2/autorebates/groups/rules/<rule_id>/` with `{"rebate_size": <pct_float>}`.
   - Bind `link_code` to Group: `PATCH /api/v2/autorebates/groups/<group_id>/` with `{"group_title": "MN<SHORT><PCT>", "is_default": false, "group_type": "AUTO", "link_code": "<link_code>"}`.
     - Note: Exness saves `link_code` and `rebate_size` immediately; if the response carries `"need_approve": true` (`group_type` stays `"MANUAL"`), switching daily disbursement from `MANUAL` to `AUTO` requires a one-time owner 2FA OTP tap in `my.exnessaffiliates.com/rebates/groups/<group_id>/info` alongside sufficient Partner Wallet balance.
4. **Record in Private Registry, Update Public Link Skill & Hand Off:**
   - Write full metadata (including internal `%`, group/plan IDs, `campaignId`, `CodeXM`, and `link_code`) to `/opt/MoonieXHQ/Work/coo/channel-partner-campaigns.yaml` (`chmod 600` on Contabo).
   - Add the public link + `CodeXM` / `link_code` row (without `%` or Partner Account IDs) to `CXO_Knowledge_ChannelPartnerLinks`.
   - Hand off links & codes to **CMO** (for channel Bio / Linktree / `mooniex.com` channel landing / content descriptions) and **CTO** (if wiring a channel DM/chat bot's `private.yaml`).

## Verify

1. **XM read-back:** `#/auto-rebate/campaigns` lists `Mooniex (<Channel>)` → new plan, `#/campaigns/trader-campaigns` shows `ชนิด: AR` + non-empty 5-char `รหัสพันธมิตร` (`CodeXM`), and `#/links/affiliate-links` resolves `c=<campaignId>&l=th&p=1`.
2. **Exness read-back:** `GET /api/campaigns/` shows `Mooniex (<Channel>)` (`archived: false`) and `GET /api/v2/autorebates/groups/` shows the new group with `"link_code": "<link_code>"` and `"rebate_size": {"min": <pct>, "max": <pct>}`.
3. **Leak check before commit:** `gitleaks git --no-banner --redact` passes and `grep -E '[0-9]+%' .claude/skills/CXO_Knowledge_ChannelPartnerLinks/SKILL.md` prints nothing.

## Failure modes seen

- **2026-12-17 — Unlinked XM campaign or `Event` (`0%`) trap:** creating a campaign on `#/campaigns/trader-campaigns` leaves it unlinked (`0%` auto-rebate) until explicitly connected on `#/auto-rebate/campaigns`. Always verify `#/auto-rebate/campaigns` before handing `CodeXM` to any bot or channel.
- **2026-12-17 — Exness Partner Change attribution loss when using raw Partner Wallet ID:** telling existing Exness traders to paste the raw Partner Wallet account number during `"เปลี่ยน Partner"` drops them into the default group (`link_code: null`) instead of the channel's group. Always give the channel's short Partner Link (`https://one.exnessonelink.com/a/<link_code>`) for Exness Partner Change so Exness binds `link_code` automatically.
- **2026-12-17 — Exness `POST /api/partner/codes/` `403` when `"partner_codes": "r"`:** custom string minting is tier-gated on Exness, whereas binding an unused 0-client `link_code` from `GET /api/partner/links/` to `POST /api/campaigns/` and `PATCH /api/v2/autorebates/groups/<id>/` succeeds (`200 OK`) with 100% isolated channel attribution.
