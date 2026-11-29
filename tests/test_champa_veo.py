"""Tests of paid Veo preflight, credit handling and recovery, with no live submits."""
import base64
import csv
import os
import sqlite3
from pathlib import Path

import pytest

from scripts.champa import champa_veo as veo


@pytest.fixture
def batch(tmp_path):
    reference = tmp_path / "reference.png"
    reference.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jPecAAAAASUVORK5CYII="
    ))
    path = tmp_path / "shots.csv"
    with path.open("w", newline="") as stream:
        csv.writer(stream).writerows([
            ("clip_id", "prompt", "reference"),
            ("phone", "Move phone over walnut desk", reference.name),
            ("laptop", "Move hand away from laptop", ""),
        ])
    out = tmp_path / "out"
    settings = {"tier": "Lite", "ratio": "9:16", "duration": "6s", "resolution": "720p"}
    shots, digest = veo.load_batch(path, settings)
    return ["--prompts", str(path), "--out", str(out)], out, digest, shots


class Composer:
    def __init__(self, prices=(7, 8), balance=100, catch_charge=True, finished=()):
        self.prices = iter(prices)
        self.remaining = balance
        self.catch_charge = catch_charge
        self.finished = set(finished)
        self.prepared = []
        self.submits = []

    def prepare(self, shot, settings):
        self.prepared.append(shot)
        return next(self.prices)

    def balance(self):
        return self.remaining

    def submit(self, price):
        self.submits.append(price)
        self.remaining -= price

    def charge_received(self, before, price):
        return self.catch_charge and self.remaining == before - price

    def show_history(self):
        pass

    def save_result(self, shot, destination):
        if shot.clip_id not in self.finished:
            return False
        destination.write_bytes(b"test video")
        return True


def fire(args, digest, cap=15, *extra):
    return [*args, "--fire", "--manifest-sha256", digest, "--max-credits", str(cap), *extra]


def states(out):
    with sqlite3.connect(out / "veo_queue.sqlite3") as db:
        return db.execute("SELECT clip_id, price, state FROM jobs ORDER BY rowid").fetchall()


def test_quote_reads_price_after_reference_and_never_submits(batch, capsys):
    args, out, _, _ = batch
    fake = Composer()
    assert veo.main([*args, "--quote"], adapter=fake) == 0
    assert [shot.reference is not None for shot in fake.prepared] == [True, False]
    assert fake.submits == [] and not out.exists()
    assert "TOTAL 15; available 100" in capsys.readouterr().out


def test_batch_cap_survives_resume(batch):
    args, out, digest, _ = batch
    first = Composer()
    assert veo.main(fire(args, digest, 14), adapter=first) == 3
    assert first.submits == [7]
    second = Composer(prices=(8,))
    assert veo.main(fire(args, digest, 14), adapter=second) == 3
    assert [shot.clip_id for shot in second.prepared] == ["laptop"]
    assert not second.submits
    assert states(out) == [("phone", 7, "accepted")]


def test_unconfirmed_submit_is_never_retried_and_can_be_harvested(batch):
    args, out, digest, _ = batch
    assert veo.main(fire(args, digest), adapter=Composer(catch_charge=False)) == 3
    assert states(out) == [("phone", 7, "reserved")]
    resume = Composer()
    assert veo.main(fire(args, digest), adapter=resume) == 3
    assert not resume.prepared and not resume.submits
    harvest = Composer(finished=("phone",))
    assert veo.main([*args, "--harvest"], adapter=harvest) == 0
    assert not harvest.submits
    assert (out / "phone.mp4").exists()
    assert states(out) == [("phone", 7, "done")]


def test_second_wave_reuses_ledger_and_queue_limit(batch):
    args, out, digest, _ = batch
    first = Composer()
    assert veo.main(fire(args, digest, 15, "--max-jobs", "1"), adapter=first) == 5
    assert first.submits == [7]
    assert veo.main([*args, "--harvest"], adapter=Composer(finished=("phone",))) == 0
    second = Composer(prices=(8,))
    assert veo.main(fire(args, digest, 15, "--max-jobs", "1"), adapter=second) == 5
    assert second.submits == [8]
    assert states(out) == [("phone", 7, "done"), ("laptop", 8, "accepted")]


def test_modified_frame_rejected_before_any_browser_action(batch):
    args, out, digest, shots = batch
    shots["phone"].reference.write_bytes(b"changed")
    fake = Composer()
    assert veo.main(fire(args, digest), adapter=fake) == 2
    assert not fake.prepared and not fake.submits and not out.exists()


def test_insufficient_balance_prevents_reservation(batch):
    args, out, digest, _ = batch
    fake = Composer(balance=6)
    assert veo.main(fire(args, digest), adapter=fake) == 3
    assert not fake.submits and states(out) == []


@pytest.mark.parametrize("bad", ["สร้าง", "สร้าง 0", "สร้าง 7.5", "ส่งเข้าคิว Unlimited 0", "สร้าง 7 12"])
def test_price_fail_closed(bad):
    with pytest.raises(veo.Refused):
        veo.paid_price(bad)


def test_batch_lock_refuses_second_writer(tmp_path):
    with veo.ledger_lock(tmp_path):
        with pytest.raises(veo.Refused, match="cannot lock"):
            with veo.ledger_lock(tmp_path):
                pytest.fail("simultaneous writer was admitted")


@pytest.mark.skipif(not os.environ.get("CHAMPA_TEST_CHROME"), reason="requires local Chrome")
def test_browser_composer_fixture_attaches_frame_and_quotes_without_submit(batch):
    from playwright.sync_api import sync_playwright

    _, _, _, shots = batch
    html = '''<button aria-label="จำปาและการใช้งาน">839</button>
    <button>วิดีโอ<span class="absolute"></span></button><button>Frame<span class="absolute"></span></button>
    <button>Google Veo 3.1</button><button class="shadow-sm">Lite</button>
    <button>9:16</button><button id="duration" onclick="options.hidden=false">4s</button>
    <div id="options" hidden><button onclick="duration.textContent='6s';options.hidden=true">6s</button></div>
    <button>720p</button><button title="Attach image" onclick="document.querySelector('input[type=file]').click()">📎</button>
    <input type="file" id="frame" hidden onchange="const reader=new FileReader();reader.onload=()=>{document.querySelector('#preview').src=reader.result;document.querySelector('#preview').hidden=false;document.querySelector('#price').textContent='9'};reader.readAsDataURL(this.files[0])">
    <img id="preview" width="12" height="12" hidden><textarea oninput="document.querySelector('#create').disabled=!this.value"></textarea>
    <button aria-label="สร้าง" id="create" disabled onclick="this.dataset.clicked='yes'">สร้าง<span id="price">7</span></button>'''
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["CHAMPA_TEST_CHROME"])
        page = browser.new_page()
        page.route(veo.COMPOSER_URL, lambda route: route.fulfill(body=html, content_type="text/html; charset=utf-8"))
        adapter = veo.VeoPage(page)
        settings = {"tier": "Lite", "ratio": "9:16", "duration": "6s", "resolution": "720p"}
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        try:
            assert adapter.prepare(shots["phone"], settings) == 9
        except Exception as error:
            raise AssertionError(page_errors) from error
        assert adapter.submit_button.get_attribute("data-clicked") is None
        assert adapter.prepare(shots["laptop"], settings) == 7
        with pytest.raises(Exception):
            adapter.submit(9)
        assert adapter.submit_button.get_attribute("data-clicked") is None
        browser.close()
