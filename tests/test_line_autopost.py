"""Tests for scripts/line_autopost/gen_week.py (task-18e49e05): the dry-run weekly LINE post generator.

HARD: no network and no spend. Every HTTP call goes through gen_week.http_json, which each test replaces with
FakeNet; urlopen and sockets refuse. The character gate is the repo's real scripts/check-post-text.sh.
"""
from __future__ import annotations

import json
import re
import socket
import sqlite3
import subprocess
import urllib.request
from datetime import date, datetime
from pathlib import Path

import pytest

from scripts.line_autopost import gen_week as gw
from scripts.line_autopost import pull_examples as pe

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
GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GKEY = "-".join(["AIza", "Sy", "TESTGEMINIKEY0123456789"])  # built at runtime, like KEY
# CEO 2026-12-16 (Q-20261216-0128-d227): the fallback of --backend gemini is DeepSeek on OpenRouter, so it
# resolves against ENDPOINTS above (wafer/us, the same endpoint the openrouter backend pins) and not against
# any Gemini endpoint. Its prices are 0.00000005 in / 0.00000048 out, its budget MAX_TOKENS, its switch on.
FALLBACK_MODEL = "deepseek/deepseek-v4.1-flash"
FALLBACK_PRICE_IN, FALLBACK_PRICE_OUT = 0.00000005, 0.00000048
POOL = [  # distinct on purpose: two posts at >= 85% similarity are rejected
    ["วันนี้มีข่าวเมกา 2 ทุ่มครึ่งนะครับ", "คืนนี้อาจจะไม่รถไฟเหาะเท่าเมื่อวาน"],
    ["อีกครึ่งชั่วโมงอังกฤษประกาศเงินเฟ้อนะครับ", "คนเทรด GBPUSD ระวังสเปรดถ่างหน่อย"],
    ["ทองลากแรงแบบนี้อย่าเพิ่งรีบสวนนะครับ", "รอให้กราฟเลือกทางก่อนค่อยตามก็ได้"],
    ["เพิ่งเริ่มเทรดทองถามเรื่อง SL กันเยอะครับ", "แต่ให้คำนวณ Lot จากระยะที่พอร์ตรับไหวก่อน"],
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
        self.google_calls: list[dict] = []
        self.meta_calls: list[tuple] = []
        self.calendar = CAL
        self.calendar_next: list = []  # ff_calendar_nextweek.json
        self.endpoints = ENDPOINTS
        self.chat = lambda payload, n: ok_reply(POOL[(n - 1) % len(POOL)])
        # the live state on 2026-12-16: Google's prepay is empty, so every direct call answers 402
        self.google = lambda payload, n: gw.ApiError(402, "prepay credits are 0")

    def __call__(self, url, payload=None, key=None, timeout=120):
        if url in (gw.CALENDAR_URL, gw.CALENDAR_NEXT_URL):
            self.meta_calls.append((url, key))
            r = self.calendar if url == gw.CALENDAR_URL else self.calendar_next
            if isinstance(r, Exception):
                raise r
            return r
        if url.endswith("/endpoints"):
            self.meta_calls.append((url, key))
            return self.endpoints
        if url == gw.GEMINI_CHAT:
            self.google_calls.append({"payload": payload, "key": key})
            r = self.google(payload, len(self.google_calls))
            if isinstance(r, Exception):
                raise r
            return r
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
    monkeypatch.setattr(gw, "_secrets", [])


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(gw, "today_th", lambda: date(2026, 12, 15))  # a Tuesday: 16-18 Dec are this week, 21 Dec next
    monkeypatch.setattr(pe, "today_th", lambda: date(2026, 12, 15))


@pytest.fixture
def gem(net, monkeypatch):
    """--backend gemini: the card injects GEMINI_API_KEY, OPENROUTER_API_KEY is the fallback's key."""
    monkeypatch.setenv(gw.GEMINI_KEY_NAME, GKEY)
    return net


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


def args(tmp_path, *, start="2026-12-16", end="2026-12-16", rooms="VIP,TradeTech", cap="1", extra=(), out="out", queue=None,
         examples=None, backend="openrouter"):
    # backend=openrouter is the default here on purpose: every test below this line was written against the
    # OpenRouter route and must keep passing untouched (the gemini route has its own section at the end).
    q = queue or (tmp_path / "queue.db" if (tmp_path / "queue.db").exists() else make_queue(tmp_path / "queue.db"))
    ex = examples or tmp_path / "no-examples"  # never the real folder: it holds approved post text
    return ["--start", start, "--end", end, "--rooms", rooms, "--backend", backend,
            "--model", "gemini-3.8-flash" if backend == "gemini" else "deepseek/deepseek-v4.1-flash",
            "--max-usd", cap, "--out", str(tmp_path / out), "--dry-run", "--queue-db", str(q),
            "--examples-dir", str(ex), *extra]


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


# ------------------------------------------------------------------ COO review 2026-12-16 (task-14ef9234)
# Every text below is invented. The real approved posts are never read by a test and never committed.

P = "ระวังสเปรดถ่างช่วงข่าวออกกันนะ"  # a made-up phrase of well over 16 Thai characters
NEAR = ["วันนี้ข่าวเมกาออก 2 ทุ่มครึ่งนะครับ", "คืนนี้น่าจะเงียบกว่าเมื่อวานนี้"]  # a near copy of POOL[0] (0.78): over 0.6, under the 0.85 duplicate line


def scripted(*replies):
    seq = list(replies)
    return lambda p, n: seq[n - 1] if n <= len(seq) else ok_reply(POOL[n % len(POOL)])


def write_files(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return root


def summary(tmp_path, out="out"):
    return json.loads((tmp_path / out / "summary.json").read_text(encoding="utf-8"))


# ---- item 2: a bare "แต่ " opener is refused, and the prompt no longer teaches it

def test_a_bubble_that_opens_with_a_bare_pivot_is_flagged():
    assert gw.policy_flags(["วันนี้เงียบนะครับ", "แต่ ช่วงข่าวออกระวังหน่อย"]) == ["pivot_space"]
    assert gw.policy_flags(["แต่   ช่วงข่าวออก"]) == ["pivot_space"]
    assert gw.policy_flags(["แต่ช่วงข่าวออกระวังหน่อย"]) == []  # joined to the next word
    assert gw.policy_flags(["ข่าวออกแล้ว แต่ ยังไม่ต้องรีบ"]) == []  # only an opener is refused, a mid-line pause is not


def test_sanitize_voice_repairs_the_examples_and_the_sentences_that_teach_the_artifacts():
    raw = ("3. **Spacing Signature (`แต่ ` + Spacebar, Zero Punctuation):**\n"
           "**Signature habit:** pivot bubbles start with **`แต่ ` followed by one space**.\n"
           "Write `อย่าพึ่ง` (spoken spelling, not stiff *อย่าเพิ่ง*), `ทับมือ`.\n"
           "(`มีแต่น้อยครับ` / `แต่ ปู่ เขามี...`)\n"
           "```\nแต่ ช่วงข่าวออกระวัง\n  แต่ ถ้าจะเข้า รอก่อน\nทองอย่าพึ่งรีบสวน ทับมือรอ\n```\n"
           "4. any `แต่` pivot bubble starts with `แต่ ` (followed by a space).\n")
    clean = gw.sanitize_voice(raw)
    assert not re.search(r"แต่ +[ก-๙A-Za-z0-9(]", clean) and not re.search("อย่าพึ่ง|ทับมือ", clean), clean
    assert "แต่ช่วงข่าวออกระวัง" in clean and "  แต่ถ้าจะเข้า รอก่อน" in clean and "`แต่ปู่ เขามี...`" in clean
    assert "ทองอย่าเพิ่งรีบสวน พักมือรอ" in clean and "`อย่าเพิ่ง`" in clean and "มีแต่น้อยครับ" in clean  # nothing else touched
    assert "no space" in clean and "never `แต่` and a space" in clean


def test_the_real_gob_g_skill_teaches_none_of_the_artifacts_once_sanitized():
    skill = (REPO / ".claude" / "skills" / "CMO_Standard_GobAndG_LineVoice" / "SKILL.md").read_text(encoding="utf-8")
    clean = gw.sanitize_voice(gw.drop_sections(skill, ("## When to invoke", "### 3.", "## Field notes")))
    assert not re.search(r"แต่ +[ก-๙A-Za-z0-9(]", clean), re.findall(r".*แต่ +[ก-๙A-Za-z0-9(].*", clean)[:3]
    assert not re.search("อย่าพึ่ง|ทับมือ", clean)
    assert "ครับ" in clean and "สเปรดถ่าง" in clean  # the rest of the voice is still there


def test_the_prompt_carries_the_spelling_rules_and_one_angle_per_room(net, tmp_path):
    assert gw.main(args(tmp_path)) == 0
    system = net.chat_calls[0]["payload"]["messages"][0]["content"]
    assert "never อย่าพึ่ง" in system and "never ทับมือ" in system and "Never open a bubble with แต่ followed by a space" in system
    vip, tt = (net.chat_calls[i]["payload"]["messages"][1]["content"] for i in (0, 1))
    assert gw.ROOM_ANGLE["VIP"] in vip and gw.ROOM_ANGLE["TradeTech"] not in vip
    assert gw.ROOM_ANGLE["TradeTech"] in tt and gw.ROOM_ANGLE["VIP"] not in tt
    assert "no bubble opens with แต่ and a space" in vip


def test_a_pivot_opener_is_written_again_once_and_the_fixed_post_is_kept(net, tmp_path):
    bad = ["ข่าวคืนนี้ระวังสเปรดนะครับ", "แต่ ช่วงข่าวออกรอก่อนก็ได้"]
    net.chat = scripted(ok_reply(bad), ok_reply(POOL[0]))
    assert gw.main(args(tmp_path, rooms="VIP")) == 0
    first = week(tmp_path)[0]
    assert (first["status"], first["bubbles"], first["flags"]) == ("ok", POOL[0], [])
    assert first["rewrite"]["reasons"] == ["pivot_space"] and first["rewrite"]["first_bubbles"] == bad
    ask = net.chat_calls[1]["payload"]["messages"]
    assert ask[-1]["role"] == "user" and "Write this post again, once" in ask[-1]["content"] and "แต่ and a space" in ask[-1]["content"]
    assert ask[-2]["role"] == "assistant" and "ข่าวคืนนี้" in ask[-2]["content"]
    assert first["cost_usd"] == pytest.approx(0.002) and summary(tmp_path)["rewrite"]["by_reason"] == {"pivot_space": 1}


def test_a_pivot_opener_that_survives_the_rewrite_is_rejected(net, tmp_path):
    bad = ["ข่าวคืนนี้ระวังสเปรดนะครับ", "แต่ ช่วงข่าวออกรอก่อนก็ได้"]
    net.chat = scripted(ok_reply(bad), ok_reply(bad))
    gw.main(args(tmp_path, rooms="VIP"))
    r = week(tmp_path)[0]
    assert r["status"] == "rejected" and r["flags"] == ["pivot_space"] and len(net.chat_calls) >= 2
    assert summary(tmp_path)["rewrite"]["left_after"]["pivot_space"] == 1


# ---- item 4: the two misspellings

@pytest.mark.parametrize("text,bad", [
    ("ทองลากแรงแบบนี้อย่าพึ่งรีบสวนนะครับ", True), ("ช่วงนี้ตลาดเงียบ ทับมือรอจังหวะก่อนนะครับ", True),
    ("ทองลากแรงแบบนี้อย่าเพิ่งรีบสวนนะครับ", False), ("ช่วงนี้ตลาดเงียบ พักมือรอจังหวะก่อนนะครับ", False),
    ("อย่าพึ่งพาคำแนะนำคนอื่นอย่างเดียว", False), ("วางมือทับมือแล้วนั่งรอ", False),
])
def test_the_misspelling_rule_lives_in_gen_week_only(text, bad):
    # CEO Q-20261215-2034-a3fc: correct spelling for the LINE autopost only; the shared gate keeps both spellings.
    flagged = any(f.startswith("misspelling:") for f in gw.policy_flags([text]))
    gate = gw.run_gate([text], CHECKER)
    assert flagged is bad and gate["ran"] and gate["exit"] == 0, (text, gate)


def test_a_misspelling_is_written_again_with_the_fix_named(net, tmp_path):
    net.chat = scripted(ok_reply(["ทองลากแรงนะครับ", "อย่าพึ่งรีบสวนช่วงนี้"]), ok_reply(POOL[0]))
    gw.main(args(tmp_path, rooms="VIP"))
    r = week(tmp_path)[0]
    assert r["status"] == "ok" and r["rewrite"]["reasons"] == ["misspelling"]
    assert "อย่าพึ่ง must be อย่าเพิ่ง" in net.chat_calls[1]["payload"]["messages"][-1]["content"]


def test_two_reasons_still_cost_one_rewrite_and_name_both(net, tmp_path):
    net.chat = scripted(ok_reply(["ทองลากแรงนะครับ", "แต่ อย่าพึ่งรีบสวนช่วงนี้"]), ok_reply(POOL[0]))
    gw.main(args(tmp_path, rooms="VIP"))
    r = week(tmp_path)[0]
    assert r["rewrite"]["reasons"] == ["pivot_space", "misspelling"]
    note = net.chat_calls[1]["payload"]["messages"][-1]["content"]
    assert "แต่ and a space" in note and "อย่าพึ่ง must be" in note
    assert len([c for c in net.chat_calls[:2]]) == 2 and r["attempts"] == 1


# ---- item 3: a phrase of 4+ Thai words used twice already

def test_repeated_phrases_need_16_thai_characters_and_a_third_use():
    assert len("ระวังสเปรดถ่าง") == 14 < gw.PHRASE_MIN_CHARS <= len(P)
    hist = [["เช้านี้เงียบ", "ใครถือไม้ " + P], ["บ่ายนี้ข่าวออก", P + " ด้วยนะครับ"]]
    assert gw.repeated_phrases(hist, ["คืนนี้อีกที", "อย่าลืม " + P]) == [P]
    assert gw.repeated_phrases(hist[:1], ["อย่าลืม " + P]) == []  # one earlier use: this would be the second, allowed
    assert gw.repeated_phrases(hist, ["ระวังสเปรดถ่าง"]) == []  # 14 characters is under 4 words
    assert gw.repeated_phrases(hist, ["อย่าลืม ระวังสเปรดถ่าง ช่วงข่าวออก กันนะ"]) == [P]  # a breath pause changes nothing
    fixed = [["อีก 30 นาที"]] * 3
    assert gw.repeated_phrases(fixed, ["อีก 30 นาที"]) == []  # digits end a run: a fixed opener never counts


def test_a_phrase_used_twice_is_written_again_with_a_do_not_reuse_list(net, tmp_path):
    net.chat = scripted(ok_reply(["เช้านี้ตลาดเงียบนะครับ", "ช่วงบ่ายค่อยดูอีกที " + P]),
                        ok_reply(["บ่ายนี้ข่าวอังกฤษออกนะครับ", "ใครถือคู่ปอนด์ " + P]),
                        ok_reply(["คืนนี้ข่าวเมกานะครับ", "ทองคำก็ขยับได้ " + P]),
                        ok_reply(["คืนนี้ข่าวเมกานะครับ", "ทองคำขยับแรงได้เหมือนกัน"]))
    assert gw.main(args(tmp_path, rooms="VIP")) == 0
    rows = week(tmp_path)
    assert [r["rewrite"]["reasons"] for r in rows[:3]] == [[], [], ["repeat_phrase"]]
    ask = net.chat_calls[3]["payload"]["messages"][-1]["content"]
    assert "Do not reuse these phrases" in ask and P in ask and rows[2]["bubbles"][1] == "ทองคำขยับแรงได้เหมือนกัน"
    s = summary(tmp_path)["rewrite"]
    assert s["by_reason"] == {"repeat_phrase": 1} and s["slots_rewritten"] == 1 and s["left_after"]["repeat_phrase"] == 0
    assert s["limits"]["phrase_min_chars"] == 16 and s["limits"]["phrase_max_uses"] == 2


def test_last_weeks_approved_posts_count_toward_the_repeat_limit(net, tmp_path):
    ex = write_files(tmp_path / "examples", {
        "2026-12-10/assets/vip_1_morning.txt": "เช้านี้เงียบนะครับ\nใครถือไม้ " + P + "\n",
        "2026-12-11/assets/tt_1_midday.txt": "บ่ายนี้ข่าวออกนะครับ\n" + P + " ด้วยนะครับ\n",
        "2026-12-01/assets/vip_1_morning.txt": "นานเกินไปแล้ว " + P + "\n",  # older than 7 days: not history
    })
    net.chat = scripted(ok_reply(["เช้านี้ตลาดเงียบนะครับ", "ช่วงบ่ายค่อยดูอีกที " + P]), ok_reply(POOL[1]))
    gw.main(args(tmp_path, rooms="VIP", examples=ex))
    assert summary(tmp_path)["history_posts"] == 2
    assert week(tmp_path)[0]["rewrite"]["reasons"] == ["repeat_phrase"] and P in net.chat_calls[1]["payload"]["messages"][-1]["content"]


# ---- item 5: the two rooms must read differently for one slot

def test_the_two_rooms_near_copies_are_written_again_once(net, tmp_path):
    assert 0.6 < gw.similarity(POOL[0], NEAR) < gw.DUP_THRESHOLD
    net.chat = scripted(ok_reply(POOL[0]), ok_reply(NEAR), ok_reply(POOL[3]))
    gw.main(args(tmp_path))
    vip, tt = week(tmp_path)[:2]
    assert tt["rewrite"]["reasons"] == ["too_similar"] and tt["rewrite"]["done"] and tt["bubbles"] == POOL[3]
    assert tt["similarity_to_other"] < gw.SIMILAR_RETRY and tt["status"] == "ok" and vip["rewrite"]["reasons"] == []
    assert "Too close to the other room's post" in net.chat_calls[2]["payload"]["messages"][-1]["content"]
    r = summary(tmp_path)["rewrite"]
    assert r["by_reason"] == {"too_similar": 1} and r["left_after"]["too_similar"] == 0


def test_a_pair_under_the_limit_is_not_written_again(net, tmp_path):
    gw.main(args(tmp_path))
    assert all(r["rewrite"]["reasons"] == [] for r in week(tmp_path)) and summary(tmp_path)["rewrite"]["slots_flagged"] == 0


def test_a_rewrite_that_breaks_a_hard_rule_loses_to_the_first_post(net, tmp_path):
    net.chat = scripted(ok_reply(POOL[0]), ok_reply(NEAR), ok_reply(["ข่าวคืนนี้ — ระวังสเปรดนะครับ"]))
    gw.main(args(tmp_path))
    tt = week(tmp_path)[1]
    assert tt["bubbles"] == NEAR and tt["status"] == "ok" and tt["rewrite"]["result"].startswith("kept_first: the rewrite broke")
    assert summary(tmp_path)["rewrite"]["left_after"]["too_similar"] == 1  # still counted, never hidden


def test_a_rewrite_that_does_not_fit_the_cap_keeps_the_first_post_and_stops_the_run(net, tmp_path, monkeypatch):
    monkeypatch.setattr(gw.Run, "reserve", lambda self, m: 0.004)
    net.chat = scripted(ok_reply(["ข่าวคืนนี้ระวังสเปรดนะครับ", "แต่ ช่วงข่าวออกรอก่อนก็ได้"]))
    assert gw.main(args(tmp_path, rooms="VIP", cap="0.0045")) == gw.EXIT_CAP
    r = week(tmp_path)[0]
    assert r["rewrite"]["result"] == "kept_first: CapReached" and r["bubbles"] and len(net.chat_calls) == 1
    assert summary(tmp_path)["spent_usd"] <= 0.0045


def test_the_worst_case_line_counts_the_rewrite(net, tmp_path, capsys):
    gw.main(args(tmp_path, extra=["--plan-only"]))
    assert "worst case if every slot needs both attempts and a rewrite" in capsys.readouterr().out


# ---- item 1: voice examples from the pulled folder

EX_FILES = {
    "2026-12-14/assets/vip_1_morning.txt": "เช้านี้ตลาดเงียบๆ นะครับ\nแต่ ช่วงบ่ายค่อยดูอีกที อย่าพึ่งรีบ\n",  # artifacts to repair
    "2026-12-14/assets/vip_xm.txt": "โปรสมมติ https://example.com\n",  # ad-hoc promo: not a slot asset
    "2026-12-14/assets/tt_1_midday.txt": "ตั้ง SL ให้พอดีก่อนนะครับ\n",
    "2026-12-10/assets/tt_2_prenews.txt": "อีก 30 นาทีข่าวนะครับ\nพักมือรอก่อนก็ได้\n",
    "2026-12-15/notes.txt": "ไม่ใช่ assets\n",
    "junk/assets/vip_1_x.txt": "ไม่ใช่โฟลเดอร์วันที่\n",
}


def test_the_example_folder_reader_takes_the_slot_assets_newest_first(tmp_path):
    root = write_files(tmp_path / "ex", EX_FILES)
    (root / "2026-12-12" / "assets").mkdir(parents=True)
    (root / "2026-12-12" / "assets" / "vip_2_afternoon.txt").write_bytes("\ufeffบ่ายวันศุกร์นะครับ\n\n".encode("utf-8"))  # BOM, blank line
    posts = gw.load_example_dir(root)
    assert [(p["room"], str(p["date"]), p["slot"]) for p in posts] == [
        ("TradeTech", "2026-12-14", 1), ("VIP", "2026-12-14", 1), ("VIP", "2026-12-12", 2), ("TradeTech", "2026-12-10", 2)]
    assert posts[2]["lines"] == ["บ่ายวันศุกร์นะครับ"]
    assert gw.load_example_dir(tmp_path / "missing") == []


def test_dir_examples_are_repaired_before_they_reach_the_prompt(tmp_path):
    posts = gw.load_example_dir(write_files(tmp_path / "ex", EX_FILES))
    vip = next(p for p in posts if p["room"] == "VIP")
    assert gw.usable_example("\n".join(vip["lines"])) is None  # as approved it carries both artifacts
    ex = gw.pick_dir_examples(posts, ["VIP", "TradeTech"], 4)
    assert ex["VIP"] == ["เช้านี้ตลาดเงียบๆ นะครับ\nแต่ช่วงบ่ายค่อยดูอีกที อย่าเพิ่งรีบ"]
    assert ex["TradeTech"] == ["ตั้ง SL ให้พอดีก่อนนะครับ", "อีก 30 นาทีข่าวนะครับ\nพักมือรอก่อนก็ได้"]
    assert gw.pick_dir_examples(posts, ["TradeTech"], 1)["TradeTech"] == ["ตั้ง SL ให้พอดีก่อนนะครับ"]  # up to N per room


def test_examples_reach_the_model_and_the_summary(net, tmp_path):
    ex = write_files(tmp_path / "ex", EX_FILES)
    gw.main(args(tmp_path, examples=ex))
    system = net.chat_calls[0]["payload"]["messages"][0]["content"]
    assert "PAST POSTED MESSAGES" in system and "แต่ช่วงบ่ายค่อยดูอีกที อย่าเพิ่งรีบ" in system and "อย่าพึ่งรีบ" not in system
    assert "https://example.com" not in system
    s = summary(tmp_path)
    assert s["examples_used"] == {"VIP": 1, "TradeTech": 2} and s["examples_source"] == {"VIP": "examples-dir", "TradeTech": "examples-dir"}
    assert s["history_posts"] == 3 and s["examples_dir"] == str(ex)


def test_queue_db_only_fills_a_room_the_folder_gave_nothing_for(net, tmp_path, capsys):
    q = make_queue(tmp_path / "queue.db", [("MoonieX TradeTech", "ตั้ง SL ให้พอดีนะครับ", "2026-12-10T02:00:00Z", "posted")])
    ex = write_files(tmp_path / "ex", {"2026-12-14/assets/vip_1_morning.txt": "เช้านี้ตลาดเงียบๆ นะครับ\n"})
    gw.main(args(tmp_path, examples=ex, queue=q))
    assert summary(tmp_path)["examples_source"] == {"VIP": "examples-dir", "TradeTech": "queue.db"}
    gw.main(args(tmp_path, out="o2", examples=tmp_path / "none", queue=make_queue(tmp_path / "empty.db")))
    assert summary(tmp_path, "o2")["examples_source"] == {"VIP": "none", "TradeTech": "none"}
    assert "WARNING: no voice examples for VIP: run scripts/line_autopost/pull_examples.py first" in capsys.readouterr().out


# ---- item 6: the calendar feeds

def feed(day_et: str, title="CPI m/m", cur="USD"):
    return {"title": title, "country": cur, "date": f"{day_et}T08:30:00-05:00", "impact": "High"}


def sunday(monkeypatch, d=date(2026, 12, 20)):
    monkeypatch.setattr(gw, "today_th", lambda: d)


def feeds_read(net):
    return [u.rsplit("/", 1)[1] for u, _ in net.meta_calls if "ff_calendar" in u]


def test_feed_weeks_follow_the_monday_to_sunday_week_of_today():
    d = date.fromisoformat
    assert gw.feed_weeks([d("2026-12-16"), d("2026-12-18")], d("2026-12-15")) == [0]
    assert gw.feed_weeks([d("2026-12-21"), d("2026-12-27")], d("2026-12-20")) == [1]  # a Sunday run: the week after it is next week
    assert gw.feed_weeks([d("2026-12-16"), d("2026-12-21")], d("2026-12-15")) == [0, 1]
    ev, _ = gw.parse_calendar([feed("2026-12-16")])
    assert gw.missing_days([d("2026-12-16"), d("2026-12-19"), d("2026-12-20"), d("2026-12-21")], ev) == [d("2026-12-21")]  # weekend needs no feed


def test_a_run_that_starts_next_week_reads_the_nextweek_feed_only(net, tmp_path, monkeypatch):
    sunday(monkeypatch)
    net.calendar = RuntimeError("the this-week feed must not be read")
    net.calendar_next = [feed("2026-12-21", "Retail Sales m/m"), feed("2026-12-22")]
    assert gw.main(args(tmp_path, start="2026-12-21", end="2026-12-22")) == 0
    assert feeds_read(net) == ["ff_calendar_nextweek.json"]
    assert summary(tmp_path)["calendar_feeds"] == ["ff_calendar_nextweek.json"]
    assert any(r["events"] for r in week(tmp_path))  # the Monday and Tuesday slots saw real events


def test_a_request_across_two_weeks_reads_both_feeds_and_gets_monday(net, tmp_path):
    net.calendar_next = [feed("2026-12-21")]
    assert gw.main(args(tmp_path, start="2026-12-16", end="2026-12-21", rooms="VIP")) == 0
    assert feeds_read(net) == ["ff_calendar_thisweek.json", "ff_calendar_nextweek.json"]
    monday = [r for r in week(tmp_path) if r["date"] == "2026-12-21"]
    assert monday and any(r["events"] for r in monday)  # the day that came out empty in the dry run
    assert not [n for n in summary(tmp_path)["notes"] if "no data" in n]  # the weekend gave no false alarm either


def test_a_weekday_with_no_feed_stops_the_run_before_any_call(net, tmp_path, capsys):
    net.calendar_next = []  # the 2026-12-16 dry run: the feed ended on Friday and Mon 21 Dec came out empty
    assert gw.main(args(tmp_path, start="2026-12-16", end="2026-12-21")) == gw.EXIT_BAD
    err = capsys.readouterr().err
    assert "no data for 2026-12-21" in err and "2026-12-19" not in err and "2026-12-20" not in err  # weekend days need none
    assert "ff_calendar_thisweek.json" in err and "ff_calendar_nextweek.json" in err and "Nothing was generated" in err
    assert net.chat_calls == [] and not (tmp_path / "out").exists()
    assert gw.main(args(tmp_path, start="2026-12-16", end="2026-12-21", extra=["--plan-only"])) == gw.EXIT_BAD


def test_the_other_feed_is_tried_when_the_week_rolled_over_on_the_sites_own_clock(net, tmp_path, monkeypatch):
    sunday(monkeypatch)
    net.calendar_next = [feed("2026-12-28")]  # already the week after: the site rolled before this Sunday run
    net.calendar = [feed("2026-12-21"), feed("2026-12-22")]
    assert gw.main(args(tmp_path, start="2026-12-21", end="2026-12-22")) == 0
    assert feeds_read(net) == ["ff_calendar_nextweek.json", "ff_calendar_thisweek.json"]


def test_a_feed_that_cannot_be_read_stops_the_run_and_names_it(net, tmp_path, capsys):
    net.calendar = gw.ApiError(429, "slow down")
    assert gw.main(args(tmp_path)) == gw.EXIT_BAD
    assert "ff_calendar_thisweek.json" in capsys.readouterr().err and net.chat_calls == []


def test_a_weekend_only_request_needs_no_calendar_data(net, tmp_path):
    net.calendar = []
    assert gw.main(args(tmp_path, start="2026-12-19", end="2026-12-20")) == 0
    assert {r["kind"] for r in week(tmp_path)} == {"weekend"}


def test_a_calendar_file_is_held_to_the_same_coverage_rule(net, tmp_path, capsys):
    f = tmp_path / "cal.json"
    f.write_text(json.dumps(CAL), encoding="utf-8")
    assert gw.main(args(tmp_path, end="2026-12-18", extra=["--calendar-file", str(f)])) == 0
    assert feeds_read(net) == [] and summary(tmp_path)["calendar_feeds"] == [str(f)]
    assert gw.main(args(tmp_path, out="o2", end="2026-12-21", extra=["--calendar-file", str(f)])) == gw.EXIT_BAD
    assert "no data for 2026-12-21" in capsys.readouterr().err


# ---- item 1: pull_examples (read-only on the box, nothing in the repo)

class FakeBox:
    """Stands in for ssh and scp. Real git answers the repo question; the box is a list of day folders."""

    def __init__(self, days, fail_ssh=False):
        self.days, self.fail_ssh, self.calls = days, fail_ssh, []

    def __call__(self, cmd, timeout=120):
        self.calls.append(cmd)
        if cmd[0] == "git":
            return subprocess.run(cmd, capture_output=True, text=True)
        if cmd[0] == "ssh":
            return subprocess.CompletedProcess(cmd, 255 if self.fail_ssh else 0, "\n".join(self.days) + "\n", "")
        day = re.search(r"/(\d{4}-\d{2}-\d{2})/assets/", cmd[-2]).group(1)
        if day not in self.days:
            return subprocess.CompletedProcess(cmd, 1, "", "no match")
        Path(cmd[-1], "vip_1_morning.txt").write_text(f"ข้อความสมมติของวัน {day}\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def test_pull_examples_copies_the_last_28_days_and_only_reads_the_box(tmp_path, monkeypatch, capsys):
    box = FakeBox(["2026-11-10", "2026-11-17", "2026-12-14", "2026-12-15", "junk", "2026-13-45"])
    monkeypatch.setattr(pe, "run", box)
    dest = tmp_path / "pulled"
    assert pe.main(["--dest", str(dest)]) == 0
    assert sorted(p.name for p in dest.iterdir()) == ["2026-11-17", "2026-12-14", "2026-12-15"]  # 28 days back, none older
    assert (dest / "2026-12-15" / "assets" / "vip_1_morning.txt").is_file()
    ssh = [c for c in box.calls if c[0] == "ssh"]
    assert len(ssh) == 1 and "Get-ChildItem -Directory -Name" in ssh[0][-1]
    assert not any(w in ssh[0][-1] for w in ("Remove-", "Set-", "Out-File", "Move-", "Copy-", "New-", "del ", "rm ", ">"))
    scp = [c for c in box.calls if c[0] == "scp"]
    assert len(scp) == 3 and all(c[-2].startswith("winbox:C:/Users/") and c[-2].endswith("/assets/*.txt") for c in scp)
    assert all(str(dest) in c[-1] for c in scp)  # every copy goes from the box to the local folder, never the other way
    out = capsys.readouterr().out
    assert "3 day folders" in out and "ข้อความสมมติ" not in out  # counts only, never the text


def test_pull_examples_refuses_a_folder_that_git_would_track(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    box = FakeBox(["2026-12-15"])
    monkeypatch.setattr(pe, "run", box)
    assert pe.main(["--dest", str(repo / "posts")]) == 2
    assert "git would track it" in capsys.readouterr().err and not (repo / "posts").exists()
    assert not [c for c in box.calls if c[0] in ("ssh", "scp")]  # refused before the box was touched
    (repo / ".gitignore").write_text("/posts/\n", encoding="utf-8")  # the HQ repo ignores /Work/* the same way
    assert pe.main(["--dest", str(repo / "posts")]) == 0 and (repo / "posts" / "2026-12-15").is_dir()


def test_pull_examples_exit_codes_and_argument_guards(tmp_path, monkeypatch):
    monkeypatch.setattr(pe, "run", FakeBox([], fail_ssh=True))
    assert pe.main(["--dest", str(tmp_path / "a")]) == 3  # the box did not answer
    monkeypatch.setattr(pe, "run", FakeBox(["2026-12-15"]))
    monkeypatch.setattr(pe, "pull_day", lambda *a, **k: 0)
    assert pe.main(["--dest", str(tmp_path / "b")]) == 1  # answered, but nothing came back
    for bad in (["--days", "0"], ["--days", "91"], ["--remote-dir", "C:/x'; Remove-Item -r /"], ["--host", "a b"]):
        with pytest.raises(SystemExit) as e:
            pe.main(["--dest", str(tmp_path / "c"), *bad])
        assert e.value.code == 2


def test_the_pull_step_lives_outside_the_generator():
    src = (REPO / "scripts" / "line_autopost" / "gen_week.py").read_text(encoding="utf-8")
    assert "pull_examples" in src and "import pull_examples" not in src  # a spend card runs gen_week.py's bytes alone


# ------------------------------------------------------------------ --backend gemini -> OpenRouter fallback
# CEO 2026-12-16 (Q-20261216-0128-d227, and his chat order of 08:35): Gemini direct is the default route, and
# a Google failure retries the same call ONCE on OpenRouter with the same model. Everything below is offline.

def gem_args(tmp_path, **kw):
    return args(tmp_path, backend="gemini", **kw)


def test_the_default_backend_is_gemini_and_the_outbound_body_carries_no_openrouter_fields(gem, tmp_path):
    gem.google = lambda p, n: ok_reply(POOL[(n - 1) % len(POOL)], cost=0.001)  # one distinct post per slot
    a = [x for x in gem_args(tmp_path, rooms="VIP") if x not in ("--backend", "gemini")]  # the documented default
    assert gw.main(a) == 0
    g = gem.google_calls[0]
    assert gw.GEMINI_CHAT == GEMINI and g["key"] == GKEY  # the exact endpoint, and the key rides in the header
    p = g["payload"]
    assert p["model"] == gw.DEFAULT_GEMINI_MODEL and p["max_tokens"] == gw.GEMINI_MAX_TOKENS
    assert p["temperature"] == gw.TEMPERATURE
    assert "provider" not in p and "usage" not in p and "reasoning" not in p  # OpenRouter-only fields
    assert p["response_format"]["type"] == "json_schema" and p["response_format"]["json_schema"]["strict"] is True
    assert p["messages"][0]["role"] == "system" and GKEY not in json.dumps(p)
    rows = week(tmp_path)
    assert gem.chat_calls == [] and all(r["status"] == "ok" for r in rows) and len(rows) == 3  # daily + 2 pre-news
    s = summary(tmp_path)
    assert (s["backend"], s["model"], s["provider"]) == ("gemini", "gemini-3.8-flash", "google-ai-studio")
    assert s["routing"] == {"calls_by_route": {"google": 3}, "fallbacks": 0, "rows_by_backend_used": {"google": 3},
                            "rows_by_model_used": {"gemini-3.8-flash": 3}}
    assert s["fallback_model"] == gw.DEFAULT_FALLBACK_MODEL and s["fallback_provider"] == "wafer/us"


def test_a_google_402_falls_back_to_openrouter_once_per_call_and_the_row_says_which_route_ran(gem, tmp_path, capsys):
    assert gw.main(gem_args(tmp_path, rooms="VIP")) == 0
    rows = week(tmp_path)
    # one try on Google and exactly one on OpenRouter per slot: the fallback is never itself retried
    assert len(gem.google_calls) == len(gem.chat_calls) == len(rows) == 3
    f = gem.chat_calls[0]
    assert f["payload"]["model"] == gw.DEFAULT_FALLBACK_MODEL and f["key"] == KEY
    assert f["payload"]["provider"] == {"order": ["wafer/us"], "allow_fallbacks": False}
    assert (rows[0]["status"], rows[0]["backend"], rows[0]["backend_used"], rows[0]["fallbacks"]) == \
           ("ok", "google", "openrouter", 1)
    assert all(r["backend_used"] == "openrouter" and r["fallbacks"] == 1 for r in rows)
    # the model that actually wrote each post is the DeepSeek fallback, not the run's Gemini model
    assert all(r["model_used"] == gw.DEFAULT_FALLBACK_MODEL == "deepseek/deepseek-v4.1-flash" for r in rows)
    assert all(r["model"] == gw.DEFAULT_GEMINI_MODEL for r in rows)  # the run's own model is still recorded
    assert capsys.readouterr().out.count("fallback: google 402 -> openrouter") == 3  # every fallback is logged
    s = summary(tmp_path)
    assert s["routing"] == {"calls_by_route": {"openrouter": 3}, "fallbacks": 3,
                            "rows_by_backend_used": {"openrouter": 3},
                            "rows_by_model_used": {"deepseek/deepseek-v4.1-flash": 3}}
    assert s["fallback_model"] == gw.DEFAULT_FALLBACK_MODEL


@pytest.mark.parametrize("fail", [gw.ApiError(429, "slow down"), gw.ApiError(503, "busy"), gw.ApiError(0, "TimeoutError")])
def test_a_429_a_5xx_and_a_timeout_fall_back_too(gem, tmp_path, fail, capsys):
    gem.google = lambda p, n: fail
    assert gw.main(gem_args(tmp_path, rooms="VIP")) == 0
    assert len(gem.google_calls) == len(gem.chat_calls) == 3
    assert week(tmp_path)[0]["backend_used"] == "openrouter"
    want = "timeout" if fail.status == 0 else str(fail.status)
    assert capsys.readouterr().out.count(f"fallback: google {want} -> openrouter") == 3


def test_a_google_reply_that_breaks_the_schema_does_not_fall_back_it_retries_on_google(gem, tmp_path):
    gem.google = lambda p, n: ok_reply(POOL[0], ids=("E9",))  # parses, but invents an event id
    assert gw.main(gem_args(tmp_path, rooms="VIP")) == 0
    rows = week(tmp_path)
    # two schema attempts on Google for each of the 3 slots, and not one call to the fallback
    assert len(gem.google_calls) == 2 * len(rows) == 6 and gem.chat_calls == []
    assert {r["status"] for r in rows} == {"malformed"} and all(r["backend_used"] == "google" for r in rows)
    assert summary(tmp_path)["routing"] == {"calls_by_route": {"google": 6}, "fallbacks": 0,
                                            "rows_by_backend_used": {"google": 3},
                                            "rows_by_model_used": {"gemini-3.8-flash": 3}}


def test_a_google_400_stops_the_run_instead_of_falling_back(gem, tmp_path, capsys):
    gem.google = lambda p, n: gw.ApiError(400, "bad request")
    assert gw.main(gem_args(tmp_path, rooms="VIP")) == gw.EXIT_BAD
    assert len(gem.google_calls) == 1 and gem.chat_calls == []
    assert {r["status"] for r in week(tmp_path)} == {"skipped_abort"}
    assert "refused the call" in capsys.readouterr().err


def test_an_error_body_inside_a_200_falls_back_on_its_code_too(gem, tmp_path):
    gem.google = lambda p, n: {"error": {"code": 402, "message": "prepay credits are 0"}}
    assert gw.main(gem_args(tmp_path, rooms="VIP")) == 0
    assert len(gem.google_calls) == len(gem.chat_calls) == 3
    assert week(tmp_path)[0]["backend_used"] == "openrouter"


def test_the_google_route_is_priced_from_the_table_and_the_fallback_from_its_endpoint(gem, tmp_path):
    ep = gw.gemini_endpoint(gw.DEFAULT_GEMINI_MODEL)
    assert (ep.price_in, ep.price_out) == (0.75e-6, 3.75e-6) and ep.response_format["type"] == "json_schema"
    run = gw.Run("k", gw.DEFAULT_GEMINI_MODEL, ep, 1.0, "s", route=gw.ROUTE_GOOGLE)
    assert run.cost_of({"usage": {"prompt_tokens": 1000, "completion_tokens": 500}, "_route": "google",
                        "_reserve": 9}) == pytest.approx(0.00075 + 0.001875)
    assert run.reserve([{"role": "user", "content": "x" * 100}]) == pytest.approx((100 + 64) * 0.75e-6
                                                                                  + gw.GEMINI_MAX_TOKENS * 3.75e-6)
    with pytest.raises(gw.SetupError):
        gw.gemini_endpoint("gemini-9.9-unpriced")


def test_both_routes_share_one_cap_and_the_reply_tokens_price_the_fallback(gem, tmp_path):
    gem.chat = lambda p, n: {"choices": ok_reply(POOL[0])["choices"],
                             "usage": {"prompt_tokens": 1000, "completion_tokens": 500}}  # no usage.cost
    assert gw.main(gem_args(tmp_path, rooms="VIP", cap="1")) == 0
    rows = week(tmp_path)
    # 1000 x $0.05/MTok + 500 x $0.48/MTok: the fallback's OWN endpoint prices, not the Google table's
    assert rows[0]["cost_usd"] == pytest.approx(0.00029)
    assert rows[0]["backend_used"] == "openrouter"
    assert summary(tmp_path)["spent_usd"] == pytest.approx(0.00029 * len(rows))


def test_a_cap_that_fits_google_but_not_the_fallback_stops_the_run_without_spending(gem, tmp_path, monkeypatch):
    monkeypatch.setattr(gw.Run, "reserve", lambda self, m: 0.004)  # the Google route fits under the cap
    monkeypatch.setattr(gw.Run, "_reserve", lambda self, m, t: 0.006)  # the fallback no longer does
    assert gw.main(gem_args(tmp_path, rooms="VIP", cap="0.005")) == gw.EXIT_CAP
    assert len(gem.google_calls) == 1 and gem.chat_calls == []  # the fallback was never sent
    assert week(tmp_path)[0]["status"] == "skipped_cap" and summary(tmp_path)["spent_usd"] == 0


def test_a_missing_gemini_key_stops_before_any_call(gem, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(gw.GEMINI_KEY_NAME)
    assert gw.main(gem_args(tmp_path, rooms="VIP")) == gw.EXIT_KEY
    assert gem.google_calls == [] and gem.chat_calls == []
    err = capsys.readouterr().err
    assert gw.GEMINI_KEY_NAME in err and "infisical_setup.py run Agents-Core prod" in err


def test_the_gemini_key_is_redacted_from_every_output(gem, tmp_path, capsys):
    gem.chat = scripted(raw_reply("echo " + GKEY), raw_reply("echo " + GKEY), ok_reply(POOL[3]))
    gw.main(gem_args(tmp_path, rooms="VIP"))
    seen = capsys.readouterr()
    blob = seen.out + seen.err + "".join(f.read_text(encoding="utf-8") for f in (tmp_path / "out").iterdir())
    assert GKEY not in blob and "<redacted>" in blob
    assert gw.GEMINI_KEY_NAME not in gw.child_env() and gw.KEY_NAME not in gw.child_env()


def test_the_openrouter_backend_keeps_its_own_default_model(net, tmp_path):
    a = [x for x in args(tmp_path, rooms="VIP") if x not in ("--model", "deepseek/deepseek-v4.1-flash")]
    assert gw.main(a) == 0
    assert net.chat_calls[0]["payload"]["model"] == gw.DEFAULT_MODEL and net.google_calls == []
    row = week(tmp_path)[0]
    assert row["backend_used"] == "openrouter" and row["model_used"] == gw.DEFAULT_MODEL  # no fallback involved


def test_the_google_route_gets_a_reply_budget_the_thinking_fits_in_and_the_fallback_does_not(gem, tmp_path):
    """Measured on 2026-12-16: with the DeepSeek budget (900) Gemini 3.8 Flash's mandatory thinking ate the
    whole reply and all 22 slots came back cut mid-JSON. The Google route alone carries GEMINI_MAX_TOKENS;
    the fallback is DeepSeek, which needs no thinking room and keeps the openrouter route's 900."""
    gem.chat = lambda p, n: ok_reply(POOL[(n - 1) % len(POOL)], cost=0.001)
    assert gw.main(gem_args(tmp_path, rooms="VIP")) == 0
    g = gem.google_calls[0]["payload"]
    assert g["max_tokens"] == gw.GEMINI_MAX_TOKENS > gw.MAX_TOKENS
    assert g["model"] == gw.DEFAULT_GEMINI_MODEL and "reasoning" not in g  # mandatory: the switch is a no-op
    f = gem.chat_calls[0]["payload"]
    assert f["max_tokens"] == gw.MAX_TOKENS == 900 and f["model"] == gw.DEFAULT_FALLBACK_MODEL
    assert f["reasoning"] == {"enabled": False}  # the openrouter route's own switch, kept


def test_the_default_fallback_model_is_deepseek_on_the_openrouter_providers_endpoint():
    """CEO 2026-12-16 (Q-20261216-0128-d227): no Gemini top-up, so the fallback is DeepSeek, not Gemini."""
    assert gw.DEFAULT_FALLBACK_MODEL == "deepseek/deepseek-v4.1-flash" == gw.DEFAULT_MODEL
    assert gw.DEFAULT_FALLBACK_PROVIDER == gw.DEFAULT_PROVIDER == "wafer/us"
    assert "gemini" not in gw.DEFAULT_FALLBACK_MODEL.lower()


def test_a_fallback_call_is_priced_and_budgeted_as_deepseek_not_as_gemini(gem, tmp_path):
    """One call: the Google route's own reserve (Gemini prices, 8192), then the fallback's (DeepSeek prices,
    900) — the cap covers both together and neither borrows the other's numbers."""
    gem.chat = lambda p, n: {"choices": ok_reply(POOL[0])["choices"], "usage": {"prompt_tokens": 1000,
                                                                               "completion_tokens": 500}}
    assert gw.main(gem_args(tmp_path, rooms="VIP", cap="1")) == 0
    s = summary(tmp_path)
    assert (gw.GEMINI_MAX_TOKENS, gw.MAX_TOKENS) == (8192, 900)
    assert s["reply_budget"] == {"google": 8192, "fallback": 900}  # one budget per route, not one for both
    f = gem.chat_calls[0]["payload"]
    assert f["max_tokens"] == gw.MAX_TOKENS and "reasoning" in f  # the fallback runs on DeepSeek's terms
    assert week(tmp_path)[0]["cost_usd"] == pytest.approx(1000 * 5e-8 + 500 * 4.8e-7)  # wafer/us, not $0.75/$3.75


def test_the_google_reserve_is_priced_at_its_own_budget_and_the_fallback_at_the_deepseek_one(gem):
    ep = gw.gemini_endpoint("gemini-3.8-flash")
    assert ep.max_tokens == gw.GEMINI_MAX_TOKENS and ep.reasoning is False
    # the defaults resolve to the endpoint the openrouter route pins, on that endpoint's own prices
    fep = gw.resolve_endpoint(gw.DEFAULT_FALLBACK_MODEL, gw.DEFAULT_FALLBACK_PROVIDER)
    assert (fep.tag, fep.max_tokens, fep.price_in, fep.price_out) == ("wafer/us", gw.MAX_TOKENS, 0.05e-6, 0.48e-6)
    run = gw.Run("k", "gemini-3.8-flash", ep, 1.0, "s", route=gw.ROUTE_GOOGLE,
                 fallback=gw.Target(gw.ROUTE_OPENROUTER, gw.DEFAULT_FALLBACK_MODEL, "k2", fep))
    msg = [{"role": "user", "content": "x" * 100}]
    assert run.reserve(msg) == pytest.approx((100 + 64) * 0.75e-6 + gw.GEMINI_MAX_TOKENS * 3.75e-6)
    assert run._reserve(msg, run.fallback) == pytest.approx((100 + 64) * 0.05e-6 + gw.MAX_TOKENS * 0.48e-6)
    assert run._reserve(msg, run.fallback) < run.reserve(msg)  # the fallback is the cheaper reservation
    # a reply from the fallback with no usage.cost is charged at the fallback's prices, never Google's
    assert run.cost_of({"usage": {"prompt_tokens": 1000, "completion_tokens": 500}, "_route": "openrouter",
                        "_reserve": 9}) == pytest.approx(1000 * 0.05e-6 + 500 * 0.48e-6)


def test_the_openrouter_backend_keeps_the_900_token_budget_and_its_reasoning_switch(net, tmp_path):
    assert gw.main(args(tmp_path, rooms="VIP")) == 0
    p = net.chat_calls[0]["payload"]
    assert p["max_tokens"] == gw.MAX_TOKENS == 900 and p["reasoning"] == {"enabled": False}
