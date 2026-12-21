"""tools/desktop_ops: pacing, yield guards, write-ahead ledger, verify helper, daily cards.

Offline and deterministic: every clock, sleep and random source is injected. Nothing here
touches a browser, a card, the network or the real state directory (all under tmp_path)."""
from __future__ import annotations

import random
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from tools.desktop_ops import daily_card, pacing, verify, yield_guard
from tools.desktop_ops.ledger import (
    STATUS_RETRY_OK, STATUS_SENDING, STATUS_SENT, STATUS_SKIPPED, STATUS_UNSURE,
    DuplicateTextError, Ledger, LockHeld, account_lock, dm_subject, fingerprint, similarity,
)

TH = pacing.TH_TZ
ACC = "black_liquidity"


def th(h: int, m: int = 0, day: int = 15) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=TH)


# ═════════════════════════════════════════ pacing ═════════════════════════════════════════
class TestPacing:
    def test_quiet_hours_thai_time_from_any_zone(self):
        assert pacing.in_quiet_hours(th(3))
        assert not pacing.in_quiet_hours(th(7))            # the window is [00:00, 07:00)
        assert not pacing.in_quiet_hours(th(12))
        # 20:30 UTC on the 14th is 03:30 in Bangkok: quiet, whatever zone the caller used
        assert pacing.in_quiet_hours(datetime(2026, 12, 14, 20, 30, tzinfo=timezone.utc))

    def test_window_that_wraps_midnight(self):
        from datetime import time
        cfg = pacing.PaceConfig(quiet_start=time(22, 0), quiet_end=time(6, 0))
        assert pacing.in_quiet_hours(th(23), cfg) and pacing.in_quiet_hours(th(2), cfg)
        assert not pacing.in_quiet_hours(th(12), cfg)

    def test_next_active_time_is_the_window_end(self):
        assert pacing.next_active_time(th(3)) == th(7)
        assert pacing.next_active_time(th(12)) == th(12)

    def test_gap_is_bounded_and_never_repeats(self):
        cfg = pacing.PaceConfig()
        rng = random.Random(7)
        prev, gaps = None, []
        for _ in range(60):
            g = pacing.inter_action_gap_sec(cfg, prev_gap_sec=prev, rng=rng)
            assert cfg.gap_min_s <= g <= cfg.gap_max_s
            if prev is not None:
                assert abs(g - prev) >= 14.9               # two consecutive gaps never land together
            gaps.append(g)
            prev = g
        assert len({round(x) for x in gaps}) > 20           # wide, not a fixed beat

    def test_typing_and_keystroke_bounds(self):
        rng = random.Random(1)
        for n in (1, 20, 140, 10_000):
            assert 0.95 <= pacing.typing_pause_sec(n, rng=rng) <= 5.5
        assert all(45 <= pacing.keystroke_delay_ms(rng=rng) <= 140 for _ in range(200))

    def test_caps_hour_day_and_quiet(self):
        cfg = pacing.PaceConfig()
        ok = pacing.check_caps(hour_count=0, day_count=0, kind="reply", cfg=cfg, now=th(12))
        assert ok.allowed
        assert pacing.check_caps(hour_count=cfg.per_hour, day_count=0, kind="reply", cfg=cfg, now=th(12)).reason == "reply_hour_cap"
        assert pacing.check_caps(hour_count=0, day_count=cfg.per_day, kind="reply", cfg=cfg, now=th(12)).reason == "reply_day_cap"
        q = pacing.check_caps(hour_count=0, day_count=0, kind="reply", cfg=cfg, now=th(3))
        assert (q.allowed, q.reason) == (False, "quiet_hours") and q.wait_s == 4 * 3600

    def test_like_and_dm_have_their_own_caps(self):
        cfg = pacing.PaceConfig()
        # a count that would stop a reply is fine for a like: likes are cheaper
        assert pacing.check_caps(hour_count=cfg.per_hour, day_count=0, kind="like", cfg=cfg, now=th(12)).allowed
        # the first DM is the riskiest action: its caps are the slowest of the three
        assert cfg.dm_per_hour < cfg.per_hour < cfg.likes_per_hour
        assert cfg.dm_per_day < cfg.per_day < cfg.likes_per_day
        assert pacing.check_caps(hour_count=cfg.dm_per_hour, day_count=0, kind="dm", cfg=cfg, now=th(12)).reason == "dm_hour_cap"
        assert pacing.check_caps(hour_count=0, day_count=cfg.dm_per_day, kind="dm", cfg=cfg, now=th(12)).reason == "dm_day_cap"
        assert pacing.check_caps(hour_count=cfg.dm_per_hour - 1, day_count=0, kind="dm", cfg=cfg, now=th(12)).allowed

    def test_min_gap_since_last_action(self):
        d = pacing.check_caps(hour_count=0, day_count=0, kind="reply", now=th(12, 1), last_action_at=th(12, 0), min_gap_s=120)
        assert (d.allowed, d.reason) == (False, "gap_not_elapsed") and d.wait_s == 60
        assert pacing.check_caps(hour_count=0, day_count=0, kind="reply", now=th(12, 5), last_action_at=th(12, 0), min_gap_s=120).allowed


# ═════════════════════════════════════════ yield ═════════════════════════════════════════
class TestYield:
    def test_human_active_stops_the_run(self):
        with pytest.raises(yield_guard.HumanActiveError):
            yield_guard.ensure_human_absent(300, idle_fn=lambda: 12.0)
        yield_guard.ensure_human_absent(300, idle_fn=lambda: 900.0)

    def test_unreadable_idle_time_counts_as_absent_only_when_reported_as_inf(self):
        # idle_seconds() returns inf when the platform cannot say; the guard then lets the run go
        # (a headless Contabo has no human at the keyboard). A real reading always wins.
        yield_guard.ensure_human_absent(300, idle_fn=lambda: float("inf"))

    def test_blocking_process_matching(self):
        assert yield_guard.find_blocking({"dota2.exe", "chrome.exe"}, ["Dota2.exe"]) == ["Dota2.exe"]
        assert yield_guard.find_blocking({"dota2"}, ["Dota2.exe"]) == ["Dota2.exe"]                   # POSIX comm has no .exe
        assert yield_guard.find_blocking({"chrome.exe"}, ["Dota2.exe"]) == []
        assert yield_guard.find_blocking({"averyveryverylongprocessname"}, ["AVeryVeryVeryLongProcessName.exe"])  # comm cut at 15

    def test_ensure_clear_raises_and_never_kills(self, tmp_path):
        with pytest.raises(yield_guard.BlockingProcessError) as ei:
            yield_guard.ensure_clear(tmp_path, running_fn=lambda: {"dota2.exe"}, env={})
        assert ei.value.names == ["Dota2.exe"]
        yield_guard.ensure_clear(tmp_path, running_fn=lambda: {"notepad.exe"}, env={})

    def test_blocklist_sources_env_then_file_then_default(self, tmp_path):
        assert yield_guard.load_blocklist(tmp_path, env={}) == list(yield_guard.DEFAULT_BLOCKING_PROCESSES)
        (tmp_path / yield_guard.CONFIG_NAME).write_text('{"processes": ["Game.exe", "game.exe", ""]}', encoding="utf-8")
        assert yield_guard.load_blocklist(tmp_path, env={}) == ["Game.exe"]                            # de-duplicated, blanks dropped
        assert yield_guard.load_blocklist(tmp_path, env={"BLOCKING_PROCESSES": "A.exe, B.exe"}) == ["A.exe", "B.exe"]
        (tmp_path / yield_guard.CONFIG_NAME).write_text("{not json", encoding="utf-8")
        assert yield_guard.load_blocklist(tmp_path, env={}) == list(yield_guard.DEFAULT_BLOCKING_PROCESSES)


# ═════════════════════════════════════════ ledger ═════════════════════════════════════════
@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "ledger.sqlite3")


class TestLedgerNeverTwice:
    def test_sending_is_written_before_the_action_and_blocks_a_second_begin(self, ledger):
        assert ledger.begin(ACC, "c1", "reply", text="สวัสดีครับ", author="a", context="clip")
        row = ledger.get(ACC, "c1", "reply")
        assert row["status"] == STATUS_SENDING and row["text"] == "สวัสดีครับ"
        assert ledger.begin(ACC, "c1", "reply", text="อย่างอื่น") is False        # a row exists: do not act

    def test_every_blocking_status_blocks_begin(self, ledger):
        for i, status in enumerate((STATUS_SENT, STATUS_SKIPPED, STATUS_UNSURE)):
            assert ledger.begin(ACC, f"c{i}", "reply", text="x")
            ledger.mark(ACC, f"c{i}", "reply", status)
            assert ledger.is_settled(ACC, f"c{i}", "reply")
            assert ledger.begin(ACC, f"c{i}", "reply", text="x") is False

    def test_only_retry_ok_may_be_taken_again(self, ledger):
        ledger.begin(ACC, "c1", "reply", text="a")
        ledger.mark(ACC, "c1", "reply", STATUS_RETRY_OK)
        assert not ledger.is_settled(ACC, "c1", "reply")
        assert ledger.begin(ACC, "c1", "reply", text="b")
        row = ledger.get(ACC, "c1", "reply")
        assert row["status"] == STATUS_SENDING and row["attempts"] == 2

    def test_a_row_survives_a_new_ledger_object(self, tmp_path):
        Ledger(tmp_path / "l.db").begin(ACC, "c1", "reply", text="a")
        assert Ledger(tmp_path / "l.db").begin(ACC, "c1", "reply", text="a") is False

    def test_the_database_itself_refuses_a_duplicate(self, ledger, tmp_path):
        ledger.begin(ACC, "c1", "reply", text="a")
        con = sqlite3.connect(tmp_path / "ledger.sqlite3")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO actions (account, subject, kind, status, created_at, updated_at)"
                        " VALUES (?,?,?,?,?,?)", (ACC, "c1", "reply", "sending", "x", "x"))

    def test_reply_and_like_are_separate_rows(self, ledger):
        assert ledger.begin(ACC, "c1", "reply", text="a") and ledger.begin(ACC, "c1", "like")

    def test_record_skip_is_idempotent_and_never_downgrades_a_sent_row(self, ledger):
        assert ledger.record_skip(ACC, "c1", "spam") is True
        assert ledger.record_skip(ACC, "c1", "spam again") is False
        ledger.begin(ACC, "c2", "reply", text="a")
        ledger.mark(ACC, "c2", "reply", STATUS_SENT)
        ledger.record_skip(ACC, "c2", "later doubt")
        assert ledger.get(ACC, "c2", "reply")["status"] == STATUS_SENT

    def test_same_user_same_clip(self, ledger):
        ledger.begin(ACC, "c1", "reply", text="a", author="u1", context="clipA")
        assert ledger.replied_to_author(ACC, "clipA", "u1")
        assert not ledger.replied_to_author(ACC, "clipB", "u1")
        assert not ledger.replied_to_author(ACC, "clipA", "u2")
        assert not ledger.replied_to_author(ACC, "clipA", "")


class TestLedgerCrashRecovery:
    def _stuck(self, ledger, subject="c1", kind="reply"):
        assert ledger.begin(ACC, subject, kind, text="ข้อความ", author="u")
        return ledger

    def test_visible_live_becomes_sent_and_is_never_re_sent(self, ledger):
        self._stuck(ledger)
        out = ledger.recover(ACC, lambda row: True)
        assert out == {"sent": 1, "retry_ok": 0, "unsure": 0}
        assert ledger.get(ACC, "c1", "reply")["status"] == STATUS_SENT
        assert ledger.begin(ACC, "c1", "reply", text="again") is False

    def test_provably_absent_becomes_retry_ok(self, ledger):
        self._stuck(ledger)
        assert ledger.recover(ACC, lambda row: False)["retry_ok"] == 1
        assert ledger.begin(ACC, "c1", "reply", text="again") is True

    def test_cannot_tell_is_unsure_and_blocks(self, ledger):
        self._stuck(ledger)
        assert ledger.recover(ACC, lambda row: None)["unsure"] == 1
        assert ledger.begin(ACC, "c1", "reply", text="again") is False

    def test_a_failing_recheck_is_cannot_tell_not_absent(self, ledger):
        self._stuck(ledger)

        def boom(row):
            raise OSError("page gone")

        assert ledger.recover(ACC, boom)["unsure"] == 1
        assert "OSError" in ledger.get(ACC, "c1", "reply")["reason"]

    def test_only_sending_rows_are_looked_at(self, ledger):
        ledger.begin(ACC, "c1", "reply", text="a")
        ledger.mark(ACC, "c1", "reply", STATUS_SENT)
        called = []
        ledger.recover(ACC, lambda row: called.append(row) or True)
        assert called == []


class TestLedgerDuplicateText:
    def test_exact_and_near_duplicates_are_refused(self, ledger):
        ledger.begin(ACC, "c1", "reply", text="ขอบคุณที่ติดตามและคอมเมนต์ครับ ทัก inbox ได้เลย")
        ledger.mark(ACC, "c1", "reply", STATUS_SENT)
        with pytest.raises(DuplicateTextError):
            ledger.assert_text_unique(ACC, "ขอบคุณที่ติดตามและคอมเมนต์ครับ ทัก inbox ได้เลย")
        with pytest.raises(DuplicateTextError):
            ledger.assert_text_unique(ACC, "ขอบคุณที่ติดตามและคอมเมนต์ครับ ทัก inbox ได้เลยนะ")   # one extra word
        ledger.assert_text_unique(ACC, "รับทราบครับ ถ้าใช้โบรกเกอร์อื่นอยู่ก็แจ้งมาได้นะครับ")        # genuinely different

    def test_texts_seen_live_on_the_page_count_too(self, ledger):
        with pytest.raises(DuplicateTextError):
            ledger.assert_text_unique(ACC, "ข้อความที่คนในทีมพิมพ์เองไว้แล้วในเธรดนี้ครับ", extra_recent=["ข้อความที่คนในทีมพิมพ์เองไว้แล้วในเธรดนี้ครับ"])

    def test_old_texts_age_out_of_the_window(self, tmp_path):
        clock = [datetime(2026, 12, 1, tzinfo=timezone.utc)]
        led = Ledger(tmp_path / "l.db", clock=lambda: clock[0])
        led.begin(ACC, "c1", "reply", text="ข้อความเก่าที่ส่งไปนานแล้วมากๆ ครับผม")
        led.mark(ACC, "c1", "reply", STATUS_SENT)
        clock[0] += timedelta(days=15)
        led.assert_text_unique(ACC, "ข้อความเก่าที่ส่งไปนานแล้วมากๆ ครับผม")

    def test_short_texts_are_only_refused_when_identical(self, ledger):
        ledger.begin(ACC, "c1", "reply", text="ครับผม")
        ledger.mark(ACC, "c1", "reply", STATUS_SENT)
        ledger.assert_text_unique(ACC, "ครับเลย")
        with pytest.raises(DuplicateTextError):
            ledger.assert_text_unique(ACC, "ครับผม")

    def test_fingerprint_and_similarity(self):
        assert fingerprint("  A   B ")[0] == "a b"
        assert similarity("abc", "abc") == 1.0 and similarity("", "abc") == 0.0


class TestLedgerCountsAndMeta:
    def test_sending_counts_toward_the_caps(self, ledger):
        ledger.begin(ACC, "c1", "reply", text="a")                     # still sending: counts
        ledger.begin(ACC, "c2", "reply", text="b")
        ledger.mark(ACC, "c2", "reply", STATUS_UNSURE)                  # unsure: not proven sent, not counted
        since = datetime.now(timezone.utc) - timedelta(hours=1)
        assert ledger.count_since(ACC, "reply", since) == 1
        assert ledger.count_since(ACC, "like", since) == 0

    def test_last_action_by_kind(self, ledger):
        assert ledger.last_action_at(ACC) is None
        ledger.begin(ACC, dm_subject("@User_A"), "dm", text="x")
        assert ledger.last_action_at(ACC) is None                       # a DM is not a reply or a like
        assert ledger.last_action_at(ACC, ("dm",)) is not None

    def test_meta_roundtrip_and_stop_for_day(self, ledger):
        assert ledger.meta_get("k") is None
        ledger.meta_set("k", "v1")
        ledger.meta_set("k", "v2")
        assert ledger.meta_get("k") == "v2"
        assert ledger.stopped_for(ACC, "2026-12-15") is None
        ledger.stop_for_day(ACC, "2026-12-15", "TikTok: too fast")
        assert ledger.stopped_for(ACC, "2026-12-15") == "TikTok: too fast"
        assert ledger.stopped_for(ACC, "2026-12-16") is None            # the stop ends with the Thai day

    def test_dm_subject_is_one_key_per_person(self):
        assert dm_subject("@User_A") == dm_subject("user_a ") == "user:user_a"


class TestFirstDmEver:
    """CEO ruling: exactly one first DM per user, ever, across all clips."""

    def test_a_second_first_dm_to_the_same_user_is_refused_across_clips(self, ledger):
        assert ledger.begin(ACC, dm_subject("User_A"), "dm", text="[]", author="User_A", context="clip EP72")
        assert ledger.begin(ACC, dm_subject("@user_a"), "dm", text="[]", author="user_a", context="clip EP73") is False

    def test_a_skipped_dm_is_recorded_under_the_same_key(self, ledger):
        assert ledger.record_skip(ACC, dm_subject("u"), "dm_settings_block", author="u", kind="dm")
        assert ledger.is_settled(ACC, dm_subject("u"), "dm")
        assert ledger.begin(ACC, dm_subject("u"), "dm", text="[]") is False
        assert ledger.get(ACC, dm_subject("u"), "dm")["reason"] == "dm_settings_block"


class TestAccountLock:
    def test_second_runner_is_refused_and_the_lock_is_released_on_exit(self, tmp_path):
        with account_lock(tmp_path, ACC):
            with pytest.raises(LockHeld):
                with account_lock(tmp_path, ACC):
                    pass
            with account_lock(tmp_path, "mypasakon"):                   # another account is independent
                pass
        with account_lock(tmp_path, ACC):                                # released
            pass

    def test_awkward_account_names_make_a_safe_file_name(self, tmp_path):
        with account_lock(tmp_path, "../x y") as path:
            assert path.parent == tmp_path


# ═════════════════════════════════════════ verify ═════════════════════════════════════════
class TestVerify:
    def test_returns_the_first_truthy_read(self):
        reads = iter([False, None, "visible"])
        slept = []
        assert verify.prove(lambda: next(reads), what="x", sleep=slept.append) == "visible"
        assert slept == [1.5, 1.5]

    def test_raises_after_the_last_attempt_and_never_passes_a_doubt(self):
        slept = []
        with pytest.raises(verify.VerifyFailed):
            verify.prove(lambda: False, what="reply under c1", attempts=3, sleep=slept.append)
        assert len(slept) == 2

    def test_a_raising_read_counts_as_not_yet_and_is_chained(self):
        def boom():
            raise KeyError("row gone")

        with pytest.raises(verify.VerifyFailed) as ei:
            verify.prove(boom, what="x", attempts=2, sleep=lambda s: None)
        assert isinstance(ei.value.__cause__, KeyError)

    def test_pixel_change(self):
        Image = pytest.importorskip("PIL.Image")
        a = Image.new("RGB", (60, 60), (255, 255, 255))
        b = a.copy()
        for x in range(10, 40):
            for y in range(10, 40):
                b.putpixel((x, y), (0, 0, 0))
        assert verify.changed_pixels(a, a) == 0
        assert verify.changed_pixels(a, b, (0, 0, 60, 60)) > 10
        assert verify.require_pixel_change(a, b, (0, 0, 60, 60), min_px=10, what="send button") > 10
        with pytest.raises(verify.VerifyFailed):
            verify.require_pixel_change(a, a, (0, 0, 60, 60), min_px=1, what="send button")


# ═════════════════════════════════════════ daily cards ═════════════════════════════════════════
DAY = date(2026, 12, 15)


class TestUnsureCard:
    def rows(self, n):
        return [{"id": i, "author": f"u{i}", "reason": "scam_accusation", "text": "คอมเมนต์ " * 30} for i in range(1, n + 1)]

    def test_nothing_unsure_means_no_card(self):
        assert daily_card.build_unsure_card([], account=ACC, day=DAY) is None

    def test_card_fits_the_ask_run_limits_and_lists_at_most_eight(self):
        card = daily_card.build_unsure_card(self.rows(20), account=ACC, day=DAY, clip="EP72")
        assert len(card["question"]) <= daily_card.QUESTION_MAX and len(card["why"]) <= daily_card.WHY_MAX
        assert card["count"] == 20 and len(card["ids"]) == 20
        assert card["why"].count("\n- ") <= daily_card.MAX_LISTED
        assert "และอีก 12" in card["why"] or len(card["why"]) == daily_card.WHY_MAX
        assert 2 <= len(card["options"]) <= 4

    def test_job_key_is_stable_per_account_and_day_so_a_double_send_replaces_not_adds(self):
        a = daily_card.build_unsure_card(self.rows(1), account=ACC, day=DAY)
        b = daily_card.build_unsure_card(self.rows(3), account=ACC, day=DAY)
        c = daily_card.build_unsure_card(self.rows(1), account=ACC, day=DAY + timedelta(days=1))
        assert a["job"] == b["job"] == f"bl-comment-unsure-{ACC}-20261215" and c["job"] != a["job"]

    def test_no_guillemets_in_any_card(self):
        for card in (daily_card.build_unsure_card(self.rows(2), account=ACC, day=DAY),
                     daily_card.build_limit_card(account=ACC, day=DAY, what="too fast"),
                     daily_card.build_first_dm_enable_card(account=ACC, day=DAY, candidates=3)):
            blob = card["question"] + card["why"] + " ".join(card["options"])
            assert "«" not in blob and "»" not in blob

    def test_card_argv_carries_every_field_and_sends_nothing(self):
        card = daily_card.build_unsure_card(self.rows(1), account=ACC, day=DAY)
        argv = daily_card.card_argv(card)
        assert argv[:3] == ["python3", "tools/ask_run.py", "ask"]
        assert argv[argv.index("--job") + 1] == card["job"]
        assert argv.count("--option") == len(card["options"])

    def test_once_a_day(self, ledger):
        assert daily_card.should_send_today(ledger, ACC, DAY)
        ledger.begin(ACC, "c1", "reply", text="a", author="u1")
        ledger.mark(ACC, "c1", "reply", STATUS_UNSURE, "x")
        pending = daily_card.pending_unsure(ledger, ACC)
        assert len(pending) == 1
        card = daily_card.build_unsure_card(pending, account=ACC, day=DAY)
        daily_card.mark_sent(ledger, ACC, DAY, card)
        assert not daily_card.should_send_today(ledger, ACC, DAY)
        assert daily_card.should_send_today(ledger, ACC, DAY + timedelta(days=1))
        assert daily_card.pending_unsure(ledger, ACC) == []              # carded rows are not carded twice


class TestLimitAndEnableCards:
    def test_limit_card_names_what_tiktok_said_and_says_the_run_stopped(self):
        card = daily_card.build_limit_card(account=ACC, day=DAY, what="You are doing this too fast. Try again later.")
        assert "too fast" in card["why"] and "หยุด" in card["question"]
        assert card["job"] == f"bl-comment-limit-{ACC}-20261215"
        assert len(card["question"]) <= daily_card.QUESTION_MAX and len(card["why"]) <= daily_card.WHY_MAX

    def test_limit_card_cuts_a_long_notice(self):
        card = daily_card.build_limit_card(account=ACC, day=DAY, what="x" * 5000)
        assert len(card["why"]) <= daily_card.WHY_MAX

    def test_first_dm_enable_card_is_its_own_question_with_the_reversal_and_the_risk_stated(self):
        card = daily_card.build_first_dm_enable_card(account=ACC, day=DAY, candidates=5)
        assert card["count"] == 5 and card["job"] == f"bl-first-dm-enable-{ACC}"
        assert "API" in card["why"]                                       # says it reverses "chat through the API only"
        assert "ความเสี่ยง" in card["why"] and "แบน" in card["why"]       # states the account risk
        assert len(card["options"]) == 2 and "ยังไม่เปิด" in card["options"][1]
        assert len(card["question"]) <= daily_card.QUESTION_MAX and len(card["why"]) <= daily_card.WHY_MAX
