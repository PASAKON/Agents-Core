"""6 Thai-first Flex Message builders + plain-text fallback for MX-EA-LINE-01."""

from __future__ import annotations

import re
from typing import Any

from .models import (
    AccountRecord,
    CommandRecord,
    CommandState,
    EMPTY_DATA_TEXT,
    IBStatus,
    mask_account,
)
from .time_utils import format_thai_time

MAX_ALT_TEXT = 400
MAX_FLEX_TEXT = 1000
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _is_thai_combining(ch: str) -> bool:
    code = ord(ch)
    return (0x0E31 <= code <= 0x0E3A) or (0x0E47 <= code <= 0x0E4E)


def safe_thai_text(value: Any, *, max_len: int = MAX_FLEX_TEXT, empty_text: str = EMPTY_DATA_TEXT) -> str:
    if value is None:
        return empty_text
    text = _CTRL_RE.sub("", str(value)).strip()
    if not text:
        return empty_text
    if len(text) <= max_len:
        return text
    cutoff = max(1, max_len - 1)
    while cutoff > 1 and _is_thai_combining(text[cutoff]):
        cutoff -= 1
    return text[:cutoff].rstrip() + "…"


def _fmt_num(value: float | int | None, *, fmt: str = ",.2f", suffix: str = "") -> str:
    if value is None:
        return EMPTY_DATA_TEXT
    return f"{value:{fmt}}{suffix}"


def _badge_box(env: str) -> dict[str, Any]:
    """MoonieX Brand-Truth badge: Champagne Gold #CDAC65 for DEMO, Semantic Red #EF4444 for LIVE."""
    is_demo = env == "DEMO"
    return {
        "type": "box",
        "layout": "vertical",
        "backgroundColor": "#CDAC65" if is_demo else "#EF4444",
        "cornerRadius": "4px",
        "paddingStart": "8px",
        "paddingEnd": "8px",
        "paddingTop": "2px",
        "paddingBottom": "2px",
        "flex": 0,
        "contents": [
            {
                "type": "text",
                "text": "DEMO" if is_demo else "LIVE",
                "color": "#0C1C2B" if is_demo else "#FFFFFF",
                "size": "xxs",
                "weight": "bold",
                "align": "center",
            }
        ],
    }


def _kv_row(label: str, value: str) -> dict[str, Any]:
    return {
        "type": "box",
        "layout": "baseline",
        "spacing": "sm",
        "contents": [
            {"type": "text", "text": safe_thai_text(label, max_len=60), "color": "#CBD5E1", "size": "xs", "flex": 4},
            {
                "type": "text",
                "text": safe_thai_text(value, max_len=160),
                "color": "#FFFFFF",
                "size": "xs",
                "weight": "bold",
                "flex": 6,
                "wrap": True,
                "align": "end",
            },
        ],
    }


def _mooniex_styles() -> dict[str, Any]:
    """MoonieX Brand-Truth bubble surfaces (#0c1c2b header, #112438 body, #0a1622 footer)."""
    return {
        "header": {"backgroundColor": "#0C1C2B"},
        "body": {"backgroundColor": "#112438"},
        "footer": {"backgroundColor": "#0A1622", "separator": True, "separatorColor": "#CDAC65"},
    }


def _wrap_flex(
    *,
    template_name: str,
    alt_text: str,
    env: str,
    masked_account: str,
    timestamp_th: str,
    bubble: dict[str, Any],
    command_buttons_enabled: bool = False,
) -> dict[str, Any]:
    safe_alt = safe_thai_text(alt_text, max_len=MAX_ALT_TEXT)
    return {
        "type": "flex",
        "template": template_name,
        "altText": safe_alt,
        "transport": "replyToken_only",
        "push_allowed": False,
        "meta": {
            "env": env,
            "masked_account": masked_account,
            "timestamp_th": timestamp_th,
            "command_buttons_enabled": command_buttons_enabled,
        },
        "contents": bubble,
    }


def build_start_pairing_flex(
    *,
    pairing_code: str,
    account_number: str | None,
    broker_server: str,
    env: str = "DEMO",
    now_ts: float,
    expires_at_ts: float,
) -> dict[str, Any]:
    masked = mask_account(account_number)
    now_th = format_thai_time(now_ts)
    exp_th = format_thai_time(expires_at_ts)
    warning = "สำคัญ: ห้ามส่งรหัสผ่าน MT5 ในแชทเด็ดขาด ระบบไม่ขอรหัสผ่านบัญชีเทรด"
    bubble: dict[str, Any] = {
        "type": "bubble",
        "styles": _mooniex_styles(),
        "header": {
            "type": "box",
            "layout": "horizontal",
            "contents": [
                {"type": "text", "text": "เริ่มจับคู่บัญชี EA", "weight": "bold", "size": "md", "color": "#E6D0A3", "flex": 1},
                _badge_box(env),
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                _kv_row("บัญชี", masked),
                _kv_row("เซิร์ฟเวอร์", broker_server),
                _kv_row("รหัสจับคู่ (ใช้ครั้งเดียว)", pairing_code),
                _kv_row("หมดอายุ (5 นาที)", exp_th),
                _kv_row("เวลาที่ส่ง", now_th),
                {"type": "text", "text": warning, "color": "#EF4444", "size": "xs", "weight": "bold", "wrap": True, "margin": "md"},
            ],
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#CDAC65",
                    "action": {
                        "type": "postback",
                        "label": "ตรวจสอบการจับคู่",
                        "data": f"ns=mxea.v1&action=check_verification&code={pairing_code}",
                    },
                }
            ],
        },
    }
    alt = f"[{env}] เริ่มจับคู่บัญชี {masked} รหัส {pairing_code} (หมดอายุ {exp_th}) ห้ามส่งรหัสผ่าน MT5 ในแชท"
    return _wrap_flex(
        template_name="start_pairing",
        alt_text=alt,
        env=env,
        masked_account=masked,
        timestamp_th=now_th,
        bubble=bubble,
        command_buttons_enabled=False,
    )


def build_pending_verification_flex(
    *,
    account: AccountRecord,
    ib_status: IBStatus,
    now_ts: float,
    note: str | None = None,
) -> dict[str, Any]:
    masked = account.key.masked
    env = account.key.env.value
    now_th = format_thai_time(now_ts)
    status_label_map = {
        IBStatus.PENDING: "กำลังรอตรวจสอบสิทธิ์ IB",
        IBStatus.UNAVAILABLE: "ระบบตรวจสอบ IB ไม่พร้อมใช้งานชั่วคราว",
        IBStatus.DENIED: "ไม่ผ่านการตรวจสอบสิทธิ์ IB",
        IBStatus.VERIFIED: "ยืนยันสิทธิ์ IB แล้ว",
    }
    status_text = status_label_map.get(ib_status, EMPTY_DATA_TEXT)
    detail_text = safe_thai_text(note) if note is not None else EMPTY_DATA_TEXT
    bubble: dict[str, Any] = {
        "type": "bubble",
        "styles": _mooniex_styles(),
        "header": {
            "type": "box",
            "layout": "horizontal",
            "contents": [
                {"type": "text", "text": "รอตรวจสอบสิทธิ์บัญชี", "weight": "bold", "size": "md", "color": "#F59E0B", "flex": 1},
                _badge_box(env),
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                _kv_row("บัญชี", masked),
                _kv_row("เซิร์ฟเวอร์", account.key.broker_server),
                _kv_row("สถานะ IB", status_text),
                _kv_row("หมายเหตุ", detail_text),
                _kv_row("อัปเดตล่าสุด", now_th),
            ],
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "xs",
            "contents": [
                {
                    "type": "button",
                    "style": "secondary",
                    "action": {
                        "type": "postback",
                        "label": "เช็กสถานะอีกครั้ง",
                        "data": f"ns=mxea.v1&action=check_verification&account_ref={account.account_ref}",
                    },
                }
            ],
        },
    }
    alt = f"[{env}] บัญชี {masked}: {status_text} ({now_th})"
    return _wrap_flex(
        template_name="pending_verification",
        alt_text=alt,
        env=env,
        masked_account=masked,
        timestamp_th=now_th,
        bubble=bubble,
        command_buttons_enabled=False,
    )


def build_offline_stale_flex(
    *,
    account: AccountRecord,
    now_ts: float,
    reason: str = "ไม่ได้รับสัญญาณ Heartbeat เกิน 180 วินาที",
) -> dict[str, Any]:
    masked = account.key.masked
    env = account.key.env.value
    now_th = format_thai_time(now_ts)
    last_seen_th = format_thai_time(account.snapshot.last_heartbeat_ts)
    vps_text = safe_thai_text(account.snapshot.vps_state)
    bubble: dict[str, Any] = {
        "type": "bubble",
        "styles": _mooniex_styles(),
        "header": {
            "type": "box",
            "layout": "horizontal",
            "contents": [
                {"type": "text", "text": "EA ออฟไลน์ / ข้อมูลเก่า", "weight": "bold", "size": "md", "color": "#EF4444", "flex": 1},
                _badge_box(env),
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                _kv_row("บัญชี", masked),
                _kv_row("สถานะ EA", "ออฟไลน์ / เกิน 180 วินาที"),
                _kv_row("สถานะ VPS", vps_text),
                _kv_row("Heartbeat ล่าสุด", last_seen_th),
                _kv_row("เวลาตรวจสอบ", now_th),
                {
                    "type": "text",
                    "text": f"ปิดปุ่มคำสั่งชั่วคราว: {safe_thai_text(reason, max_len=240)}",
                    "color": "#EF4444",
                    "size": "xs",
                    "wrap": True,
                    "margin": "sm",
                },
            ],
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "spacing": "xs",
            "contents": [
                {
                    "type": "button",
                    "style": "secondary",
                    "action": {
                        "type": "postback",
                        "label": "รีเฟรชสถานะ",
                        "data": f"ns=mxea.v1&action=status&account_ref={account.account_ref}",
                    },
                },
                {
                    "type": "button",
                    "style": "link",
                    "action": {"type": "message", "label": "ติดต่อแอดมิน", "text": "#ติดต่อแอดมิน"},
                },
            ],
        },
    }
    alt = f"[{env}] EA ออฟไลน์/ข้อมูลเก่า บัญชี {masked} (Heartbeat ล่าสุด {last_seen_th}) ปิดปุ่มคำสั่งชั่วคราว"
    return _wrap_flex(
        template_name="offline_stale",
        alt_text=alt,
        env=env,
        masked_account=masked,
        timestamp_th=now_th,
        bubble=bubble,
        command_buttons_enabled=False,
    )


def build_ea_status_flex(
    *,
    account: AccountRecord,
    now_ts: float,
    extra_note: str | None = None,
) -> dict[str, Any]:
    snap = account.snapshot
    if snap.is_stale(now_ts):
        return build_offline_stale_flex(account=account, now_ts=now_ts)

    masked = account.key.masked
    env = account.key.env.value
    now_th = format_thai_time(now_ts)
    last_seen_th = format_thai_time(snap.last_heartbeat_ts)
    toggle_action = "resume_ea" if snap.ea_state == "paused" else "pause_new_entries"
    toggle_label = "ทำงานต่อ" if snap.ea_state == "paused" else "พักเปิดไม้ใหม่"

    body_contents: list[dict[str, Any]] = [
        _kv_row("บัญชี", masked),
        _kv_row("เซิร์ฟเวอร์", account.key.broker_server),
        _kv_row("สถานะ EA", safe_thai_text(snap.ea_state)),
        _kv_row("สถานะ VPS", safe_thai_text(snap.vps_state)),
        _kv_row("Equity", _fmt_num(snap.equity, suffix=" USD")),
        _kv_row("Floating P&L", _fmt_num(snap.floating_pnl, suffix=" USD")),
        _kv_row("Drawdown", _fmt_num(snap.drawdown_pct, suffix="%")),
        _kv_row("Open Orders", EMPTY_DATA_TEXT if snap.open_orders is None else str(snap.open_orders)),
        _kv_row("Closed Lots", _fmt_num(snap.closed_lots, fmt=",.2f", suffix=" lots")),
        _kv_row("Net P&L", _fmt_num(snap.net_pnl, suffix=" USD")),
        _kv_row("รีเบตประมาณการ", _fmt_num(snap.estimated_rebate_usd, suffix=" USD")),
        _kv_row("รีเบตยืนยันแล้ว", _fmt_num(snap.confirmed_rebate_usd, suffix=" USD")),
        _kv_row("Heartbeat ล่าสุด", last_seen_th),
        _kv_row("เวลาแสดงผล", now_th),
        {"type": "text", "text": "หมายเหตุ: รีเบตประมาณการและรีเบตยืนยันแล้วแสดงแยกกัน ห้ามบวกซ้ำ", "size": "xxs", "color": "#E6D0A3", "wrap": True},
    ]
    if extra_note is not None:
        body_contents.append({"type": "text", "text": safe_thai_text(extra_note, max_len=240), "size": "xs", "color": "#F8FAFC", "wrap": True})

    bubble: dict[str, Any] = {
        "type": "bubble",
        "styles": _mooniex_styles(),
        "header": {
            "type": "box",
            "layout": "horizontal",
            "contents": [
                {"type": "text", "text": "สถานะ EA ของฉัน", "weight": "bold", "size": "md", "color": "#E6D0A3", "flex": 1},
                _badge_box(env),
            ],
        },
        "body": {"type": "box", "layout": "vertical", "spacing": "xs", "contents": body_contents},
        "footer": {
            "type": "box",
            "layout": "horizontal",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#CDAC65",
                    "action": {"type": "postback", "label": toggle_label, "data": f"ns=mxea.v1&action={toggle_action}&account_ref={account.account_ref}"},
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "action": {"type": "postback", "label": "รีเฟรช", "data": f"ns=mxea.v1&action=status&account_ref={account.account_ref}"},
                },
            ],
        },
    }
    alt = f"[{env}] สถานะ EA บัญชี {masked}: EA={safe_thai_text(snap.ea_state, max_len=20)} VPS={safe_thai_text(snap.vps_state, max_len=20)} ({now_th})"
    return _wrap_flex(
        template_name="ea_status",
        alt_text=alt,
        env=env,
        masked_account=masked,
        timestamp_th=now_th,
        bubble=bubble,
        command_buttons_enabled=True,
    )


def build_action_confirmation_flex(
    *,
    command: CommandRecord,
    now_ts: float,
) -> dict[str, Any]:
    masked = command.account_key.masked
    env = command.account_key.env.value
    now_th = format_thai_time(now_ts)
    exp_th = format_thai_time(command.expires_at)
    action_labels = {
        "pause_new_entries": "พักเปิดไม้ใหม่",
        "resume_ea": "ให้ EA ทำงานต่อ",
        "switch_account": "สลับบัญชีใช้งาน",
        "unlink_account": "ยกเลิกการเชื่อมต่อบัญชี",
    }
    action_th = action_labels.get(command.command_type.value, command.command_type.value)
    bubble: dict[str, Any] = {
        "type": "bubble",
        "styles": _mooniex_styles(),
        "header": {
            "type": "box",
            "layout": "horizontal",
            "contents": [
                {"type": "text", "text": "ยืนยันคำสั่ง EA", "weight": "bold", "size": "md", "color": "#F59E0B", "flex": 1},
                _badge_box(env),
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                _kv_row("คำสั่ง", action_th),
                _kv_row("บัญชี", masked),
                _kv_row("เซิร์ฟเวอร์", command.account_key.broker_server),
                _kv_row("รหัสคำสั่ง", command.command_id),
                _kv_row("หมดอายุ (60 วินาที)", exp_th),
                _kv_row("เวลาออกคำสั่ง", now_th),
            ],
        },
        "footer": {
            "type": "box",
            "layout": "horizontal",
            "spacing": "sm",
            "contents": [
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#CDAC65",
                    "action": {
                        "type": "postback",
                        "label": "ยืนยันคำสั่ง",
                        "data": f"ns=mxea.v1&action=confirm_command&command_id={command.command_id}&nonce={command.nonce}",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "action": {
                        "type": "postback",
                        "label": "ยกเลิก",
                        "data": f"ns=mxea.v1&action=cancel_command&command_id={command.command_id}&nonce={command.nonce}",
                    },
                },
            ],
        },
    }
    alt = f"[{env}] ยืนยันคำสั่ง {action_th} บัญชี {masked} (หมดอายุ {exp_th})"
    return _wrap_flex(
        template_name="action_confirmation",
        alt_text=alt,
        env=env,
        masked_account=masked,
        timestamp_th=now_th,
        bubble=bubble,
        command_buttons_enabled=True,
    )


def build_execution_result_flex(
    *,
    command: CommandRecord,
    now_ts: float,
) -> dict[str, Any]:
    masked = command.account_key.masked
    env = command.account_key.env.value
    now_th = format_thai_time(now_ts)

    if command.state == CommandState.ACKNOWLEDGED and command.can_report_success():
        title = "ดำเนินการสำเร็จ (ACK แล้ว)"
        color = "#22C55E"
        status_th = "สำเร็จ (acknowledged)"
    elif command.state == CommandState.PENDING:
        title = "กำลังรอการตอบรับจาก EA"
        color = "#F59E0B"
        status_th = "รอดำเนินการ (ยังไม่สำเร็จจนกว่าจะได้รับ ACK)"
    elif command.state == CommandState.EXPIRED:
        title = "คำสั่งหมดอายุ"
        color = "#94A3B8"
        status_th = "หมดอายุ (expired)"
    elif command.state == CommandState.CANCELLED:
        title = "ยกเลิกคำสั่งแล้ว"
        color = "#94A3B8"
        status_th = "ยกเลิก (cancelled)"
    else:
        title = "คำสั่งถูกปฏิเสธ"
        color = "#EF4444"
        status_th = "ถูกปฏิเสธ (rejected)"

    reason_text = safe_thai_text(command.reason) if command.reason else EMPTY_DATA_TEXT
    bubble: dict[str, Any] = {
        "type": "bubble",
        "styles": _mooniex_styles(),
        "header": {
            "type": "box",
            "layout": "horizontal",
            "contents": [
                {"type": "text", "text": title, "weight": "bold", "size": "md", "color": color, "flex": 1},
                _badge_box(env),
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "sm",
            "contents": [
                _kv_row("บัญชี", masked),
                _kv_row("คำสั่ง", command.command_type.value),
                _kv_row("รหัสคำสั่ง", command.command_id),
                _kv_row("สถานะ", status_th),
                _kv_row("เหตุผล", reason_text),
                _kv_row("เวลาที่แจ้งผล", now_th),
            ],
        },
    }
    alt = f"[{env}] ผลคำสั่ง {command.command_id} บัญชี {masked}: {status_th} ({now_th})"
    return _wrap_flex(
        template_name="execution_result",
        alt_text=alt,
        env=env,
        masked_account=masked,
        timestamp_th=now_th,
        bubble=bubble,
        command_buttons_enabled=False,
    )


def build_text_fallback(flex_message: dict[str, Any]) -> dict[str, Any]:
    meta = flex_message.get("meta") or {}
    env = meta.get("env") or "DEMO"
    masked = meta.get("masked_account") or EMPTY_DATA_TEXT
    ts_th = meta.get("timestamp_th") or EMPTY_DATA_TEXT
    alt = safe_thai_text(flex_message.get("altText"), max_len=MAX_ALT_TEXT)
    body = f"[{env}] บัญชี {masked}\n{alt}\nเวลา: {ts_th}"
    return {
        "type": "text",
        "text": body,
        "fallback_from": flex_message.get("template"),
        "transport": "replyToken_only",
        "push_allowed": False,
        "meta": dict(meta),
    }


def to_line_api_message(message: dict[str, Any]) -> dict[str, Any]:
    """Strip internal Stage A metadata so payload passes LINE /v2/bot/message/validate/reply."""
    msg_type = message.get("type")
    if msg_type == "flex":
        alt = safe_thai_text(message.get("altText"), max_len=MAX_ALT_TEXT)
        contents = message.get("contents")
        if not isinstance(contents, dict):
            raise ValueError("flex message missing contents dict")
        return {"type": "flex", "altText": alt, "contents": contents}
    if msg_type == "text":
        text = safe_thai_text(message.get("text"), max_len=5000)
        return {"type": "text", "text": text}
    raise ValueError(f"unsupported LINE message type: {msg_type!r}")
