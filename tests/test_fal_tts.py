"""tools/fal_tts.py: the cap holds across calls, retries and reruns; nothing reaches fal or Infisical."""
import ast
import fcntl
import http.client
import io
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tools import fal_tts

KEY = "fal-test-key-not-real-0123456789"
PRICE = fal_tts.PRICES["elevenlabs/tts/eleven-v4"]


class FakeFal:
    """Stands in for queue.fal.run and the file host; records every URL the key was sent to."""

    def __init__(self, fail=None):
        self.fail = fail or (lambda body: None)
        self.submits = []
        self.keyed_urls = []
        self.downloads = []
        self.uploads = []

    def http_json(self, url, key, body=None):
        assert key == KEY
        self.keyed_urls.append(url)
        if body is not None:
            self.submits.append(dict(body))
            code = self.fail(body)
            if code:
                raise fal_tts.FalError(code, f"refused, echoing {key}")
            return {"request_id": f"r{len(self.submits)}", "status_url": fal_tts.QUEUE + "x/status",
                    "response_url": fal_tts.QUEUE + "x"}
        if url.endswith("/status"):
            return {"status": "COMPLETED"}
        return {"audio": {"url": "https://v3.fal.media/files/a.mp3"}, "timestamps": []}

    def upload(self, path, key):
        assert key == KEY
        self.uploads.append(path)
        return f"https://v3.fal.media/files/{path.name}"

    def download(self, url, dest):
        self.downloads.append(url)
        dest.write_bytes(b"ID3")


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(fal_tts, "WORK", tmp_path)
    monkeypatch.setattr(fal_tts, "fetch_key", lambda: KEY)
    return tmp_path


@pytest.fixture
def fal(monkeypatch):
    fake = FakeFal()
    monkeypatch.setattr(fal_tts, "http_json", fake.http_json)
    monkeypatch.setattr(fal_tts, "upload", fake.upload)
    monkeypatch.setattr(fal_tts, "download", fake.download)
    return fake


def make_job(work, n=3, chars=100, timestamps=False, **extra):
    calls = []
    for i in range(1, n + 1):
        t = work / f"line{i}.txt"
        t.write_text(str(i) + "ก" * (chars - 1), encoding="utf-8")
        calls.append({"name": f"t{i}", "text_file": str(t), "voice": "Brian", "stability": 0.5,
                      "language_code": "th", "seed": 7, "timestamps": timestamps})
    job = {"model": "elevenlabs/tts/eleven-v4", "out_dir": str(work / "takes"), "calls": calls, **extra}
    p = work / "job.json"
    p.write_text(json.dumps(job), encoding="utf-8")
    return p


def attempts(work):
    led = work / "job.ledger.jsonl"
    rows = [json.loads(line) for line in led.read_text().splitlines()] if led.exists() else []
    return [r for r in rows if r["what"] == "attempt"]


def test_stops_before_the_call_that_would_pass_the_cap(work, fal):
    job = make_job(work, n=3, chars=100)  # $0.008 a call
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.02"]) == fal_tts.EXIT_CAP
    assert len(fal.submits) == 2 and len(attempts(work)) == 2
    assert sorted(p.name for p in (work / "takes").glob("*.mp3")) == ["t1.mp3", "t2.mp3"]


def test_reruns_share_the_cap_through_the_ledger(work, fal):
    job = make_job(work, n=3, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.02"]) == fal_tts.EXIT_CAP
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.02"]) == fal_tts.EXIT_CAP
    assert len(fal.submits) == 2, "the second run must not spend: two calls are already in the ledger"
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.03"]) == 0
    assert len(fal.submits) == 3


def test_an_existing_take_is_skipped_and_costs_nothing(work, fal):
    job = make_job(work, n=2, chars=100)
    (work / "takes").mkdir()
    (work / "takes" / "t1.mp3").write_bytes(b"ID3")
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.008"]) == 0
    assert [s["text"][:1] for s in fal.submits] == ["2"] and len(attempts(work)) == 1


def test_422_with_timestamps_retries_once_without_and_both_count(work, fal):
    fal.fail = lambda body: 422 if body.get("timestamps") else None
    job = make_job(work, n=1, chars=100, timestamps=True)
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.02"]) == 0
    assert [("timestamps" in s) for s in fal.submits] == [True, False]
    assert len(attempts(work)) == 2


def test_the_retry_is_capped_too(work, fal):
    fal.fail = lambda body: 422 if body.get("timestamps") else None
    job = make_job(work, n=1, chars=100, timestamps=True)
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.01"]) == fal_tts.EXIT_CAP
    assert len(fal.submits) == 1


def test_a_refused_key_stops_the_whole_job(work, fal):
    fal.fail = lambda body: 403
    job = make_job(work, n=3, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_FAIL
    assert len(fal.submits) == 1 and len(attempts(work)) == 1


def test_the_key_is_never_printed(work, fal, capsys):
    fal.fail = lambda body: 500
    job = make_job(work, n=1, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_FAIL
    out = capsys.readouterr()
    assert KEY not in out.out + out.err and "<redacted>" in out.out
    assert KEY not in (work / "job.ledger.jsonl").read_text()


def test_the_key_goes_only_to_the_queue(work, fal):
    job = make_job(work, n=2, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == 0
    assert fal.keyed_urls and all(u.startswith(fal_tts.QUEUE) for u in fal.keyed_urls)
    assert fal.downloads == ["https://v3.fal.media/files/a.mp3"] * 2


def test_http_json_refuses_a_foreign_url_before_any_request():
    with pytest.raises(fal_tts.FalError) as e:
        fal_tts.http_json("https://example.com/status", KEY)
    assert "refusing" in str(e.value)


def test_dry_run_calls_nothing_and_writes_nothing(work, fal, monkeypatch):
    monkeypatch.setattr(fal_tts, "fetch_key", lambda: pytest.fail("a dry run must not fetch the key"))
    job = make_job(work, n=3, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.03", "--dry-run"]) == 0
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.02", "--dry-run"]) == fal_tts.EXIT_CAP
    assert not fal.submits and not (work / "job.ledger.jsonl").exists() and not (work / "takes").exists()


@pytest.mark.parametrize("args", [["--max", "1"], ["--max-u", "1"], ["--max-usd", "1e3"],
                                  ["--max-usd", "nan"], ["--max-usd", "-1"], ["--max-usd", "1 "],
                                  ["--max-usd", "1\n"], ["--max-usd", "1", "--max-usd", "2"]])
def test_only_the_exact_cap_flag_with_a_plain_number(work, fal, args):
    job = make_job(work, n=1)
    with pytest.raises(SystemExit) as e:
        fal_tts.main(["--job", str(job), *args])
    assert e.value.code == 2 and not fal.submits


def test_paths_must_stay_under_work(work, fal, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "x.txt").write_text("hello", encoding="utf-8")
    job = make_job(work, n=1)
    data = json.loads(job.read_text())
    for field, value in (("text_file", str(outside / "x.txt")), ("text_file", "relative.txt")):
        data["calls"][0][field] = value
        job.write_text(json.dumps(data))
        assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    link = work / "link.txt"
    link.symlink_to(outside / "x.txt")
    data["calls"][0]["text_file"] = str(link)
    job.write_text(json.dumps(data))
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    data["calls"][0]["text_file"] = str(work / "line1.txt")
    data["out_dir"] = str(outside)
    job.write_text(json.dumps(data))
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.submits


@pytest.mark.parametrize("change", [
    {"model": "fal-ai/some-other-model"},
    {"model": []},
    {"calls": []},
    {"extra": 1},
])
def test_a_bad_job_spends_nothing(work, fal, change):
    job = make_job(work, n=1)
    data = {**json.loads(job.read_text()), **change}
    job.write_text(json.dumps(data))
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.submits


@pytest.mark.parametrize("call_change", [
    {"voice": "Brian; rm -rf /"}, {"stability": 2}, {"stability": True}, {"seed": -1},
    {"language_code": "thai"}, {"timestamps": "yes"}, {"name": "../x"}, {"url": "x"},
    {"name": "t1\n"}, {"voice": "Brian\n"}, {"language_code": "th\n"},
])
def test_a_bad_call_spends_nothing(work, fal, call_change):
    job = make_job(work, n=1)
    data = json.loads(job.read_text())
    data["calls"][0].update(call_change)
    job.write_text(json.dumps(data))
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.submits


def test_an_unreadable_ledger_row_refuses_instead_of_reading_zero(work, fal):
    job = make_job(work, n=1)
    (work / "job.ledger.jsonl").write_text('{"what": "attempt", "usd": "lots"}\n')
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.submits


def test_a_second_run_is_refused_while_one_holds_the_ledger(work, fal):
    job = make_job(work, n=1)
    with open(work / "job.ledger.jsonl", "a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.submits


def test_no_key_spends_nothing(work, fal, monkeypatch):
    monkeypatch.setattr(fal_tts, "fetch_key", lambda: None)
    job = make_job(work, n=1)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_KEY
    assert not fal.submits and not attempts(work)


def test_standard_library_only():
    """A script card runs the file with the system python3, so neither it nor what it imports may need the venv."""
    root = Path(fal_tts.__file__).resolve().parent.parent
    for rel in ("tools/fal_tts.py", "tools/infisical_setup.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        mods |= {n.module.split(".")[0] for n in ast.walk(tree)
                 if isinstance(n, ast.ImportFrom) and n.module and n.level == 0}
        assert mods - set(sys.stdlib_module_names) - {"tools", "__future__"} == set(), rel


GEMINI_PRICE = fal_tts.PRICES[fal_tts.GEMINI]
STYLE = "A Thai storyteller in his fifties, deep and warm, unhurried."


def make_gemini_job(work, n=1, chars=100, **call):
    calls = []
    for i in range(1, n + 1):
        t = work / f"g{i}.txt"
        t.write_text(str(i) + "ก" * (chars - 1), encoding="utf-8")
        calls.append({"name": f"g{i}", "text_file": str(t), "voice": "Charon", "style_instructions": STYLE,
                      "language_code": "th", "temperature": 1.0, **call})
    p = work / "job.json"
    p.write_text(json.dumps({"model": fal_tts.GEMINI, "out_dir": str(work / "takes"), "calls": calls}),
                 encoding="utf-8")
    return p


def test_gemini_sends_its_own_fields_and_prices_prompt_only(work, fal):
    job = make_gemini_job(work, n=1, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == 0
    assert fal.submits == [{"prompt": "1" + "ก" * 99, "voice": "Charon", "output_format": "mp3",
                            "style_instructions": STYLE, "language_code": "Thai (Thailand)", "temperature": 1.0}]
    row = attempts(work)[0]
    assert row["chars"] == 100
    assert row["style_chars"] == len(STYLE)
    assert row["usd"] == round(100 * GEMINI_PRICE, 6)
    assert (work / "takes" / "g1.mp3").exists()


def test_gemini_cap_prices_prompt_only(work, fal):
    job = make_gemini_job(work, n=2, chars=100)  # 100 billed chars a call, $0.005 each
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.009"]) == fal_tts.EXIT_CAP
    assert len(fal.submits) == 1


@pytest.mark.parametrize("call_change", [
    {"voice": "Brian"}, {"voice": "charon"}, {"stability": 0.5}, {"seed": 7}, {"timestamps": True},
    {"language_code": "Thai (Thailand)"}, {"language_code": "xx"}, {"temperature": 3}, {"temperature": True},
    {"style_instructions": "x" * (fal_tts.MAX_STYLE + 1)}, {"style_instructions": "line\rbreak"},
    {"style_instructions": 7}, {"language_code": ["th"]}, {"language_code": {}},
])
def test_a_bad_gemini_call_spends_nothing(work, fal, call_change):
    job = make_gemini_job(work, n=1, **call_change)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.submits


GEMINI38_PRICE = fal_tts.PRICES[fal_tts.GEMINI38]


def make_gemini38_job(work, n=1, chars=100, **call):
    calls = []
    for i in range(1, n + 1):
        t = work / f"h{i}.txt"
        t.write_text(str(i) + "ก" * (chars - 1), encoding="utf-8")
        calls.append({"name": f"h{i}", "text_file": str(t), "voice": "Charon", "style_instructions": STYLE, **call})
    p = work / "job.json"
    p.write_text(json.dumps({"model": fal_tts.GEMINI38, "out_dir": str(work / "takes"), "calls": calls}),
                 encoding="utf-8")
    return p


def test_gemini38_sends_only_its_own_fields_to_its_queue_path(work, fal):
    job = make_gemini38_job(work, n=1, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == 0
    assert fal.submits == [{"prompt": "1" + "ก" * 99, "voice": "Charon", "style_instructions": STYLE}]
    assert fal.keyed_urls[0] == fal_tts.QUEUE + "fal-ai/gemini-3.8-flash-tts"
    row = attempts(work)[0]
    assert row["chars"] == 100
    assert row["style_chars"] == len(STYLE)
    assert row["usd"] == round(100 * GEMINI38_PRICE, 6)
    assert (work / "takes" / "h1.mp3").exists()


@pytest.mark.parametrize("call_change", [
    {"language_code": "th"}, {"temperature": 1.0}, {"output_format": "mp3"}, {"voice": "Brian"},
    {"stability": 0.5}, {"style_instructions": "line\rbreak"},
])
def test_a_bad_gemini38_call_spends_nothing(work, fal, call_change):
    job = make_gemini38_job(work, n=1, **call_change)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.submits


def test_two_server_errors_in_a_row_stop_the_job(work, fal, capsys):
    fal.fail = lambda body: 500
    job = make_job(work, n=4)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_FAIL
    assert len(fal.submits) == 2 and len(attempts(work)) == 2
    assert "2 server errors in a row" in capsys.readouterr().out


def test_a_good_call_between_server_errors_keeps_the_job_going(work, fal):
    fal.fail = lambda body: 500 if body["text"][0] in "13" else None
    job = make_job(work, n=4)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_FAIL
    assert len(fal.submits) == 4
    assert sorted(p.name for p in (work / "takes").glob("*.mp3")) == ["t2.mp3", "t4.mp3"]


def test_a_client_error_ends_a_run_of_server_errors(work, fal):
    fal.fail = lambda body: {"1": 500, "2": 422, "3": 500}.get(body["text"][0])
    job = make_job(work, n=4)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_FAIL
    assert len(fal.submits) == 4


def test_the_audio_keeps_the_extension_its_content_type_names(work, fal, monkeypatch):
    real = fal.http_json

    def wav(url, key, body=None):
        res = real(url, key, body)
        if body is None and not url.endswith("/status"):
            res["audio"] = {"url": "https://v3.fal.media/files/a", "content_type": "audio/wav"}
        return res

    monkeypatch.setattr(fal_tts, "http_json", wav)
    job = make_gemini38_job(work, n=1)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == 0
    assert (work / "takes" / "h1.wav").exists() and not (work / "takes" / "h1.mp3").exists()
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == 0
    assert len(fal.submits) == 1  # the rerun skipped the .wav take


@pytest.mark.parametrize("audio, ext", [
    ({"url": "https://h/a.mp3"}, "mp3"), ({"url": "https://h/a.wav"}, "wav"), ({"url": "https://h/a.exe"}, "mp3"),
    ({"url": "https://h/a", "content_type": "audio/ogg; codecs=opus"}, "ogg"),
    ({"url": "https://h/a.wav", "content_type": "audio/mpeg"}, "mp3"),
])
def test_audio_ext(audio, ext):
    assert fal_tts.audio_ext(audio) == ext


def test_an_answer_without_an_audio_file_is_a_failed_call(work, fal, monkeypatch):
    real = fal.http_json
    monkeypatch.setattr(fal_tts, "http_json", lambda url, key, body=None: (
        {"audio": "nope"} if body is None and not url.endswith("/status") else real(url, key, body)))
    job = make_gemini38_job(work, n=1)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_FAIL
    assert [p.name for p in (work / "takes").iterdir()] == ["h1.json"]


class FakeAnswer:
    """What urlopen hands back: a context manager whose read(n) returns at most n bytes."""

    def __init__(self, raw, length=-1):
        self.raw = raw
        self.headers = {} if length is None else {"Content-Length": str(len(raw) if length == -1 else length)}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return self.raw if n < 0 else self.raw[:n]


def test_the_key_stays_behind_on_a_redirect(monkeypatch):
    seen = []
    monkeypatch.setattr(fal_tts, "_queue_open", lambda req, timeout: seen.append(req) or FakeAnswer(b"{}"))
    fal_tts.http_json(fal_tts.QUEUE + "x/status", KEY)
    req = seen[0]
    assert req.get_header("Authorization") == f"Key {KEY}"
    moved = urllib.request.HTTPRedirectHandler().redirect_request(req, None, 302, "Found", {},
                                                                  "https://elsewhere.example/x")
    assert moved is not None and not moved.has_header("Authorization")


def test_http_json_takes_only_a_json_object(monkeypatch):
    monkeypatch.setattr(fal_tts, "_queue_open", lambda req, timeout: FakeAnswer(b'["a", "list"]'))
    with pytest.raises(fal_tts.FalError) as e:
        fal_tts.http_json(fal_tts.QUEUE + "x/status", KEY)
    assert e.value.code == 0 and "not a JSON object" in str(e.value)


def test_http_json_refuses_an_oversized_answer(monkeypatch):
    monkeypatch.setattr(fal_tts, "MAX_ANSWER", 8)
    monkeypatch.setattr(fal_tts, "_queue_open", lambda req, timeout: FakeAnswer(b'{"a": "123456789"}'))
    with pytest.raises(fal_tts.FalError) as e:
        fal_tts.http_json(fal_tts.QUEUE + "x/status", KEY)
    assert "larger than 8 bytes" in str(e.value)


def test_an_error_body_loses_the_key_before_it_is_cut(monkeypatch):
    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 500, "err", {}, io.BytesIO(b"x" * 290 + KEY.encode()))
    monkeypatch.setattr(fal_tts, "_queue_open", refuse)
    with pytest.raises(fal_tts.FalError) as e:
        fal_tts.http_json(fal_tts.QUEUE + "x", KEY, {"a": 1})
    assert e.value.code == 500 and KEY[:8] not in str(e.value)


@pytest.mark.parametrize("stored", [KEY[:10] + "\n" + KEY[10:], KEY[:10] + "\r" + KEY[10:],
                                    KEY[:10] + " " + KEY[10:], KEY + "\u0e01", "short"])
def test_a_key_a_header_cannot_carry_is_refused_unseen(monkeypatch, capsys, stored):
    monkeypatch.setenv(fal_tts.KEY_NAME, stored)
    assert fal_tts.fetch_key() is None
    out = capsys.readouterr()
    assert KEY[:10] not in out.out + out.err and "short" not in out.out + out.err


def test_a_stored_key_loses_its_surrounding_whitespace(monkeypatch):
    monkeypatch.setenv(fal_tts.KEY_NAME, f" {KEY}\n")
    assert fal_tts.fetch_key() == KEY


def test_download_refuses_a_url_that_is_not_text(tmp_path):
    with pytest.raises(fal_tts.FalError):
        fal_tts.download(None, tmp_path / "a.mp3")
    assert list(tmp_path.iterdir()) == []


def test_download_refuses_an_oversized_file_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(fal_tts, "MAX_AUDIO", 4)
    monkeypatch.setattr(fal_tts, "_file_open", lambda url, timeout: FakeAnswer(b"12345"))
    with pytest.raises(fal_tts.FalError):
        fal_tts.download("https://v3.fal.media/files/a.mp3", tmp_path / "a.mp3")
    assert list(tmp_path.iterdir()) == []


def test_an_answer_that_is_not_an_object_is_a_failed_call(work, fal, monkeypatch, capsys):
    real = fal.http_json
    monkeypatch.setattr(fal_tts, "http_json", lambda url, key, body=None: (
        ["not", "an", "object"] if body is None and not url.endswith("/status") else real(url, key, body)))
    job = make_gemini38_job(work, n=1)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_FAIL
    assert "FAIL h1: ValueError" in capsys.readouterr().out
    rows = [json.loads(line) for line in (work / "job.ledger.jsonl").read_text().splitlines()]
    assert [r["what"] for r in rows] == ["attempt", "result"]


class Body:
    """A response body that records whether anything read it while it was still open."""

    def __init__(self):
        self.closed = False
        self.read_open = False

    def read(self, n=-1):
        self.read_open = self.read_open or not self.closed
        return b""

    def close(self):
        self.closed = True


def redirect(handler, target):
    req = urllib.request.Request("https://v3.fal.media/files/a.mp3")
    req.timeout = 5
    body = Body()
    return handler.http_error_302(req, body, 302, "Found", {"location": target}), body


def test_the_queue_follows_no_redirect_and_reads_none_of_its_body():
    result, body = redirect(fal_tts._NoRedirects(), "https://queue.fal.run/elsewhere")
    assert result is None and not body.read_open


def test_a_file_redirect_goes_to_https_only_and_reads_none_of_its_body():
    h, opened = fal_tts._Redirects(), []
    h.parent = type("Opener", (), {"open": lambda self, new, timeout=None: opened.append(new.full_url) or "next"})()
    result, body = redirect(h, "https://cdn.example/a.mp3")
    assert result == "next" and opened == ["https://cdn.example/a.mp3"] and not body.read_open
    for target in ("http://cdn.example/a.mp3", "ftp://cdn.example/a.mp3"):
        result, body = redirect(h, target)
        assert result is None and not body.read_open
    assert opened == ["https://cdn.example/a.mp3"]


@pytest.mark.parametrize("raw, length", [(b"12345", 10), (b"", 0), (b"", None)])
def test_an_empty_or_cut_off_audio_file_is_refused_and_writes_nothing(tmp_path, monkeypatch, raw, length):
    monkeypatch.setattr(fal_tts, "_file_open", lambda url, timeout: FakeAnswer(raw, length))
    with pytest.raises(fal_tts.FalError) as e:
        fal_tts.download("https://v3.fal.media/files/a.mp3", tmp_path / "a.mp3")
    assert "empty or cut off" in str(e.value) and list(tmp_path.iterdir()) == []


def test_a_whole_audio_file_is_saved(tmp_path, monkeypatch):
    monkeypatch.setattr(fal_tts, "_file_open", lambda url, timeout: FakeAnswer(b"ID3 whole"))
    fal_tts.download("https://v3.fal.media/files/a.mp3", tmp_path / "a.mp3")
    assert (tmp_path / "a.mp3").read_bytes() == b"ID3 whole" and [p.name for p in tmp_path.iterdir()] == ["a.mp3"]


@pytest.mark.parametrize("exc", [http.client.IncompleteRead(b""), http.client.InvalidURL("bad"),
                                 RecursionError("too deep")])
def test_an_http_client_or_parser_error_is_a_failed_call(work, fal, monkeypatch, capsys, exc):
    real = fal.http_json

    def answer(url, key, body=None):
        if body is None and not url.endswith("/status"):
            raise exc
        return real(url, key, body)
    monkeypatch.setattr(fal_tts, "http_json", answer)
    job = make_gemini38_job(work, n=1)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_FAIL
    assert f"FAIL h1: {exc.__class__.__name__}" in capsys.readouterr().out
    rows = [json.loads(line) for line in (work / "job.ledger.jsonl").read_text().splitlines()]
    assert [r["what"] for r in rows] == ["attempt", "result"] and rows[1]["ok"] is False


SEED_PRICE = fal_tts.PRICES[fal_tts.SEED]


def make_seed_job(work, n=2, chars=100, top_ref=True, **call):
    ref = work / "ref.mp3"
    if not ref.exists():
        ref.write_bytes(b"ID3-ref")
    calls = []
    for i in range(1, n + 1):
        t = work / f"s{i}.txt"
        t.write_text(str(i) + "ก" * (chars - 1), encoding="utf-8")
        c = {"name": f"s{i}", "text_file": str(t), **call}
        if not top_ref and "reference_audio" not in c:
            c["reference_audio"] = str(ref)
        calls.append(c)
    job = {"model": fal_tts.SEED, "out_dir": str(work / "takes"), "calls": calls}
    if top_ref:
        job["reference_audio"] = str(ref)
    p = work / "job.json"
    p.write_text(json.dumps(job), encoding="utf-8")
    return p


def test_seed_uploads_reference_once_and_sends_prompt_and_audio_urls(work, fal):
    job = make_seed_job(work, n=2, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == 0
    assert fal.uploads == [work / "ref.mp3"]
    assert fal.submits == [
        {"prompt": "1" + "ก" * 99, "audio_urls": ["https://v3.fal.media/files/ref.mp3"],
         "multilingual": True, "output_format": "mp3"},
        {"prompt": "2" + "ก" * 99, "audio_urls": ["https://v3.fal.media/files/ref.mp3"],
         "multilingual": True, "output_format": "mp3"},
    ]
    assert fal.keyed_urls[0] == fal_tts.QUEUE + "bytedance/seed-audio-1.0"
    assert attempts(work)[0]["usd"] == round(100 * SEED_PRICE, 6)
    assert attempts(work)[0]["voice"] == "ref.mp3"
    assert sorted(p.name for p in (work / "takes").glob("*.mp3")) == ["s1.mp3", "s2.mp3"]


def test_seed_stops_before_cap_and_uploads_nothing_when_first_call_exceeds_cap(work, fal):
    job = make_seed_job(work, n=2, chars=100)  # $0.03125 each
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.02"]) == fal_tts.EXIT_CAP
    assert not fal.uploads and not fal.submits and not attempts(work)


def test_seed_dry_run_uploads_nothing_and_fetches_no_key(work, fal, monkeypatch):
    monkeypatch.setattr(fal_tts, "fetch_key", lambda: pytest.fail("a dry run must not fetch the key"))
    job = make_seed_job(work, n=2, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.07", "--dry-run"]) == 0
    assert not fal.uploads and not fal.submits and not (work / "job.ledger.jsonl").exists()


def test_seed_duration_overrun_counts_toward_cap_and_reruns(work, fal, monkeypatch):
    real = fal.http_json

    def slow_audio(url, key, body=None):
        res = real(url, key, body)
        if body is None and not url.endswith("/status"):
            res["audio"]["duration"] = 20.0  # $0.0625 actual vs $0.03125 estimate for 100 chars
        return res

    monkeypatch.setattr(fal_tts, "http_json", slow_audio)
    job = make_seed_job(work, n=2, chars=100)
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.07"]) == fal_tts.EXIT_CAP
    assert len(fal.submits) == 1
    assert fal_tts.main(["--job", str(job), "--max-usd", "0.09"]) == fal_tts.EXIT_CAP
    assert len(fal.submits) == 1  # $0.0625 spent + $0.03125 next call = $0.09375 > $0.09


@pytest.mark.parametrize("call_change", [
    {"voice": "Brian"}, {"stability": 0.5}, {"multilingual": "yes"}, {"reference_audio": "relative.mp3"},
])
def test_a_bad_seed_call_spends_nothing(work, fal, call_change):
    job = make_seed_job(work, n=1, **call_change)
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.uploads and not fal.submits


def test_seed_requires_valid_reference_audio_under_work(work, fal, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "ref.mp3").write_bytes(b"ID3")
    job = make_seed_job(work, n=1, top_ref=False)
    data = json.loads(job.read_text())
    del data["calls"][0]["reference_audio"]
    job.write_text(json.dumps(data))
    assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    for bad in (str(outside / "ref.mp3"), str(work / "missing.mp3"), str(work / "s1.txt")):
        data["reference_audio"] = bad
        job.write_text(json.dumps(data))
        assert fal_tts.main(["--job", str(job), "--max-usd", "1"]) == fal_tts.EXIT_BAD
    assert not fal.uploads and not fal.submits


def test_upload_puts_to_fal_storage_without_key_and_refuses_foreign_urls(tmp_path, monkeypatch):
    ref = tmp_path / "ref.mp3"
    ref.write_bytes(b"ID3-bytes")
    seen = []

    def fake_open(req, timeout):
        seen.append(req)
        if req.full_url == fal_tts.UPLOAD_URL:
            return FakeAnswer(json.dumps({"upload_url": "https://v3b.fal.media/upload/ref.mp3",
                                          "file_url": "https://v3b.fal.media/files/ref.mp3"}).encode())
        return FakeAnswer(b"")

    monkeypatch.setattr(fal_tts, "_queue_open", fake_open)
    url = fal_tts.upload(ref, KEY)
    assert url == "https://v3b.fal.media/files/ref.mp3" and len(seen) == 2
    assert seen[0].get_header("Authorization") == f"Key {KEY}"
    assert not seen[1].has_header("Authorization") and seen[1].get_method() == "PUT"
    assert seen[1].data == b"ID3-bytes"

    monkeypatch.setattr(fal_tts, "_queue_open", lambda req, timeout: FakeAnswer(
        json.dumps({"upload_url": "https://evil.example/up", "file_url": "https://v3.fal.media/f"}).encode()))
    with pytest.raises(fal_tts.FalError) as e:
        fal_tts.upload(ref, KEY)
    assert "fal storage" in str(e.value)
