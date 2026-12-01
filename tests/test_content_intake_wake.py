from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import content_intake_wake as ciw  # noqa: E402


def _folder(root: Path, name: str, text: str, images=()) -> Path:
    f = root / name
    f.mkdir(parents=True)
    (f / "text.md").write_text(text + "\n", encoding="utf-8")
    (f / "meta.json").write_text(json.dumps({"images": list(images), "errors": []}), encoding="utf-8")
    (root / ".queue").mkdir(exist_ok=True)
    (root / ".queue" / f"{name}.json").write_text(json.dumps({"folder": str(f)}))
    return f


def test_one_letter_per_folder_then_marker_removed(tmp_path):
    f = _folder(tmp_path, "20261202-0900-ev1", "ทองร่วง 2%", ["image-1.png"])
    sent = []
    assert ciw.run(tmp_path, sender=lambda s, b: sent.append((s, b)) or True) == 0
    assert len(sent) == 1
    subject, body = sent[0]
    assert subject == "#content: ทองร่วง 2%"
    assert str(f) in body and "image-1.png" in body
    assert not list((tmp_path / ".queue").iterdir())


def test_failed_letter_moves_marker_to_retry_then_next_run_sends_it(tmp_path):
    _folder(tmp_path, "a", "x")
    assert ciw.run(tmp_path, sender=lambda s, b: False) == 1
    assert not list((tmp_path / ".queue").iterdir())  # the watched dir empties: no re-fire loop
    assert len(list((tmp_path / ".retry").iterdir())) == 1
    sent = []
    assert ciw.run(tmp_path, sender=lambda s, b: sent.append(s) or True) == 0
    assert sent == ["#content: x"] and not list((tmp_path / ".retry").iterdir())


def test_letter_kind_is_message_not_order():
    import inspect
    src = inspect.getsource(ciw.send)
    assert 'kind="message"' in src and "order" not in src and '"system", "content-intake"' in src


def test_marker_outside_root_is_refused(tmp_path):
    (tmp_path / ".queue").mkdir()
    (tmp_path / ".queue" / "x.json").write_text(json.dumps({"folder": "/etc"}))
    sent = []
    assert ciw.run(tmp_path, sender=lambda s, b: sent.append(s) or True) == 1
    assert sent == []


def test_no_queue_is_quiet(tmp_path):
    assert ciw.run(tmp_path / "missing", sender=lambda s, b: True) == 0
