#!/usr/bin/env python3
"""Evidence-only structured Video Defect Ledger (#92 / #114, 1:1 with CGO schema).

Closed 10-code enum, strict validation (no vague evidence, no round > 3, real compare.json required),
and ADR 0026 summary (`distinct_clips >= 2` -> `adr_0026_ready=True`). Pure Python stdlib (zero cv2 dep).

Subcommands:
    log     --clip-id S1 --channel black_liquidity --round 1 --defect-code MISS_CUT ...
    summary [--ledger <path>] [--format json|md]
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import datetime as dt
import json
from pathlib import Path
import sys
from typing import Any

DEFAULT_LEDGER = Path("state/cgo/edit-defect-ledger.jsonl")
DEFECT_CODES = (
    "MISS_CUT",
    "FROZEN_FRAME",
    "TEXT_POS_OVERLAP",
    "FONT_STYLE_COLOR",
    "BG_LAYER_MISSING",
    "TIMING_SYNC",
    "MOTION_EASING",
    "SAFE_ZONE_CROP",
    "AUDIO_LUFS_SFX",
    "OTHER",
)
VALID_ROUNDS = (1, 2, 3)
MIN_TEXT_LEN = 10


def _read_compare_metrics(compare_json: Path) -> dict[str, Any]:
    if not compare_json.is_file():
        raise ValueError(f"compare.json not found: {compare_json}")
    try:
        data = json.loads(compare_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid compare.json ({compare_json}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"compare.json must be a JSON object: {compare_json}")
    qg = data.get("quality_gate") if isinstance(data.get("quality_gate"), dict) else {}
    vd = data.get("visual_diff") if isinstance(data.get("visual_diff"), dict) else {}
    ca = data.get("cut_alignment") if isinstance(data.get("cut_alignment"), dict) else {}

    sim = qg.get("visual_similarity_pct", vd.get("overall_similarity_pct"))
    edge = qg.get("edge_corr", vd.get("overall_edge_corr"))
    cut_pct = qg.get("cut_match_pct")
    if cut_pct is None and isinstance(ca.get("orig_count"), int) and isinstance(ca.get("matched_count"), int):
        oc = ca["orig_count"]
        cut_pct = round(100.0 * ca["matched_count"] / oc, 2) if oc > 0 else 100.0
    if sim is None:
        raise ValueError(f"compare.json missing visual_similarity_pct / overall_similarity_pct: {compare_json}")
    return {
        "visual_similarity_pct": round(float(sim), 2),
        "cut_match_pct": round(float(cut_pct), 2) if cut_pct is not None else None,
        "edge_corr": round(float(edge), 4) if edge is not None else None,
    }


def log_defect(
    *,
    ledger_path: Path,
    clip_id: str,
    channel: str,
    round_num: int,
    defect_code: str,
    shot_id: str,
    t_start_s: float,
    t_end_s: float,
    compare_json: Path,
    measured_evidence: str,
    fix_applied: str,
    skill_name: str = "",
    skill_rule_candidate: str = "",
) -> dict[str, Any]:
    if int(round_num) not in VALID_ROUNDS:
        raise ValueError(f"round must be one of {VALID_ROUNDS}, got {round_num}")
    code = defect_code.strip().upper()
    if code not in DEFECT_CODES:
        raise ValueError(f"unknown defect_code {defect_code!r}; allowed={DEFECT_CODES}")
    ev = (measured_evidence or "").strip()
    fx = (fix_applied or "").strip()
    if len(ev) < MIN_TEXT_LEN:
        raise ValueError(f"measured_evidence must be concrete (>= {MIN_TEXT_LEN} chars), got {len(ev)}")
    if len(fx) < MIN_TEXT_LEN:
        raise ValueError(f"fix_applied must be concrete (>= {MIN_TEXT_LEN} chars), got {len(fx)}")
    if float(t_end_s) < float(t_start_s):
        raise ValueError(f"t_end_s ({t_end_s}) < t_start_s ({t_start_s})")

    metrics = _read_compare_metrics(Path(compare_json))
    row: dict[str, Any] = {
        "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "clip_id": clip_id.strip(),
        "channel": channel.strip(),
        "round": int(round_num),
        "defect_code": code,
        "shot_id": shot_id.strip(),
        "t_start_s": round(float(t_start_s), 3),
        "t_end_s": round(float(t_end_s), 3),
        "compare_json_path": str(compare_json),
        "metrics": metrics,
        "measured_evidence": ev,
        "fix_applied": fx,
        "skill_name": skill_name.strip(),
        "skill_rule_candidate": skill_rule_candidate.strip(),
    }
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def summarize_ledger(ledger_path: Path) -> list[dict[str, Any]]:
    if not ledger_path.is_file():
        return []
    groups: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {"total_occurrences": 0, "clips": set(), "shots": []}
    )
    for raw in ledger_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        row = json.loads(line)
        key = (str(row.get("channel") or "external"), str(row.get("defect_code") or "OTHER"))
        g = groups[key]
        g["total_occurrences"] += 1
        cid = str(row.get("clip_id") or "")
        if cid:
            g["clips"].add(cid)
        sid = str(row.get("shot_id") or "")
        tag = f"{cid}:{sid}" if (cid and sid) else (sid or cid)
        if tag and tag not in g["shots"] and len(g["shots"]) < 5:
            g["shots"].append(tag)

    out: list[dict[str, Any]] = []
    for (channel, code), g in sorted(groups.items(), key=lambda kv: (-len(kv[1]["clips"]), -kv[1]["total_occurrences"], kv[0])):
        n_clips = len(g["clips"])
        out.append({
            "channel": channel,
            "defect_code": code,
            "total_occurrences": g["total_occurrences"],
            "distinct_clips": n_clips,
            "sample_shots": g["shots"],
            "adr_0026_ready": n_clips >= 2,
        })
    return out


def format_summary_md(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "No defects recorded.\n"
    lines = [
        "| Channel | Defect Code | Occurrences | Distinct Clips | ADR 0026 Ready | Sample Shots |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        shots = ", ".join(r["sample_shots"]) if r["sample_shots"] else "-"
        lines.append(
            f"| `{r['channel']}` | `{r['defect_code']}` | `{r['total_occurrences']}` | "
            f"`{r['distinct_clips']}` | `{'YES' if r['adr_0026_ready'] else 'NO'}` | `{shots}` |"
        )
    return "\n".join(lines) + "\n"


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    pl = sub.add_parser("log", help="append 1 validated defect row to JSONL ledger")
    pl.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    pl.add_argument("--clip-id", required=True)
    pl.add_argument("--channel", required=True)
    pl.add_argument("--round", dest="round_num", type=int, required=True)
    pl.add_argument("--defect-code", required=True)
    pl.add_argument("--shot-id", required=True)
    pl.add_argument("--t-start-s", type=float, required=True)
    pl.add_argument("--t-end-s", type=float, required=True)
    pl.add_argument("--compare-json", type=Path, required=True)
    pl.add_argument("--measured-evidence", required=True)
    pl.add_argument("--fix-applied", required=True)
    pl.add_argument("--skill-name", default="")
    pl.add_argument("--skill-rule-candidate", default="")

    ps = sub.add_parser("summary", help="group ledger by (channel, defect_code) with ADR 0026 readiness")
    ps.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    ps.add_argument("--format", choices=("json", "md"), default="json")

    args = ap.parse_args(argv)
    if args.command == "log":
        row = log_defect(
            ledger_path=args.ledger,
            clip_id=args.clip_id,
            channel=args.channel,
            round_num=args.round_num,
            defect_code=args.defect_code,
            shot_id=args.shot_id,
            t_start_s=args.t_start_s,
            t_end_s=args.t_end_s,
            compare_json=args.compare_json,
            measured_evidence=args.measured_evidence,
            fix_applied=args.fix_applied,
            skill_name=args.skill_name,
            skill_rule_candidate=args.skill_rule_candidate,
        )
        print(json.dumps(row, ensure_ascii=False))
        return 0
    rows = summarize_ledger(args.ledger)
    if args.format == "md":
        sys.stdout.write(format_summary_md(rows))
    else:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
