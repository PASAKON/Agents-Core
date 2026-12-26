"""Unit tests for MoonieX Poster Smart Queue (CEO Q-20261217-2137-16e7):
  - 4-option Final Video Review Card & backward-compatible outcome parsing
  - Smart Numeric Date Parser (1..31): same month, month/year rollover, 30-day & Feb non-existent day -> 1st of next month
  - Ask-Again Safety Gate: >31 (e.g. 34), 0, empty, letters/words mixed with digits, multiple numbers, 5/5 full day
  - 16:00 Asia/Bangkok primary anchor + 1..5 clips/day anti-spam spacing + Urgent Insert Non-Disruption Rule
  - Top-right HEADER_DATE 03:00 AM grace window & $0 Edit Kit patcher
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime
from pathlib import Path

import pytest

from tools import bl_multi_drip, mooniex_poster
from tools import poster_smart_queue as sq


def _bkk(iso_no_tz: str) -> datetime:
    return datetime.fromisoformat(f"{iso_no_tz}+07:00")


def test_review_card_4_options_and_backward_compatible_outcome_parser() -> None:
    assert len(sq.REVIEW_CARD_OPTIONS) == 4
    assert "ทันที" in sq.REVIEW_CARD_OPTIONS[0]
    assert "16:00" in sq.REVIEW_CARD_OPTIONS[1]
    assert "ระบุวันที่เอง" in sq.REVIEW_CARD_OPTIONS[2]
    assert "ขอแก้ไขเนื้อหา" in sq.REVIEW_CARD_OPTIONS[3]

    # New 4-button card: choices 0, 1, 2 are approvals (NOT revisions); choice 3 is revision
    for idx, expected_action in ((0, "urgent"), (1, "queue"), (2, "custom_day")):
        rec = {
            "status": "answered",
            "answer": {"choice": idx, "label": sq.REVIEW_CARD_OPTIONS[idx], "text": "20" if idx == 2 else ""},
        }
        dec = sq.parse_review_card_decision(rec, True)
        assert dec.action == expected_action
        is_rev, _ = mooniex_poster.parse_poster_card_outcome(rec, True)
        assert is_rev is False

    rec_rev = {
        "status": "answered",
        "answer": {"choice": 3, "label": sq.REVIEW_CARD_OPTIONS[3], "text": "ปรับเสียงช่วงเปิดให้ดังขึ้น"},
    }
    dec_rev = sq.parse_review_card_decision(rec_rev, True)
    assert dec_rev.action == "revision"
    is_rev2, note2 = mooniex_poster.parse_poster_card_outcome(rec_rev, True)
    assert is_rev2 is True
    assert "ปรับเสียง" in note2

    # Legacy 2-button card where choice=1 had label "แก้ไข / ทำใหม่" still parses as revision!
    legacy_rev = {
        "status": "answered",
        "answer": {"choice": 1, "label": "แก้ไข / ทำใหม่", "text": "เปลี่ยนปก"},
    }
    assert sq.parse_review_card_decision(legacy_rev, True).action == "revision"

    # Comment-only pure digits without tapping Option 3 (choice=None, text="25" or "34") -> custom_day (NOT revision!)
    for raw_digits in ("25", "1", "34"):
        digit_only_rec = {
            "status": "answered",
            "answer": {"choice": None, "label": None, "text": raw_digits},
        }
        dec_d = sq.parse_review_card_decision(digit_only_rec, True)
        assert dec_d.action == "custom_day"
        assert dec_d.note == raw_digits
        is_rev_d, _ = mooniex_poster.parse_poster_card_outcome(digit_only_rec, True)
        assert is_rev_d is False

    # Comment-only prose/mixed text without tapping an option (choice=None, text="แก้ปกที่ 2") -> still revision!
    prose_only_rec = {
        "status": "answered",
        "answer": {"choice": None, "label": None, "text": "แก้ปกที่ 2 ให้ตัวหนังสือใหญ่ขึ้น"},
    }
    assert sq.parse_review_card_decision(prose_only_rec, True).action == "revision"
    assert mooniex_poster.parse_poster_card_outcome(prose_only_rec, True)[0] is True


def test_smart_numeric_date_parser_same_month_next_month_year_rollover_and_short_months() -> None:
    # 1) Today = 2026-12-18: n >= 18 -> December 2026; n < 18 -> January 2027 (cross-year rollover!)
    today_dec = date(2026, 12, 18)
    r_same = sq.parse_smart_day_number("18", today_dec)
    assert r_same.ok is True and r_same.target_date == date(2026, 12, 18)

    r_later = sq.parse_smart_day_number("31", today_dec)
    assert r_later.ok is True and r_later.target_date == date(2026, 12, 31)

    for n_str, exp_day in (("1", 1), ("2", 2), ("3", 3), ("4", 4), ("17", 17)):
        r_next_yr = sq.parse_smart_day_number(n_str, today_dec)
        assert r_next_yr.ok is True
        assert r_next_yr.target_date == date(2027, 1, exp_day)

    # 2) Today = 2026-11-20 (30-day November): typing "31" -> rolls forward to 1 Dec 2026!
    today_nov = date(2026, 11, 20)
    r_nov31 = sq.parse_smart_day_number("31", today_nov)
    assert r_nov31.ok is True
    assert r_nov31.target_date == date(2026, 12, 1)

    # 3) Today = 2026-02-15 (28-day non-leap February): typing 29, 30, or 31 -> rolls forward to 1 Mar 2026!
    today_feb = date(2026, 2, 15)
    for feb_missing in ("29", "30", "31"):
        r_feb = sq.parse_smart_day_number(feb_missing, today_feb)
        assert r_feb.ok is True
        assert r_feb.target_date == date(2026, 3, 1)

    # 4) Today = 2028-02-15 (29-day leap February): "29" -> 2028-02-29, "30" -> 2028-03-01!
    today_leap = date(2028, 2, 15)
    assert sq.parse_smart_day_number("29", today_leap).target_date == date(2028, 2, 29)
    assert sq.parse_smart_day_number("30", today_leap).target_date == date(2028, 3, 1)


@pytest.mark.parametrize(
    "bad_input, expected_reason",
    [
        ("", "empty_input"),
        ("   ", "empty_input"),
        ("0", "out_of_range_1_31"),
        ("32", "out_of_range_1_31"),
        ("34", "out_of_range_1_31"),
        ("99", "out_of_range_1_31"),
        ("20 ครับ", "mixed_or_non_numeric"),
        ("วันที่ 20", "mixed_or_non_numeric"),
        ("20 หรือ 21", "mixed_or_non_numeric"),
        ("20 21", "mixed_or_non_numeric"),
        ("20/12", "mixed_or_non_numeric"),
        ("-5", "mixed_or_non_numeric"),
    ],
)
def test_smart_numeric_date_parser_rejects_ambiguous_or_invalid_inputs_with_ask_again(
    bad_input: str,
    expected_reason: str,
) -> None:
    res = sq.parse_smart_day_number(bad_input, date(2026, 12, 18))
    assert res.ok is False
    assert res.target_date is None
    assert res.needs_ask_again is True
    assert res.reason == expected_reason
    assert res.ask_question != ""


def test_smart_numeric_date_parser_asks_again_when_target_day_has_5_of_5_clips() -> None:
    today = date(2026, 12, 18)
    booked = {date(2026, 12, 22): 5}
    res = sq.parse_smart_day_number("22", today, booked_count_by_date=booked)
    assert res.ok is False
    assert res.needs_ask_again is True
    assert res.reason == "day_full_5_of_5"
    assert "5/5" in res.ask_question


def test_daily_slot_table_1600_anchor_and_max_5_hard_cap() -> None:
    assert sq.daily_slot_times(1) == [dtime(16, 0)]
    assert sq.daily_slot_times(2) == [dtime(12, 0), dtime(16, 0)]
    assert sq.daily_slot_times(2, afternoon_insert=True) == [dtime(16, 0), dtime(20, 30)]
    assert sq.daily_slot_times(3) == [dtime(12, 0), dtime(16, 0), dtime(20, 0)]
    assert sq.daily_slot_times(4) == [dtime(10, 30), dtime(14, 0), dtime(17, 30), dtime(21, 0)]
    assert sq.daily_slot_times(5) == [dtime(9, 30), dtime(12, 30), dtime(15, 30), dtime(18, 30), dtime(21, 30)]
    with pytest.raises(sq.DayFullError):
        sq.daily_slot_times(6)

    # bl_multi_drip default slots mirror the 16:00 anchor rule
    assert bl_multi_drip.default_slots_for_max_per_day(1) == "16:00"
    assert bl_multi_drip.default_slots_for_max_per_day(3) == "12:00,16:00,20:00"


def test_queue_mode_appends_to_open_tail_day_at_1600_and_custom_day_redistributes_1_to_5() -> None:
    now = _bkk("2026-12-18T10:00:00")
    # 1st queued clip -> today 16:00
    p1 = sq.plan_smart_schedule(existing_clips=[], new_ep="EP76", mode="queue", now_bkk=now)
    assert p1.assignments["EP76"].publish_dt_bkk == _bkk("2026-12-18T16:00:00")

    # 2nd queued clip (`ตามคิว` tail) -> tomorrow Dec 19 at 16:00
    existing = [sq.ScheduledClip(ep="EP76", publish_dt_bkk=p1.assignments["EP76"].publish_dt_bkk)]
    p2 = sq.plan_smart_schedule(existing_clips=existing, new_ep="EP77", mode="queue", now_bkk=now)
    assert p2.assignments["EP76"].publish_dt_bkk == _bkk("2026-12-18T16:00:00")
    assert p2.assignments["EP77"].publish_dt_bkk == _bkk("2026-12-19T16:00:00")

    # Custom day: add a 2nd, 3rd, 4th, 5th clip onto Dec 19 -> redistributes across canonical slots; 6th refuses!
    cur_dec19 = [sq.ScheduledClip(ep="EP77", publish_dt_bkk=_bkk("2026-12-19T16:00:00"))]
    for idx, new_ep in enumerate(("EP78", "EP79", "EP80", "EP81"), start=2):
        plan_k = sq.plan_smart_schedule(
            existing_clips=cur_dec19,
            new_ep=new_ep,
            mode="custom_day",
            now_bkk=now,
            target_date=date(2026, 12, 19),
        )
        expected_times = sq.daily_slot_times(idx)
        got_times = sorted(s.publish_dt_bkk.timetz().replace(tzinfo=None) for s in plan_k.assignments.values())
        assert got_times == expected_times
        cur_dec19 = [
            sq.ScheduledClip(ep=ep_k, publish_dt_bkk=sl.publish_dt_bkk)
            for ep_k, sl in sorted(plan_k.assignments.items())
        ]

    with pytest.raises(sq.DayFullError):
        sq.plan_smart_schedule(
            existing_clips=cur_dec19,
            new_ep="EP82",
            mode="custom_day",
            now_bkk=now,
            target_date=date(2026, 12, 19),
        )


def test_urgent_insert_non_disruption_rule_keeps_3h_gap_shifts_close_clip_and_bumps_evergreen_at_5() -> None:
    scheduled_1600 = [sq.ScheduledClip(ep="EP76", publish_dt_bkk=_bkk("2026-12-18T16:00:00"))]

    # Case A: Urgent approved at 11:30 (>= 3h before 16:00) -> urgent fires at 11:30, EP76 stays at 16:00!
    plan_far = sq.plan_smart_schedule(
        existing_clips=scheduled_1600,
        new_ep="EP_URG1",
        mode="urgent",
        now_bkk=_bkk("2026-12-18T11:30:00"),
    )
    assert plan_far.assignments["EP_URG1"].publish_dt_bkk == _bkk("2026-12-18T11:30:00")
    assert plan_far.assignments["EP76"].publish_dt_bkk == _bkk("2026-12-18T16:00:00")
    assert plan_far.assignments["EP_URG1"].slot_index_in_day == 1
    assert plan_far.assignments["EP76"].slot_index_in_day == 2
    assert plan_far.assignments["EP76"].total_in_day == 2

    # Case B: Urgent approved at 15:20 (< 3h before 16:00) -> urgent fires at 15:20, EP76 shifts +4h to 19:20 same day!
    plan_close = sq.plan_smart_schedule(
        existing_clips=scheduled_1600,
        new_ep="EP_URG2",
        mode="urgent",
        now_bkk=_bkk("2026-12-18T15:20:00"),
    )
    assert plan_close.assignments["EP_URG2"].publish_dt_bkk == _bkk("2026-12-18T15:20:00")
    assert plan_close.assignments["EP76"].publish_dt_bkk == _bkk("2026-12-18T19:20:00")

    # Case C: Today already has 5/5 clips (3 published + 2 unpublished evergreen) and urgent arrives at 14:00 ->
    # bumps 1 unpublished evergreen clip to tomorrow 16:00 (`date_changed=True`) and keeps today at 5/5!
    five_today = [
        sq.ScheduledClip(ep="EP1", publish_dt_bkk=_bkk("2026-12-18T09:30:00"), published=True),
        sq.ScheduledClip(ep="EP2", publish_dt_bkk=_bkk("2026-12-18T12:30:00"), published=True),
        sq.ScheduledClip(ep="EP3", publish_dt_bkk=_bkk("2026-12-18T15:30:00"), published=False, is_evergreen=False),
        sq.ScheduledClip(ep="EP4", publish_dt_bkk=_bkk("2026-12-18T18:30:00"), published=False, is_evergreen=True),
        sq.ScheduledClip(ep="EP5", publish_dt_bkk=_bkk("2026-12-18T21:30:00"), published=False, is_evergreen=True),
    ]
    plan_bump = sq.plan_smart_schedule(
        existing_clips=five_today,
        new_ep="EP_BREAKING",
        mode="urgent",
        now_bkk=_bkk("2026-12-18T14:00:00"),
    )
    assert plan_bump.bumped_ep == "EP5"
    assert plan_bump.assignments["EP5"].publish_dt_bkk == _bkk("2026-12-19T16:00:00")
    assert plan_bump.assignments["EP5"].date_changed is True
    today_count = sum(
        1 for sl in plan_bump.assignments.values() if sl.publish_dt_bkk.date() == date(2026, 12, 18)
    )
    assert today_count == 5


def test_header_date_0300_grace_window_and_zero_dollar_edit_kit_patcher(tmp_path: Path) -> None:
    stamped = date(2026, 12, 17)

    # 1) Same day (03:01..23:59) -> NO re-render
    need1, _, req1 = sq.needs_header_date_rerender(stamped, _bkk("2026-12-17T16:00:00"))
    assert need1 is False and req1 == stamped

    # 2) Post-midnight grace window (00:00..03:00 inclusive of next morning Dec 18) -> NO re-render!
    need2, reason2, _ = sq.needs_header_date_rerender(stamped, _bkk("2026-12-18T00:15:00"))
    assert need2 is False and "grace" in reason2
    need3, reason3, _ = sq.needs_header_date_rerender(stamped, _bkk("2026-12-18T03:00:00"))
    assert need3 is False and "grace" in reason3

    # 3) 03:01 AM of next morning -> MUST re-render to 2026-12-18!
    need4, _, req4 = sq.needs_header_date_rerender(stamped, _bkk("2026-12-18T03:01:00"))
    assert need4 is True and req4 == date(2026, 12, 18)

    # 4) Queued onto future day Dec 21 -> MUST re-render to 2026-12-21!
    need5, _, req5 = sq.needs_header_date_rerender(date(2026, 12, 18), _bkk("2026-12-21T16:00:00"))
    assert need5 is True and req5 == date(2026, 12, 21)

    # 5) Historical backlog clip -> NEVER re-renders even when published on a future date
    need6, _, _ = sq.needs_header_date_rerender(stamped, _bkk("2026-12-25T16:00:00"), is_historical_backlog=True)
    assert need6 is False

    # 6) patch_edit_kit_header_date patches Python, JS/CJS, and HTML files cleanly at $0
    kit = tmp_path / "edit_kit"
    kit.mkdir()
    (kit / "render.py").write_text('HEADER_DATE = "17 DEC 2026"\nFPS = 30\n', encoding="utf-8")
    (kit / "graphics.cjs").write_text("const HEADER_DATE = '17 DEC 2026';\n", encoding="utf-8")
    (kit / "compose.html").write_text('<div id="header-date" class="badge">17 DEC 2026</div>\n', encoding="utf-8")

    patched = sq.patch_edit_kit_header_date(kit, date(2026, 12, 21))
    assert sorted(patched) == ["compose.html", "graphics.cjs", "render.py"]
    assert 'HEADER_DATE = "21 DEC 2026"' in (kit / "render.py").read_text(encoding="utf-8")
    assert "const HEADER_DATE = '21 DEC 2026';" in (kit / "graphics.cjs").read_text(encoding="utf-8")
    assert ">21 DEC 2026<" in (kit / "compose.html").read_text(encoding="utf-8")


def test_thai_slot_summary_format_and_stamped_date_parsing() -> None:
    assert sq.parse_stamped_date("2026-12-18", "17 DEC 2026") == date(2026, 12, 18)
    assert sq.parse_stamped_date(None, "18 DEC 2026") == date(2026, 12, 18)
    assert sq.parse_stamped_date("", "5 JAN 2027") == date(2027, 1, 5)
    assert sq.format_header_date_en(date(2027, 1, 5)) == "05 JAN 2027"

    summary = sq.format_thai_slot_summary(_bkk("2026-12-18T16:00:00"), 1, 2)
    assert "18 ธ.ค." in summary
    assert "ลำดับ 1/2 ของวัน" in summary
    assert "16:00 น." in summary

