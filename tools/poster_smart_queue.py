#!/usr/bin/env python3
"""Smart Queue Engine for MoonieX Poster (CEO Ruling Q-20261217-2137-16e7 · 2026-12-18).

Implements:
  1. 4-Option Final Video Review Card (`REVIEW_CARD_OPTIONS`) & backward-compatible outcome parser:
       - Option 1 (`choice=0`): `อนุมัติ · ทันที (โพสต์ภายในวันนี้ AI จัดสล็อตไวที่สุดให้)` -> `urgent`
       - Option 2 (`choice=1`): `อนุมัติ · ตามคิว (เอาไปต่อท้ายสุด เวลาหลัก 16:00 น.)` -> `queue`
       - Option 3 (`choice=2`): `อนุมัติ · ระบุวันที่เอง (พิมพ์เฉพาะตัวเลขวันในช่องคอมเมนต์)` -> `custom_day`
       - Option 4 (`choice=3`): `ขอแก้ไขเนื้อหา / ตัดใหม่` -> `revision`
  2. Smart Numeric Date Parser (`1..31`) + Ask-Again Safety Gate (`parse_smart_day_number`):
       - `n >= today.day` (valid in current month) -> day `n` of current month
       - `n >= today.day` (non-existent in current month, e.g. `31` in Apr/Jun/Sep/Nov or `29..31` in Feb)
         -> rolls forward to day `1` of next month
       - `n < today.day` -> day `n` of next month (rolling Dec -> Jan year automatically; if next month lacks
         day `n`, rolls forward to day `1` of the following month)
       - Invalid / ambiguous input (`n > 31` like `34`, `n < 1`, empty string, letters/words mixed with digits,
         multiple numbers, or target date already at `5/5` capacity) -> NEVER guesses; returns
         `ok=False, needs_ask_again=True` to trigger a short confirmation Question Card (`Q-...`).
  3. `16:00 น.` (`Asia/Bangkok`) Primary Anchor + Dynamic Same-Day Anti-Spam Redistribution (`Max 5 Clips/Day`):
       - `1` clip/day:  `16:00`
       - `2` clips/day: `12:00, 16:00` (or `16:00, 20:30` when inserted in the afternoon/evening)
       - `3` clips/day: `12:00, 16:00, 20:00`
       - `4` clips/day: `10:30, 14:00, 17:30, 21:00`
       - `5` clips/day: `09:30, 12:30, 15:30, 18:30, 21:30` (Hard Cap = 5 clips/day)
       - Urgent Insert Non-Disruption Rule: never cancels existing scheduled clips; keeps today's scheduled
         clip untouched if `>= 3h` away, shifts it `+4h` (`+3.5h` near midnight) on the same day if `< 3h` away,
         and bumps 1 unpublished evergreen clip to tomorrow `16:00` (with `HEADER_DATE` re-render) if today is `5/5` full.
  4. Top-Right Date Stamp (`HEADER_DATE`) + `00:00–03:00 น.` Post-Midnight Grace Window + `$0` Edit-Kit Patcher:
       - Same calendar day (`00:00–23:59` of `stamped_date`) -> ship immediately
       - Post-midnight grace (`00:00–03:00` of `stamped_date + 1 day`) -> ship immediately without re-render
       - `>= 03:01` of next day OR any other `publish_date != stamped_date` -> requires `$0` `HEADER_DATE` re-render
         to `publish_date` before YT/FB API or TikTok Draft release (historical backlog clips exempted).
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

BANGKOK_TZ = ZoneInfo("Asia/Bangkok")
MAX_CLIPS_PER_DAY = 5
PRIMARY_ANCHOR_TIME = dtime(16, 0)
GRACE_CUTOFF_TIME = dtime(3, 0)  # 00:00..03:00 inclusive allowed on stamped_date + 1 day

REVIEW_CARD_OPTIONS: tuple[str, str, str, str] = (
    "อนุมัติ · ทันที (โพสต์ภายในวันนี้ AI จัดสล็อตไวที่สุดให้)",
    "อนุมัติ · ตามคิว (เอาไปต่อท้ายสุด เวลาหลัก 16:00 น.)",
    "อนุมัติ · ระบุวันที่เอง (พิมพ์เฉพาะตัวเลขวันในช่องคอมเมนต์)",
    "ขอแก้ไขเนื้อหา / ตัดใหม่",
)

ASK_AGAIN_DATE_OPTIONS: tuple[str, str, str, str] = (
    "ลงตามคิวถัดไปที่ว่าง (เวลาหลัก 16:00 น.)",
    "ลงวันนี้เลย (ทันที · จัดสล็อตไวที่สุด)",
    "ระบุเลขวันใหม่ (พิมพ์เฉพาะตัวเลข 1-31 ในช่องคอมเมนต์)",
    "ขอแก้ไขเนื้อหา / ตัดใหม่",
)

EN_MONTHS_UPPER: tuple[str, ...] = (
    "",
    "JAN",
    "FEB",
    "MAR",
    "APR",
    "MAY",
    "JUN",
    "JUL",
    "AUG",
    "SEP",
    "OCT",
    "NOV",
    "DEC",
)

THAI_MONTHS_SHORT: tuple[str, ...] = (
    "",
    "ม.ค.",
    "ก.พ.",
    "มี.ค.",
    "เม.ย.",
    "พ.ค.",
    "มิ.ย.",
    "ก.ค.",
    "ส.ค.",
    "ก.ย.",
    "ต.ค.",
    "พ.ย.",
    "ธ.ค.",
)

_EN_MONTH_LOOKUP: dict[str, int] = {m: idx for idx, m in enumerate(EN_MONTHS_UPPER) if m}
_PURE_ASCII_DIGITS_RE = re.compile(r"^[0-9]+$")


class SmartQueueError(RuntimeError):
    """Base error for Smart Queue planning."""


class DayFullError(SmartQueueError):
    """Raised when a target date already has 5/5 clips booked."""


@dataclass(frozen=True)
class ReviewCardDecision:
    ended: bool
    action: str  # "none" | "urgent" | "queue" | "custom_day" | "revision"
    note: str


@dataclass(frozen=True)
class DateParseResult:
    ok: bool
    target_date: date | None
    needs_ask_again: bool
    reason: str
    ask_question: str = ""
    ask_why: str = ""


@dataclass(frozen=True)
class ScheduledClip:
    ep: str
    publish_dt_bkk: datetime
    published: bool = False
    is_evergreen: bool = True
    stamped_date: date | None = None


@dataclass(frozen=True)
class AssignedSlot:
    ep: str
    publish_dt_bkk: datetime
    slot_index_in_day: int
    total_in_day: int
    moved_from_dt: datetime | None = None
    date_changed: bool = False


@dataclass(frozen=True)
class SchedulePlan:
    mode: str
    target_ep: str
    assignments: dict[str, AssignedSlot]
    bumped_ep: str | None = None


# --------------------------------------------------------- Date Formatting & Parsing


def format_header_date_en(d: date) -> str:
    """Format date as canonical top-right BL badge string, e.g. `'18 DEC 2026'` (or `'05 JAN 2027'`)."""
    return f"{d.day:02d} {EN_MONTHS_UPPER[d.month]} {d.year}"


def format_short_date_en(d: date) -> str:
    return f"{d.day:02d} {EN_MONTHS_UPPER[d.month]}"


def format_thai_date_short(d: date) -> str:
    return f"{d.day} {THAI_MONTHS_SHORT[d.month]} {d.year}"


def format_thai_slot_summary(publish_dt_bkk: datetime, slot_index_in_day: int, total_in_day: int) -> str:
    dt_bkk = publish_dt_bkk.astimezone(BANGKOK_TZ)
    d_txt = f"{dt_bkk.day} {THAI_MONTHS_SHORT[dt_bkk.month]}"
    t_txt = dt_bkk.strftime("%H:%M")
    return f"คิว {d_txt} (ลำดับ {slot_index_in_day}/{total_in_day} ของวัน) · แนะนำโพสต์ {t_txt} น."


def parse_stamped_date(raw_stamped: str | None, fallback_date_label: str | None = None) -> date | None:
    """Parse `--stamped-date YYYY-MM-DD` or fallback `--date '18 DEC 2026'` into a `date`."""
    for candidate in (raw_stamped, fallback_date_label):
        s = (candidate or "").strip()
        if not s:
            continue
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            try:
                return date.fromisoformat(s)
            except ValueError:
                pass
        m = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})", s)
        if m:
            day_num = int(m.group(1))
            mon_key = m.group(2)[:3].upper()
            yr_num = int(m.group(3))
            mon_num = _EN_MONTH_LOOKUP.get(mon_key)
            if mon_num:
                try:
                    return date(yr_num, mon_num, day_num)
                except ValueError:
                    pass
    return None


def _next_year_month(year: int, month: int) -> tuple[int, int]:
    if month == 12:
        return year + 1, 1
    return year, month + 1


def parse_smart_day_number(
    raw_text: str | None,
    today: date,
    *,
    booked_count_by_date: dict[date, int] | None = None,
    max_per_day: int = MAX_CLIPS_PER_DAY,
) -> DateParseResult:
    """Parse a pure day-of-month number (`1..31`) relative to `today` with strict safety checks."""
    s = (raw_text or "").strip()
    if not s:
        return DateParseResult(
            ok=False,
            target_date=None,
            needs_ask_again=True,
            reason="empty_input",
            ask_question="คุณกด 'ระบุวันที่เอง' แต่ยังไม่ได้พิมพ์ตัวเลขวัน — ต้องการให้โพสต์วันที่เท่าไหร่ครับ?",
            ask_why="ระบบไม่เดาวันโพสต์เองเมื่อช่องคอมเมนต์ว่าง เพื่อป้องกันลงคลิปผิดวัน",
        )

    if not _PURE_ASCII_DIGITS_RE.fullmatch(s):
        return DateParseResult(
            ok=False,
            target_date=None,
            needs_ask_again=True,
            reason="mixed_or_non_numeric",
            ask_question=f"ข้อความ '{s[:28]}' มีตัวอักษรหรือตัวเลขหลายชุด — ยืนยันเลขวันโพสต์ (1-31) อีกครั้งครับ?",
            ask_why="ระบบรับเฉพาะตัวเลขวันล้วน 1-31 และห้ามเดาเองเมื่อมีข้อความปน",
        )

    n = int(s)
    if n < 1 or n > 31:
        return DateParseResult(
            ok=False,
            target_date=None,
            needs_ask_again=True,
            reason="out_of_range_1_31",
            ask_question=f"ตัวเลข '{n}' เกินช่วงวันที่ 1-31 — ต้องการให้โพสต์วันที่เท่าไหร่ครับ?",
            ask_why="เลขวันที่ต้องอยู่ระหว่าง 1 ถึง 31 เท่านั้น ระบบจึงถามยืนยันซ้ำก่อนจัดคิว",
        )

    cur_month_days = calendar.monthrange(today.year, today.month)[1]
    if n >= today.day:
        if n <= cur_month_days:
            resolved = date(today.year, today.month, n)
        else:
            # Non-existent day in current month (e.g. 31 in 30-day month, or 29..31 in Feb) -> 1st of next month
            ny, nm = _next_year_month(today.year, today.month)
            resolved = date(ny, nm, 1)
    else:
        # n < today.day -> day n of next month (or 1st of the month after if next month lacks day n)
        ny, nm = _next_year_month(today.year, today.month)
        next_month_days = calendar.monthrange(ny, nm)[1]
        if n <= next_month_days:
            resolved = date(ny, nm, n)
        else:
            ny2, nm2 = _next_year_month(ny, nm)
            resolved = date(ny2, nm2, 1)

    booked = int((booked_count_by_date or {}).get(resolved, 0))
    if booked >= max_per_day:
        d_th = format_thai_date_short(resolved)
        return DateParseResult(
            ok=False,
            target_date=resolved,
            needs_ask_again=True,
            reason="day_full_5_of_5",
            ask_question=f"วันที่ {d_th} คิวเต็ม {booked}/{max_per_day} คลิปแล้ว — ต้องการขยับไปวันไหนครับ?",
            ask_why=f"จำกัดสูงสุด {max_per_day} คลิป/วัน เพื่อป้องกันแพลตฟอร์มมองเป็นสแปม",
        )

    return DateParseResult(
        ok=True,
        target_date=resolved,
        needs_ask_again=False,
        reason="resolved_ok",
    )


# --------------------------------------------------------- Card Outcome Parser


def parse_review_card_decision(rec: dict[str, Any] | None, ended: bool) -> ReviewCardDecision:
    """Parse both 4-button Smart Queue cards and legacy 2-button Review Cards cleanly."""
    if not ended or not isinstance(rec, dict):
        return ReviewCardDecision(ended=False, action="none", note="")
    status = str(rec.get("status") or "").strip().lower()
    if status != "answered":
        return ReviewCardDecision(ended=True, action="none", note="")

    ans_obj = rec.get("answer") if isinstance(rec.get("answer"), dict) else {}
    choice = ans_obj.get("choice") if "choice" in ans_obj else rec.get("answer_choice")
    label = str(ans_obj.get("label") or rec.get("answer_label") or "").strip()
    note = str(ans_obj.get("text") or rec.get("answer_text") or rec.get("note") or "").strip()

    if ans_obj.get("redo"):
        return ReviewCardDecision(
            ended=True,
            action="revision",
            note=note or "(สั่งแก้ไข/ทำใหม่ โดยไม่ได้ระบุข้อความเพิ่มเติม)",
        )

    # Text-only comment without tapping an option button:
    # - Pure digits (e.g. '25', '1', '34') -> treat as custom_day (1..31 schedules, >31 triggers Ask-Again Safety Card)
    # - Any prose/mixed comment -> treat as revision
    if choice is None:
        if note and _PURE_ASCII_DIGITS_RE.fullmatch(note):
            return ReviewCardDecision(ended=True, action="custom_day", note=note)
        return ReviewCardDecision(
            ended=True,
            action="revision",
            note=note or "(สั่งแก้ไข/ทำใหม่ โดยไม่ได้ระบุข้อความเพิ่มเติม)",
        )

    # Explicit revision label (legacy choice=1 'แก้ไข / ทำใหม่' or new choice=3 'ขอแก้ไขเนื้อหา / ตัดใหม่')
    if choice == 3 or ("แก้ไข" in label and "อนุมัติ" not in label) or ("ทำใหม่" in label and "อนุมัติ" not in label):
        return ReviewCardDecision(
            ended=True,
            action="revision",
            note=note or "(สั่งแก้ไข/ทำใหม่ โดยไม่ได้ระบุข้อความเพิ่มเติม)",
        )

    if choice == 0:
        return ReviewCardDecision(ended=True, action="urgent", note=note)
    if choice == 1:
        return ReviewCardDecision(ended=True, action="queue", note=note)
    if choice == 2:
        return ReviewCardDecision(ended=True, action="custom_day", note=note)

    return ReviewCardDecision(
        ended=True,
        action="revision",
        note=note or "(สั่งแก้ไข/ทำใหม่ โดยไม่ได้ระบุข้อความเพิ่มเติม)",
    )


# --------------------------------------------------------- Daily Slot Table & Smart Scheduler


def daily_slot_times(count: int, *, afternoon_insert: bool = False) -> list[dtime]:
    """Return canonical Bangkok posting times for `1..5` clips on a single calendar day."""
    if count < 1:
        raise ValueError("count must be >= 1")
    if count > MAX_CLIPS_PER_DAY:
        raise DayFullError(f"Hard cap exceeded: maximum {MAX_CLIPS_PER_DAY} clips/day, got {count}")
    if count == 1:
        return [dtime(16, 0)]
    if count == 2:
        if afternoon_insert:
            return [dtime(16, 0), dtime(20, 30)]
        return [dtime(12, 0), dtime(16, 0)]
    if count == 3:
        return [dtime(12, 0), dtime(16, 0), dtime(20, 0)]
    if count == 4:
        return [dtime(10, 30), dtime(14, 0), dtime(17, 30), dtime(21, 0)]
    return [dtime(9, 30), dtime(12, 30), dtime(15, 30), dtime(18, 30), dtime(21, 30)]


def _next_open_tail_day(items_by_date: dict[date, list[ScheduledClip]], now_bkk: datetime) -> date:
    """Find the next open tail day (`0` clips booked) for `ตามคิว` (`16:00 น.` anchor)."""
    today = now_bkk.date()
    future_or_today_dates = [d for d, arr in items_by_date.items() if arr and d >= today]
    if not future_or_today_dates:
        today_anchor = datetime.combine(today, PRIMARY_ANCHOR_TIME, tzinfo=BANGKOK_TZ)
        if now_bkk < today_anchor:
            return today
        return today + timedelta(days=1)

    max_booked = max(future_or_today_dates)
    if today not in items_by_date or not items_by_date[today]:
        today_anchor = datetime.combine(today, PRIMARY_ANCHOR_TIME, tzinfo=BANGKOK_TZ)
        if now_bkk < today_anchor and max_booked < today:
            return today
    return max_booked + timedelta(days=1)


def _finalize_day_rankings(raw_map: dict[str, tuple[datetime, datetime | None]]) -> dict[str, AssignedSlot]:
    by_day: dict[date, list[tuple[datetime, str, datetime | None]]] = {}
    for ep, (dt_bkk, orig_dt) in raw_map.items():
        norm = dt_bkk.astimezone(BANGKOK_TZ)
        by_day.setdefault(norm.date(), []).append((norm, ep, orig_dt))

    out: dict[str, AssignedSlot] = {}
    for _day, rows in by_day.items():
        rows.sort(key=lambda r: (r[0], r[1]))
        total = len(rows)
        for idx, (dt_bkk, ep, orig_dt) in enumerate(rows, 1):
            orig_norm = orig_dt.astimezone(BANGKOK_TZ) if orig_dt else None
            date_changed = bool(orig_norm and orig_norm.date() != dt_bkk.date())
            moved_from = orig_norm if (orig_norm and orig_norm != dt_bkk) else None
            out[ep] = AssignedSlot(
                ep=ep,
                publish_dt_bkk=dt_bkk,
                slot_index_in_day=idx,
                total_in_day=total,
                moved_from_dt=moved_from,
                date_changed=date_changed,
            )
    return out


def plan_smart_schedule(
    *,
    existing_clips: list[ScheduledClip],
    new_ep: str,
    mode: str,
    now_bkk: datetime,
    target_date: date | None = None,
) -> SchedulePlan:
    """Compute non-disruptive, anti-spam (`<=5/day`) slot assignments for `urgent`, `queue`, or `custom_day`."""
    clock = now_bkk.astimezone(BANGKOK_TZ)
    today = clock.date()

    filtered_existing = [c for c in existing_clips if c.ep != new_ep]
    items_by_date: dict[date, list[ScheduledClip]] = {}
    raw_assignments: dict[str, tuple[datetime, datetime | None]] = {}
    for c in filtered_existing:
        dt_norm = c.publish_dt_bkk.astimezone(BANGKOK_TZ)
        items_by_date.setdefault(dt_norm.date(), []).append(c)
        raw_assignments[c.ep] = (dt_norm, dt_norm)

    chosen_mode = (mode or "queue").strip().lower()
    bumped_ep: str | None = None

    if chosen_mode == "queue":
        tail_day = _next_open_tail_day(items_by_date, clock)
        slot_dt = datetime.combine(tail_day, PRIMARY_ANCHOR_TIME, tzinfo=BANGKOK_TZ)
        raw_assignments[new_ep] = (slot_dt, None)
        return SchedulePlan(
            mode="queue",
            target_ep=new_ep,
            assignments=_finalize_day_rankings(raw_assignments),
            bumped_ep=None,
        )

    if chosen_mode == "custom_day":
        if target_date is None:
            raise SmartQueueError("target_date is required for mode='custom_day'")
        day_clips = list(items_by_date.get(target_date, []))
        if len(day_clips) >= MAX_CLIPS_PER_DAY:
            raise DayFullError(f"Date {target_date.isoformat()} already has {len(day_clips)}/{MAX_CLIPS_PER_DAY} clips")

        published_clips = sorted(
            [c for c in day_clips if c.published],
            key=lambda c: (c.publish_dt_bkk.astimezone(BANGKOK_TZ), c.ep),
        )
        unpublished_clips = sorted(
            [c for c in day_clips if not c.published],
            key=lambda c: (c.publish_dt_bkk.astimezone(BANGKOK_TZ), c.ep),
        )
        total_k = len(day_clips) + 1
        afternoon = (target_date == today) and (total_k == 2) and (clock.timetz().replace(tzinfo=None) > dtime(12, 0))
        template = daily_slot_times(total_k, afternoon_insert=afternoon)

        # Published clips retain their actual timestamps; unpublished + new_ep take the remaining tail slots
        needed = len(unpublished_clips) + 1
        candidate_slots = [datetime.combine(target_date, st, tzinfo=BANGKOK_TZ) for st in template[-needed:]]

        prev_dt: datetime | None = (
            published_clips[-1].publish_dt_bkk.astimezone(BANGKOK_TZ) if published_clips else None
        )
        ordered_eps = [c.ep for c in unpublished_clips] + [new_ep]
        orig_lookup = {c.ep: c.publish_dt_bkk.astimezone(BANGKOK_TZ) for c in unpublished_clips}

        for ep_code, cand_dt in zip(ordered_eps, candidate_slots):
            adj_dt = cand_dt
            if target_date == today and adj_dt < clock:
                adj_dt = clock + timedelta(minutes=2)
            if prev_dt is not None and (adj_dt - prev_dt) < timedelta(hours=3):
                shifted = prev_dt + timedelta(hours=3, minutes=30)
                end_of_day = datetime.combine(target_date, dtime(23, 45), tzinfo=BANGKOK_TZ)
                adj_dt = min(shifted, end_of_day) if shifted.date() == target_date else end_of_day
            raw_assignments[ep_code] = (adj_dt, orig_lookup.get(ep_code))
            prev_dt = adj_dt

        return SchedulePlan(
            mode="custom_day",
            target_ep=new_ep,
            assignments=_finalize_day_rankings(raw_assignments),
            bumped_ep=None,
        )

    if chosen_mode == "urgent":
        today_clips = list(items_by_date.get(today, []))
        unpublished_today = sorted(
            [c for c in today_clips if not c.published],
            key=lambda c: (c.publish_dt_bkk.astimezone(BANGKOK_TZ), c.ep),
        )

        if len(today_clips) >= MAX_CLIPS_PER_DAY:
            if not unpublished_today:
                raise DayFullError(f"Today ({today.isoformat()}) already has {MAX_CLIPS_PER_DAY}/{MAX_CLIPS_PER_DAY} published clips")
            # Bump 1 unpublished evergreen clip (preferring evergreen, latest slot first) to next open tail day 16:00
            evergreen_candidates = [c for c in unpublished_today if c.is_evergreen]
            victim = evergreen_candidates[-1] if evergreen_candidates else unpublished_today[-1]
            unpublished_today = [c for c in unpublished_today if c.ep != victim.ep]
            bumped_ep = victim.ep
            cand_day = today + timedelta(days=1)
            while len(items_by_date.get(cand_day, [])) >= MAX_CLIPS_PER_DAY:
                cand_day = cand_day + timedelta(days=1)
            if not items_by_date.get(cand_day):
                bump_dt = datetime.combine(cand_day, PRIMARY_ANCHOR_TIME, tzinfo=BANGKOK_TZ)
                raw_assignments[victim.ep] = (bump_dt, victim.publish_dt_bkk.astimezone(BANGKOK_TZ))
            else:
                sub_plan = plan_smart_schedule(
                    existing_clips=[c for c in filtered_existing if c.ep != victim.ep],
                    new_ep=victim.ep,
                    mode="custom_day",
                    now_bkk=clock,
                    target_date=cand_day,
                )
                for k_ep, k_slot in sub_plan.assignments.items():
                    if k_ep == victim.ep or k_slot.publish_dt_bkk.date() == cand_day:
                        orig_dt = victim.publish_dt_bkk.astimezone(BANGKOK_TZ) if k_ep == victim.ep else raw_assignments.get(k_ep, (None, None))[1]
                        raw_assignments[k_ep] = (k_slot.publish_dt_bkk, orig_dt)

        # Urgent clip publishes immediately right now
        urgent_dt = clock
        raw_assignments[new_ep] = (urgent_dt, None)

        # Non-disruptive shift of today's remaining unpublished clips ONLY if within < 3 hours
        anchor_dt = urgent_dt
        for u in unpublished_today:
            u_orig = u.publish_dt_bkk.astimezone(BANGKOK_TZ)
            if u_orig > anchor_dt and (u_orig - anchor_dt) >= timedelta(hours=3):
                raw_assignments[u.ep] = (u_orig, u_orig)
                anchor_dt = u_orig
            else:
                plus_4h = anchor_dt + timedelta(hours=4)
                plus_35h = anchor_dt + timedelta(hours=3, minutes=30)
                day_end = datetime.combine(today, dtime(23, 45), tzinfo=BANGKOK_TZ)
                if plus_4h.date() == today and plus_4h <= day_end:
                    shifted_dt = plus_4h
                elif plus_35h.date() == today and plus_35h <= day_end:
                    shifted_dt = plus_35h
                elif (day_end - anchor_dt) >= timedelta(hours=2):
                    shifted_dt = day_end
                else:
                    cand_day = today + timedelta(days=1)
                    while len(items_by_date.get(cand_day, [])) >= MAX_CLIPS_PER_DAY:
                        cand_day = cand_day + timedelta(days=1)
                    shifted_dt = datetime.combine(cand_day, PRIMARY_ANCHOR_TIME, tzinfo=BANGKOK_TZ)
                    if bumped_ep is None:
                        bumped_ep = u.ep
                raw_assignments[u.ep] = (shifted_dt, u_orig)
                if shifted_dt.date() == today:
                    anchor_dt = shifted_dt

        return SchedulePlan(
            mode="urgent",
            target_ep=new_ep,
            assignments=_finalize_day_rankings(raw_assignments),
            bumped_ep=bumped_ep,
        )

    raise SmartQueueError(f"Unsupported Smart Queue mode: {mode!r}")


# --------------------------------------------------------- Top-Right HEADER_DATE 03:00 Grace Gate & Patcher


def needs_header_date_rerender(
    stamped_date: date | None,
    publish_dt_bkk: datetime,
    *,
    is_historical_backlog: bool = False,
) -> tuple[bool, str, date]:
    """Check whether top-right `HEADER_DATE` must be re-rendered before publishing at `publish_dt_bkk`.

    Returns `(needs_rerender, reason, required_header_date)`.
    """
    dt_bkk = publish_dt_bkk.astimezone(BANGKOK_TZ)
    pub_date = dt_bkk.date()
    pub_time = dt_bkk.timetz().replace(tzinfo=None)

    if is_historical_backlog or stamped_date is None:
        return False, "historical_or_unstamped", (stamped_date or pub_date)

    if pub_date == stamped_date:
        return False, "same_day_match", stamped_date

    # Post-midnight grace window: 00:00:00..03:00:00 inclusive on (stamped_date + 1 day)
    if pub_date == (stamped_date + timedelta(days=1)) and pub_time <= GRACE_CUTOFF_TIME:
        return False, "post_midnight_grace_until_0300", stamped_date

    return True, f"stamped_{stamped_date.isoformat()}_vs_publish_{pub_date.isoformat()}", pub_date


_HEADER_DATE_ASSIGN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r'(\bHEADER_DATE\s*=\s*)(["\'])([^"\']+)(\2)'),
        r"\g<1>\g<2>{NEW_DATE}\g<4>",
    ),
    (
        re.compile(r'(["\']HEADER_DATE["\']\s*:\s*)(["\'])([^"\']+)(\2)'),
        r"\g<1>\g<2>{NEW_DATE}\g<4>",
    ),
    (
        re.compile(r'((?:id=["\']header-date["\']|data-role=["\']header-date["\'])[^>]*>)([^<]+)(<)'),
        r"\g<1>{NEW_DATE}\g<3>",
    ),
)


def patch_edit_kit_header_date(edit_kit_dir: Path, new_target_date: date) -> list[str]:
    """Update `HEADER_DATE` literals inside an episode's `Edit Kit/` source files at `$0`."""
    if not edit_kit_dir.is_dir():
        raise SmartQueueError(f"Edit Kit directory not found: {edit_kit_dir}")
    new_str = format_header_date_en(new_target_date)
    patched_files: list[str] = []
    exts = {".py", ".js", ".cjs", ".mjs", ".ts", ".json", ".html", ".css", ".zsh", ".sh"}

    for fp in sorted(edit_kit_dir.rglob("*")):
        if not fp.is_file() or fp.suffix.lower() not in exts:
            continue
        if any(part in {"node_modules", ".git", ".venv", "__pycache__"} for part in fp.parts):
            continue
        try:
            orig = fp.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        updated = orig
        for rx, repl_tmpl in _HEADER_DATE_ASSIGN_PATTERNS:
            updated = rx.sub(repl_tmpl.format(NEW_DATE=new_str), updated)
        if updated != orig:
            fp.write_text(updated, encoding="utf-8")
            patched_files.append(str(fp.relative_to(edit_kit_dir)))
    return patched_files
