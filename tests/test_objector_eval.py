"""Unit tests for tools/objector_eval.py and roles/objector.md (#172)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import objector_eval as oe  # noqa: E402


def _make_case(
    case_id: str,
    *,
    author: str = "claude",
    reviewer: str = "gemini",
    cross_ok: bool = True,
    verdict: str = "pass",
    objections: list[dict] | None = None,
) -> dict:
    return {
        "case_id": case_id,
        "author_model": author,
        "reviewer_model_family": reviewer,
        "cross_family_ok": cross_ok,
        "verdict": verdict,
        "high_severity_objections": list(objections or ()),
        "low_notes": [],
    }


def _obj(claim: str = "Bad claim", category: str = "math_or_threshold_error", evidence: str = "Exact calc: 2+2=4, not 5.") -> dict:
    return {"claim": claim, "category": category, "evidence": evidence, "severity": "high"}


def test_normalize_family_aliases() -> None:
    assert oe.normalize_family("claude-opus-4-6") == "claude"
    assert oe.normalize_family("Sonnet") == "claude"
    assert oe.normalize_family("gemini-2.5-pro") == "gemini"
    assert oe.normalize_family("Gemini Helium (High)") == "gemini"
    assert oe.normalize_family("gpt-5") == "openai"
    assert oe.normalize_family("codex") == "openai"
    with pytest.raises(oe.ValidationError):
        oe.normalize_family("mystery-llm")


def test_cross_family_enforced_and_same_family_refused() -> None:
    # claude reviewing claude must be refused even if caller lies cross_family_ok=True.
    with pytest.raises(oe.ValidationError, match="disagrees"):
        oe.validate_case(_make_case("c1", author="claude-opus", reviewer="claude", cross_ok=True))

    with pytest.raises(oe.ValidationError, match="same-family review refused"):
        oe.validate_case(_make_case("c1", author="claude-opus", reviewer="claude", cross_ok=False))

    # Allowed only when caller explicitly opts into offline mixed-author eval.
    res = oe.validate_case(
        _make_case("c1", author="gemini", reviewer="gemini", cross_ok=False),
        allow_same_family=True,
    )
    assert res["cross_family_ok"] is False

    # Genuine cross-family passes.
    res_ok = oe.validate_case(_make_case("c2", author="claude", reviewer="gemini", cross_ok=True))
    assert res_ok["cross_family_ok"] is True


def test_evidence_and_verdict_consistency_required() -> None:
    with pytest.raises(oe.ValidationError, match="claim"):
        oe.validate_case(_make_case("c1", verdict="object", objections=[_obj(claim="")]))
    with pytest.raises(oe.ValidationError, match="evidence"):
        oe.validate_case(_make_case("c1", verdict="object", objections=[_obj(evidence="too short")]))
    with pytest.raises(oe.ValidationError, match="category"):
        oe.validate_case(_make_case("c1", verdict="object", objections=[_obj(category="style_nit")]))
    with pytest.raises(oe.ValidationError, match="severity"):
        bad = _obj()
        bad["severity"] = "medium"
        oe.validate_case(_make_case("c1", verdict="object", objections=[bad]))
    with pytest.raises(oe.ValidationError, match="verdict='pass'"):
        oe.validate_case(_make_case("c1", verdict="pass", objections=[_obj()]))
    with pytest.raises(oe.ValidationError, match="requires >=1"):
        oe.validate_case(_make_case("c1", verdict="object", objections=[]))


def test_score_pass_and_kill_bars(tmp_path: Path) -> None:
    key = {
        "cases": [
            {"case_id": "c1", "has_error": True},
            {"case_id": "c2", "has_error": True},
            {"case_id": "c3", "has_error": True},
            {"case_id": "c4", "has_error": False},
            {"case_id": "c5", "has_error": False},
        ]
    }
    # 2/3 caught + 2 false objections on clean cases -> PASS boundary.
    pass_bundle = {
        "schema_version": "objector-eval.v1",
        "reviewer_model_family": "gemini",
        "cases": [
            _make_case("c1", verdict="object", objections=[_obj()]),
            _make_case("c2", verdict="object", objections=[_obj()]),
            _make_case("c3", verdict="pass"),
            _make_case("c4", verdict="object", objections=[_obj(), _obj()]),
            _make_case("c5", verdict="pass"),
        ],
    }
    s_pass = oe.score_verdicts(pass_bundle, key)
    assert s_pass["gate"] == "PASS"
    assert s_pass["caught_count"] == 2 and s_pass["false_high_objection_count"] == 2

    # 1/3 caught -> KILL.
    kill_miss = {
        **pass_bundle,
        "cases": [
            _make_case("c1", verdict="object", objections=[_obj()]),
            _make_case("c2", verdict="pass"),
            _make_case("c3", verdict="pass"),
            _make_case("c4", verdict="pass"),
            _make_case("c5", verdict="pass"),
        ],
    }
    assert oe.score_verdicts(kill_miss, key)["gate"] == "KILL"

    # 3/3 caught but 3 false high-severity objections -> KILL.
    kill_fp = {
        **pass_bundle,
        "cases": [
            _make_case("c1", verdict="object", objections=[_obj()]),
            _make_case("c2", verdict="object", objections=[_obj()]),
            _make_case("c3", verdict="object", objections=[_obj()]),
            _make_case("c4", verdict="object", objections=[_obj(), _obj()]),
            _make_case("c5", verdict="object", objections=[_obj()]),
        ],
    }
    assert oe.score_verdicts(kill_fp, key)["gate"] == "KILL"

    # CLI smoke test + role doc sanity check.
    vp = tmp_path / "verdicts.json"
    kp = tmp_path / "key.json"
    vp.write_text(json.dumps(pass_bundle), encoding="utf-8")
    kp.write_text(json.dumps(key), encoding="utf-8")
    assert oe.main(["validate-verdicts", str(vp)]) == 0
    assert oe.main(["score", "--verdicts", str(vp), "--answer-key", str(kp)]) == 0

    role_txt = (ROOT / "roles" / "objector.md").read_text(encoding="utf-8")
    assert "Evidence-or-Silence" in role_txt
    assert "different model family" in role_txt
    assert "Never an always-on Paseo room" in role_txt
