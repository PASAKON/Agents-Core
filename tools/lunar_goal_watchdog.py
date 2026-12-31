#!/usr/bin/env python3
"""LuNar Proactive Care & Goal Engine Watchdog (`lunar_goal_watchdog.py`).

Implements CEO-approved `lunar_proactive_goal_engine_spec.md`:
  - True Goal (`TRUE DONE`): `rebate_cycle_complete` (customer traded -> IB commission active ->
    client rebate active/paid), verified 100% via Read-Only Broker APIs with 0 LLM tokens.
  - Silent Broker API Lane (`0 LLM tokens`, `100% Read-Only`):
      * `silent_api_trade_check` (D+1..D+14): detects `lots > 0` -> `first_trade_detected` and schedules
        D+1 11:00 TH `silent_api_rebate_check`; sends at most 1 gentle reassurance nudge at >=72h if 0 lots.
      * `silent_api_rebate_check` (D+1 11:00 TH): confirms partner commission + client rebate ->
        `rebate_cycle_complete` + 1 congratulation message; if traded (`lots > 0`) and `rebate == 0` ->
        sets `blocker_code = 'traded_but_no_rebate'` and Auto-Alerts COS immediately (0 write actions!).
  - Proactive Care Lane (`ALL_Rules_HumanVoice` + `COS_Standard_LunarChatClosing`):
      * `exness_72h_checkin` (+72h Exness partner-change approval email check-in).
      * Problem-aware `blocker_resolution` / `mt5_id` follow-ups (max 2, anti-duplicate across ledgers).
      * Cross-platform fallback: if TikTok DM 48h window is closed, automatically delivers via linked
        `line_oa` identity in `crm_identities` when available.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import traceback
from typing import Any, Callable, Mapping
from urllib.parse import urlencode
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.care.channels import get_channel_profile  # noqa: E402
from lib.care.outbox import make_idempotency_key  # noqa: E402
from lib.crm.central_crm import (  # noqa: E402
    CentralCrmStore,
    _add_hours_iso,
    _next_d1_11th_iso,
    _parse_iso_utc,
    _utc_now_iso,
)
from tools import care_outbox, care_runner  # noqa: E402
from tools.bl_dm.ledger import DMLedger  # noqa: E402
from tools.bl_line_oa.engine import validate_bl_line_oa_bubbles  # noqa: E402

CLAUDEFLOW_DIR_CONTABO = Path("/opt/MoonieXHQ/Projects/MoonieX/ClaudeFlow")
BL_DM_STATE_DIR_CONTABO = Path("/opt/MoonieXHQ/Work/bl-dm/state")
# LUNAR_COO_BOX=coo sends every alert to the COS mailbox on this host instead of an AGY room.
DEFAULT_COS_AGY_BOX = os.environ.get("LUNAR_COS_BOX") or os.environ.get("LUNAR_COO_BOX") or "coo"
DEFAULT_COO_AGY_BOX = DEFAULT_COS_AGY_BOX


def _safe_pos_float(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    try:
        s = str(val).replace(",", "").replace("$", "").strip()
        return max(0.0, float(s)) if s else 0.0
    except ValueError:
        return 0.0


def sanitize_exness_trade_rebate_signal(
    account_id: str,
    raw_accounts: list[dict[str, Any]],
    raw_autorebate_clients: list[dict[str, Any]] | None = None,
    raw_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Derive boolean trade/commission/rebate signals from Exness Partner API without exposing raw amounts or `%`."""
    acct = str(account_id or "").strip()
    acc_rows = [a for a in (raw_accounts or []) if isinstance(a, dict) and str(a.get("client_account") or "").strip() == acct]
    ar_rows = [c for c in (raw_autorebate_clients or []) if isinstance(c, dict) and str(c.get("client_account") or "").strip() == acct]
    hist_rows = [h for h in (raw_history or []) if isinstance(h, dict) and str(h.get("client_account") or "").strip() == acct]

    if not acc_rows and not ar_rows and not hist_rows:
        return {
            "ok": True,
            "broker": "exness",
            "found": False,
            "account_id": acct,
            "has_traded": False,
            "partner_commission_active": False,
            "client_rebate_active": False,
            "rebate_plan": "",
        }

    lots_sum = 0.0
    reward_sum = 0.0
    for r in acc_rows:
        lots_sum += max(
            _safe_pos_float(r.get("volume_lots")),
            _safe_pos_float(r.get("lots")),
            _safe_pos_float(r.get("trade_volume")),
        )
        reward_sum += max(
            _safe_pos_float(r.get("reward")),
            _safe_pos_float(r.get("reward_usd")),
            _safe_pos_float(r.get("commission")),
        )

    paid_hist_rebate = False
    for h in hist_rows:
        lots_sum = max(lots_sum, _safe_pos_float(h.get("volume_lots")), _safe_pos_float(h.get("lots")))
        st = str(h.get("status") or "").strip().upper()
        amt = max(
            _safe_pos_float(h.get("rebate_amount")),
            _safe_pos_float(h.get("amount")),
            _safe_pos_float(h.get("client_rebate")),
        )
        if st in ("APPROVED", "PAID", "COMPLETED", "SUCCESS") and (amt > 0 or "amount" not in h):
            paid_hist_rebate = True

    group_name = ""
    ar_positive_plan = False
    for c in ar_rows:
        grp = str(c.get("rebate_group") or c.get("group_name") or c.get("group_id") or "").strip()
        if grp:
            group_name = grp
        pct_val = _safe_pos_float(c.get("percentage") if c.get("percentage") is not None else c.get("rebate_rate"))
        if pct_val > 0 or (grp and "0%" not in grp.lower()):
            ar_positive_plan = True

    has_traded = lots_sum > 0.0 or reward_sum > 0.0 or paid_hist_rebate
    partner_comm_ok = reward_sum > 0.0 or paid_hist_rebate
    client_rebate_ok = paid_hist_rebate or (partner_comm_ok and ar_positive_plan and len(hist_rows) == 0 and bool(group_name))
    if hist_rows and not paid_hist_rebate:
        # History rows exist for traded account, none approved/paid -> flag for COS audit
        client_rebate_ok = False

    return {
        "ok": True,
        "broker": "exness",
        "found": True,
        "account_id": acct,
        "has_traded": bool(has_traded),
        "partner_commission_active": bool(partner_comm_ok),
        "client_rebate_active": bool(client_rebate_ok),
        "rebate_plan": group_name[:40] if "0%" in group_name else ("active_group" if group_name else "none"),
    }


def sanitize_xm_trade_rebate_signal(account_id: str, raw_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive boolean trade/commission/rebate signals from XM Partner API without exposing raw amounts or `%`."""
    acct = str(account_id or "").strip()
    matches = [
        r
        for r in (raw_rows or [])
        if isinstance(r, dict)
        and str(r.get("traderId") or r.get("loginId") or r.get("account_id") or "").strip() == acct
    ]
    if not matches:
        return {
            "ok": True,
            "broker": "xm",
            "found": False,
            "account_id": acct,
            "has_traded": False,
            "partner_commission_active": False,
            "client_rebate_active": False,
            "rebate_plan": "",
        }

    lots_sum = 0.0
    comm_sum = 0.0
    rebate_sum = 0.0
    plan_label = ""
    has_explicit_rebate_col = False

    for r in matches:
        lots_sum += max(
            _safe_pos_float(r.get("lots")),
            _safe_pos_float(r.get("standardLots")),
            _safe_pos_float(r.get("totalLots")),
            _safe_pos_float(r.get("closedLots")),
        )
        comm_sum += max(
            _safe_pos_float(r.get("commission")),
            _safe_pos_float(r.get("affiliateCommission")),
            _safe_pos_float(r.get("totalCommission")),
            _safe_pos_float(r.get("partnerCommission")),
        )
        for rk in ("autoRebateCommission", "traderRebateCommission", "rebateCommission", "clientRebate", "rebate"):
            if rk in r and r.get(rk) is not None:
                has_explicit_rebate_col = True
                rebate_sum += _safe_pos_float(r.get(rk))
        raw_plan = str(r.get("rebatePlan") or r.get("autoRebateScheme") or r.get("rebate_plan") or "").strip()
        if raw_plan:
            plan_label = raw_plan

    has_traded = lots_sum > 0.0 or comm_sum > 0.0 or rebate_sum > 0.0
    partner_comm_ok = comm_sum > 0.0 or rebate_sum > 0.0
    zero_plan = ("0%" in plan_label.lower()) or (plan_label.lower() in ("default", "none"))
    if rebate_sum > 0.0:
        client_rebate_ok = True
    elif has_traded and (zero_plan or has_explicit_rebate_col):
        client_rebate_ok = False
    else:
        client_rebate_ok = False

    safe_plan = "default_zero_plan" if zero_plan else (plan_label.split("%")[0].strip()[:40] if plan_label else "")
    return {
        "ok": True,
        "broker": "xm",
        "found": True,
        "account_id": acct,
        "has_traded": bool(has_traded),
        "partner_commission_active": bool(partner_comm_ok),
        "client_rebate_active": bool(client_rebate_ok),
        "rebate_plan": safe_plan,
    }


def default_broker_trade_rebate_signal(
    *,
    broker: str,
    account_id: str,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read-Only Silent Broker API lookup for Watchdog (`0 LLM tokens`, `0 write calls`)."""
    eff_env = os.environ if env is None else env
    b_clean = str(broker or "").strip().lower()
    acct = str(account_id or "").strip()
    if not acct.isdigit():
        return {"ok": False, "error": "missing_or_invalid_mt5_id"}

    if b_clean == "exness":
        if not CLAUDEFLOW_DIR_CONTABO.is_dir():
            return {"ok": False, "error": "exness_env_unavailable"}
        node_script = """
require("dotenv").config({ quiet: true });
const acct = process.argv[1];
(async () => {
  const authRes = await fetch("https://my.exnessaffiliates.com/api/auth/", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({login: process.env.EXNESS_PARTNER_EMAIL, password: process.env.EXNESS_PARTNER_PASSWORD})
  });
  if (!authRes.ok) { console.log(JSON.stringify({error: "auth_http_" + authRes.status})); return; }
  const { token } = await authRes.json();
  const hdrs = { Authorization: "JWT " + token };
  const [accRes, arRes, histRes] = await Promise.all([
    fetch("https://my.exnessaffiliates.com/api/reports/clients/accounts/?client_account=" + encodeURIComponent(acct) + "&limit=10", { headers: hdrs }),
    fetch("https://my.exnessaffiliates.com/api/v2/autorebates/clients/?client_account=" + encodeURIComponent(acct) + "&limit=10", { headers: hdrs }),
    fetch("https://my.exnessaffiliates.com/api/v2/autorebates/approvals/history/?client_account=" + encodeURIComponent(acct) + "&limit=10", { headers: hdrs })
  ]);
  const accJson = accRes.ok ? await accRes.json() : {};
  const arJson = arRes.ok ? await arRes.json() : {};
  const histJson = histRes.ok ? await histRes.json() : {};
  process.stdout.write(JSON.stringify({
    accounts: accJson.data || accJson.results || [],
    ar_clients: arJson.data || arJson.results || [],
    history: histJson.data || histJson.results || []
  }));
})();
"""
        node_bin = "/opt/node-v22/bin/node" if os.path.isfile("/opt/node-v22/bin/node") else "node"
        proc = subprocess.run(
            [node_bin, "-e", node_script, acct],
            cwd=str(CLAUDEFLOW_DIR_CONTABO),
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return {"ok": False, "error": "exness_lookup_failed"}
        raw = json.loads(proc.stdout.strip())
        if raw.get("error"):
            return {"ok": False, "error": str(raw["error"])}
        return sanitize_exness_trade_rebate_signal(
            acct,
            raw.get("accounts") or [],
            raw.get("ar_clients") or [],
            raw.get("history") or [],
        )

    if b_clean == "xm":
        sompong_key = (eff_env.get("SOMPONG_INTERNAL_KEY") or eff_env.get("SOMPONG_INTERNAL_BEARER") or "").strip()
        partner_base = (eff_env.get("LUNAR_PARTNER_API_URL") or "http://127.0.0.1:3011").strip().rstrip("/")
        if sompong_key:
            qs = urlencode({"broker": "xm", "account": acct})
            req = urllib.request.Request(
                f"{partner_base}/internal/sompong/partner/lookup?{qs}",
                headers={"Authorization": f"Bearer {sompong_key}", "Accept": "application/json"},
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=10.0) as resp:
                    if resp.status == 200:
                        payload = json.loads(resp.read().decode("utf-8"))
                        if isinstance(payload, dict) and isinstance(payload.get("accounts"), list):
                            return sanitize_xm_trade_rebate_signal(acct, payload["accounts"])
            except (urllib.error.URLError, TimeoutError, ValueError, OSError):
                pass
        return {"ok": False, "error": "xm_signal_api_unavailable"}

    return {"ok": False, "error": f"unsupported_broker:{b_clean}"}


POST_SIGNUP_CHECKIN_MSG = "เป็นยังไงบ้างครับ ติดปัญหาตรงไหนให้แอดมินช่วยเหลือไหมครับ"
_VERIFIED_STAGES = frozenset({"verified_active", "first_trade_detected", "rebate_cycle_complete"})
_OUTBOUND_CRM_EVENTS = (
    "followup_sent",
    "outbound_msg",
    "followup",
    "reply",
    "rebate_cycle_complete",
    "approved_reply",
    "exness_72h_checkin",
    "dm_followup",
)


def _care_db_for_channel(channel_slug: str) -> Path | None:
    slug = str(channel_slug or "").strip().lower()
    if slug == "black_liquidity":
        return Path("/opt/MoonieXHQ/Work/MoonieXCare/state/care_bl_runtime.db")
    if slug == "mooniex":
        return Path("/opt/MoonieXHQ/Work/MoonieXCare/state/care_runtime.db")
    return None


def _norm_match_name(value: str) -> str:
    return " ".join(str(value or "").split()).strip().casefold()


def sync_verified_to_care_db(
    channel_slug: str,
    platform_user_id: str,
    display_name: str = "",
    *,
    care_db_path: Path | None = None,
) -> bool:
    """Best-effort sync `verified_done = 1` back into `care_followups` (`#164`), propagating to all sibling rows."""
    if care_db_path is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    db_file = care_db_path or _care_db_for_channel(channel_slug)
    if db_file is None or not db_file.is_file():
        return False
    puid = str(platform_user_id or "").strip()
    norm_dname = _norm_match_name(display_name)
    if not puid and not norm_dname:
        return False
    now_iso = _utc_now_iso()
    conn = sqlite3.connect(str(db_file), timeout=10.0)
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='care_followups' LIMIT 1"
        ).fetchone()
        if not has_tbl:
            return False
        rows = conn.execute(
            "SELECT customer_id, display_name, verified_done FROM care_followups"
        ).fetchall()
        matched_names: set[str] = {norm_dname} if norm_dname else set()
        for r_cid, r_dname, _r_ver in rows:
            if puid and str(r_cid or "").strip() == puid:
                rn = _norm_match_name(str(r_dname or ""))
                if rn:
                    matched_names.add(rn)
        to_mark = [
            str(r_cid)
            for r_cid, r_dname, r_ver in rows
            if not int(r_ver or 0)
            and (
                (puid and str(r_cid or "").strip() == puid)
                or (_norm_match_name(str(r_dname or "")) in matched_names and bool(_norm_match_name(str(r_dname or ""))))
            )
        ]
        if not to_mark:
            return False
        ph = ",".join("?" for _ in to_mark)
        with conn:
            cur = conn.execute(
                f"UPDATE care_followups SET verified_done = 1, updated_at = ? WHERE customer_id IN ({ph})",
                (now_iso, *to_mark),
            )
            return cur.rowcount > 0
    except Exception:  # noqa: BLE001 -- never break watchdog loop on sidecar DB
        return False
    finally:
        conn.close()


def _recent_cross_engine_outbound_hours(
    crm_store: Any,
    *,
    case_id: Any,
    channel_slug: str,
    platform_user_id: str,
    display_name: str,
    ref_dt: datetime,
    care_db_path: Path | None = None,
) -> float | None:
    """Return hours elapsed since most recent outbound message across CRM & Care DB, or None."""
    latest: datetime | None = None

    def _consider(raw_ts: Any) -> None:
        nonlocal latest
        dt = _parse_iso_utc(str(raw_ts or ""))
        if dt is not None and (latest is None or dt > latest):
            latest = dt

    # 1. CRM events
    if case_id is not None:
        try:
            is_pg = bool(getattr(crm_store, "_is_pg", False))
            ph = "%s" if is_pg else "?"
            placeholders = ",".join(ph for _ in _OUTBOUND_CRM_EVENTS)
            sql = f"SELECT MAX(ts) FROM crm_events WHERE case_id = {ph} AND event_type IN ({placeholders})"
            if is_pg:
                with crm_store._connect_pg() as pconn:
                    with pconn.cursor() as cur:
                        cur.execute(sql, (case_id, *_OUTBOUND_CRM_EVENTS))
                        row = cur.fetchone()
                        if row and row[0]:
                            _consider(row[0])
            elif hasattr(crm_store, "_connect_sqlite"):
                sconn = crm_store._connect_sqlite()
                try:
                    row = sconn.execute(sql, (case_id, *_OUTBOUND_CRM_EVENTS)).fetchone()
                    if row and row[0]:
                        _consider(row[0])
                finally:
                    sconn.close()
        except Exception:  # noqa: BLE001
            pass

    # 2. Care DB (last_out_at / last_followup_at / care_outbox across sibling rows with same normalized display_name)
    norm_dname = _norm_match_name(display_name)
    db_file = care_db_path or (None if os.environ.get("PYTEST_CURRENT_TEST") else _care_db_for_channel(channel_slug))
    if db_file is not None and db_file.is_file():
        cconn = sqlite3.connect(str(db_file), timeout=10.0)
        try:
            sib_ids: set[str] = {platform_user_id} if platform_user_id else set()
            matched_names: set[str] = {norm_dname} if norm_dname else set()
            has_fu = cconn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='care_followups' LIMIT 1"
            ).fetchone()
            if has_fu:
                fu_rows = cconn.execute(
                    "SELECT customer_id, display_name, last_out_at, last_followup_at FROM care_followups"
                ).fetchall()
                for r_cid, r_dname, _lo, _lf in fu_rows:
                    scid = str(r_cid or "").strip()
                    rn = _norm_match_name(str(r_dname or ""))
                    if scid == platform_user_id and rn:
                        matched_names.add(rn)
                for r_cid, r_dname, r_lo, r_lf in fu_rows:
                    scid = str(r_cid or "").strip()
                    rn = _norm_match_name(str(r_dname or ""))
                    if scid == platform_user_id or (rn and rn in matched_names):
                        if scid:
                            sib_ids.add(scid)
                        _consider(r_lo)
                        _consider(r_lf)
            has_ob = cconn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='care_outbox' LIMIT 1"
            ).fetchone()
            if has_ob:
                for r_rid, r_rdn, r_ts in cconn.execute(
                    "SELECT recipient_id, recipient_display_name, COALESCE(sent_at, created_at) "
                    "FROM care_outbox WHERE state != 'dropped'"
                ).fetchall():
                    if str(r_rid or "").strip() in sib_ids or (
                        _norm_match_name(str(r_rdn or "")) in matched_names
                        and bool(_norm_match_name(str(r_rdn or "")))
                    ):
                        _consider(r_ts)
        except Exception:  # noqa: BLE001
            pass
        finally:
            cconn.close()

    if latest is None:
        return None
    return (ref_dt - latest).total_seconds() / 3600.0


def build_problem_aware_message(
    *,
    waiting_for: str,
    next_action_type: str,
    blocker_code: str,
    followup_round: int,
    mt5_id: str = "",
    verified_or_signed_up: bool = False,
) -> str:
    """Return human-voice Thai proactive care message matching `lunar_proactive_goal_engine_spec.md` §3.

    CEO 2026-12-30 17:19 TH (`#164`): after signup/verification, NEVER ask 'ยังสนใจอยู่ไหมครับ'
    or 'สะดวกเทรดโบรกไหน'; use ONLY `POST_SIGNUP_CHECKIN_MSG`.
    """
    if verified_or_signed_up or bool(str(mt5_id or "").strip()) or waiting_for == "first_trade":
        return POST_SIGNUP_CHECKIN_MSG

    if next_action_type == "exness_72h_checkin" or waiting_for == "exness_3d_approval":
        return POST_SIGNUP_CHECKIN_MSG

    if waiting_for == "blocker_resolution":
        if blocker_code == "exness_bot_no_reason":
            if followup_round <= 1:
                return (
                    "เรื่องแชทบอท Exness ลองพิมพ์ขอคุยเจ้าหน้าที่หรือยังครับ "
                    "ถ้ายังติดอยู่เดี๋ยวแอดมินส่งวิธีเปิดโปรไฟล์อีเมลใหม่ที่ใช้เวลา 5 นาทีให้แทนนะครับ"
                )
            return (
                "ถ้าฝั่งบอท Exness ยังย้ายไม่ได้ แอดมินแนะนำสมัครโปรไฟล์อีเมลใหม่จะไวที่สุดครับ "
                "ติดขั้นตอนไหนทักบอกแอดมินได้เลยนะครับ"
            )
        if blocker_code in ("exness_cooldown", "exness_partner_rejected"):
            if followup_round <= 1:
                return (
                    "เรื่องเปิดโปรไฟล์อีเมลใหม่ของ Exness ลองทำดูหรือยังครับ "
                    "ใช้ KYC ชื่อเดิมได้เลย ติดตรงไหนแจ้งแอดมินช่วยดูให้ได้นะครับ"
                )
            return "ยังสนใจผูกพอร์ตรับเงินคืนรีเบตอยู่ไหมครับ ถ้าติดขั้นตอนสมัครอีเมลใหม่ ทักหาแอดมินได้ตลอดเลยครับ"
        if blocker_code == "login_or_apple_id":
            if followup_round <= 1:
                return "เข้าหน้าเว็บ Exness ผ่านล็อกอินปกติได้หรือยังครับ ถ้าติดตรง Apple ID แจ้งแอดมินช่วยดูขั้นตอนให้ได้นะครับ"
            return "ถ้ายังล็อกอินเข้าตั้งค่าพาร์ทเนอร์ไม่ได้ ทักบอกแอดมินได้เลยนะครับ เดี๋ยวช่วยไล่ทีละขั้นให้ครับ"

    if followup_round <= 1:
        return "เป็นไงบ้างครับ ติดขั้นตอนไหนหรือทำไม่เป็น แจ้งได้เลยนะครับ"
    return "ยังสนใจรับเงินคืนรีเบตอยู่ไหมครับ ถ้าติดตรงไหนให้แอดมินช่วยดูให้ได้นะครับ"


def _log_failure(what: str, exc: BaseException) -> None:
    """Exception type and stack frames only: messages can carry customer data."""
    sys.stderr.write(
        f"[lunar-goal-watchdog] {what} failed: {type(exc).__name__}\n"
        + "".join(traceback.format_tb(exc.__traceback__))
    )


def _deliver_tiktok_dm(*, handle: str, channel_slug: str, text: str, state_dir: Path) -> dict[str, Any]:
    """One live proactive TikTok DM, under the same holds as the DM follow-up sweep."""
    from tools.bl_dm.browser import BlDmBrowser, DmRefused
    from tools.bl_dm.channel import DEFAULT_CHANNEL, UnknownChannelError, resolve_channel
    from tools.bl_dm.intent import load_config
    from tools.home_lock import HomeLockHeld

    def refuse(code: str) -> dict[str, Any]:
        return {"ok": False, "error": code, "code": code}

    try:
        ch = resolve_channel(channel_slug)
    except UnknownChannelError:
        ch = DEFAULT_CHANNEL
    # Without a record none of the holds below can be checked, so nothing is sent.
    if not (state_dir / ch.ledger_filename).is_file():
        return refuse("no_dm_record")
    with DMLedger(state_dir, ledger_filename=ch.ledger_filename) as ledger:
        conv = ledger.get_conversation(user_handle=handle)
        if conv is None:
            return refuse("no_dm_record")
        now = datetime.now(timezone.utc)
        # A person owns this thread, it is finished, or we wrote within 24 h.
        last_out = _parse_iso_utc(str(conv.get("last_out_at") or ""))
        if (
            conv.get("needs_human")
            or conv.get("stage") == "done"
            or (last_out is not None and (now - last_out).total_seconds() < 86400)
        ):
            return refuse("recent_outbound")
        in_row = ledger._conn.execute(
            "SELECT MAX(ts) FROM messages WHERE conversation_id=? AND direction='in'",
            (int(conv["id"]),),
        ).fetchone()
        last_in = _parse_iso_utc(str(in_row[0])) if in_row and in_row[0] else None
        if last_in is not None and (now - last_in).total_seconds() > 47.5 * 3600:
            return refuse("tiktok_48h_window_closed")

    dm = None
    try:
        with BlDmBrowser(
            channel=ch,
            config=load_config(ch.config_path),
            state_dir=state_dir,
            dry_run=False,
            lock_purpose=f"lunar-goal-watchdog:{ch.slug}",
            lock_wait_s=20,
        ) as browser:
            browser._ensure_page()
            dm = browser
            sent = browser.send_dm(handle, text, allow_existing=True, allow_after_out=True)
    except HomeLockHeld:
        return refuse("lock_busy")
    except DmRefused as exc:
        if dm is not None and dm.send_clicked:  # a later part was refused; the first one is out
            return refuse("send_unconfirmed")
        return refuse("dm_blocked" if exc.kind in ("blocked", "dm_privacy_blocked") else exc.kind)
    except Exception as exc:  # noqa: BLE001
        _log_failure("tiktok dm send", exc)
        if dm is None:
            return refuse("browser_unavailable")
        return refuse("send_unconfirmed" if dm.send_clicked else f"not_sent:{type(exc).__name__}")
    if sent.get("status") != "sent" or not sent.get("sent_parts"):
        return refuse("send_unconfirmed")

    try:
        with DMLedger(state_dir, ledger_filename=ch.ledger_filename) as ledger:
            conv = ledger.upsert_conversation(handle, stage="replied")
            ledger.record_message(
                conversation_id=int(conv["id"]),
                user_handle=handle,
                direction="out",
                mode="defense",
                text=text,
                status="sent",
            )
    except Exception as exc:  # noqa: BLE001 -- the DM is out; never report it as unsent
        _log_failure("tiktok ledger record", exc)
    return {"ok": True, "platform": "tiktok_dm", "channel_slug": channel_slug}


def _default_deliver_message(
    *,
    platform: str,
    channel_slug: str,
    platform_user_id: str,
    display_name: str,
    text: str,
    live_send: bool,
    care_state_dir: Path | None = None,
    bl_dm_state_dir: Path = BL_DM_STATE_DIR_CONTABO,
    coo_box: str = DEFAULT_COO_AGY_BOX,
    notify_coo_fn: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Deliver 1 proactive care bubble on `line_oa` or `tiktok_dm` with strict brand & anti-duplicate gates."""
    if "%" in text:
        return {"ok": False, "error": "pct_symbol_forbidden"}
    if channel_slug == "black_liquidity":
        bl_errs = validate_bl_line_oa_bubbles([text])
        if bl_errs:
            return {"ok": False, "error": "bl_brand_gate:" + ",".join(bl_errs)}

    if not live_send:
        return {"ok": True, "dry_run": True, "platform": platform, "channel_slug": channel_slug}

    if platform == "line_oa":
        if channel_slug not in ("black_liquidity", "mooniex"):
            return {"ok": False, "error": f"unsupported_line_oa_channel:{channel_slug}"}
        prof = get_channel_profile(channel_slug)
        db_path = (care_state_dir / prof.default_db_path.name) if care_state_dir else prof.default_db_path
        # A new, empty record would hide what we already wrote to this customer.
        if not db_path.is_file():
            return {"ok": False, "error": "no_line_record", "code": "no_line_record"}
        conn, outbox, _ = care_outbox.open_runtime(db_path, account_slug=channel_slug)
        try:
            from lib.care import follow_events

            care_runner._ensure_auxiliary_tables(conn)
            if follow_events.is_line_user_blocked(conn, account_slug=channel_slug, line_user_id=platform_user_id):
                return {"ok": False, "error": follow_events.CANCEL_REASON, "code": follow_events.CANCEL_REASON}
            silence_hold, silence_why, last_out = care_runner._recent_customer_outbound_state(
                conn,
                customer_id=platform_user_id,
                oa_messages=None,
                now_utc=datetime.now(timezone.utc),
            )
            if silence_hold:
                return {"ok": False, "error": f"holding_silence:{silence_why}", "code": "recent_outbound"}
            is_dup, dup_why = care_runner._is_near_duplicate_outbound([text], last_out)
            if is_dup:
                return {"ok": False, "error": f"duplicate:{dup_why}", "code": "duplicate"}
            idem = make_idempotency_key(
                prof.channel_basic_id,
                platform_user_id,
                "goal-watchdog-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12],
                _utc_now_iso()[:13],
            )
            from lib.care.outbound_facts import OutboundFactsBlockedError, notify_enqueue_blocked

            try:
                out_id, _ = outbox.enqueue(
                    idempotency_key=idem,
                    recipient_id=platform_user_id,
                    recipient_display_name=display_name,
                    message_kind="care_reply",
                    payload=[{"type": "text", "text": text}],
                    reply_token=None,
                    channel_basic_id=prof.channel_basic_id,
                )
                follow_events.mark_followup_outbox(conn, out_id)
            except OutboundFactsBlockedError as exc:
                notify_enqueue_blocked(
                    "lunar_goal_watchdog",
                    exc,
                    outbox=outbox,
                    notify_fn=notify_coo_fn,
                    dedupe_key=idem,
                    coo_box=coo_box,
                )
                return {
                    "ok": False,
                    "platform": "line_oa",
                    "channel_slug": channel_slug,
                    "error": str(exc),
                    "code": "outbound_facts_blocked",
                    "reasons": list(exc.reasons),
                }
        finally:
            conn.close()
        try:
            drain_res = care_outbox.drain_outbox_winbox(
                db_path=db_path,
                live=True,
                coo_box=coo_box,
                account_slug=channel_slug,
            )
        except Exception as exc:  # noqa: BLE001 -- the queued row goes out with the next drain
            _log_failure("drain after enqueue", exc)
            drain_res = {"ok": False, "error": type(exc).__name__}
        return {"ok": True, "platform": "line_oa", "channel_slug": channel_slug, "outbox_id": out_id, "drain": drain_res}

    if platform == "tiktok_dm":
        handle = platform_user_id.lstrip("@").strip()
        if not handle:
            return {"ok": False, "error": "empty_tiktok_handle"}
        eff_dm_dir = bl_dm_state_dir
        if bl_dm_state_dir == BL_DM_STATE_DIR_CONTABO and channel_slug == "mypasakon":
            from tools.bl_dm.channel import resolve_channel

            eff_dm_dir = resolve_channel("mypasakon").state_dir
        return _deliver_tiktok_dm(
            handle=handle, channel_slug=channel_slug, text=text, state_dir=eff_dm_dir
        )

    return {"ok": False, "error": f"unsupported_platform:{platform}"}


def _deliver_with_cross_platform_fallback(
    crm_store: CentralCrmStore,
    case: Mapping[str, Any],
    *,
    text: str,
    live_send: bool,
    deliver_fn: Callable[..., dict[str, Any]],
    care_state_dir: Path | None = None,
) -> dict[str, Any]:
    """Send on case's platform; if TikTok 48h window closed, fall back to linked LINE OA identity."""
    plat = str(case.get("platform") or "tiktok_dm")
    c_slug = str(case.get("channel_slug") or "black_liquidity")
    puid = str(case.get("platform_user_id") or "")
    dname = str(case.get("display_name") or puid)

    primary = deliver_fn(
        platform=plat,
        channel_slug=c_slug,
        platform_user_id=puid,
        display_name=dname,
        text=text,
        live_send=live_send,
    )
    if primary.get("ok"):
        return {**primary, "used_cross_platform_fallback": False}

    if plat == "tiktok_dm" and str(primary.get("code") or primary.get("error") or "") in (
        "tiktok_48h_window_closed",
        "composer_missing",
        "dm_blocked",
    ):
        idents = crm_store.get_linked_identities(str(case.get("customer_id") or ""))
        line_ident = next(
            (
                it
                for it in idents
                if it.get("platform") == "line_oa"
                and (it.get("channel_slug") == c_slug or it.get("channel_slug") == "black_liquidity")
            ),
            None,
        )
        if line_ident is not None:
            from lib.care.follow_events import is_line_user_blocked_in_state_dir

            if not is_line_user_blocked_in_state_dir(
                channel_slug=str(line_ident["channel_slug"]),
                line_user_id=str(line_ident["platform_user_id"]),
                care_state_dir=care_state_dir,
            ):
                fb_res = deliver_fn(
                    platform="line_oa",
                    channel_slug=str(line_ident["channel_slug"]),
                    platform_user_id=str(line_ident["platform_user_id"]),
                    display_name=dname,
                    text=text,
                    live_send=live_send,
                )
                if fb_res.get("ok"):
                    return {**fb_res, "used_cross_platform_fallback": True, "fallback_from": "tiktok_dm"}

    return {**primary, "used_cross_platform_fallback": False}


class _ReadOnlyCrm:
    """The CRM of a run that sends nothing: reads go through, no turn is recorded. A trial run used to
    record each follow-up as sent, so the customer never got the real one."""

    def __init__(self, store: CentralCrmStore) -> None:
        self._store = store

    def list_due_goal_cases(self, **kw: Any) -> list[dict[str, Any]]:
        return self._store.list_due_goal_cases(**kw)

    def get_linked_identities(self, customer_id: str) -> list[dict[str, Any]]:
        return self._store.get_linked_identities(customer_id)

    def upsert_turn(self, turn: Mapping[str, Any]) -> dict[str, Any]:
        return {}


def run_goal_watchdog(
    crm_store: CentralCrmStore,
    *,
    now_iso: str | None = None,
    limit: int = 25,
    checks_only: bool = False,
    live_send: bool = False,
    hold_mooniex_rebate_cases: bool = True,
    channel: str | None = None,
    broker_signal_fn: Callable[..., dict[str, Any]] = default_broker_trade_rebate_signal,
    deliver_fn: Callable[..., dict[str, Any]] = _default_deliver_message,
    notify_coo_fn: Callable[[str], bool] | None = None,
    care_state_dir: Path | None = None,
) -> dict[str, Any]:
    """Process due Goal Engine cases across the Silent Read-Only Broker API lane and Proactive Care lane.

    With `live_send=False` it only reports: no message, no CRM change, no alert to the COS.
    With `checks_only=True` it does the broker checks and leaves the "how is it going" messages alone: the LINE care
    sweep and the TikTok DM sweep already send those, 24 h and 48 h after the last word, so both would write."""
    if not live_send:
        crm_store = _ReadOnlyCrm(crm_store)  # type: ignore[assignment]
        notify_coo_fn = None
    want_channel = str(channel or "").strip().lower()
    ref_iso = str(now_iso or _utc_now_iso()).strip()
    ref_dt = _parse_iso_utc(ref_iso) or datetime.now(timezone.utc)
    _action_priority = {
        "silent_api_rebate_check": 0,
        "silent_api_trade_check": 1,
        "exness_72h_checkin": 2,
        "dm_followup": 3,
    }
    due_cases = sorted(
        crm_store.list_due_goal_cases(now_iso=ref_iso, limit=max(limit, 500) if (checks_only or want_channel) else limit),
        key=lambda r: (_action_priority.get(str(r.get("next_action_type") or ""), 9), str(r.get("next_action_at") or "")),
    )
    if want_channel and want_channel != "all":
        due_cases = [r for r in due_cases if str(r.get("channel_slug") or "").strip().lower() == want_channel]
    if checks_only:
        due_cases = [r for r in due_cases if str(r.get("next_action_type") or "").startswith("silent_api_")]
    due_cases = due_cases[:limit]
    messaged_customers: set[str] = set()

    stats: dict[str, Any] = {
        "ok": True,
        "ts": ref_iso,
        "live_send": live_send,
        "due_inspected": len(due_cases),
        "first_trade_detected": 0,
        "rebate_cycle_completed": 0,
        "traded_but_no_rebate_alerts": 0,
        "proactive_messages_sent": 0,
        "cross_platform_fallbacks": 0,
        "silent_rescheduled": 0,
        "skipped_mooniex_rebate_hold": 0,
        "send_unconfirmed": 0,
        "delivery_failed": 0,
        "errors": 0,
        "items": [],
    }

    def _handle_case(case: Mapping[str, Any]) -> None:
        c_slug = str(case.get("channel_slug") or "")
        plat = str(case.get("platform") or "")
        puid = str(case.get("platform_user_id") or "")
        dname = str(case.get("display_name") or puid)
        c_type = str(case.get("case_type") or "onboarding")
        broker = str(case.get("broker") or "unknown")
        mt5_id = str(case.get("mt5_account_id") or "").strip()
        waiting = str(case.get("waiting_for") or "none")
        act_type = str(case.get("next_action_type") or "none")
        blocker = str(case.get("blocker_code") or "none")
        fu_cnt = int(case.get("followup_count") or 0)

        if not puid:
            return

        # HARD Governance Gate: never touch @mooniex rebate support cases while MOONIEX_HOLD_REBATE_CASES=1
        if hold_mooniex_rebate_cases and c_slug == "mooniex" and c_type == "rebate_support":
            stats["skipped_mooniex_rebate_hold"] += 1
            return

        # --- LANE A1: Silent Read-Only Trade Volume Check (0 LLM tokens) ---
        if act_type == "silent_api_trade_check":
            if (
                mt5_id
                or str(case.get("outcome_status") or "").strip().lower() == "success"
                or str(case.get("stage") or "").strip().lower() in _VERIFIED_STAGES
            ):
                sync_verified_to_care_db(c_slug, puid, dname)
            if not mt5_id or broker not in ("exness", "xm"):
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "watchdog_clear",
                        "waiting_for": "none",
                        "next_action_type": "none",
                        "crm_patch": {"case_type": c_type, "stage": str(case["stage"])},
                    }
                )
                return

            sig = broker_signal_fn(broker=broker, account_id=mt5_id)
            if sig.get("ok") and sig.get("has_traded"):
                d1_iso = _next_d1_11th_iso(ref_iso)
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "silent_trade_detected",
                        "first_trade_at": ref_iso,
                        "waiting_for": "first_rebate_payout",
                        "next_action_type": "silent_api_rebate_check",
                        "next_action_at": d1_iso,
                        "crm_patch": {
                            "case_type": c_type,
                            "broker": broker,
                            "stage": "first_trade_detected",
                            "outcome_status": "success",
                            "blocker_code": "none",
                            "mt5_account_id": mt5_id,
                            "latest_context_summary": f"ตรวจเจอการเทรดไม้แรกบน MT5 {mt5_id} รอเช็กเงินคืนรีเบตวันถัดไป",
                        },
                    }
                )
                stats["first_trade_detected"] += 1
                sync_verified_to_care_db(c_slug, puid, dname)
                stats["items"].append({"case_id": case["case_id"], "event": "first_trade_detected", "mt5": mt5_id})
                return

            ver_dt = _parse_iso_utc(str(case.get("verified_at") or case.get("updated_at") or "")) or ref_dt
            elapsed_h = (ref_dt - ver_dt).total_seconds() / 3600.0
            if elapsed_h >= 72.0 and fu_cnt == 0 and not checks_only:
                nudge_txt = (
                    f"พอร์ต MT5 {mt5_id} ผูกสิทธิ์เรียบร้อยแล้วนะครับ "
                    "ถ้าเริ่มเทรดเมื่อไหร่ระบบจะสะสมเงินคืนให้เลย มีอะไรให้แอดมินช่วยดูเพิ่มเติมแจ้งได้ตลอดครับ"
                )
                if str(case.get("customer_id") or "-") in messaged_customers:
                    deliv = {"ok": False, "code": "same_person_already_messaged"}  # one person with two cases
                else:
                    deliv = _deliver_with_cross_platform_fallback(
                        crm_store, case, text=nudge_txt, live_send=live_send, deliver_fn=deliver_fn
                    )
                if deliv.get("ok"):
                    messaged_customers.add(str(case.get("customer_id") or ""))
                    stats["proactive_messages_sent"] += 1
                    if deliv.get("used_cross_platform_fallback"):
                        stats["cross_platform_fallbacks"] += 1
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "lunar_agno",
                        "action": "followup",
                        "followup_count": 1,
                        "outbound_summary": nudge_txt if deliv.get("ok") else "",
                        "waiting_for": "first_trade",
                        "next_action_type": "silent_api_trade_check",
                        "next_action_at": _add_hours_iso(ref_iso, 24),
                        "crm_patch": {"case_type": c_type, "stage": "verified_active", "mt5_account_id": mt5_id},
                    }
                )
                stats["items"].append({"case_id": case["case_id"], "event": "72h_zero_lot_reassurance", "delivered": bool(deliv.get("ok"))})
            elif elapsed_h >= 14.0 * 24.0:
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "watchdog_dormant_stop",
                        "waiting_for": "none",
                        "next_action_type": "none",
                        "crm_patch": {"case_type": c_type, "stage": "verified_active", "mt5_account_id": mt5_id},
                    }
                )
            else:
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "silent_reschedule",
                        "waiting_for": "first_trade",
                        "next_action_type": "silent_api_trade_check",
                        "next_action_at": _add_hours_iso(ref_iso, 24),
                        "crm_patch": {"case_type": c_type, "stage": "verified_active", "mt5_account_id": mt5_id},
                    }
                )
                stats["silent_rescheduled"] += 1
            return

        # --- LANE A2: Silent Read-Only Commission + Client Rebate Check (`TRUE DONE` vs Anomaly Alert) ---
        if act_type == "silent_api_rebate_check":
            sig = broker_signal_fn(broker=broker, account_id=mt5_id)
            if not sig.get("ok"):
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "silent_retry",
                        "waiting_for": "first_rebate_payout",
                        "next_action_type": "silent_api_rebate_check",
                        "next_action_at": _add_hours_iso(ref_iso, 6),
                        "crm_patch": {"case_type": c_type, "stage": "first_trade_detected", "mt5_account_id": mt5_id},
                    }
                )
                stats["silent_rescheduled"] += 1
                return

            if sig.get("partner_commission_active") and sig.get("client_rebate_active"):
                congrats_txt = (
                    f"แอดมินเช็กหลังบ้านให้แล้วนะครับ พอร์ต MT5 {mt5_id} เริ่มได้รับเงินคืนรีเบตเรียบร้อยแล้ว "
                    "ยินดีด้วยนะครับ เทรดได้ยาวๆ เลย ถ้าติดตรงไหนทักหาแอดมินได้ตลอดครับ"
                )
                deliv = _deliver_with_cross_platform_fallback(
                    crm_store, case, text=congrats_txt, live_send=live_send, deliver_fn=deliver_fn
                )
                if deliv.get("ok"):
                    messaged_customers.add(str(case.get("customer_id") or ""))
                    stats["proactive_messages_sent"] += 1
                    if deliv.get("used_cross_platform_fallback"):
                        stats["cross_platform_fallbacks"] += 1
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "lunar_agno",
                        "action": "rebate_cycle_complete",
                        "first_rebate_confirmed_at": ref_iso,
                        "outbound_summary": congrats_txt if deliv.get("ok") else "",
                        "waiting_for": "none",
                        "next_action_type": "none",
                        "crm_patch": {
                            "case_type": c_type,
                            "broker": broker,
                            "stage": "rebate_cycle_complete",
                            "outcome_status": "success",
                            "blocker_code": "none",
                            "mt5_account_id": mt5_id,
                            "latest_context_summary": f"TRUE DONE: พอร์ต MT5 {mt5_id} เทรดจริง + ค่าคอมเข้า + ลูกค้าได้รับเงินคืนรีเบตรอบแรกเรียบร้อย",
                        },
                    }
                )
                stats["rebate_cycle_completed"] += 1
                sync_verified_to_care_db(c_slug, puid, dname)
                stats["items"].append({"case_id": case["case_id"], "event": "rebate_cycle_complete", "mt5": mt5_id})
                return

            # Traded, but client_rebate_active == False -> Proactive Anomaly Catch! Alert COS immediately!
            plan_note = str(sig.get("rebate_plan") or "unknown")
            detail = f"ตรวจพบพอร์ต MT5 {mt5_id} ({broker}) มีออเดอร์เทรดแล้วแต่ยอดรีเบตลูกค้าเป็น 0 (plan={plan_note})"
            crm_store.upsert_turn(
                {
                    "ts": ref_iso,
                    "platform": plat,
                    "channel_slug": c_slug,
                    "platform_user_id": puid,
                    "display_name": dname,
                    "assigned_to": "coo",
                    "actor": "system",
                    "action": "escalate",
                    "waiting_for": "coo_action",
                    "next_action_type": "none",
                    "crm_patch": {
                        "case_type": c_type,
                        "broker": broker,
                        "stage": "first_trade_detected",
                        "outcome_status": "blocked",
                        "blocker_code": "traded_but_no_rebate",
                        "blocker_detail": detail,
                        "mt5_account_id": mt5_id,
                        "latest_context_summary": detail,
                    },
                }
            )
            if notify_coo_fn is not None:
                alert_msg = (
                    f"[LuNar Goal Watchdog -> COS ALERT · traded_but_no_rebate]\n"
                    f"- ลูกค้า: {dname} ({plat}/{c_slug} · {puid})\n"
                    f"- โบรกเกอร์ / พอร์ต: {broker.upper()} MT5 {mt5_id} (plan={plan_note})\n"
                    f"- สิ่งที่ตรวจพบ: ลูกค้าเทรดแล้ว แต่ยอดเงินคืนรีเบตลูกค้า = 0 (ห้าม LuNar แก้แผนเองตามกฎ Read-Only — กรุณาตรวจแผนและส่ง RunCard ให้ CEO แก้ก่อนลูกค้ารู้ตัวครับ)"
                )
                notify_coo_fn(alert_msg)
            stats["traded_but_no_rebate_alerts"] += 1
            sync_verified_to_care_db(c_slug, puid, dname)
            stats["items"].append({"case_id": case["case_id"], "event": "traded_but_no_rebate_alert", "mt5": mt5_id})
            return

        # --- LANE B: Problem-Aware & Exness +72h Proactive Care Check-In ---
        if act_type in ("exness_72h_checkin", "dm_followup"):
            is_verified_case = (
                bool(mt5_id)
                or str(case.get("outcome_status") or "").strip().lower() == "success"
                or str(case.get("stage") or "").strip().lower() in _VERIFIED_STAGES
            )
            if is_verified_case:
                sync_verified_to_care_db(c_slug, puid, dname)
            # `#164` Iron Anti-Spam Cap: >=3 trailing outbound bubbles -> HARD STOP
            if int(case.get("trailing_out_count") or 0) >= 3:
                stats["items"].append({"case_id": case["case_id"], "event": "suppressed_trailing_out_cap"})
                return
            # `#164` Iron Anti-Spam Cap: <24h cross-engine outbound cooldown
            elapsed_out_h = _recent_cross_engine_outbound_hours(
                crm_store,
                case_id=case.get("case_id"),
                channel_slug=c_slug,
                platform_user_id=puid,
                display_name=dname,
                ref_dt=ref_dt,
            )
            if elapsed_out_h is not None and elapsed_out_h < 24.0:
                stats["silent_rescheduled"] += 1
                stats["items"].append({"case_id": case["case_id"], "event": "suppressed_24h_cross_engine_cooldown"})
                return
            cust_key = str(case.get("customer_id") or "")
            if cust_key and cust_key in messaged_customers:
                # Anti-spam across linked platforms: never send 2 proactive messages to the same human in one sweep
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "defer_cross_platform_dedup",
                        "waiting_for": waiting,
                        "next_action_type": act_type,
                        "next_action_at": _add_hours_iso(ref_iso, 24),
                        "crm_patch": {"case_type": c_type, "stage": str(case["stage"]), "blocker_code": blocker},
                    }
                )
                stats["silent_rescheduled"] += 1
                return

            if fu_cnt >= 2 and act_type == "dm_followup":
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "followup_cap_reached",
                        "followup_count": fu_cnt,
                        "waiting_for": "none",
                        "next_action_type": "none",
                        "crm_patch": {
                            "case_type": c_type,
                            "stage": str(case["stage"]),
                            "outcome_status": "ghosted",
                            "blocker_code": blocker if blocker != "none" else "no_reply_after_2_followups",
                        },
                    }
                )
                return

            next_round = fu_cnt + 1
            if plat == "line_oa":
                from lib.care.follow_events import is_line_user_blocked_in_state_dir

                if is_line_user_blocked_in_state_dir(
                    channel_slug=c_slug,
                    line_user_id=puid,
                    care_state_dir=care_state_dir,
                ):
                    stats["items"].append({"case_id": case["case_id"], "event": "suppressed_line_unfollow"})
                    return
            care_msg = build_problem_aware_message(
                waiting_for=waiting,
                next_action_type=act_type,
                blocker_code=blocker,
                followup_round=next_round,
                mt5_id=mt5_id,
                verified_or_signed_up=is_verified_case,
            )
            deliv = _deliver_with_cross_platform_fallback(
                crm_store,
                case,
                text=care_msg,
                live_send=live_send,
                deliver_fn=deliver_fn,
                care_state_dir=care_state_dir,
            )
            if deliv.get("ok"):
                if cust_key:
                    messaged_customers.add(cust_key)
                stats["proactive_messages_sent"] += 1
                if deliv.get("used_cross_platform_fallback"):
                    stats["cross_platform_fallbacks"] += 1
                still_more = (act_type == "exness_72h_checkin") or (next_round < 2)
                next_w = "mt5_id" if act_type == "exness_72h_checkin" else (waiting if still_more else "none")
                next_t = "dm_followup" if still_more else "none"
                next_at = _add_hours_iso(ref_iso, 48 if act_type == "exness_72h_checkin" else 24) if still_more else None
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "lunar_agno",
                        "action": "followup",
                        "followup_count": next_round,
                        "outbound_summary": care_msg,
                        "waiting_for": next_w,
                        "next_action_type": next_t,
                        "next_action_at": next_at,
                        "crm_patch": {
                            "case_type": c_type,
                            "broker": broker,
                            "stage": str(case["stage"]),
                            "blocker_code": blocker,
                            "mt5_account_id": mt5_id or None,
                        },
                    }
                )
                stats["items"].append(
                    {
                        "case_id": case["case_id"],
                        "event": act_type,
                        "round": next_round,
                        "cross_platform": bool(deliv.get("used_cross_platform_fallback")),
                    }
                )
            elif str(deliv.get("code") or "") == "recent_outbound":
                # Platform follow-up recently sent a bubble; advance next_action_at by +24h without double-sending
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "defer_recent_outbound",
                        "waiting_for": waiting,
                        "next_action_type": act_type,
                        "next_action_at": _add_hours_iso(ref_iso, 24),
                        "crm_patch": {"case_type": c_type, "stage": str(case["stage"]), "blocker_code": blocker},
                    }
                )
                stats["silent_rescheduled"] += 1
            elif str(deliv.get("code") or "") == "send_unconfirmed":
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "followup_send_unconfirmed",
                        "followup_count": next_round,
                        "waiting_for": "none",
                        "next_action_type": "none",
                        "crm_patch": {"case_type": c_type, "stage": str(case["stage"]), "blocker_code": blocker},
                    }
                )
                stats["send_unconfirmed"] += 1
                if notify_coo_fn is not None:
                    notify_coo_fn(
                        f"[LuNar Goal Watchdog] follow-up may or may not have been delivered "
                        f"(case {case['case_id']}). Please check the thread; it will not be resent."
                    )
            elif str(deliv.get("code") or deliv.get("error") or "") in ("tiktok_48h_window_closed", "composer_missing"):
                # TikTok 48h window closed and no linked LINE OA identity -> stop DM timer cleanly
                crm_store.upsert_turn(
                    {
                        "ts": ref_iso,
                        "platform": plat,
                        "channel_slug": c_slug,
                        "platform_user_id": puid,
                        "display_name": dname,
                        "actor": "system",
                        "action": "tiktok_48h_window_closed",
                        "waiting_for": "none",
                        "next_action_type": "none",
                        "crm_patch": {"case_type": c_type, "stage": str(case["stage"]), "blocker_code": blocker},
                    }
                )
            else:
                _defer(case, 1 if str(deliv.get("code") or "") in ("lock_busy", "browser_unavailable") else 6)
                stats["delivery_failed"] += 1

    def _defer(case: Mapping[str, Any], hours: int) -> None:
        """Move a case back in the queue so it cannot keep its slot ahead of the others."""
        crm_store.upsert_turn(
            {
                "ts": ref_iso,
                "platform": str(case.get("platform") or ""),
                "channel_slug": str(case.get("channel_slug") or ""),
                "platform_user_id": str(case.get("platform_user_id") or ""),
                "actor": "system",
                "action": "watchdog_defer",
                "waiting_for": str(case.get("waiting_for") or "none"),
                "next_action_type": str(case.get("next_action_type") or "none"),
                "next_action_at": _add_hours_iso(ref_iso, hours),
                "crm_patch": {
                    "case_type": str(case.get("case_type") or "onboarding"),
                    "stage": str(case.get("stage")),
                    "blocker_code": str(case.get("blocker_code") or "none"),
                },
            }
        )

    for case in due_cases:
        try:
            _handle_case(case)
        except Exception as exc:  # noqa: BLE001 -- one bad case must not stop the sweep
            stats["errors"] += 1
            _log_failure(f"case {case.get('case_id')}", exc)
            try:
                _defer(case, 24)
            except Exception as defer_exc:  # noqa: BLE001
                _log_failure(f"defer of case {case.get('case_id')}", defer_exc)
    if due_cases and stats["errors"] == len(due_cases):
        stats["ok"] = False

    return stats


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="LuNar Proactive Care & Goal Engine Watchdog")
    p.add_argument("--sqlite-db", default="", help="optional SQLite CRM path when ORG_DB_URL is unset")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--checks-only", action="store_true", help="broker checks, no follow-up messages (the sweeps send them)")
    p.add_argument("--live-send", action="store_true")
    p.add_argument("--channel", choices=("black_liquidity", "mypasakon", "all"), default="all",
                   help="filter due goal cases by channel slug (default: all)")
    p.add_argument("--cos-box", "--coo-box", dest="cos_box", default=os.environ.get("LUNAR_COS_BOX") or os.environ.get("LUNAR_COO_BOX", DEFAULT_COS_AGY_BOX))
    args = p.parse_args(argv)

    from tools.lunar_gateway_api import _default_notify_cos  # noqa: E402

    store = CentralCrmStore(
        sqlite_path=Path(args.sqlite_db) if args.sqlite_db else None,
        skills_root=ROOT / ".claude" / "skills",
    )
    hold_rebate = (os.environ.get("MOONIEX_HOLD_REBATE_CASES") or "1").strip().lower() not in ("0", "false", "no")
    res = run_goal_watchdog(
        store,
        limit=args.limit,
        checks_only=bool(args.checks_only),
        live_send=bool(args.live_send),
        hold_mooniex_rebate_cases=hold_rebate,
        channel=args.channel,
        notify_coo_fn=lambda body: _default_notify_cos(body, coo_box=args.cos_box),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
