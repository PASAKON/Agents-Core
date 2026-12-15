from __future__ import annotations

from pathlib import Path
import subprocess


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check-post-text.sh"


def _run_gate(*args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )


def test_social_mode_passes_clean_thai_and_english(tmp_path: Path) -> None:
    draft = tmp_path / "clean.txt"
    draft.write_text(
        "ลองเอา AI จับพอร์ตจริงครบ 8 เดือน สิ่งที่ต่างคือตอนกราฟสวนแล้วมันไม่หลอนตามเรา\n"
        'Original story, animated with AI. Read the "checklist" below...\n',
        encoding="utf-8",
    )
    res = _run_gate(str(draft))
    assert res.returncode == 0
    assert "ผ่าน" in res.stdout


def test_social_mode_rejects_em_dash_guillemets_and_curly_quotes() -> None:
    for sample in (
        "ผมลอง 6 เทค — ผ่านแค่เทคเดียว\n",
        "ดูเต็มเรื่อง «ตบผิดคน» คืนนี้\n",
        "He said \u201cthe project is on track\u201d\n",
    ):
        res = _run_gate("-", stdin_text=sample)
        assert res.returncode == 1
        assert "ไม่ผ่าน" in res.stdout


def test_formal_mode_allows_curly_quotes_and_numeric_endash_but_rejects_guillemets_and_clause_dashes() -> None:
    clean_formal = (
        "ข้อ 1. ใบเสนอราคาเลขที่ QT2026-04 ระยะเวลาส่งมอบ 10\u201315 วันทำการ "
        "ตามสัญญา \u201cบริการผลิตสื่อวิดีโอ\u201d ปี 2026\u20132027\n"
    )
    res_ok = _run_gate("--mode", "formal", "-", stdin_text=clean_formal)
    assert res_ok.returncode == 0
    assert "ผ่าน" in res_ok.stdout

    # Clause-joining en-dash with spaces must still fail in formal mode
    res_bad_endash = _run_gate("--mode", "formal", "-", stdin_text="บริษัทฯ ขอแจ้งราคา \u2013 ตามรายละเอียดด้านล่าง\n")
    assert res_bad_endash.returncode == 1

    # Em-dash and guillemets remain strictly banned in formal mode
    res_bad_em = _run_gate("--mode", "formal", "-", stdin_text="The package — valued at $1,000 — includes two revisions.\n")
    assert res_bad_em.returncode == 1

    res_bad_guil = _run_gate("--mode", "formal", "-", stdin_text="เรื่อง «ลูกคิดประเมินฟ้า» ตอนที่ 1\n")
    assert res_bad_guil.returncode == 1


def test_bilingual_ai_slop_warnings_and_strict_warn_flag() -> None:
    sloppy = (
        "ในยุคที่ AI เปลี่ยนโลก นี่ไม่ใช่แค่เครื่องมือ แต่เป็นกุญแจสำคัญ\n"
        "Let's dive into this seamless game-changer to unlock your potential.\n"
    )
    res_warn = _run_gate("-", stdin_text=sloppy)
    assert res_warn.returncode == 0
    assert "[WARN]" in res_warn.stdout
    assert "TH Staged opener" in res_warn.stdout
    assert "EN AI trope word" in res_warn.stdout

    res_strict = _run_gate("--strict-warn", "-", stdin_text=sloppy)
    assert res_strict.returncode == 1
    assert "ไม่ผ่าน" in res_strict.stdout


def test_thai_misspellings_always_fail_with_the_fix_and_correct_words_pass() -> None:
    # COO review 2026-12-16 (task-14ef9234): อย่าพึ่ง -> อย่าเพิ่ง and ทับมือ -> พักมือ, a hard fail in both modes.
    for mode in ("social", "formal"):
        res = _run_gate("--mode", mode, "-", stdin_text="ทองลากแรงแบบนี้อย่าพึ่งรีบสวนนะครับ\n")
        assert res.returncode == 1 and "อย่าเพิ่ง" in res.stdout and "ไม่ผ่าน" in res.stdout
        res = _run_gate("--mode", mode, "-", stdin_text="ช่วงนี้ตลาดเงียบ ทับมือรอจังหวะก่อนนะครับ\n")
        assert res.returncode == 1 and "พักมือ" in res.stdout
    # the corrected spellings and the correct words that contain the wrong ones still pass
    for ok in ("อย่าเพิ่งรีบสวนนะครับ", "พักมือรอจังหวะก่อนนะครับ", "อย่าพึ่งพาคำแนะนำคนอื่นอย่างเดียว",
               "วางมือทับมือแล้วนั่งรอ"):
        res = _run_gate("-", stdin_text=ok + "\n")
        assert res.returncode == 0, (ok, res.stdout)
    # the report names the line, so a long post shows where the wrong spelling is
    res = _run_gate("-", stdin_text="บรรทัดแรกปกติ\nบรรทัดสองอย่าพึ่งออกไม้\n")
    assert res.returncode == 1 and "2:บรรทัดสองอย่าพึ่งออกไม้" in res.stdout
