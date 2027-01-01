"""Regression tests for 31 Dec 2026 #162 LuNar audit fixes (QG-20261231-0516-a4d9)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import care_approved_reply as car, care_runner, lunar_daily_audit_card as audit  # noqa: E402
from tools.bl_dm import lunar  # noqa: E402


def _make_care_db(path: Path, now: datetime) -> Path:
    t0 = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    t1 = (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE care_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT,
            display_name TEXT,
            text TEXT,
            received_at TEXT
        );
        CREATE TABLE care_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient_id TEXT,
            recipient_display_name TEXT,
            payload_json TEXT,
            status TEXT,
            sent_at TEXT,
            created_at TEXT,
            updated_at TEXT,
            source TEXT
        );
        CREATE TABLE care_escalations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT,
            state TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO care_queue (customer_id, display_name, text, received_at) VALUES (?, ?, ?, ?)",
        ("Ua0b4c8c89f2", "Somchai", "ขอเช็กรีเบตครับ", t0),
    )
    conn.execute(
        "INSERT INTO care_queue (customer_id, display_name, text, received_at) VALUES (?, ?, ?, ?)",
        ("Ua0b4c8c89f2", "Somchai", "ยอดเข้าเรียบร้อยแล้วครับ ขอบคุณมากครับผม", t1),
    )
    conn.execute(
        "INSERT INTO care_escalations (customer_id, state) VALUES (?, ?)",
        ("Ua0b4c8c89f2", "pending"),
    )
    conn.commit()
    conn.close()
    return path


def test_fix1_persist_approved_reply_and_merge_in_load_care_threads(tmp_path: Path) -> None:
    now = datetime(2026, 12, 31, 6, 0, tzinfo=timezone.utc)
    db = _make_care_db(tmp_path / "care_bl_runtime.db", now)
    approved_root = tmp_path / "approved"
    claim_dir = approved_root / "abcd1234abcd1234"
    sent_at = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    res = car._persist_sent_oa_reply(
        db,
        "Somchai",
        ["แอดมินเช็กยอดให้แล้วนะครับ", "โอนเข้าเรียบร้อยครับ"],
        account="black_liquidity",
        claim_dir=claim_dir,
        sent_at=sent_at,
    )
    assert res["saved_json"] is True
    assert res["inserted_outbox"] is True
    assert res["customer_id"] == "Ua0b4c8c89f2"
    assert (claim_dir / "sent.json").is_file()

    # care_outbox AND approved/*/sent.json hold the same 2-bubble reply: it shows once, as the 2 bubbles sent.
    threads = audit.load_care_threads(
        "@484hmkqs",
        db,
        since=now - timedelta(hours=24),
        now=now,
        approved_dir=approved_root,
    )
    assert len(threads) == 1
    msgs = threads[0]["messages"]
    roles = [m["role"] for m in msgs]
    assert roles == ["customer", "lunar", "lunar", "customer"]
    assert [m["text"] for m in msgs[1:3]] == ["แอดมินเช็กยอดให้แล้วนะครับ", "โอนเข้าเรียบร้อยครับ"]

    # Also verify legacy sent.json alone (even without a care_outbox row) merges cleanly.
    db2 = _make_care_db(tmp_path / "care_legacy.db", now)
    legacy_dir = tmp_path / "approved_legacy"
    (legacy_dir / "legacy1").mkdir(parents=True)
    (legacy_dir / "legacy1" / "sent.json").write_text(
        json.dumps(
            {
                "account": "black_liquidity",
                "name": "Somchai",
                "texts": ["ตอบจาก RUN card เก่าครับ"],
                "sent_at": sent_at,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    threads2 = audit.load_care_threads(
        "@484hmkqs",
        db2,
        since=now - timedelta(hours=24),
        now=now,
        approved_dir=legacy_dir,
    )
    assert [m["role"] for m in threads2[0]["messages"]] == ["customer", "lunar", "customer"]
    assert "ตอบจาก RUN card เก่าครับ" in threads2[0]["messages"][1]["text"]


def test_fix2_warm_closing_and_anti_loop_guard() -> None:
    assert lunar.is_resolved_thank_you_turn("ยอดเข้าเรียบร้อยแล้วครับ ขอบคุณมากครับผม") is True
    assert lunar.is_resolved_thank_you_turn("ยอดเข้าแล้วครับ แต่ยังไม่ได้รีเบต") is False

    # TikTok DM warm 1-bubble close
    d_close = lunar.plan_lunar_turn(
        [
            {"side": "self", "text": "ส่งยอดเข้าเรียบร้อยครับ"},
            {"side": "peer", "text": "ยอดเข้าเรียบร้อยแล้วครับ ขอบคุณมากครับผม"},
        ]
    )
    assert d_close.action == "reply"
    assert d_close.bubbles == (lunar.WARM_CLOSING_DM,)

    # Anti-loop: short ack or thanks right after our warm closing stays silent!
    for reply_txt in ("ครับ", "ขอบคุณครับ"):
        d_loop = lunar.plan_lunar_turn(
            [
                {"side": "self", "text": lunar.WARM_CLOSING_DM},
                {"side": "peer", "text": reply_txt},
            ]
        )
        assert d_loop.action == "skip"
        assert d_loop.stage == "already_closed_ack"

    # LINE OA care_runner warm closing + anti-loop
    oa_close = care_runner.invoke_care_llm_turn(
        customer_id="U1",
        display_name="Somchai",
        history_data={"messages": [{"direction": "out", "text": "เช็กยอดเรียบร้อยครับ"}]},
        events_data=[{"type": "text", "text": "ได้แล้วครับ ขอบคุณครับ"}],
        media_dir=Path("/tmp"),
        media_files=[],
        account_slug="black_liquidity",
    )
    assert oa_close["action"] == "reply"
    assert oa_close["bubbles"] == [lunar.WARM_CLOSING_OA]

    oa_loop = care_runner.invoke_care_llm_turn(
        customer_id="U1",
        display_name="Somchai",
        history_data={"messages": [{"direction": "out", "text": lunar.WARM_CLOSING_OA}]},
        events_data=[{"type": "text", "text": "ครับ"}],
        media_dir=Path("/tmp"),
        media_files=[],
        account_slug="black_liquidity",
    )
    assert oa_loop["action"] == "skip"
    assert oa_loop["reason"] == "already_closed_ack"

    oa_loop_outbox = care_runner.invoke_care_llm_turn(
        customer_id="U1",
        display_name="Somchai",
        history_data={
            "untrusted_inbound": [("ขอบคุณครับ", "[]", "2026-12-31T05:00:00Z")],
            "outbound": [(json.dumps([{"text": lunar.WARM_CLOSING_OA}], ensure_ascii=False), "sent")],
        },
        events_data=[{"type": "text", "text": "ขอบคุณครับ"}],
        media_dir=Path("/tmp"),
        media_files=[],
        account_slug="black_liquidity",
    )
    assert oa_loop_outbox["action"] == "skip"
    assert oa_loop_outbox["reason"] == "already_closed_ack"

    oa_close_outbox = care_runner.invoke_care_llm_turn(
        customer_id="U1",
        display_name="Somchai",
        history_data={
            "untrusted_inbound": [
                ("ขอเช็กรีเบตครับ", "[]", "2026-12-31T04:00:00Z"),
                ("ยอดเข้าเรียบร้อยแล้วครับ ขอบคุณมากครับผม", "[]", "2026-12-31T05:00:00Z"),
            ],
            "outbound_timed": [
                (
                    json.dumps([{"text": "เช็กยอดเรียบร้อยครับ"}], ensure_ascii=False),
                    "sent",
                    "2026-12-31T04:30:00Z",
                )
            ],
        },
        events_data=[{"type": "text", "text": "ยอดเข้าเรียบร้อยแล้วครับ ขอบคุณมากครับผม"}],
        media_dir=Path("/tmp"),
        media_files=[],
        account_slug="black_liquidity",
    )
    assert oa_close_outbox["action"] == "reply"
    assert oa_close_outbox["bubbles"] == [lunar.WARM_CLOSING_OA]


def test_fix3_copilot_missing_exness_email_and_specific_followup() -> None:
    d_email = lunar.plan_lunar_turn(
        [
            {"side": "peer", "text": "ย้ายพาร์ทเนอร์ Exness ครับ"},
            {"side": "self", "text": "ส่งคำขอแล้วรออีเมลยืนยันนะครับ"},
            {"side": "peer", "text": "ยังไม่ได้เมลเลยคับ"},
        ]
    )
    assert d_email.action == "reply"
    assert d_email.stage == "kb_exness_missing_email_copilot"
    assert d_email.facts["last_blocker"] == "exness_missing_confirmation_email"
    assert "สมัครอีเมลใหม่" not in d_email.reply_text
    assert "Spam" in d_email.bubbles[0] and "นะครับ" in d_email.bubbles[0]
    assert "แคปหน้าจอ" in d_email.bubbles[1] and d_email.bubbles[1].endswith("ครับ")

    # No email brush-off inside migration-failed fallback either
    d_mig = lunar.plan_lunar_turn(
        [
            {"side": "peer", "text": "ย้ายพาทเนอร์ Exness ครับ"},
            {"side": "self", "text": "แจ้งย้ายในแชท Exness ได้เลยครับ"},
            {"side": "peer", "text": "พิมพ์เปลี่ยน Partner แล้วบอทไม่ขึ้นเหตุผลรีเบทให้เลือกครับ"},
        ]
    )
    assert "สมัคร Exness ด้วยอีเมลใหม่" not in d_mig.reply_text
    assert "แคปหน้าจอ" in d_mig.reply_text

    # Specific follow-up references last_blocker
    fu = lunar.plan_lunar_followup(
        [
            {"side": "peer", "text": "ยังไม่ได้เมลเลยคับ"},
            {"side": "self", "text": d_email.reply_text},
        ],
        followup_count=0,
        elapsed_hours=25.0,
    )
    assert fu.action == "reply"
    assert "Spam" in fu.reply_text and "support" in fu.reply_text


def test_fix4_verification_bubble_split_and_polite_cadence() -> None:
    d_ver = lunar.plan_lunar_turn(
        [
            {"side": "peer", "text": "รีเบต Exness ครับ"},
            {"side": "self", "text": "ส่งเลข MT5 มาเช็กได้เลยครับ"},
            {"side": "peer", "text": "218865995"},
        ],
        mt5_verifier=lambda broker, acct: (broker == "exness" and acct == "218865995"),
    )
    assert d_ver.stage == "stage5_verified_confirmed"
    assert 2 <= len(d_ver.bubbles) <= 3
    assert "นะครับ" in d_ver.bubbles[0]
    assert d_ver.bubbles[1].endswith("ครับ") and not d_ver.bubbles[1].endswith("นะครับ")

    split = care_runner._split_short_phone_bubbles(
        ["ตรวจสอบแล้วบัญชีใช้งานได้ครับ\nเริ่มเทรดเพื่อรับสิทธิ์ได้เลยครับ\nยินดีช่วยเหลือครับ"],
        max_bubbles=3,
        max_chars=80,
    )
    assert len(split) == 3
    cad = care_runner._apply_polite_cadence(split)
    assert cad[0].endswith("นะครับ")
    assert cad[1].endswith("ครับ") and not cad[1].endswith("นะครับ")

    # Single-line space-separated 3-sentence verification confirmation also splits cleanly.
    split_1l = care_runner._split_short_phone_bubbles(
        ["ตรวจสอบแล้วบัญชีใช้งานได้ครับ เริ่มเทรดเพื่อรับสิทธิ์ได้เลยครับ ยินดีช่วยเหลือครับ"],
        max_bubbles=3,
        max_chars=40,
    )
    assert len(split_1l) == 3
    assert care_runner._apply_polite_cadence(split_1l)[0].endswith("นะครับ")
