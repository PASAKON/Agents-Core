#!/usr/bin/env python3
r"""Pre-render validator for episode_spec.json (10 mechanical checks, $0, seconds).

Catches the real defects measured across 18 historical MYPASAKON & BLACK LIQUIDITY episodes
BEFORE any render or paid API call starts:
  1. schema_valid         - validates against schemas/episode_spec.schema.json
  2. no_abs_os_paths      - rejects /Users/, /root/, C:\, D:\ for multi-host portability
  3. media_probe_ok       - ffprobe every clip (rejects 0-byte, missing moov, tiny dims, range overrun)
  4. native_fps_flag      - warns / flags non-30fps clips requiring CFR normalization
  5. unique_sources       - rejects duplicate source_sha256 with overlapping source_range_s
  6. single_preset_id     - enforces one presenter preset across every presenter_aroll beat
  7. privacy_verified     - requires privacy_verified_1fps=true on every screen_record beat
  8. cues_coverage        - rejects truncated transcripts (cues[-1].end < audio_dur - 0.5s)
  9. banned_and_link_scan - scans headlines/captions/cues/description for URLs, codes & client bans
 10. sfx_non_empty        - rejects episodes missing SFX (Q-20261220-0049-5a9c)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from tools.video_check_common import ffprobe_media, sha256_file

ROOT = Path(__file__).resolve().parents[1]
ABS_OS_RE = re.compile(r"(^/Users/|^/root/|^[A-Za-z]:\\|^[A-Za-z]:/)")
PATH_FIELDS = ("master_audio", "bgm_audio", "cues_file", "description_file", "partner_logo")


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _ranges_overlap(a: list[float], b: list[float]) -> bool:
    return max(float(a[0]), float(b[0])) < min(float(a[1]), float(b[1])) - 0.01


def _collect_text_fields(spec: dict[str, Any], base_dir: Path) -> list[tuple[str, str]]:
    texts: list[tuple[str, str]] = []
    for beat in spec.get("beats") or []:
        bid = beat.get("id", "?")
        for k in ("headline", "caption_emphasis"):
            v = beat.get(k)
            if isinstance(v, str) and v.strip():
                texts.append((f"beat:{bid}.{k}", v))
    cues_rel = spec.get("cues_file")
    if isinstance(cues_rel, str):
        cp = base_dir / cues_rel
        if cp.is_file():
            cues = _load_json(cp)
            rows = cues if isinstance(cues, list) else cues.get("cues") or cues.get("segments") or []
            for idx, row in enumerate(rows):
                t = row.get("text") if isinstance(row, dict) else None
                if isinstance(t, str) and t.strip():
                    texts.append((f"cues[{idx}]", t))
    desc_rel = spec.get("description_file")
    if isinstance(desc_rel, str):
        dp = base_dir / desc_rel
        if dp.is_file():
            texts.append(("description", dp.read_text(encoding="utf-8")))
    return texts


def validate_spec(
    spec_path: Path,
    root: Path | None = None,
    probe_media: bool = True,
    verify_hashes: bool = True,
) -> dict[str, Any]:
    repo_root = (root or ROOT).resolve()
    base_dir = spec_path.resolve().parent
    spec = _load_json(spec_path)
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def err(code: str, msg: str) -> None:
        errors.append({"code": code, "message": msg})

    def warn(code: str, msg: str) -> None:
        warnings.append({"code": code, "message": msg})

    # 1. Schema validation
    schema_path = repo_root / "schemas" / "episode_spec.schema.json"
    try:
        import jsonschema  # type: ignore
        schema = _load_json(schema_path)
        jsonschema.validate(spec, schema)
    except Exception as exc:
        err("schema_invalid", str(exc).splitlines()[0])

    channel = spec.get("channel") or "mypasakon"
    brand_path = repo_root / "config" / "channels" / channel / "BRAND_LOCK.json"
    brand = _load_json(brand_path) if brand_path.is_file() else {}

    # 2. No hardcoded OS absolute paths (multi-host portability)
    all_paths: list[tuple[str, str]] = []
    for k in PATH_FIELDS:
        v = spec.get(k)
        if isinstance(v, str) and v:
            all_paths.append((k, v))
    for i, ev in enumerate(spec.get("sfx_events") or []):
        if isinstance(ev.get("sfx_path"), str) and ev["sfx_path"]:
            all_paths.append((f"sfx_events[{i}].sfx_path", ev["sfx_path"]))
    for i, fe in enumerate(spec.get("flow_edits") or []):
        for k in ("orig", "edited"):
            if isinstance(fe.get(k), str) and fe[k]:
                all_paths.append((f"flow_edits[{i}].{k}", fe[k]))
    for b in spec.get("beats") or []:
        if isinstance(b.get("source"), str) and b["source"]:
            all_paths.append((f"beat:{b.get('id', '?')}.source", b["source"]))
    for field, val in all_paths:
        if ABS_OS_RE.match(val):
            err("no_abs_os_paths", f"{field} uses host-specific path: {val}")

    # 10. SFX presence guard (check early too)
    if not (spec.get("sfx_events") or []):
        err("sfx_non_empty", "sfx_events is empty — every episode requires peak-aligned SFX")

    # 3/4/5/6/7. Beat checks
    seen_ranges: dict[str, list[tuple[str, list[float]]]] = {}
    master_preset = spec.get("presenter_preset_id")
    for b in spec.get("beats") or []:
        bid = b.get("id", "?")
        rng = b.get("source_range_s") or [0.0, 0.0]
        if len(rng) == 2 and float(rng[1]) <= float(rng[0]):
            err("bad_source_range", f"beat:{bid} source_range_s invalid: {rng}")
        if float(b.get("end_s", 0)) <= float(b.get("start_s", 0)):
            err("bad_timeline_range", f"beat:{bid} end_s <= start_s")

        stype = b.get("source_type")
        if stype == "presenter_aroll":
            pid = b.get("preset_id")
            if pid and master_preset and pid != master_preset:
                err("single_preset_id", f"beat:{bid} preset_id={pid} != {master_preset}")
        if stype == "screen_record" and not b.get("privacy_verified_1fps", False):
            err("privacy_verified", f"beat:{bid} is screen_record without privacy_verified_1fps=true")

        src_sha = b.get("source_sha256")
        if isinstance(src_sha, str) and src_sha and stype != "motion_canvas":
            prev_list = seen_ranges.setdefault(src_sha, [])
            for prev_id, prev_rng in prev_list:
                if _ranges_overlap(prev_rng, rng):
                    err("unique_sources", f"beat:{bid} duplicates {prev_id} (sha={src_sha[:12]} range={rng} vs {prev_rng})")
            prev_list.append((bid, rng))

        if stype == "motion_canvas":
            continue
        src_rel = b.get("source")
        if isinstance(src_rel, str) and not ABS_OS_RE.match(src_rel):
            sp = base_dir / src_rel
            if verify_hashes and sp.is_file() and src_sha:
                actual_sha = sha256_file(sp)
                if actual_sha != src_sha:
                    err("source_sha256_mismatch", f"beat:{bid} {src_rel} sha256 mismatch")
            if probe_media:
                try:
                    info = ffprobe_media(sp)
                    if not info["has_video"]:
                        err("media_probe_ok", f"beat:{bid} {src_rel} has no video stream")
                    if info["width"] < 360 or info["height"] < 360:
                        err("media_probe_ok", f"beat:{bid} {src_rel} too small: {info['width']}x{info['height']}")
                    if info["duration_s"] > 0 and float(rng[1]) > info["duration_s"] + 0.05:
                        err("media_probe_ok", f"beat:{bid} {src_rel} range end {rng[1]}s > dur {info['duration_s']:.2f}s")
                    if info["fps"] and abs(info["fps"] - 30.0) > 0.2:
                        warn("native_fps_normalize", f"beat:{bid} {src_rel} is {info['fps']}fps (engine normalizes CFR 30fps)")
                except ValueError as exc:
                    err("media_probe_ok", f"beat:{bid}: {exc}")

    # 8. Cues coverage vs master_audio duration
    audio_rel = spec.get("master_audio")
    cues_rel = spec.get("cues_file")
    if isinstance(cues_rel, str) and not ABS_OS_RE.match(cues_rel):
        cp = base_dir / cues_rel
        if not cp.is_file():
            err("cues_coverage", f"missing cues_file: {cues_rel}")
        elif probe_media and isinstance(audio_rel, str) and not ABS_OS_RE.match(audio_rel):
            ap = base_dir / audio_rel
            try:
                audio_dur = ffprobe_media(ap)["duration_s"]
                cues = _load_json(cp)
                rows = cues if isinstance(cues, list) else cues.get("cues") or cues.get("segments") or []
                if not rows:
                    err("cues_coverage", "cues_file contains no segments")
                else:
                    last_end = max(float(r.get("end", r.get("t1", 0.0))) for r in rows if isinstance(r, dict))
                    if audio_dur > 0 and last_end < audio_dur - 0.5:
                        err("cues_coverage", f"cues end at {last_end:.2f}s < audio {audio_dur:.2f}s (-0.5s tolerance)")
            except ValueError as exc:
                err("media_probe_ok", f"master_audio: {exc}")

    # 9. Banned words, partner links, and TikTok hashtag rule
    banned_patterns = list(brand.get("global_banned_patterns") or ["https?://", r"bit\.ly"])
    client_bans = [w for w in (spec.get("client_banned_words") or []) if w.strip()]
    texts = _collect_text_fields(spec, base_dir)
    for loc, txt in texts:
        for pat in banned_patterns:
            if re.search(pat, txt, re.IGNORECASE):
                err("banned_link_pattern", f"{loc} matches banned pattern {pat!r}")
        for word in client_bans:
            if word.lower() in txt.lower():
                err("client_banned_word", f"{loc} contains banned client word {word!r}")
        if loc == "description":
            tags = re.findall(r"#[^\s#]+", txt)
            cap = int((brand.get("hashtags") or {}).get("ai_cap", 4))
            slot1 = (brand.get("hashtags") or {}).get("slot_1")
            if re.search(r"#[^\s#]+#", txt):
                err("glued_hashtags", "description contains glued hashtags (missing space between #tags)")
            if len(tags) > cap:
                err("hashtag_cap", f"description has {len(tags)} #tags > AI cap {cap}")
            if slot1 and tags and tags[0].lower() != slot1.lower():
                err("hashtag_slot1", f"description tag #1 is {tags[0]!r}, expected {slot1!r}")

    return {
        "ok": not errors,
        "spec": str(spec_path),
        "channel": channel,
        "episode_id": spec.get("episode_id"),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spec", required=True, help="Path to episode_spec.json")
    ap.add_argument("--root", default=None, help="Override repo root (for tests)")
    ap.add_argument("--no-probe", action="store_true", help="Skip ffprobe media checks (schema/text only)")
    ap.add_argument("--no-hash", action="store_true", help="Skip sha256 verification of source files")
    ap.add_argument("--out", default=None, help="Write JSON report here")
    args = ap.parse_args(argv)

    res = validate_spec(
        Path(args.spec),
        root=Path(args.root) if args.root else None,
        probe_media=not args.no_probe,
        verify_hashes=not args.no_hash,
    )
    text = json.dumps(res, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
