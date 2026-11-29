import csv
import hashlib
from decimal import Decimal
from uuid import UUID

import pytest

from tools import fal_veo_broll as runner


@pytest.fixture
def batch(tmp_path):
    path = tmp_path / "batch.csv"
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["clip_id", "first_frame", "reference_sha256", "motion_prompt"])
        for index in range(10):
            name = f"shot-{index}"
            image = runner.PNG_SIGNATURE + bytes([index])
            (tmp_path / f"{name}.png").write_bytes(image)
            writer.writerow([name, f"{name}.png", hashlib.sha256(image).hexdigest(), f"Animate {name}"])
    return path


def test_prices_before_network_and_resumes_without_duplicate_requests(batch, monkeypatch):
    submitted = []

    def queue(url, key, body=None):
        if body is not None:
            assert url == runner.fal.QUEUE + runner.ENDPOINT
            assert all(body[k] == v for k, v in runner.SETTINGS.items())
            assert body["image_url"].startswith("data:image/png;base64,")
            submitted.append(body["image_url"])
            return {"request_id": str(UUID(int=len(submitted)))}
        if url.endswith("/status"):
            return {"status": "COMPLETED"}
        return {"video": {"url": "https://v3.fal.media/mocked.mp4"}}

    def download(url, path):
        path.write_bytes(b"\x00\x00\x00\x18ftyp")

    monkeypatch.setattr(runner, "DISK_MIN", 0)
    monkeypatch.setattr(runner.fal, "fetch_key", lambda: "test-key")
    monkeypatch.setattr(runner.fal, "http_json", queue)
    monkeypatch.setattr(runner.fal, "download", download)
    assert runner.run(batch, Decimal("1.79"), True) == 3
    assert submitted == []
    assert runner.run(batch, Decimal("1.80"), True) == 0
    assert len(set(submitted)) == len(submitted) == 10
    assert len(list((batch.parent / "renders").glob("*.mp4"))) == 10
    assert runner.run(batch, Decimal("1.80"), True) == 0
    assert len(submitted) == 10


def test_unknown_submission_stays_reserved(batch, monkeypatch):
    def disconnect(*args):
        raise OSError("connection dropped after submission")

    monkeypatch.setattr(runner, "DISK_MIN", 0)
    monkeypatch.setattr(runner.fal, "fetch_key", lambda: "test-key")
    monkeypatch.setattr(runner.fal, "http_json", disconnect)
    with pytest.raises(OSError):
        runner.run(batch, Decimal("1.80"), True)
    with pytest.raises(ValueError, match="unresolved paid request"):
        runner.run(batch, Decimal("1.80"), True)


def test_altered_frame_is_rejected_before_network(batch, monkeypatch):
    def network_unexpected():
        pytest.fail("must validate the frame before looking up credentials")

    (batch.parent / "shot-3.png").write_bytes(runner.PNG_SIGNATURE + b"oops")
    monkeypatch.setattr(runner.fal, "fetch_key", network_unexpected)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        runner.run(batch, Decimal("1.80"), True)
