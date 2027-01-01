#!/usr/bin/env python3
"""Backfill existing TikTok DM (`bl_dm.sqlite3`) and LINE OA (`care_bl_runtime.db` / `care_runtime.db`)
conversations into MoonieX Central CRM v1 (`ORG_DB_URL` PostgreSQL or SQLite test target).

Idempotent: safe to re-run at any time.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.crm.central_crm import CentralCrmStore, _parse_iso_utc, resolve_active_skill_version  # noqa: E402
from tools.care_runner import MOONIEX_REBATE_CASE_RE  # noqa: E402

_MT5_RE = re.compile(r"(?<!\d)(\d{6,10})(?!\d)")
_KNOWN_PARTNER_CODES = ("1076642734510546315", "898DY", "MNVIP30", "MNFUNDS", "QPHQ7")
_SPONSOR_SALES_RE = re.compile(
    r"(?:เป็นเซล|ติดต่องาน|สปอนเซอร์|sponsor|collab|โฆษณา|โปรโมท|ขอเรท)",
    re.IGNORECASE,
)


def _extract_mt5(text: str) -> str | None:
    for m in _MT5_RE.finditer(text or ""):
        cand = m.group(1)
        if cand not in ("769658",):
            return cand
    return None


def _detect_partner_code(text: str) -> str | None:
    upper = (text or "").upper()
    for code in _KNOWN_PARTNER_CODES:
        if code in upper:
            return code
    return None


def _infer_route(broker: str, text_all: str) -> str:
    low = (text_all or "").lower()
    if "เปลี่ยน partner" in low or "ย้ายพาร์ทเนอร์" in low or "1076642734510546315" in low:
        return "change_partner"
    if "อีเมลใหม่" in low:
        return "new_email"
    if "เปิดบัญชีจริงเพิ่ม" in low or "เปิดพอร์ตเพิ่ม" in low or "mnfunds" in low:
        return "additional_account"
    if "กดลิงก์หน้าโปรไฟล์" in low or "สมัครใหม่" in low or "mnvip30" in low:
        return "new_register"
    return "unknown"


def backfill_tiktok_dm_sqlite(
    store: CentralCrmStore,
    db_path: Path,
    *,
    skill_version: str = "",
    viewer_config: Path | None = None,
) -> dict[str, Any]:
    from lib import dm_test_account as dta

    if not db_path.is_file():
        return {"ok": True, "source": str(db_path), "skipped": "file_not_found", "upserted": 0}
    excluded_viewer, _viewer_warn = dta.load_excluded_test_viewer(viewer_config, warn=True)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    upserted = 0
    try:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(conversations)").fetchall()}
        convs = [dict(r) for r in conn.execute("SELECT * FROM conversations ORDER BY id ASC").fetchall()]
        eff_skill = skill_version or resolve_active_skill_version(store.skills_root)
        for c in convs:
            handle = str(c.get("user_handle") or "").strip()
            if not handle:
                continue
            raw_msgs = [
                dict(m)
                for m in conn.execute(
                    "SELECT direction, text, ts, status FROM messages WHERE conversation_id=? AND status != 'dry_run' ORDER BY id ASC",
                    (c["id"],),
                ).fetchall()
            ]
            msgs = [
                m for m in raw_msgs
                if not dta.is_excluded_test_account(handle, m.get("ts"), excluded_handle=excluded_viewer)
            ]
            if not msgs:
                if raw_msgs:
                    continue
                fallback_ts = c.get("last_user_msg_at") or c.get("created_at") or c.get("updated_at")
                if dta.is_excluded_test_account(handle, fallback_ts, excluded_handle=excluded_viewer):
                    continue
            in_texts = [str(m["text"] or "") for m in msgs if m["direction"] == "in" and m.get("text")]
            out_texts = [str(m["text"] or "") for m in msgs if m["direction"] == "out" and m.get("text")]
            all_txt = "\n".join([*in_texts, *out_texts])

            raw_stage = str(c.get("stage") or "commented")
            broker = str(c.get("broker") or "").strip().lower()
            if broker not in ("exness", "xm", "other"):
                if "exness" in all_txt.lower() or "1076642734510546315" in all_txt:
                    broker = "exness"
                elif re.search(r"\bxm\b|898dy", all_txt, re.IGNORECASE):
                    broker = "xm"
                else:
                    broker = "unknown"

            pcode = _detect_partner_code("\n".join(out_texts))
            mt5_id = _extract_mt5("\n".join(in_texts))
            route = _infer_route(broker, all_txt)
            verified = "อยู่ในระบบรับรีเบตแล้ว" in "\n".join(out_texts) or "ยืนยันบัญชี" in "\n".join(out_texts)

            if verified or raw_stage == "done":
                crm_stage = "verified_active"
            elif mt5_id:
                crm_stage = "mt5_submitted"
            elif raw_stage == "closing_sent" or pcode:
                crm_stage = "steps_sent"
            elif raw_stage in ("intent_matched", "replied") or out_texts:
                crm_stage = "qualifying"
            else:
                crm_stage = "lead_in"

            needs_human = int(c.get("needs_human") or 0) == 1
            nh_reason = str(c.get("needs_human_reason") or "")
            fu_cnt = int(c.get("followup_count") or 0)
            outcome = "success" if crm_stage == "verified_active" else "in_progress"
            blocker = "none"
            blocker_detail = ""
            exness_app = "approved_email_received" if (broker == "exness" and crm_stage == "verified_active") else "none"

            if handle.casefold() == "mypasakon" or _SPONSOR_SALES_RE.search("\n".join(in_texts)):
                outcome = "spam_or_sales"
                blocker = "competitor_or_sales"
                blocker_detail = nh_reason or "partner_or_sales_contact"
            elif "ไม่ขึ้นเหตุผล" in "\n".join(in_texts):
                outcome = "blocked"
                blocker = "exness_bot_no_reason"
                blocker_detail = "ลูกค้าแจ้งบอท Exness ไม่ขึ้นเหตุผลรีเบท"
            elif "ย้ายไม่ได้" in "\n".join(in_texts) or "เปลี่ยนไม่ได้" in "\n".join(in_texts):
                outcome = "blocked"
                blocker = "exness_cooldown"
                blocker_detail = "ลูกค้าแจ้งย้ายพาร์ทเนอร์ไม่ได้"
            elif nh_reason == "image":
                outcome = "blocked"
                blocker = "image_unreadable"
                blocker_detail = "ลูกค้าส่งรูปภาพใน TikTok DM"
            elif broker == "exness" and route == "change_partner" and ("รอ 3 วัน" in all_txt or "รออนุมัติ" in all_txt):
                exness_app = "pending_3d"
                blocker = "exness_pending_3d_approval"
            elif fu_cnt >= 2 and msgs and msgs[-1]["direction"] == "out":
                outcome = "ghosted"
                blocker = "no_reply_after_2_followups"

            vid_at = str(c.get("tutorial_video_shared_at") or "").strip() if "tutorial_video_shared_at" in cols else ""
            last_in = in_texts[-1][:140] if in_texts else ""
            last_out = out_texts[-1][:140] if out_texts else ""
            ctx_sum = (
                f"TikTok DM @{handle} ({broker}/{crm_stage})"
                + (f" | ล่าสุดลูกค้า: {last_in[:70]}" if last_in else "")
                + (f" | รหัส: {pcode}" if pcode else "")
            )[:480]

            ts_val = str(c.get("updated_at") or c.get("created_at") or "")
            ts_dt = _parse_iso_utc(ts_val)
            is_stale_archive = bool(
                ts_dt is not None
                and (datetime.now(timezone.utc) - ts_dt).total_seconds() > 7 * 86400
                and crm_stage != "verified_active"
                and exness_app != "pending_3d"
            )
            turn_payload: dict[str, Any] = {
                "ts": ts_val,
                "platform": "tiktok_dm",
                "channel_slug": "black_liquidity",
                "platform_user_id": f"@{handle.lstrip('@')}",
                "conv_id": str(c.get("external_id") or handle),
                "display_name": handle,
                "skill_version": eff_skill,
                "tutorial_video_shared_at": vid_at or None,
                "followup_count": fu_cnt,
                "assigned_to": "coo" if (needs_human and outcome != "spam_or_sales") else "lunar_agno",
                "actor": "system",
                "action": "backfill",
                "inbound_summary": last_in,
                "outbound_summary": last_out,
                "crm_patch": {
                    "case_type": "onboarding",
                    "broker": broker,
                    "route": route,
                    "stage": crm_stage,
                    "outcome_status": outcome,
                    "blocker_code": blocker,
                    "blocker_detail": blocker_detail,
                    "mt5_account_id": mt5_id,
                    "partner_code_used": pcode,
                    "exness_approval_status": exness_app,
                    "latest_context_summary": ctx_sum,
                },
            }
            if is_stale_archive:
                turn_payload["waiting_for"] = "none"
                turn_payload["next_action_type"] = "none"
            store.upsert_turn(turn_payload)
            upserted += 1
        return {"ok": True, "source": str(db_path), "upserted": upserted}
    finally:
        conn.close()


def backfill_line_oa_sqlite(
    store: CentralCrmStore,
    db_path: Path,
    *,
    channel_slug: str,
    skill_version: str = "",
) -> dict[str, Any]:
    if not db_path.is_file():
        return {"ok": True, "source": str(db_path), "channel_slug": channel_slug, "skipped": "file_not_found", "upserted": 0}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    upserted = 0
    try:
        tables = {
            str(r["name"])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "care_queue" not in tables and "care_outbox" not in tables:
            return {"ok": True, "source": str(db_path), "channel_slug": channel_slug, "upserted": 0}

        customers: dict[str, dict[str, Any]] = {}
        if "care_queue" in tables:
            for r in conn.execute(
                "SELECT customer_id, display_name, text, received_at FROM care_queue ORDER BY rowid ASC"
            ).fetchall():
                cid = str(r["customer_id"] or "").strip()
                if not cid:
                    continue
                rec = customers.setdefault(
                    cid,
                    {"display_name": str(r["display_name"] or cid), "in": [], "out": [], "ts": "", "escalated": False},
                )
                if r["display_name"]:
                    rec["display_name"] = str(r["display_name"])
                if r["text"]:
                    rec["in"].append(str(r["text"]))
                if r["received_at"]:
                    rec["ts"] = str(r["received_at"])

        if "care_outbox" in tables:
            for r in conn.execute(
                "SELECT recipient_id, recipient_display_name, payload_json, state, COALESCE(sent_at, created_at) AS ts FROM care_outbox ORDER BY id ASC"
            ).fetchall():
                cid = str(r["recipient_id"] or "").strip()
                if not cid or str(r["state"] or "") == "dropped":
                    continue
                rec = customers.setdefault(
                    cid,
                    {"display_name": str(r["recipient_display_name"] or cid), "in": [], "out": [], "ts": "", "escalated": False},
                )
                if r["recipient_display_name"]:
                    rec["display_name"] = str(r["recipient_display_name"])
                try:
                    items = json.loads(str(r["payload_json"] or "[]"))
                    for it in items if isinstance(items, list) else []:
                        if isinstance(it, dict) and it.get("text"):
                            rec["out"].append(str(it["text"]))
                except ValueError:
                    pass
                if r["ts"]:
                    rec["ts"] = str(r["ts"])

        if "care_escalations" in tables:
            for r in conn.execute(
                "SELECT customer_id, reason FROM care_escalations WHERE state='pending'"
            ).fetchall():
                cid = str(r["customer_id"] or "").strip()
                if cid in customers:
                    customers[cid]["escalated"] = True
                    customers[cid]["esc_reason"] = str(r["reason"] or "")

        eff_skill = skill_version or resolve_active_skill_version(store.skills_root)
        for cid, rec in customers.items():
            all_txt = "\n".join([*rec["in"], *rec["out"]])
            is_rebate_sup = bool(channel_slug == "mooniex" and MOONIEX_REBATE_CASE_RE.search(all_txt))
            case_type = "rebate_support" if is_rebate_sup else "onboarding"
            if "exness" in all_txt.lower() or "1076642734510546315" in all_txt:
                broker = "exness"
            elif re.search(r"\bxm\b|898dy|mnvip30|mnfunds", all_txt, re.IGNORECASE):
                broker = "xm"
            else:
                broker = "unknown"

            pcode = _detect_partner_code("\n".join(rec["out"]))
            mt5_id = _extract_mt5("\n".join(rec["in"]))
            route = _infer_route(broker, all_txt)
            verified = "อยู่ในระบบรับรีเบตแล้ว" in "\n".join(rec["out"]) or "ยืนยันพอร์ต" in "\n".join(rec["out"]) or "โอนเงินรีเบต" in "\n".join(rec["out"])

            if verified:
                crm_stage = "verified_active"
            elif mt5_id:
                crm_stage = "mt5_submitted"
            elif pcode or "one.exnessonelink.com" in "\n".join(rec["out"]) or "pipaffiliates.com" in "\n".join(rec["out"]):
                crm_stage = "steps_sent"
            elif rec["out"]:
                crm_stage = "qualifying"
            else:
                crm_stage = "lead_in"

            outcome = "success" if verified else "in_progress"
            exness_app = "approved_email_received" if (broker == "exness" and verified) else "none"
            blocker = "none"
            if broker == "exness" and route == "change_partner" and ("รอ 3 วัน" in all_txt or "รออนุมัติ" in all_txt):
                exness_app = "pending_3d"
                blocker = "exness_pending_3d_approval"

            last_in = rec["in"][-1][:140] if rec["in"] else ""
            last_out = rec["out"][-1][:140] if rec["out"] else ""
            ctx_sum = f"LINE OA {channel_slug} · {rec['display_name']} ({broker}/{crm_stage})"
            if last_in:
                ctx_sum += f" | ล่าสุด: {last_in[:70]}"

            ts_oa = rec["ts"] or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            ts_oa_dt = _parse_iso_utc(ts_oa)
            suppress_watchdog = bool(
                is_rebate_sup
                or (
                    ts_oa_dt is not None
                    and (datetime.now(timezone.utc) - ts_oa_dt).total_seconds() > 7 * 86400
                    and crm_stage != "verified_active"
                    and exness_app != "pending_3d"
                )
            )
            oa_payload: dict[str, Any] = {
                "ts": ts_oa,
                "platform": "line_oa",
                "channel_slug": channel_slug,
                "platform_user_id": cid,
                "conv_id": cid,
                "display_name": rec["display_name"],
                "skill_version": eff_skill,
                "assigned_to": "coo" if (rec.get("escalated") or is_rebate_sup) else "lunar_agno",
                "actor": "system",
                "action": "backfill",
                "inbound_summary": last_in,
                "outbound_summary": last_out,
                "crm_patch": {
                    "case_type": case_type,
                    "broker": broker,
                    "route": route,
                    "stage": crm_stage,
                    "outcome_status": outcome,
                    "blocker_code": blocker,
                    "mt5_account_id": mt5_id,
                    "partner_code_used": pcode,
                    "exness_approval_status": exness_app,
                    "latest_context_summary": ctx_sum[:480],
                },
            }
            if suppress_watchdog:
                oa_payload["waiting_for"] = "none"
                oa_payload["next_action_type"] = "none"
            store.upsert_turn(oa_payload)
            upserted += 1
        return {"ok": True, "source": str(db_path), "channel_slug": channel_slug, "upserted": upserted}
    finally:
        conn.close()


def backfill_central_crm(
    store: CentralCrmStore,
    *,
    bl_dm_db: Path = Path("/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3"),
    care_bl_db: Path = Path("/opt/MoonieXHQ/Work/MoonieXCare/care_bl_runtime.db"),
    care_mooniex_db: Path = Path("/opt/MoonieXHQ/Work/MoonieXCare/care_runtime.db"),
    skill_version: str = "",
) -> dict[str, Any]:
    r_tt = backfill_tiktok_dm_sqlite(store, bl_dm_db, skill_version=skill_version)
    r_bl = backfill_line_oa_sqlite(store, care_bl_db, channel_slug="black_liquidity", skill_version=skill_version)
    r_mn = backfill_line_oa_sqlite(store, care_mooniex_db, channel_slug="mooniex", skill_version=skill_version)
    return {
        "ok": True,
        "backend": store.backend,
        "tiktok_dm_bl": r_tt,
        "line_oa_bl": r_bl,
        "line_oa_mooniex": r_mn,
        "summary": store.summary(),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Backfill existing TikTok DM & LINE OA SQLite DBs into MoonieX Central CRM v1")
    p.add_argument("--bl-dm-db", default="/opt/MoonieXHQ/Work/bl-dm/state/bl_dm.sqlite3")
    p.add_argument("--care-bl-db", default="/opt/MoonieXHQ/Work/MoonieXCare/care_bl_runtime.db")
    p.add_argument("--care-mooniex-db", default="/opt/MoonieXHQ/Work/MoonieXCare/care_runtime.db")
    p.add_argument("--sqlite-out", default="", help="optional SQLite path when ORG_DB_URL is unset")
    p.add_argument("--skill-version", default="")
    args = p.parse_args(argv)

    store = CentralCrmStore(
        sqlite_path=Path(args.sqlite_out) if args.sqlite_out else None,
        skills_root=ROOT / ".claude" / "skills",
    )
    out = backfill_central_crm(
        store,
        bl_dm_db=Path(args.bl_dm_db),
        care_bl_db=Path(args.care_bl_db),
        care_mooniex_db=Path(args.care_mooniex_db),
        skill_version=args.skill_version,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
