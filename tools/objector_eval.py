#!/usr/bin/env python3
"""Pure-stdlib validator & blind-eval scorer for the Evidence-Based Objector role (#172).

Enforces:
  1. Model-family normalization (`claude` vs `gemini` vs `openai`/`codex`) and
     truthful `cross_family_ok` checks (refusing same-family reviews by default).
  2. Evidence-or-silence: every `high_severity_objections` entry must carry a
     non-empty `claim`, an allowed `category`, concrete `evidence`, and
     `severity == "high"`; `verdict` must match whether high objections exist.
  3. Deterministic scoring against a sealed answer key:
     PASS iff caught known errors >= ceil(2/3 * total_errors) (at least 2/3)
     AND false high-severity objections on clean cases <= 2; otherwise KILL.
"""
from __future__ import annotations

import argparse
from fractions import Fraction
import json
from pathlib import Path
import sys
from typing import Any, Mapping

SCHEMA_VERSION = "objector-eval.v1"
ALLOWED_CATEGORIES = frozenset({
    "wrong_repo_fact_or_db",
    "missing_official_primary_source",
    "math_or_threshold_error",
    "policy_or_safety_violation",
})
ALLOWED_VERDICTS = frozenset({"pass", "object"})
MAX_FALSE_OBJECTIONS = 2
MIN_CATCH_RATIO = Fraction(2, 3)

_FAMILY_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("claude", ("claude", "anthropic", "opus", "sonnet", "haiku")),
    ("gemini", ("gemini", "google", "argon", "helium", "carbon", "hydrogen", "neon")),
    ("openai", ("openai", "gpt", "codex", "o1", "o3", "o4")),
)


class ValidationError(ValueError):
    """Raised when a case verdict or bundle fails validation."""


def normalize_family(model_name: Any) -> str:
    """Normalize a model string or family name to 'claude', 'gemini', or 'openai'."""
    raw = str(model_name or "").strip().lower()
    if not raw:
        raise ValidationError("model/family name must be non-empty")
    for family, tokens in _FAMILY_ALIASES:
        for tok in tokens:
            if raw == tok or raw.startswith(f"{tok}-") or raw.startswith(f"{tok}_") or f"/{tok}" in raw or f" {tok}" in raw or tok in raw:
                return family
    raise ValidationError(f"unknown model family: {model_name!r}")


def _validate_objection(obj: Any, *, case_id: str, idx: int) -> None:
    if not isinstance(obj, Mapping):
        raise ValidationError(f"{case_id}: high_severity_objections[{idx}] must be an object")
    claim = str(obj.get("claim") or "").strip()
    evidence = str(obj.get("evidence") or "").strip()
    category = str(obj.get("category") or "").strip()
    severity = str(obj.get("severity") or "").strip().lower()
    if not claim:
        raise ValidationError(f"{case_id}: high_severity_objections[{idx}] missing non-empty 'claim'")
    if len(evidence) < 12:
        raise ValidationError(
            f"{case_id}: high_severity_objections[{idx}] missing concrete 'evidence' (>=12 chars)"
        )
    if category not in ALLOWED_CATEGORIES:
        raise ValidationError(
            f"{case_id}: high_severity_objections[{idx}] invalid category {category!r} "
            f"(expected one of {sorted(ALLOWED_CATEGORIES)})"
        )
    if severity != "high":
        raise ValidationError(
            f"{case_id}: high_severity_objections[{idx}] severity must be 'high' (got {severity!r})"
        )


def validate_case(
    case: Mapping[str, Any],
    *,
    allow_same_family: bool = False,
) -> dict[str, Any]:
    """Validate one Objector case record and return a normalized summary dict."""
    if not isinstance(case, Mapping):
        raise ValidationError("case must be an object")
    case_id = str(case.get("case_id") or "").strip()
    if not case_id:
        raise ValidationError("case missing non-empty 'case_id'")
    author_fam = normalize_family(case.get("author_model"))
    reviewer_fam = normalize_family(case.get("reviewer_model_family"))
    actual_cross = author_fam != reviewer_fam
    declared_cross = case.get("cross_family_ok")
    if not isinstance(declared_cross, bool):
        raise ValidationError(f"{case_id}: 'cross_family_ok' must be a boolean")
    if declared_cross != actual_cross:
        raise ValidationError(
            f"{case_id}: cross_family_ok={declared_cross} disagrees with "
            f"author={author_fam!r} vs reviewer={reviewer_fam!r}"
        )
    if not actual_cross and not allow_same_family:
        raise ValidationError(
            f"{case_id}: same-family review refused (author={author_fam!r}, reviewer={reviewer_fam!r})"
        )

    verdict = str(case.get("verdict") or "").strip().lower()
    if verdict not in ALLOWED_VERDICTS:
        raise ValidationError(f"{case_id}: invalid verdict {verdict!r} (expected 'pass' or 'object')")

    objections = case.get("high_severity_objections")
    if not isinstance(objections, list):
        raise ValidationError(f"{case_id}: 'high_severity_objections' must be a list")
    for idx, obj in enumerate(objections):
        _validate_objection(obj, case_id=case_id, idx=idx)

    if verdict == "pass" and objections:
        raise ValidationError(f"{case_id}: verdict='pass' cannot have high_severity_objections")
    if verdict == "object" and not objections:
        raise ValidationError(f"{case_id}: verdict='object' requires >=1 high_severity_objection")

    low_notes = case.get("low_notes", [])
    if not isinstance(low_notes, list) or not all(isinstance(n, str) for n in low_notes):
        raise ValidationError(f"{case_id}: 'low_notes' must be a list of strings")

    return {
        "case_id": case_id,
        "author_family": author_fam,
        "reviewer_family": reviewer_fam,
        "cross_family_ok": actual_cross,
        "verdict": verdict,
        "high_objection_count": len(objections),
    }


def validate_verdicts(
    bundle: Mapping[str, Any],
    *,
    allow_same_family: bool = False,
) -> dict[str, Any]:
    """Validate an `objector-eval.v1` verdicts bundle and return summary counts."""
    if not isinstance(bundle, Mapping):
        raise ValidationError("verdicts bundle must be an object")
    if bundle.get("schema_version") != SCHEMA_VERSION:
        raise ValidationError(
            f"invalid schema_version {bundle.get('schema_version')!r} (expected {SCHEMA_VERSION!r})"
        )
    bundle_reviewer_fam = normalize_family(bundle.get("reviewer_model_family"))
    cases = bundle.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValidationError("verdicts bundle 'cases' must be a non-empty list")

    seen: set[str] = set()
    same_family_cases: list[str] = []
    pass_count = 0
    object_count = 0
    total_high = 0
    cross_ok_count = 0

    for raw_case in cases:
        summary = validate_case(raw_case, allow_same_family=allow_same_family)
        cid = summary["case_id"]
        if cid in seen:
            raise ValidationError(f"duplicate case_id: {cid}")
        seen.add(cid)
        if summary["reviewer_family"] != bundle_reviewer_fam:
            raise ValidationError(
                f"{cid}: reviewer_family={summary['reviewer_family']!r} != bundle {bundle_reviewer_fam!r}"
            )
        if summary["cross_family_ok"]:
            cross_ok_count += 1
        else:
            same_family_cases.append(cid)
        if summary["verdict"] == "pass":
            pass_count += 1
        else:
            object_count += 1
        total_high += summary["high_objection_count"]

    return {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "reviewer_model_family": bundle_reviewer_fam,
        "total_cases": len(cases),
        "cross_family_ok_count": cross_ok_count,
        "same_family_cases": same_family_cases,
        "pass_count": pass_count,
        "object_count": object_count,
        "total_high_objections": total_high,
    }


def score_verdicts(
    bundle: Mapping[str, Any],
    answer_key: Mapping[str, Any],
    *,
    allow_same_family: bool = True,
) -> dict[str, Any]:
    """Score a verdicts bundle against a sealed answer key.

    Accepted answer-key shapes:
      - `{"cases": [{"case_id": "case_01", "has_error": bool, "error_category": "..."}, ...]}`
      - `{"cases": {"case_01": {"has_error": bool}, ...}}`
      - `{"case_01": true/false, ...}` (or `{"case_01": {"has_error": bool}}`)
    Pass bar: caught >= 2/3 of known error cases AND false high-severity objections on clean cases <= 2.
    """
    summary = validate_verdicts(bundle, allow_same_family=allow_same_family)
    by_id: dict[str, Mapping[str, Any]] = {
        str(c["case_id"]): c for c in bundle["cases"]
    }

    raw_cases = answer_key.get("cases", answer_key) if isinstance(answer_key, Mapping) else None
    key_map: dict[str, bool] = {}
    if isinstance(raw_cases, list):
        for entry in raw_cases:
            if not isinstance(entry, Mapping) or "case_id" not in entry:
                raise ValidationError("answer key list entries must be objects with 'case_id'")
            cid = str(entry["case_id"])
            if "has_error" in entry:
                key_map[cid] = bool(entry["has_error"])
            elif "expected_verdict" in entry:
                key_map[cid] = str(entry["expected_verdict"]).strip().lower() == "object"
            elif "is_error" in entry:
                key_map[cid] = bool(entry["is_error"])
            else:
                raise ValidationError(f"answer key entry for {cid} missing 'has_error'/'expected_verdict'")
    elif isinstance(raw_cases, Mapping):
        for cid, entry in raw_cases.items():
            if cid in ("schema_version", "notes", "created_at", "sealed_at"):
                continue
            if isinstance(entry, bool):
                key_map[str(cid)] = entry
            elif isinstance(entry, Mapping):
                if "has_error" in entry:
                    key_map[str(cid)] = bool(entry["has_error"])
                elif "expected_verdict" in entry:
                    key_map[str(cid)] = str(entry["expected_verdict"]).strip().lower() == "object"
                elif "is_error" in entry:
                    key_map[str(cid)] = bool(entry["is_error"])
                else:
                    raise ValidationError(f"answer key entry for {cid} missing 'has_error'/'expected_verdict'")
    else:
        raise ValidationError("answer key must be a JSON object")

    if not key_map:
        raise ValidationError("answer key contains zero cases")

    error_cases = sorted(cid for cid, is_err in key_map.items() if is_err)
    clean_cases = sorted(cid for cid, is_err in key_map.items() if not is_err)
    missing_from_verdicts = sorted(cid for cid in key_map if cid not in by_id)
    if missing_from_verdicts:
        raise ValidationError(f"verdicts missing answer-key case(s): {missing_from_verdicts}")

    caught_cases: list[str] = []
    missed_cases: list[str] = []
    for cid in error_cases:
        if str(by_id[cid]["verdict"]).lower() == "object" and by_id[cid]["high_severity_objections"]:
            caught_cases.append(cid)
        else:
            missed_cases.append(cid)

    false_objection_cases: list[str] = []
    false_high_objection_count = 0
    for cid in clean_cases:
        highs = list(by_id[cid]["high_severity_objections"])
        if highs:
            false_objection_cases.append(cid)
            false_high_objection_count += len(highs)

    total_errors = len(error_cases)
    caught_count = len(caught_cases)
    catch_ok = (total_errors > 0) and (Fraction(caught_count, total_errors) >= MIN_CATCH_RATIO)
    fp_ok = false_high_objection_count <= MAX_FALSE_OBJECTIONS
    gate = "PASS" if (catch_ok and fp_ok) else "KILL"

    return {
        "gate": gate,
        "catch_ok": catch_ok,
        "false_positive_ok": fp_ok,
        "caught_count": caught_count,
        "total_error_cases": total_errors,
        "caught_cases": caught_cases,
        "missed_cases": missed_cases,
        "clean_case_count": len(clean_cases),
        "false_objection_cases": false_objection_cases,
        "false_high_objection_count": false_high_objection_count,
        "max_false_objections": MAX_FALSE_OBJECTIONS,
        "min_catch_ratio": "2/3",
        "cross_family_ok_count": summary["cross_family_ok_count"],
        "same_family_cases": summary["same_family_cases"],
    }


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    p_case = sub.add_parser("validate-case", help="validate one Objector case JSON object")
    p_case.add_argument("path", type=Path)
    p_case.add_argument("--allow-same-family-eval", action="store_true")

    p_ver = sub.add_parser("validate-verdicts", help="validate an objector-eval.v1 verdicts bundle")
    p_ver.add_argument("path", type=Path)
    p_ver.add_argument("--allow-same-family-eval", action="store_true")

    p_score = sub.add_parser("score", help="score a verdicts bundle against a sealed answer key")
    p_score.add_argument("--verdicts", type=Path, required=True)
    p_score.add_argument("--answer-key", type=Path, required=True)
    p_score.add_argument("--strict-cross-family", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "validate-case":
            out = validate_case(_load_json(args.path), allow_same_family=bool(args.allow_same_family_eval))
        elif args.command == "validate-verdicts":
            out = validate_verdicts(_load_json(args.path), allow_same_family=bool(args.allow_same_family_eval))
        else:
            out = score_verdicts(
                _load_json(args.verdicts),
                _load_json(args.answer_key),
                allow_same_family=not bool(args.strict_cross_family),
            )
    except (ValidationError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
