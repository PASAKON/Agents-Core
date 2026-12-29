"""VQC-1228 Append-Only Pre-Card Take-1 Prediction + Separate Outcomes/Growth CSVs.

Primary specs:
- /opt/MoonieXHQ/Work/vqc-1228/design-01a2bcef-v1/Human-Review.md
- /opt/MoonieXHQ/Work/vqc-1228/design-01a2bcef-v1/{prediction,outcomes,growth}.csv
- /opt/MoonieXHQ/Work/cgo-audit-283133/cgo-take1-prior-and-6d-attribution-spec-2026-12-29.md

Hard rules:
- prediction.csv is append-only (1 row BEFORE creating a /run clip review card).
- Never delete failed takes or reset n on revision.
- Cold-Start Null-Not-90%: when n < 10 verified non-empty Take-1 outcomes exist,
  probability="", uncertainty="", p_estimate=None, display_label="ยังประเมินไม่ได้".
- auto_pass_allowed=False, human_verify_required=True, empty_answer_counts_as_approval=False.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PREDICTION_HEADERS = (
    "work_id",
    "channel",
    "format",
    "template_revision",
    "module_revisions",
    "file_hash",
    "idea_by",
    "script_by",
    "hook_by",
    "edit_by",
    "audio_by",
    "render_by",
    "human_interventions",
    "pipeline_mode",
    "predicted_at_utc",
    "model_version",
    "cohort",
    "n",
    "probability",
    "uncertainty",
    "risks",
)

OUTCOMES_HEADERS = (
    "work_id",
    "file_hash",
    "take",
    "card_id",
    "reviewed_at_utc",
    "decision",
    "reason",
    "revision_notes",
)

GROWTH_HEADERS = (
    "work_id",
    "post_id",
    "channel",
    "posted_at",
    "window_hours",
    "topic",
    "script",
    "hook",
    "effect",
    "duration",
    "paid_spend",
    "views",
    "retention",
    "completion_rate",
    "attributed_sales",
    "attribution_method",
)

PIPELINE_MODES = ("autonomous_full", "human_assisted")
PIPELINE_MODE_LABELS_TH = {
    "autonomous_full": "ทำเองครบทุกขั้น",
    "human_assisted": "มีคนช่วยก่อนส่ง",
}
COLD_START_MIN_N = 10
COLD_START_DISPLAY = "ยังประเมินไม่ได้"
WILSON_Z_95 = 1.959963984540054

_PASS_DECISIONS = frozenset({"accept_unmodified", "approved_no_edit", "รับโดยไม่แก้", "approve_no_edit"})
_FAIL_DECISIONS = frozenset({"revise", "needs_revision", "แก้", "reject", "rejected", "ไม่รับ", "accept_with_edits"})
_EXCLUDED_DECISIONS = frozenset({"", "waiting", "pending", "expired", "cancelled", "canceled", "ยกเลิก"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class PredictionError(ValueError):
    """Raised when an append-only prediction/outcome/growth invariant is violated."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _norm_hash(file_hash: str) -> str:
    h = (file_hash or "").strip().lower()
    if not _SHA256_RE.fullmatch(h):
        raise PredictionError("file_hash must be a 64-char lowercase hex sha256")
    return h


def _read_csv_rows(path: Path, expected_headers: tuple[str, ...]) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != expected_headers:
            raise PredictionError(f"header mismatch in {path}: got {reader.fieldnames}, want {list(expected_headers)}")
        return [dict(row) for row in reader]


def _append_csv_row(path: Path, headers: tuple[str, ...], row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.is_file() or path.stat().st_size == 0
    if not write_header:
        with path.open("r", encoding="utf-8", newline="") as check_fh:
            first_line = csv.reader(check_fh)
            existing_header = tuple(next(first_line, ()))
        if existing_header != headers:
            raise PredictionError(f"header mismatch in {path}: got {existing_header}, want {list(headers)}")
    with path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(headers), extrasaction="raise")
        if write_header:
            writer.writeheader()
        writer.writerow({k: "" if row.get(k) is None else str(row[k]) for k in headers})
        fh.flush()
        os.fsync(fh.fileno())


def wilson_95(k: int, n: int) -> dict[str, Any]:
    """Compute 95% Wilson score interval for k passes out of n trials."""
    if n <= 0:
        raise PredictionError("wilson_95 requires n > 0")
    if k < 0 or k > n:
        raise PredictionError("wilson_95 requires 0 <= k <= n")
    z = WILSON_Z_95
    z2 = z * z
    phat = k / n
    denom = 1.0 + z2 / n
    center = (phat + z2 / (2.0 * n)) / denom
    margin = (z * math.sqrt((phat * (1.0 - phat) + z2 / (4.0 * n)) / n)) / denom
    low = max(0.0, center - margin)
    high = min(1.0, center + margin)
    return {
        "method": "wilson_95",
        "low": round(low, 4),
        "high": round(high, 4),
        "half_width": round((high - low) / 2.0, 4),
    }


def brier_score(pairs: list[tuple[float, int]]) -> float | None:
    """Mean squared error between predicted probabilities and binary outcomes (None if empty)."""
    if not pairs:
        return None
    total = 0.0
    for prob, outcome in pairs:
        if outcome not in (0, 1):
            raise PredictionError("brier_score outcome must be 0 or 1")
        p = float(prob)
        if not (0.0 <= p <= 1.0):
            raise PredictionError("brier_score probability must be in [0, 1]")
        total += (p - outcome) ** 2
    return round(total / len(pairs), 6)


def _classify_take1_outcome(decision: str, revision_notes: str) -> str:
    """Return 'pass' | 'fail' | 'excluded' per Human-Review.md Take-1 definition."""
    d = (decision or "").strip().lower()
    if d in _EXCLUDED_DECISIONS:
        return "excluded"
    if d in _PASS_DECISIONS:
        # Even a single requested edit makes Take 1 = 0!
        return "fail" if (revision_notes or "").strip() else "pass"
    if d in _FAIL_DECISIONS:
        return "fail"
    # Unknown non-empty answer fails closed as excluded (never counted as pass!).
    return "excluded"


def compute_take1_prior(
    predictions_rows: list[dict[str, str]],
    outcomes_rows: list[dict[str, str]],
    *,
    channel: str,
    fmt: str,
    template_revision: str,
    pipeline_mode: str,
    model_version: str,
    cohort: str = "",
    before_utc: str | None = None,
) -> dict[str, Any]:
    """Compute historical prior-only Take-1 pass rate for one exact cohort."""
    if pipeline_mode not in PIPELINE_MODES:
        raise PredictionError(f"pipeline_mode must be one of {PIPELINE_MODES}")

    norm_ch = (channel or "").strip().lower().lstrip("@")
    norm_fmt = (fmt or "").strip().lower()
    matching_preds: dict[tuple[str, str], dict[str, str]] = {}
    for p in predictions_rows:
        if (
            (p.get("channel") or "").strip().lower().lstrip("@") == norm_ch
            and (p.get("format") or "").strip().lower() == norm_fmt
            and (p.get("template_revision") or "").strip() == (template_revision or "").strip()
            and (p.get("pipeline_mode") or "").strip() == pipeline_mode
            and (p.get("model_version") or "").strip() == (model_version or "").strip()
            and (not cohort or (p.get("cohort") or "").strip() == cohort.strip())
        ):
            matching_preds[(p.get("work_id", ""), p.get("file_hash", ""))] = p

    k = 0
    n = 0
    excluded_waiting = 0
    excluded_cancelled = 0
    excluded_other = 0
    brier_pairs: list[tuple[float, int]] = []

    for o in outcomes_rows:
        key = (o.get("work_id", ""), o.get("file_hash", ""))
        if key not in matching_preds:
            continue
        if str(o.get("take") or "").strip() != "1":
            continue
        reviewed_at = (o.get("reviewed_at_utc") or "").strip()
        if before_utc and (not reviewed_at or reviewed_at >= before_utc):
            continue
        verdict = _classify_take1_outcome(o.get("decision", ""), o.get("revision_notes", ""))
        if verdict == "pass":
            k += 1
            n += 1
            pred_prob = (matching_preds[key].get("probability") or "").strip()
            if pred_prob != "":
                brier_pairs.append((float(pred_prob), 1))
        elif verdict == "fail":
            n += 1
            pred_prob = (matching_preds[key].get("probability") or "").strip()
            if pred_prob != "":
                brier_pairs.append((float(pred_prob), 0))
        else:
            d_low = (o.get("decision") or "").strip().lower()
            if d_low in ("cancelled", "canceled", "ยกเลิก"):
                excluded_cancelled += 1
            elif d_low in ("", "waiting", "pending", "expired"):
                excluded_waiting += 1
            else:
                excluded_other += 1

    excluded = {
        "waiting": excluded_waiting,
        "cancelled": excluded_cancelled,
        "other": excluded_other,
    }
    mode_th = PIPELINE_MODE_LABELS_TH[pipeline_mode]
    if n < COLD_START_MIN_N:
        return {
            "metric": "P(CEO_accept_take1_unmodified)",
            "version": model_version,
            "cohort": cohort,
            "k": k,
            "n": n,
            "p_estimate": None,
            "probability_csv": "",
            "uncertainty": None,
            "uncertainty_csv": "",
            "brier": brier_score(brier_pairs),
            "cold_start": True,
            "cold_start_reason": "no_verified_take1_sample_for_locked_version" if n == 0 else f"insufficient_verified_take1_sample_n={n}<{COLD_START_MIN_N}",
            "display_label": COLD_START_DISPLAY,
            "card_summary": f"Take 1 • {mode_th} • โอกาสผ่าน{COLD_START_DISPLAY} (n={n})",
            "excluded": excluded,
            "human_verify_required": True,
            "auto_pass_allowed": False,
            "empty_answer_counts_as_approval": False,
        }

    p_est = round(k / n, 4)
    ci = wilson_95(k, n)
    return {
        "metric": "P(CEO_accept_take1_unmodified)",
        "version": model_version,
        "cohort": cohort,
        "k": k,
        "n": n,
        "p_estimate": p_est,
        "probability_csv": f"{p_est:.4f}",
        "uncertainty": ci,
        "uncertainty_csv": f"wilson_95:{ci['low']:.4f}-{ci['high']:.4f}",
        "brier": brier_score(brier_pairs),
        "cold_start": False,
        "cold_start_reason": None,
        "display_label": (
            f"{p_est * 100:.1f}% (version={model_version}, n={n}, "
            f"uncertainty=95% CI {ci['low'] * 100:.1f}%-{ci['high'] * 100:.1f}%)"
        ),
        "card_summary": (
            f"Take 1 • {mode_th} • อัตรากลุ่ม {k}/{n} ({p_est * 100:.1f}%, "
            f"95% CI {ci['low'] * 100:.1f}%-{ci['high'] * 100:.1f}%)"
        ),
        "excluded": excluded,
        "human_verify_required": True,
        "auto_pass_allowed": False,
        "empty_answer_counts_as_approval": False,
    }


def append_prediction(
    prediction_csv: Path,
    outcomes_csv: Path,
    *,
    work_id: str,
    channel: str,
    fmt: str,
    template_revision: str,
    module_revisions: str,
    file_hash: str,
    idea_by: str,
    script_by: str,
    hook_by: str,
    edit_by: str,
    audio_by: str,
    render_by: str,
    human_interventions: str,
    pipeline_mode: str,
    model_version: str,
    cohort: str,
    risks: str,
    predicted_at_utc: str | None = None,
    override_probability: float | None = None,
) -> dict[str, Any]:
    """Append ONE immutable row to prediction.csv BEFORE creating a /run clip review card."""
    if not (work_id or "").strip():
        raise PredictionError("work_id is required")
    norm_hash = _norm_hash(file_hash)
    if pipeline_mode not in PIPELINE_MODES:
        raise PredictionError(f"pipeline_mode must be one of {PIPELINE_MODES}")

    existing_preds = _read_csv_rows(prediction_csv, PREDICTION_HEADERS)
    if any(r.get("work_id") == work_id.strip() and r.get("file_hash") == norm_hash for r in existing_preds):
        raise PredictionError(f"prediction already locked for ({work_id}, {norm_hash}); append-only")

    ts = (predicted_at_utc or _utc_now()).strip()
    existing_outcomes = _read_csv_rows(outcomes_csv, OUTCOMES_HEADERS)
    prior = compute_take1_prior(
        existing_preds,
        existing_outcomes,
        channel=channel,
        fmt=fmt,
        template_revision=template_revision,
        pipeline_mode=pipeline_mode,
        model_version=model_version,
        cohort=cohort,
        before_utc=ts,
    )

    # Hard Null-Not-90% guard: never allow hardcoded/guessed probability in cold start!
    if prior["cold_start"] and override_probability is not None:
        raise PredictionError(
            f"cold-start Null-Not-90%: cannot set probability={override_probability} when n={prior['n']} < {COLD_START_MIN_N}"
        )

    row = {
        "work_id": work_id.strip(),
        "channel": channel.strip().lower().lstrip("@"),
        "format": fmt.strip().lower(),
        "template_revision": template_revision.strip(),
        "module_revisions": module_revisions.strip(),
        "file_hash": norm_hash,
        "idea_by": idea_by.strip(),
        "script_by": script_by.strip(),
        "hook_by": hook_by.strip(),
        "edit_by": edit_by.strip(),
        "audio_by": audio_by.strip(),
        "render_by": render_by.strip(),
        "human_interventions": human_interventions.strip(),
        "pipeline_mode": pipeline_mode,
        "predicted_at_utc": ts,
        "model_version": model_version.strip(),
        "cohort": cohort.strip(),
        "n": prior["n"],
        "probability": prior["probability_csv"],
        "uncertainty": prior["uncertainty_csv"],
        "risks": risks.strip(),
    }
    _append_csv_row(prediction_csv, PREDICTION_HEADERS, row)
    return {"row": row, "prior": prior}


def append_outcome(
    outcomes_csv: Path,
    *,
    work_id: str,
    file_hash: str,
    take: int,
    card_id: str,
    decision: str,
    reason: str = "",
    revision_notes: str = "",
    reviewed_at_utc: str | None = None,
) -> dict[str, Any]:
    """Append a real CEO review outcome to outcomes.csv (never touches prediction.csv)."""
    if not (work_id or "").strip() or not (card_id or "").strip():
        raise PredictionError("work_id and card_id are required")
    if int(take) < 1:
        raise PredictionError("take must be >= 1")
    norm_hash = _norm_hash(file_hash)
    row = {
        "work_id": work_id.strip(),
        "file_hash": norm_hash,
        "take": int(take),
        "card_id": card_id.strip(),
        "reviewed_at_utc": (reviewed_at_utc or _utc_now()).strip(),
        "decision": (decision or "").strip(),
        "reason": (reason or "").strip(),
        "revision_notes": (revision_notes or "").strip(),
    }
    _append_csv_row(outcomes_csv, OUTCOMES_HEADERS, row)
    return row


def append_growth(
    growth_csv: Path,
    *,
    work_id: str,
    post_id: str,
    channel: str,
    posted_at: str,
    window_hours: int | str,
    topic: str,
    script: str,
    hook: str,
    effect: str,
    duration: str | float,
    paid_spend: str | float,
    views: str | int,
    retention: str,
    completion_rate: str,
    attributed_sales: str | int,
    attribution_method: str,
) -> dict[str, Any]:
    """Append post-publish attribution to growth.csv (never changes Take 1 or library)."""
    if not (work_id or "").strip() or not (post_id or "").strip():
        raise PredictionError("work_id and post_id are required")
    row = {
        "work_id": work_id.strip(),
        "post_id": post_id.strip(),
        "channel": channel.strip().lower().lstrip("@"),
        "posted_at": str(posted_at).strip(),
        "window_hours": str(window_hours).strip(),
        "topic": topic.strip(),
        "script": script.strip(),
        "hook": hook.strip(),
        "effect": effect.strip(),
        "duration": str(duration).strip(),
        "paid_spend": str(paid_spend).strip(),
        "views": str(views).strip(),
        "retention": str(retention).strip(),
        "completion_rate": str(completion_rate).strip(),
        "attributed_sales": str(attributed_sales).strip(),
        "attribution_method": attribution_method.strip(),
    }
    _append_csv_row(growth_csv, GROWTH_HEADERS, row)
    return row


def build_pre_submit_lock_block(
    prior: dict[str, Any],
    *,
    video_sha256: str,
    locked_at_utc: str | None = None,
    cgo_attribution_tags: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the CGO/CTO JSON pre_submit_take1_forecast contract block."""
    norm_hash = _norm_hash(video_sha256)
    return {
        "pre_submit_take1_forecast": {
            "metric": "P(CEO_accept_take1_unmodified)",
            "version": prior["version"],
            "n": prior["n"],
            "p_estimate": prior["p_estimate"],
            "uncertainty": prior["uncertainty"],
            "display_label": prior["display_label"],
            "cold_start": prior["cold_start"],
            "cold_start_reason": prior["cold_start_reason"],
            "human_verify_required": True,
            "auto_pass_allowed": False,
            "empty_answer_counts_as_approval": False,
            "video_sha256": norm_hash,
            "locked_at_utc": (locked_at_utc or _utc_now()).strip(),
        },
        "cgo_attribution_tags": dict(cgo_attribution_tags or {}),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="VQC-1228 append-only Take-1 prediction & outcome/growth CSVs")
    sub = p.add_subparsers(dest="cmd", required=True)

    pp = sub.add_parser("prior", help="compute prior-only Take-1 estimate for one cohort")
    pp.add_argument("--predictions", required=True)
    pp.add_argument("--outcomes", required=True)
    pp.add_argument("--channel", required=True)
    pp.add_argument("--format", dest="fmt", required=True)
    pp.add_argument("--template-revision", required=True)
    pp.add_argument("--pipeline-mode", required=True, choices=PIPELINE_MODES)
    pp.add_argument("--model-version", required=True)
    pp.add_argument("--cohort", default="")
    pp.add_argument("--before-utc", default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "prior":
        preds = _read_csv_rows(Path(args.predictions), PREDICTION_HEADERS)
        outs = _read_csv_rows(Path(args.outcomes), OUTCOMES_HEADERS)
        out = compute_take1_prior(
            preds,
            outs,
            channel=args.channel,
            fmt=args.fmt,
            template_revision=args.template_revision,
            pipeline_mode=args.pipeline_mode,
            model_version=args.model_version,
            cohort=args.cohort,
            before_utc=args.before_utc,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
