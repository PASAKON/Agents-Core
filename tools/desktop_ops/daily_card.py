"""One "unsure" card a day, never one per comment (plan Guards, brief item 6).

This module only BUILDS the card (pure) and keeps the once-a-day bookkeeping in the ledger's
meta table. It never sends: a worker never raises a card; the C-level or PH that owns the run
sends it with the argv `card_argv()` returns (`tools/ask_run.py ask ...`). The `--job` key is
stable per account and Thai day, so even a double send replaces the pending card instead of
adding a second.

Thai text uses straight quotes, never the French guillemets (CEO 2026-10-26).
"""
from __future__ import annotations

from datetime import date

from tools.desktop_ops.ledger import STATUS_UNSURE, Ledger

QUESTION_MAX = 300
WHY_MAX = 1000
MAX_LISTED = 8
EXCERPT_CHARS = 40

OPTIONS = ("ทีมตอบเอง ระบบข้ามทั้งหมด", "ข้ามทั้งหมด ไม่ต้องตอบ")


def _excerpt(text: str, n: int = EXCERPT_CHARS) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def meta_key(account: str, day: str) -> str:
    return f"unsure_card:{account}:{day}"


def should_send_today(ledger: Ledger, account: str, day: date) -> bool:
    """False once a card went out for this Thai day (max one a day)."""
    return ledger.meta_get(meta_key(account, day.isoformat())) is None


def build_unsure_card(rows: list[dict], *, account: str, day: date, clip: str = "") -> dict | None:
    """Return {question, why, options, job} or None when there is nothing unsure.
    `rows` are ledger rows (status=unsure) or dicts with subject, reason, text/excerpt, author."""
    if not rows:
        return None
    n = len(rows)
    question = f"คอมเมนต์ {account} ที่ระบบไม่แน่ใจ {n} รายการ ({day.isoformat()}) ให้ทำอย่างไร?"
    lines = [f"ระบบไม่ตอบหรือกดไลก์ {n} คอมเมนต์นี้ เพราะไม่แน่ใจ (ไม่มีอะไรถูกโพสต์):"]
    for r in rows[:MAX_LISTED]:
        who = r.get("author") or "?"
        why = r.get("reason") or "unsure"
        ex = _excerpt(r.get("excerpt") or r.get("text") or "")
        lines.append(f'- {who}: "{ex}" ({why})')
    if n > MAX_LISTED:
        lines.append(f"…และอีก {n - MAX_LISTED} รายการ")
    if clip:
        lines.append(f"คลิป: {clip}")
    why_text = "\n".join(lines)
    return {
        "question": question[:QUESTION_MAX],
        "why": why_text[:WHY_MAX],
        "options": list(OPTIONS),
        "job": f"bl-comment-unsure-{account}-{day.strftime('%Y%m%d')}",
        "count": n,
        "ids": [r["id"] for r in rows if "id" in r],
    }


def card_argv(card: dict) -> list[str]:
    """argv for tools/ask_run.py. The caller (a C-level or PH) runs it; this tool never does."""
    argv = ["python3", "tools/ask_run.py", "ask", "--question", card["question"], "--why", card["why"],
            "--job", card["job"]]
    for opt in card["options"]:
        argv += ["--option", opt]
    return argv


def mark_sent(ledger: Ledger, account: str, day: date, card: dict) -> None:
    ledger.meta_set(meta_key(account, day.isoformat()), card["job"])
    ledger.mark_carded(card.get("ids", []), day.isoformat())


def pending_unsure(ledger: Ledger, account: str) -> list[dict]:
    """Unsure rows not yet put on a card."""
    return ledger.rows_by_status(account, STATUS_UNSURE, uncarded_only=True)


def build_limit_card(*, account: str, day: date, what: str) -> dict:
    """One card when TikTok shows a limit or warning. The run stops for the rest of the Thai day;
    the stable job key means a second limit the same day replaces this card, never adds one."""
    return {
        "question": f"TikTok แจ้งข้อจำกัดหรือคำเตือนที่บัญชี {account} ระบบหยุดส่งทั้งวันนี้แล้ว จะให้ทำอย่างไร?"[:QUESTION_MAX],
        "why": (f'ข้อความที่ TikTok แสดง: "{_excerpt(what, 200)}". ไม่มีอะไรถูกส่งเพิ่มหลังจากนี้ในวันนี้ '
                "ระบบจะไม่เริ่มใหม่เองจนกว่าจะข้ามวัน และจะไม่แก้ปัญหาด้วยการกดต่อหรือเปลี่ยนวิธี")[:WHY_MAX],
        "options": ["รอข้ามวันแล้วให้ระบบกลับมาตามเดิม", "ปิดการตอบคอมเมนต์ทั้งหมดไว้ก่อน"],
        "job": f"bl-comment-limit-{account}-{day.strftime('%Y%m%d')}",
        "count": 1,
        "ids": [],
    }


def build_first_dm_enable_card(*, account: str, day: date, candidates: int, clip: str = "") -> dict:
    """The dry-run asks the CEO SEPARATELY to switch on first DMs by script. This reverses his
    earlier "chat through the API only", so it needs his own tap (task addendum 2026-12-15).
    Built here, sent by the C-level or PH that owns the run; this tool never sends it."""
    why = [
        f"ผลรันแห้ง: มี {candidates} คอมเมนต์ที่ระบบจะส่ง DM แรกให้ (คอมเมนต์ที่ตรงคีย์เวิร์ดหรือบอกว่าสนใจชัดเจนเท่านั้น).",
        "ตอนนี้ DM ผ่าน API ส่งหาคนที่ยังไม่ทักเราไม่ได้ การส่งด้วยสคริปต์ของเราเองคือการเปลี่ยนคำสั่งเดิมที่ให้ใช้ API อย่างเดียว",
        "กติกาที่ใส่แล้ว: 1 คนได้ DM แรกครั้งเดียวตลอดไป ตรวจกล่องข้อความจริงก่อนส่ง จำกัดต่อชั่วโมงและต่อวัน "
        "ถ้า TikTok เตือนหรือจำกัด หยุดทั้งวันและส่งการ์ดเดียว ถ้าคนนั้นปิดรับ DM จะข้ามและบันทึกไว้",
        "ความเสี่ยง: การใช้สคริปต์อัตโนมัติอาจขัดข้อตกลงของ TikTok บัญชีอาจถูกจำกัดหรือแบน และ DM เสี่ยงกว่าคอมเมนต์",
    ]
    return {
        "question": f"เปิดให้ระบบส่ง DM แรกหาคนที่คอมเมนต์สนใจ ({account}) หรือยัง?"[:QUESTION_MAX],
        "why": "\n".join(why)[:WHY_MAX],
        "options": ["เปิดได้ ตามกติกาที่ใส่ไว้", "ยังไม่เปิด ใช้คอมเมนต์ตอบอย่างเดียว"],
        "job": f"bl-first-dm-enable-{account}",
        "count": candidates,
        "ids": [],
    }
