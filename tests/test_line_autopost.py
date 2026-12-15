"""Tests for scripts/line_autopost/gen_week.py (task-18e49e05): the dry-run weekly LINE post generator.

HARD: no network and no spend. Every HTTP call goes through gen_week.http_json, which each test replaces with
FakeNet; urlopen and sockets refuse. The character gate is the repo's real scripts/check-post-text.sh.
"""
from __future__ import annotations

import json
import socket
import sqlite3
import urllib.request
from datetime import date, datetime
from pathlib import Path

import pytest

from scripts.line_autopost import gen_week as gw

REPO = Path(__file__).resolve().parent.parent
CHECKER = REPO / "scripts" / "check-post-text.sh"
KEY = "-".join(["sk", "or", "v1", "TESTSECRET0123456789"])  # built at runtime so no key-shaped literal sits in the file

CAL = [  # US Eastern in the feed; Bangkok is +12 h in December
    {"title": "CPI y/y", "country": "GBP", "date": "2026-12-16T02:00:00-05:00", "impact": "High", "forecast": "3.7%", "previous": "3.6%"},
    {"title": "Retail Sales m/m", "country": "USD", "date": "2026-12-16T08:30:00-05:00", "impact": "High", "forecast": "0.0%", "previous": "0.2%"},
    {"title": "Core Retail Sales m/m", "country": "USD", "date": "2026-12-16T08:30:00-05:00", "impact": "High", "forecast": "-0.1%", "previous": "0.6%"},
    {"title": "GDP q/q", "country": "NZD", "date": "2026-12-16T16:45:00-05:00", "impact": "High", "forecast": "0.5%", "previous": "0.2%"},
    {"title": "Minor thing", "country": "EUR", "date": "2026-12-16T05:00:00-05:00", "impact": "Low"},
    {"title": "Bank Holiday", "country": "JPY", "date": "2026-12-17T19:00:00-05:00", "impact": "Holiday"},
    {"title": "Late week", "country": "USD", "date": "2026-12-18T08:30:00-05:00", "impact": "High"},
]
ENDPOINTS = {"data": {"id": "deepseek/deepseek-v4.1-flash", "architecture": {"input_modalities": ["text", "image"]},
                      "endpoints": [
                          {"tag": "wafer/us", "provider_name": "Wafer", "pricing": {"prompt": "0.00000005", "completion": "0.00000048"},
                           "supported_parameters": ["structured_outputs", "response_format", "reasoning", "max_tokens"]},
                          {"tag": "alibaba", "provider_name": "Alibaba", "pricing": {"prompt": "0.00000018", "completion": "0.00000072"},
                           "supported_parameters": ["response_format"]}]}}
POOL = [  # distinct on purpose: two posts at >= 85% similarity are rejected
    ["วันนี้มีข่าวเมกา 2 ทุ่มครึ่งนะครับ", "คืนนี้อาจจะไม่รถไฟเหาะเท่าเมื่อวาน"],
    ["อีกครึ่งชั่วโมงอังกฤษประกาศเงินเฟ้อนะครับ", "คนเทรด GBPUSD ระวังสเปรดถ่างหน่อย"],
    ["ทองลากแรงแบบนี้อย่าพึ่งรีบสวนนะครับ", "รอให้กราฟเลือกทางก่อนค่อยตามก็ได้"],
    ["เพิ่งเริ่มเทรดทองถามเรื่อง SL กันเยอะครับ", "แต่ ให้คำนวณ Lot จากระยะที่พอร์ตรับไหวก่อน"],
    ["บ่ายนี้ตลาดเงียบๆ นะครับ", "ไม่ต้องรีบออกไม้ รอจังหวะสวยๆ ช่วงค่ำ"],
    ["เย็นนี้ค่าขายปลีกเมกาออกนะครับ", "ใครถือทองข้ามข่าวระวังกราฟสะบัดสองทาง"],
    ["พักผ่อนให้เต็มที่นะครับ", "สัปดาห์หน้าค่อยว่ากันใหม่"],
    ["เช็กแผนก่อนเข้าไม้ทุกครั้งนะครับ", "ใจเย็นๆ ตลาดไม่หนีไปไหน"],
]


def ok_reply(bubbles, ids=("E1",), cost=0.001, topic="news"):
    content = json.dumps({"bubbles": list(bubbles), "topic": topic, "event_ids": list(ids)}, ensure_ascii=False)
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"cost": cost, "prompt_tokens": 100, "completion_tokens": 50}}


def raw_reply(text, cost=0.001):
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": {"cost": cost}}


class FakeNet:
    def __init__(self):
        self.chat_calls: list[dict] = []
        self.meta_calls: list[tuple] = []
        self.calendar = CAL
        self.endpoints = ENDPOINTS
        self.chat = lambda payload, n: ok_reply(POOL[(n - 1) % len(POOL)])

    def __call__(self, url, payload=None, key=None, timeout=120):
        if url == gw.CALENDAR_URL:
            self.meta_calls.append((url, key))
            return self.calendar
        if url.endswith("/endpoints"):
            self.meta_calls.append((url, key))
            return self.endpoints
        assert url == gw.OPENROUTER + "/chat/completions", url
        self.chat_calls.append({"payload": payload, "key": key})
        r = self.chat(payload, len(self.chat_calls))
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("network used in a test")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(gw, "_secret", "")


@pytest.fixture
def net(monkeypatch):
    n = FakeNet()
    monkeypatch.setenv(gw.KEY_NAME, KEY)
    monkeypatch.setattr(gw, "http_json", n)
    monkeypatch.setattr(gw, "TRANSPORT_SLEEPS", (0, 0))
    monkeypatch.setattr(gw, "load_voice", lambda core: ("VOICE TEXT", [{"skill": "test", "source": "test"}]))
    monkeypatch.setattr(gw, "stage_checker", lambda core, tmp: (CHECKER, "test"))
    return n


def make_queue(path: Path, rows=()):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY AUTOINCREMENT, group_name TEXT NOT NULL, message TEXT NOT NULL, "
                "due_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, "
                "note TEXT, created_at TEXT, updated_at TEXT)")
    con.executemany("INSERT INTO posts (group_name, message, due_at, status) VALUES (?,?,?,?)", rows)
    con.commit()
    con.close()
    return path


def args(tmp_path, *, start="2026-12-16", end="2026-12-16", rooms="VIP,TradeTech", cap="1", extra=(), out="out", queue=None):
    q = queue or (tmp_path / "queue.db" if (tmp_path / "queue.db").exists() else make_queue(tmp_path / "queue.db"))
    return ["--start", start, "--end", end, "--rooms", rooms, "--model", "deepseek/deepseek-v4.1-flash",
            "--max-usd", cap, "--out", str(tmp_path / out), "--dry-run", "--queue-db", str(q), *extra]


def week(tmp_path, out="out"):
    return [json.loads(x) for x in (tmp_path / out / "week.jsonl").read_text(encoding="utf-8").splitlines()]


# ------------------------------------------------------------------ schema validation

GOOD = {"bubbles": ["วันนี้มีข่าวเมกา 2 ทุ่มครึ่งนะครับ", "ระวังสเปรดถ่างกันนิดนึง"], "topic": "usd news", "event_ids": ["E1"]}


def test_validate_post_accepts_a_good_post():
    assert gw.validate_post(GOOD, {"E1", "E2"}, "daily") == []


@pytest.mark.parametrize("mutate,needle", [
    (lambda p: p.update(bubbles=[]), "fewer than 1"),
    (lambda p: p.update(bubbles=["ก" * 5] * 4), "more than 3"),
    (lambda p: p.update(bubbles=["ก" * 201]), "longer than 200"),
    (lambda p: p.update(bubbles=["ข่าว\nสองบรรทัด"]), "line break"),
    (lambda p: p.update(bubbles="not a list"), "expected array"),
    (lambda p: p.update(extra="x"), "not allowed"),
    (lambda p: p.pop("topic"), "missing"),
    (lambda p: p.update(event_ids=["E9"]), "not in this slot's calendar"),
    (lambda p: p.update(event_ids=["news"]), "does not match"),
])
def test_validate_post_rejects(mutate, needle):
    p = json.loads(json.dumps(GOOD))
    mutate(p)
    errs = gw.validate_post(p, {"E1"}, "daily")
    assert errs and any(needle in e for e in errs), errs


def test_validate_post_kind_rules():
    assert gw.validate_post({**GOOD, "event_ids": []}, {"E1"}, "prenews")  # must cite the event
    assert gw.validate_post(GOOD, {"E1"}, "weekend")  # must not cite events
    assert gw.validate_post({**GOOD, "event_ids": []}, set(), "weekend") == []
    assert gw.validate_post(["not", "an", "object"], set(), "daily")


def test_wire_schema_keeps_structure_and_drops_limits():
    w = gw.wire_schema()
    assert w["required"] == ["bubbles", "topic", "event_ids"] and w["additionalProperties"] is False
    flat = json.dumps(w)
    for k in ("minItems", "maxItems", "minLength", "maxLength", "pattern"):
        assert k not in flat
    assert "maxItems" in json.dumps(gw.POST_SCHEMA)  # the original is untouched


def test_extract_json_handles_fences_and_prose():
    assert gw.extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert gw.extract_json('here you go: {"a": 1} done') == {"a": 1}
    with pytest.raises(ValueError):
        gw.extract_json("no braces at all")


@pytest.mark.parametrize("text,flag", [
    ("ดูที่ https://mooniex.com ครับ", "url"), ("ดู www.mooniex.com", "url"),
    ("รอ buy ก่อนนะ", "trade_call"), ("รอbuyก่อน", "trade_call"), ("ไม่จำกัดเลย", "unlimited_claim"),
    ("สวยมาก 🔥", "emoji"), ("**ข่าว**", "bold"), ("ข่าวออก 20:30 น.", "formal_clock"),
])
def test_policy_flags_catch(text, flag):
    assert flag in gw.policy_flags([text])


def test_policy_flags_clean_text_and_lookalikes():
    assert gw.policy_flags(["วันนี้มีข่าวเมกา 2 ทุ่มครึ่งนะครับ", "ซื้อขายระวังสเปรด"]) == []
    assert gw.policy_flags(["Buyer beware, seller too"]) == []  # buy/sell only as whole words


# ------------------------------------------------------------------ calendar and slots

def test_calendar_converts_us_eastern_to_bangkok():
    ev, bad = gw.parse_calendar(CAL + [{"title": "no zone", "country": "USD", "date": "2026-12-16T08:30:00", "impact": "High"}, {"x": 1}])
    assert bad == 2
    usd = next(e for e in ev if e.title == "Retail Sales m/m")
    assert (usd.when.date(), usd.when.hour, usd.when.minute) == (date(2026, 12, 16), 20, 30)
    nzd = next(e for e in ev if e.currency == "NZD")  # 16:45 on the 16th in New York is 04:45 on the 17th in Bangkok
    assert (nzd.when.date(), nzd.when.hour) == (date(2026, 12, 17), 4)
    with pytest.raises(gw.SetupError):
        gw.parse_calendar({"not": "a list"})


@pytest.mark.parametrize("h,m,expected", [
    (20, 30, "2 ทุ่ม ครึ่ง"), (19, 0, "ทุ่มนึง"), (19, 30, "ทุ่ม ครึ่ง"), (15, 0, "บ่าย 3"), (13, 0, "บ่ายโมง"),
    (9, 0, "9 โมงเช้า"), (12, 0, "เที่ยง"), (17, 0, "5 โมงเย็น"), (4, 45, "ตี 4 45"), (20, 15, "2 ทุ่ม 15"), (0, 0, "เที่ยงคืน"),
])
def test_spoken_th(h, m, expected):
    assert gw.spoken_th(h, m) == expected


def plan(start, end, rooms=("VIP", "TradeTech")):
    ev, _ = gw.parse_calendar(CAL)
    days = [date.fromisoformat(start)]
    while days[-1] < date.fromisoformat(end):
        days.append(date.fromordinal(days[-1].toordinal() + 1))
    return gw.plan_slots(days, list(rooms), ev)


def test_plan_slots_daily_prenews_weekend_and_gaps():
    slots, notes = plan("2026-12-16", "2026-12-21")
    by_day = {}
    for s in slots:
        by_day.setdefault(s.day.isoformat(), []).append(s)
    wed = by_day["2026-12-16"]
    assert sorted(s.kind for s in wed) == ["daily"] * 2 + ["prenews"] * 4  # GBP 14:00 and the 20:30 USD pair, two rooms each
    daily = next(s for s in wed if s.kind == "daily" and s.room == "VIP")
    assert [e.currency for e in daily.events] == ["GBP", "USD", "USD"]  # only events after the 09:05 post time
    pre = [s for s in wed if s.kind == "prenews" and s.room == "VIP"]
    assert [f"{s.at:%H:%M}" for s in pre] == ["13:30", "20:00"] and len(pre[1].events) == 2  # two 20:30 events: one slot
    assert any("04:45 NZD" in n and "outside" in n for n in notes)  # 04:15 Bangkok is not a posting hour
    assert [s.kind for s in by_day["2026-12-19"]] == ["weekend", "weekend"] and by_day["2026-12-19"][0].events == []
    assert by_day["2026-12-21"][0].covered is False and any("2026-12-21" in n and "no data" in n for n in notes)
    assert slots == sorted(slots, key=lambda s: (s.at, s.room != "VIP"))
    assert len({s.slot_id for s in slots}) == len(slots)


def test_pair_key_links_the_same_slot_across_rooms():
    slots, _ = plan("2026-12-16", "2026-12-16")
    pre = [s for s in slots if s.kind == "prenews" and f"{s.at:%H:%M}" == "20:00"]
    assert len(pre) == 2 and pre[0].pair_key == pre[1].pair_key and pre[0].room != pre[1].room


# ------------------------------------------------------------------ skills, queue.db, examples

def test_drop_sections_removes_by_heading_and_ignores_fenced_hashes():
    md = "# T\nintro\n## Keep\nk\n### 3. Drop me\nd1\n```\n# not a heading\n```\nd2\n### 4. Back\nb\n## Field notes\nf\n"
    out = gw.drop_sections(md, ("### 3.", "## Field notes"))
    assert "k" in out and "b" in out and "d1" not in out and "d2" not in out and "not a heading" not in out and "f" not in out.split("### 4.")[1]


def test_read_pinned_falls_back_to_the_working_tree(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "a.md").write_text("hello", encoding="utf-8")
    assert gw.read_pinned(tmp_path, "x/a.md") == ("hello", "working-tree")  # tmp_path is no git repo
    assert gw.read_pinned(tmp_path, "x/missing.md") == (None, "missing")


def test_load_voice_needs_the_thai_skill_and_notes_a_missing_gob_g(tmp_path, capsys):
    skill = tmp_path / ".claude" / "skills" / "CMO_Standard_HumanVoice_TH"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: x\n---\n# H\n## The spec\nrule one\n## Field notes\nnote\n", encoding="utf-8")
    text, sources = gw.load_voice(tmp_path)
    assert "rule one" in text and "note" not in text and "name: x" not in text
    assert {s["skill"]: s["source"] for s in sources} == {"CMO_Standard_HumanVoice_TH": "working-tree", "CMO_Standard_GobAndG_LineVoice": "missing"}
    assert "WARNING: skill CMO_Standard_GobAndG_LineVoice is missing" in capsys.readouterr().out
    with pytest.raises(gw.SetupError):
        gw.load_voice(tmp_path / "empty")


def test_queue_db_is_opened_read_only_and_left_untouched(tmp_path):
    q = make_queue(tmp_path / "q.db", [("MoonieX VIP", "สวัสดีครับ", "2026-12-16T02:00:00Z", "posted")])
    before = q.read_bytes()
    con = gw.open_ro(q)
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM posts")
    with pytest.raises(sqlite3.OperationalError):
        con.execute("INSERT INTO posts (group_name, message, due_at) VALUES ('a','b','c')")
    con.close()
    rows = gw.load_queue(q)
    assert len(rows) == 1 and rows[0]["when"].hour == 9  # 02:00Z is 09:00 in Bangkok
    assert q.read_bytes() == before
    assert gw.load_queue(tmp_path / "nope.db") == []


def test_pick_examples_keeps_only_current_voice_posted_rows(tmp_path):
    long_para = "ก" * 250
    q = make_queue(tmp_path / "q.db", [
        ("MoonieX VIP", "วันนี้มีข่าวเมกา 2 ทุ่มครึ่งนะครับ\nระวังสเปรดถ่าง", "2026-12-10T02:00:00Z", "posted"),
        ("MoonieX VIP", long_para, "2026-12-11T02:00:00Z", "posted"),  # a paragraph, not 1-3 short lines
        ("MoonieX VIP", "ข่าว — วันนี้", "2026-12-12T02:00:00Z", "posted"),  # banned glyph
        ("MoonieX VIP", "ข่าว **ด่วน**", "2026-12-12T03:00:00Z", "posted"),  # bold
        ("MoonieX VIP", "ยังไม่ได้โพสต์", "2026-12-13T02:00:00Z", "pending"),
        ("MoonieX TradeTech", "ตั้ง SL ให้พอดีนะครับ", "2026-12-10T02:00:00Z", "posted")])
    ex = gw.pick_examples(gw.load_queue(q), ["VIP", "TradeTech"], 4)
    assert ex == {"VIP": ["วันนี้มีข่าวเมกา 2 ทุ่มครึ่งนะครับ\nระวังสเปรดถ่าง"], "TradeTech": ["ตั้ง SL ให้พอดีนะครับ"]}
    assert "PAST POSTED MESSAGES" in gw.build_system("V", ex) and "PAST POSTED" not in gw.build_system("V", {"VIP": []})


# ------------------------------------------------------------------ the request: pin, format, key

def test_request_pins_one_provider_and_asks_for_json(net, tmp_path):
    assert gw.main(args(tmp_path, rooms="VIP")) == 0
    p = net.chat_calls[0]["payload"]
    assert p["provider"] == {"order": ["wafer/us"], "allow_fallbacks": False}
    assert p["response_format"]["type"] == "json_schema" and p["response_format"]["json_schema"]["strict"] is True
    assert p["model"] == "deepseek/deepseek-v4.1-flash" and p["usage"] == {"include": True} and p["max_tokens"] == gw.MAX_TOKENS
    assert p["reasoning"] == {"enabled": False}
    assert KEY not in json.dumps(p) and all(c["key"] == KEY for c in net.chat_calls)  # the key rides only in the header
    assert all(k is None for _, k in net.meta_calls)  # the calendar and endpoint reads send no key


def test_response_format_falls_back_to_json_object(net, tmp_path):
    net.endpoints = json.loads(json.dumps(ENDPOINTS))
    assert gw.main(args(tmp_path, rooms="VIP", extra=["--provider", "alibaba"])) == 0
    p = net.chat_calls[0]["payload"]
    assert p["response_format"] == {"type": "json_object"} and p["provider"]["order"] == ["alibaba"] and "reasoning" not in p


def test_unknown_provider_stops_before_any_paid_call(net, tmp_path, capsys):
    assert gw.main(args(tmp_path, extra=["--provider", "nobody/x"])) == gw.EXIT_BAD
    assert net.chat_calls == [] and "wafer/us" in capsys.readouterr().err  # lists the real tags
    assert not (tmp_path / "out").exists()


def test_reasoning_switch_refused_by_the_endpoint_is_dropped_once(net, tmp_path):
    net.chat = lambda p, n: gw.ApiError(400, "reasoning is not supported") if "reasoning" in p else ok_reply(POOL[0])
    assert gw.main(args(tmp_path, rooms="VIP", extra=["--plan-only"])) == 0  # plan-only: no calls at all
    assert net.chat_calls == []
    assert gw.main(args(tmp_path, rooms="VIP", out="o2")) == 0
    assert "reasoning" in net.chat_calls[0]["payload"] and "reasoning" not in net.chat_calls[1]["payload"]
    assert all("reasoning" not in c["payload"] for c in net.chat_calls[1:])


# ------------------------------------------------------------------ retry once, then malformed

def test_invalid_first_reply_is_retried_once_and_both_calls_are_charged(net, tmp_path):
    seq = [raw_reply("not json at all", cost=0.002), ok_reply(POOL[0], cost=0.003)]
    net.chat = lambda p, n: seq[n - 1] if n <= 2 else ok_reply(POOL[n % len(POOL)])
    assert gw.main(args(tmp_path, rooms="VIP")) == 0
    first = week(tmp_path)[0]
    assert (first["status"], first["attempts"], first["first_attempt_valid"]) == ("ok", 2, False)
    assert first["cost_usd"] == pytest.approx(0.005) and first["rejected_reply_tail"] == "not json at all"
    retry_msgs = net.chat_calls[1]["payload"]["messages"]
    assert retry_msgs[-1]["role"] == "user" and "rejected" in retry_msgs[-1]["content"] and retry_msgs[-2]["role"] == "assistant"


def test_two_invalid_replies_make_the_slot_malformed_after_exactly_two_calls(net, tmp_path):
    net.chat = lambda p, n: raw_reply("{}") if n <= 2 else ok_reply(POOL[n % len(POOL)])
    assert gw.main(args(tmp_path, rooms="VIP")) == 0
    rows = week(tmp_path)
    assert (rows[0]["status"], rows[0]["attempts"], rows[0]["bubbles"]) == ("malformed", 2, None)
    assert len([c for c in net.chat_calls[:3]]) == 3 and rows[1]["attempts"] == 1  # the next slot starts fresh, no third try
    s = json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))
    assert s["rates"]["final_malformed"] == 1 and s["status_counts"]["malformed"] == 1


def test_an_invented_event_id_is_malformed(net, tmp_path):
    net.chat = lambda p, n: ok_reply(POOL[0], ids=("E9",))
    gw.main(args(tmp_path, rooms="VIP"))
    r = week(tmp_path)[0]
    assert r["status"] == "malformed" and "not in this slot's calendar" in r["errors"][0]


def test_malformed_rate_math():
    rows = ([{"status": "ok", "first_attempt_valid": True}] * 5 + [{"status": "ok", "first_attempt_valid": False}] * 2
            + [{"status": "malformed", "first_attempt_valid": False}] * 1 + [{"status": "rejected", "first_attempt_valid": True}]
            + [{"status": "transport_error", "first_attempt_valid": None}] + [{"status": "skipped_cap", "first_attempt_valid": None}] * 3
            + [{"status": "transport_error", "first_attempt_valid": False}])  # a bad first reply, then the provider died
    r = gw.malformed_rates(rows)
    assert (r["first_try_answered"], r["first_try_malformed"], r["first_try_malformed_rate"]) == (10, 4, 0.4)
    assert (r["final_answered"], r["final_malformed"], r["final_malformed_rate"]) == (9, 1, 0.1111)
    assert gw.malformed_rates([])["first_try_malformed_rate"] is None


# ------------------------------------------------------------------ the cost cap

def test_reserve_is_an_upper_bound_from_bytes_and_max_tokens():
    ep = gw.Endpoint("t", 1e-6, 2e-6, None, False, [])
    run = gw.Run("k", "m", ep, 1.0, "s")
    msgs = [{"role": "system", "content": "กขค"}, {"role": "user", "content": "ab"}]  # 9 and 2 bytes
    assert run.reserve(msgs) == pytest.approx((9 + 64 + 2 + 64) * 1e-6 + gw.MAX_TOKENS * 2e-6)


def test_call_is_refused_before_it_is_sent_when_it_could_pass_the_cap():
    ep = gw.Endpoint("t", 0.0, 1e-6, None, False, [])
    run = gw.Run("k", "m", ep, 0.0005, "s")  # reserve is MAX_TOKENS x 1e-6 = 0.0009
    with pytest.raises(gw.CapReached):
        run.call([{"role": "user", "content": "x"}])
    assert run.calls == 0 and run.spent == 0


def test_run_stops_at_the_cap_and_never_passes_it(net, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gw.Run, "reserve", lambda self, m: 0.004)
    net.chat = lambda p, n: ok_reply(POOL[(n - 1) % len(POOL)], cost=0.003)
    code = gw.main(args(tmp_path, cap="0.0105"))
    assert code == gw.EXIT_CAP
    s = json.loads((tmp_path / "out" / "summary.json").read_text(encoding="utf-8"))
    assert len(net.chat_calls) == 3 and s["spent_usd"] == pytest.approx(0.009) and s["spent_usd"] <= 0.0105
    assert s["status_counts"] == {"ok": 3, "skipped_cap": 3} and s["slots"] == 6
    assert "spend cap reached: spent 0.0090 of 0.0105 USD" in capsys.readouterr().out
    assert [r["status"] for r in week(tmp_path)][3:] == ["skipped_cap"] * 3  # unreached slots stay visible
    assert (tmp_path / "out" / "compare.md").is_file()


def test_a_cap_too_small_for_one_call_spends_nothing(net, tmp_path, monkeypatch):
    monkeypatch.setattr(gw.Run, "reserve", lambda self, m: 0.004)
    assert gw.main(args(tmp_path, cap="0.001")) == gw.EXIT_CAP
    assert net.chat_calls == []
    assert {r["status"] for r in week(tmp_path)} == {"skipped_cap"}


def test_cap_hit_on_the_retry_keeps_the_first_invalid_reply(net, tmp_path, monkeypatch):
    monkeypatch.setattr(gw.Run, "reserve", lambda self, m: 0.004)
    net.chat = lambda p, n: raw_reply("garbage", cost=0.003)
    assert gw.main(args(tmp_path, cap="0.0065")) == gw.EXIT_CAP  # 1st call fits (0.004) and costs 0.003; the retry needs 0.003 + 0.004 > 0.0065
    r = week(tmp_path)[0]
    assert (r["status"], r["attempts"], r["first_attempt_valid"], r["cost_usd"]) == ("skipped_cap", 1, False, 0.003)
    assert len(net.chat_calls) == 1


def test_cost_falls_back_to_tokens_then_to_the_worst_case():
    ep = gw.Endpoint("t", 1e-6, 2e-6, None, False, [])
    run = gw.Run("k", "m", ep, 1.0, "s")
    assert run.cost_of({"usage": {"cost": 0.5}, "_reserve": 9}) == 0.5
    assert run.cost_of({"usage": {"prompt_tokens": 1000, "completion_tokens": 500}, "_reserve": 9}) == pytest.approx(0.002)
    assert run.cost_of({"_reserve": 0.0042}) == 0.0042
    assert run.cost_of({"usage": {"cost": -1}, "_reserve": 0.0042}) == 0.0042  # a negative cost is not believed


# ------------------------------------------------------------------ transport failures

def test_transient_server_errors_are_retried_without_double_charging(net, tmp_path):
    net.chat = lambda p, n: gw.ApiError(503, "busy") if n <= 2 else ok_reply(POOL[0], cost=0.002)
    assert gw.main(args(tmp_path, rooms="VIP")) == 0
    r = week(tmp_path)[0]
    assert (r["status"], r["attempts"], r["cost_usd"]) == ("ok", 1, 0.002)


def test_a_bad_key_stops_the_whole_run_after_one_call(net, tmp_path):
    net.chat = lambda p, n: gw.ApiError(401, "no auth " + KEY)
    assert gw.main(args(tmp_path)) == gw.EXIT_KEY
    assert len(net.chat_calls) == 1
    rows = week(tmp_path)
    assert {r["status"] for r in rows} == {"skipped_abort"} and KEY not in (tmp_path / "out" / "week.jsonl").read_text(encoding="utf-8")


def test_three_dead_slots_in_a_row_abort_the_run(net, tmp_path):
    net.chat = lambda p, n: gw.ApiError(502, "bad gateway")
    assert gw.main(args(tmp_path)) == gw.EXIT_BAD
    assert len(net.chat_calls) == 3 * 3  # 3 tries per slot, 3 slots
    assert [r["status"] for r in week(tmp_path)] == ["transport_error"] * 3 + ["skipped_abort"] * 3


def test_http_200_with_an_error_body_is_a_transport_error(net, tmp_path):
    net.chat = lambda p, n: {"error": {"code": 502, "message": "upstream down"}} if n <= 3 else ok_reply(POOL[0])
    assert gw.main(args(tmp_path, rooms="VIP")) == 0
    assert week(tmp_path)[0]["status"] == "transport_error"


# ------------------------------------------------------------------ the key never leaves the process

def test_the_key_is_in_no_output_even_if_the_provider_echoes_it(net, tmp_path, capsys):
    net.chat = lambda p, n: raw_reply("echo " + KEY) if n <= 2 else ok_reply(POOL[n % len(POOL)] if n != 5 else ["x " + KEY + " y"])
    gw.main(args(tmp_path))
    seen = capsys.readouterr()
    blob = seen.out + seen.err + "".join(f.read_text(encoding="utf-8") for f in (tmp_path / "out").iterdir())
    assert KEY not in blob and "<redacted>" in blob
    assert "OPENROUTER_API_KEY" not in gw.child_env()


def test_fetch_key_reads_the_environment_and_fails_closed(monkeypatch, capsys):
    monkeypatch.setenv(gw.KEY_NAME, " " + KEY + " ")
    assert gw.fetch_key() == KEY
    monkeypatch.setenv(gw.KEY_NAME, "")

    class Boom:
        @staticmethod
        def self_host():
            return "contabo"

        class Org:
            def __init__(self, *a):
                raise RuntimeError("no credentials")

    import sys
    import tools
    monkeypatch.setitem(sys.modules, "tools.infisical_setup", Boom)
    monkeypatch.setattr(tools, "infisical_setup", Boom, raising=False)
    assert gw.fetch_key() is None
    assert "no key" in capsys.readouterr().err
    monkeypatch.setenv(gw.KEY_NAME, "short")
    assert gw.fetch_key() is None


# ------------------------------------------------------------------ the gate, near-duplicates, outputs

def test_a_banned_glyph_is_caught_by_check_post_text(net, tmp_path):
    net.chat = lambda p, n: ok_reply(["ข่าวคืนนี้ — ระวังสเปรดนะครับ"]) if n == 1 else ok_reply(POOL[n % len(POOL)])
    gw.main(args(tmp_path, rooms="VIP"))
    r = week(tmp_path)[0]
    assert r["status"] == "rejected" and r["gate"]["ran"] and r["gate"]["exit"] == 1
    assert any("—" in line for line in r["gate"]["detail"])
    assert week(tmp_path)[1]["gate"] == {"ran": True, "exit": 0, "warnings": [], "detail": []}


def test_a_policy_flag_rejects_the_post(net, tmp_path):
    net.chat = lambda p, n: ok_reply(["ดูที่ https://mooniex.com ครับ"]) if n == 1 else ok_reply(POOL[n % len(POOL)])
    gw.main(args(tmp_path, rooms="VIP"))
    r = week(tmp_path)[0]
    assert r["status"] == "rejected" and r["flags"] == ["url"] and r["bubbles"]


def test_identical_text_in_both_rooms_is_flagged_as_a_near_duplicate(net, tmp_path):
    net.chat = lambda p, n: ok_reply(POOL[0])
    gw.main(args(tmp_path))
    rows = week(tmp_path)
    assert rows[0]["status"] == "ok" and rows[1]["status"] == "rejected"
    assert rows[1]["flags"][0].startswith("near_duplicate:" + rows[0]["slot_id"])
    assert gw.similarity(["abc"], ["abc"]) == 1.0 and gw.similarity(["abc"], ["xyz"]) == 0.0


def test_the_other_rooms_post_is_shown_to_the_second_room(net, tmp_path):
    gw.main(args(tmp_path))
    first_bubble = POOL[0][0]
    user_vip, user_tt = (net.chat_calls[i]["payload"]["messages"][1]["content"] for i in (0, 1))
    assert first_bubble not in user_vip and first_bubble in user_tt and "different topic and wording" in user_tt


def test_full_dry_run_writes_the_three_files_and_the_summary(net, tmp_path, capsys):
    q = make_queue(tmp_path / "real.db", [("MoonieX VIP", "โพสต์จริงของ VIP วันนั้น", "2026-12-16T02:30:00Z", "posted"),
                                          ("Keep memo", "ไม่ใช่ห้อง", "2026-12-16T02:30:00Z", "posted")])
    assert gw.main(args(tmp_path, queue=q)) == 0
    out = tmp_path / "out"
    assert sorted(f.name for f in out.iterdir()) == ["compare.md", "summary.json", "week.jsonl"]
    rows = week(tmp_path)
    assert len(rows) == 6 and {r["status"] for r in rows} == {"ok"} and all(r["bubbles"] for r in rows)
    pre = next(r for r in rows if r["kind"] == "prenews")
    assert pre["needs_image"] is True and "red-folder crop" in pre["image_note"] and pre["events"]["E1"].startswith("E1 | ")
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["posted"] == 0 and s["dry_run"] is True and s["spent_usd"] == pytest.approx(0.006) and s["calls"] == 6
    assert s["input_modalities"] == ["text", "image"] and s["rates"]["first_try_malformed_rate"] == 0.0
    md = (out / "compare.md").read_text(encoding="utf-8")
    assert "| Generated (this run) | Real (LineAutomation queue.db) |" in md
    assert "โพสต์จริงของ VIP วันนั้น" in md and "#1 posted 09:30" in md  # the VIP daily slot sits beside the real VIP post
    assert "no real queued or posted post for this room within 3 h of this slot" in md and "ไม่ใช่ห้อง" not in md
    assert "a real post exists for 1 of 6 slots" in md  # one real row is matched to one slot, not to all three VIP slots
    assert md.count("โพสต์จริงของ VIP วันนั้น") == 1
    assert "malformed rate: first reply 0/6" in capsys.readouterr().out


def test_plan_only_calls_no_model_needs_no_key_and_writes_nothing(net, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(gw.KEY_NAME)
    assert gw.main(args(tmp_path, extra=["--plan-only"])) == 0
    assert net.chat_calls == [] and not (tmp_path / "out").exists()
    assert "worst case if every slot needs both attempts" in capsys.readouterr().out


def test_missing_key_exits_4_before_any_call(net, tmp_path, monkeypatch):
    monkeypatch.setenv(gw.KEY_NAME, "")
    monkeypatch.setattr(gw, "fetch_key", gw.fetch_key)  # real one; the Infisical lookup must fail in a test box
    import sys
    import tools

    class Boom:
        self_host = staticmethod(lambda: "contabo")

        class Org:
            def __init__(self, *a):
                raise RuntimeError("x")
    monkeypatch.setitem(sys.modules, "tools.infisical_setup", Boom)
    monkeypatch.setattr(tools, "infisical_setup", Boom, raising=False)
    assert gw.main(args(tmp_path)) == gw.EXIT_KEY and net.chat_calls == []


# ------------------------------------------------------------------ the command line

@pytest.mark.parametrize("bad", [
    ["--max-usd", "1", "--max-usd", "2"],  # twice
    ["--max", "1"],  # an abbreviation of the cap flag must not parse
    ["--max-u", "1"],
])
def test_cap_flag_cannot_be_abbreviated_or_repeated(net, tmp_path, bad):
    a = args(tmp_path)
    i = a.index("--max-usd")
    del a[i:i + 2]
    with pytest.raises(SystemExit) as e:
        gw.main(a + bad)
    assert e.value.code == 2 and net.chat_calls == []


@pytest.mark.parametrize("cap", ["0", "-1", "1e3", "abc", "1.00001", ""])
def test_cap_must_be_a_plain_positive_number(net, tmp_path, cap):
    with pytest.raises(SystemExit):
        gw.main(args(tmp_path, cap=cap))


def test_dry_run_is_required(net, tmp_path):
    a = [x for x in args(tmp_path) if x != "--dry-run"]
    with pytest.raises(SystemExit):
        gw.main(a)
    assert net.chat_calls == [] and net.meta_calls == []


@pytest.mark.parametrize("kw", [{"rooms": "TTTM"}, {"rooms": "VIP,VIP"}, {"rooms": ""}, {"start": "2026-12-22", "end": "2026-12-21"},
                                {"start": "2026-12-01", "end": "2026-12-31"}])
def test_bad_rooms_and_dates_are_refused(net, tmp_path, kw):
    with pytest.raises(SystemExit):
        gw.main(args(tmp_path, **kw))
    assert net.meta_calls == []


def test_room_names_are_case_insensitive(net, tmp_path):
    assert gw.main(args(tmp_path, rooms="vip, tradetech")) == 0
    assert {r["room"] for r in week(tmp_path)} == {"VIP", "TradeTech"}


def test_an_existing_week_file_is_never_overwritten(net, tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "week.jsonl").write_text("keep me\n", encoding="utf-8")
    assert gw.main(args(tmp_path)) == gw.EXIT_BAD
    assert (tmp_path / "out" / "week.jsonl").read_text(encoding="utf-8") == "keep me\n" and net.chat_calls == []


def test_the_tool_is_declared_in_spend_tools():
    lines = [x.strip() for x in (REPO / "config" / "spend-tools.txt").read_text(encoding="utf-8").splitlines()]
    assert "scripts/line_autopost/gen_week.py --max-usd" in lines


def test_the_script_never_imports_a_posting_or_queue_writer():
    src = (REPO / "scripts" / "line_autopost" / "gen_week.py").read_text(encoding="utf-8")
    for needle in ("winbox", "INSERT INTO", "UPDATE posts", "DELETE FROM", "post_envelope", "scp "):
        assert needle not in src, needle
