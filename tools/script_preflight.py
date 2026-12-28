#!/usr/bin/env python3
"""Deterministic YAML-driven pre-TTS & public-caption gate (Q-20261228-1118-c6b2).

Zero volatile wordlists, pronouns, thresholds, or DBA rules live in this file;
everything is loaded from `config/creative/script-preflight.yaml` and
`config/creative/edit-templates.yaml` (Q-20261226-0206-ca69 rule 4).

Stdlib + PyYAML only (no other project imports) so `tools/cmo_daily_grant.py`
can guard this file directly without pulling in extra modules.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "creative" / "script-preflight.yaml"

E_INTEL_MISSING = "E_INTEL_MISSING"
E_INTEL_STALE = "E_INTEL_STALE"
E_AVOID_RULE_VIOLATION = "E_AVOID_RULE_VIOLATION"
E_VOICE_PRONOUN = "E_VOICE_PRONOUN"
E_AI_SLOP = "E_AI_SLOP"
E_COMPLIANCE = "E_COMPLIANCE"
E_DBA_ANCHOR_MISSING = "E_DBA_ANCHOR_MISSING"
E_CAPTION_INTERNAL_LEAK = "E_CAPTION_INTERNAL_LEAK"

EXIT_OK = 0
EXIT_REFUSED = 2


@dataclass(frozen=True)
class Violation:
    code: str
    message: str
    line: int | None = None
    match: str | None = None


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    channel: str
    violations: list[Violation]
    receipt: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "channel": self.channel,
            "error_codes": sorted({v.code for v in self.violations}),
            "violations": [asdict(v) for v in self.violations],
            "receipt": self.receipt,
        }


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_receipt_sha(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "receipt_sha256"}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(raw)


def _load_structured(path: Path) -> tuple[dict[str, Any], bytes]:
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        data = yaml.safe_load(text)
    if data is None:
        return {}, raw
    if not isinstance(data, dict):
        raise ValueError(f"{path} root must be a mapping")
    return data, raw


def load_config(config_path: Path | str | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    cfg, _ = _load_structured(path)
    # Merge canonical edit-templates registry if present.
    tpl_rel = cfg.get("edit_templates_path")
    if isinstance(tpl_rel, str) and tpl_rel.strip():
        tpl_path = Path(tpl_rel)
        if not tpl_path.is_absolute():
            # Resolve relative to repo root implied by config path (<repo>/config/creative/...).
            repo_guess = path.resolve().parent.parent.parent
            cand = repo_guess / tpl_path
            tpl_path = cand if cand.is_file() else (ROOT / tpl_path)
        if tpl_path.is_file():
            tpl_data, _ = _load_structured(tpl_path)
            if isinstance(tpl_data.get("edit_templates"), dict) and not cfg.get("allowed_edit_templates"):
                cfg["allowed_edit_templates"] = list(tpl_data["edit_templates"].keys())
            if isinstance(tpl_data.get("script_patterns"), dict) and not cfg.get("allowed_script_patterns"):
                cfg["allowed_script_patterns"] = list(tpl_data["script_patterns"].keys())
            cfg["_template_registry"] = tpl_data
    return cfg


def is_enforced_in_cmo_grant(config_path: Path | str | None = None) -> bool:
    path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    if not path.is_file():
        return False
    cfg = load_config(path)
    return bool(cfg.get("enforce_in_cmo_grant", False))


def _parse_iso_dt(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day, tzinfo=dt.timezone.utc)
    s = str(value or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _extract_avoid_rules(intel: dict[str, Any], channel: str) -> tuple[set[str], set[str], list[str]]:
    banned_templates: set[str] = set()
    banned_patterns: set[str] = set()
    banned_hooks: list[str] = []

    raw = intel.get("avoid_rules")
    if not raw:
        return banned_templates, banned_patterns, banned_hooks

    def _ingest_bucket(bucket: dict[str, Any]) -> None:
        ch_filter = bucket.get("channel")
        if ch_filter and str(ch_filter).strip().lower() not in ("all", "*", channel.lower()):
            return
        for t in bucket.get("banned_templates") or []:
            banned_templates.add(str(t).strip())
        for p in bucket.get("banned_patterns") or []:
            banned_patterns.add(str(p).strip())
        for h in bucket.get("banned_hook_phrases") or []:
            hs = str(h).strip()
            if hs:
                banned_hooks.append(hs)

    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                _ingest_bucket(entry)
    elif isinstance(raw, dict):
        # Support either flat keys or per-channel/global sub-dicts.
        if any(k in raw for k in ("banned_templates", "banned_patterns", "banned_hook_phrases")):
            _ingest_bucket(raw)
        for key in ("global", "all", channel):
            sub = raw.get(key)
            if isinstance(sub, dict):
                _ingest_bucket(sub)
            elif isinstance(sub, list):
                for entry in sub:
                    if isinstance(entry, dict):
                        _ingest_bucket(entry)

    return banned_templates, banned_patterns, banned_hooks


def _extract_anchor_assets(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(_extract_anchor_assets(item))
        return out
    if isinstance(value, dict):
        for k in ("asset_id", "asset", "id"):
            if value.get(k):
                return _extract_anchor_assets(value[k])
        if value.get("assets"):
            return _extract_anchor_assets(value["assets"])
    return []


def validate_caption_internal_tags(
    caption: str,
    *,
    config_path: Path | str | None = None,
    cfg: dict[str, Any] | None = None,
) -> list[Violation]:
    conf = cfg if cfg is not None else load_config(config_path)
    patterns = conf.get("caption_banned_internal_patterns") or []
    violations: list[Violation] = []
    if not caption:
        return violations
    for lineno, line in enumerate(caption.splitlines(), 1):
        for pat in patterns:
            pat_s = str(pat)
            if not pat_s:
                continue
            m = re.search(pat_s, line, flags=re.IGNORECASE)
            if m:
                violations.append(
                    Violation(
                        code=E_CAPTION_INTERNAL_LEAK,
                        message=f"caption contains banned internal tag matching /{pat_s}/",
                        line=lineno,
                        match=m.group(0),
                    )
                )
    return violations


def _scan_text_block(
    text: str,
    *,
    pronouns: list[str],
    comp_pats: list[str],
    cfg: dict[str, Any],
    banned_hook_phrases: list[str] | None = None,
    label: str = "script",
) -> list[Violation]:
    violations: list[Violation] = []
    glyphs = [str(g) for g in (cfg.get("social_banned_glyphs") or []) if str(g)]
    ai_phrases = [str(p) for p in (cfg.get("global_banned_ai_phrases") or []) if str(p)]
    ai_regexes = [str(r) for r in (cfg.get("global_banned_ai_regex") or []) if str(r)]
    link_pats = [str(r) for r in (cfg.get("public_banned_link_patterns") or []) if str(r)]
    hooks = banned_hook_phrases or []

    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        low = line.lower()

        for glyph in glyphs:
            if glyph in line:
                violations.append(
                    Violation(
                        code=E_AI_SLOP,
                        message=f"{label} contains banned social glyph: {glyph!r}",
                        line=lineno,
                        match=glyph,
                    )
                )

        for phrase in ai_phrases:
            if phrase.lower() in low:
                violations.append(
                    Violation(
                        code=E_AI_SLOP,
                        message=f"banned AI phrase: {phrase!r}",
                        line=lineno,
                        match=phrase,
                    )
                )

        for rx in ai_regexes:
            m = re.search(rx, line, flags=re.IGNORECASE)
            if m:
                violations.append(
                    Violation(
                        code=E_AI_SLOP,
                        message=f"banned AI pattern /{rx}/",
                        line=lineno,
                        match=m.group(0),
                    )
                )

        for rx in link_pats:
            m = re.search(rx, line, flags=re.IGNORECASE)
            if m:
                violations.append(
                    Violation(
                        code=E_COMPLIANCE,
                        message=f"public link/code ban (ALL_Rules_HumanVoice Rule 7) matching /{rx}/",
                        line=lineno,
                        match=m.group(0),
                    )
                )

        for pron in pronouns:
            if pron in line:
                violations.append(
                    Violation(
                        code=E_VOICE_PRONOUN,
                        message=f"forbidden pronoun/particle for {label}: {pron!r}",
                        line=lineno,
                        match=pron,
                    )
                )

        for rx in comp_pats:
            m = re.search(rx, line, flags=re.IGNORECASE)
            if m:
                violations.append(
                    Violation(
                        code=E_COMPLIANCE,
                        message=f"compliance violation matching /{rx}/",
                        line=lineno,
                        match=m.group(0),
                    )
                )

        for hook in hooks:
            if hook.lower() in low:
                violations.append(
                    Violation(
                        code=E_AVOID_RULE_VIOLATION,
                        message=f"matches active CGO avoid_rule hook phrase: {hook!r}",
                        line=lineno,
                        match=hook,
                    )
                )

    return violations


def _scan_script_lines(
    script_text: str,
    channel_cfg: dict[str, Any],
    cfg: dict[str, Any],
    banned_hook_phrases: list[str],
) -> list[Violation]:
    pronouns = [str(p) for p in (channel_cfg.get("forbidden_pronouns") or []) if str(p)]
    comp_pats = [str(r) for r in (channel_cfg.get("compliance_banned_patterns") or []) if str(r)]
    return _scan_text_block(
        script_text,
        pronouns=pronouns,
        comp_pats=comp_pats,
        cfg=cfg,
        banned_hook_phrases=banned_hook_phrases,
        label="script",
    )


def validate_caption_human_voice(
    caption: str,
    channel_cfg: dict[str, Any],
    cfg: dict[str, Any],
) -> list[Violation]:
    """Validate public caption for internal tags, 13 social glyphs, AI-slop, Rule 7 links, and caption pronouns."""
    violations = validate_caption_internal_tags(caption, cfg=cfg)
    cap_pronouns = [
        str(p)
        for p in (channel_cfg.get("caption_forbidden_pronouns") or channel_cfg.get("forbidden_pronouns") or [])
        if str(p)
    ]
    comp_pats = [str(r) for r in (channel_cfg.get("compliance_banned_patterns") or []) if str(r)]
    violations.extend(
        _scan_text_block(
            caption,
            pronouns=cap_pronouns,
            comp_pats=comp_pats,
            cfg=cfg,
            label="caption",
        )
    )
    return violations


def check_preflight(
    *,
    channel: str,
    script_path: Path,
    meta_path: Path,
    latest_intel_path: Path | None = None,
    require_intel: bool = False,
    caption: str | None = None,
    config_path: Path | str | None = None,
    now: dt.datetime | None = None,
) -> PreflightResult:
    cfg = load_config(config_path)
    ch = channel.strip().lower()
    channels = cfg.get("channels") or {}
    if ch not in channels:
        return PreflightResult(
            ok=False,
            channel=ch,
            violations=[Violation(code=E_INTEL_MISSING, message=f"unknown channel {ch!r}; expected one of {sorted(channels)}")],
        )
    channel_cfg = channels[ch]
    violations: list[Violation] = []

    script_bytes = script_path.read_bytes()
    script_text = script_bytes.decode("utf-8")
    meta, meta_bytes = _load_structured(meta_path)

    # Resolve latest.yaml path
    if latest_intel_path is not None:
        intel_path = Path(latest_intel_path)
    else:
        rel_intel = str(cfg.get("latest_intel_path") or "state/cgo/daily-intel/latest.yaml")
        intel_path = Path(rel_intel) if Path(rel_intel).is_absolute() else (ROOT / rel_intel)

    max_age_h = float(cfg.get("latest_intel_max_age_hours", 36))
    ref_now = now or dt.datetime.now(dt.timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=dt.timezone.utc)

    intel_data: dict[str, Any] = {}
    if not intel_path.is_file():
        if require_intel:
            violations.append(Violation(code=E_INTEL_MISSING, message=f"latest intel file missing: {intel_path}"))
    else:
        intel_data, _ = _load_structured(intel_path)
        gen_dt = _parse_iso_dt(intel_data.get("generated_at"))
        if gen_dt is None:
            gen_dt = dt.datetime.fromtimestamp(intel_path.stat().st_mtime, tz=dt.timezone.utc)
        age_h = (ref_now - gen_dt).total_seconds() / 3600.0
        if age_h > max_age_h:
            violations.append(
                Violation(
                    code=E_INTEL_STALE,
                    message=f"latest intel is stale ({age_h:.1f}h > {max_age_h:g}h): {intel_path}",
                )
            )

    # Check meta citation fields
    allowed_templates = {str(x).strip() for x in (cfg.get("allowed_edit_templates") or [])}
    allowed_patterns = {str(x).strip() for x in (cfg.get("allowed_script_patterns") or [])}
    allowed_slots = {str(x).strip() for x in (cfg.get("allowed_slot_types") or ["experiment", "organic"])}

    intel_date = str(meta.get("intel_date") or "").strip()
    if not intel_date:
        violations.append(Violation(code=E_INTEL_MISSING, message="meta missing intel_date"))

    edit_tpl = str(meta.get("edit_template_id") or "").strip()
    if not edit_tpl or (allowed_templates and edit_tpl not in allowed_templates):
        violations.append(
            Violation(
                code=E_INTEL_MISSING,
                message=f"meta edit_template_id {edit_tpl!r} missing or not in {sorted(allowed_templates)}",
            )
        )

    script_pat = str(meta.get("script_pattern_id") or "").strip()
    if not script_pat or (allowed_patterns and script_pat not in allowed_patterns):
        violations.append(
            Violation(
                code=E_INTEL_MISSING,
                message=f"meta script_pattern_id {script_pat!r} missing or not in {sorted(allowed_patterns)}",
            )
        )

    slot_type = str(meta.get("slot_type") or "").strip().lower()
    if slot_type not in allowed_slots:
        violations.append(
            Violation(
                code=E_INTEL_MISSING,
                message=f"meta slot_type {slot_type!r} must be one of {sorted(allowed_slots)}",
            )
        )
    elif slot_type == "experiment":
        if not str(meta.get("exp_id") or "").strip() or not str(meta.get("arm") or "").strip():
            violations.append(
                Violation(
                    code=E_INTEL_MISSING,
                    message="meta slot_type=experiment requires both exp_id and arm",
                )
            )

    # Check CGO avoid_rules
    banned_templates, banned_patterns, banned_hooks = _extract_avoid_rules(intel_data, ch)
    if edit_tpl and edit_tpl in banned_templates:
        violations.append(
            Violation(
                code=E_AVOID_RULE_VIOLATION,
                message=f"edit_template_id {edit_tpl!r} is banned by active avoid_rules for {ch}",
                match=edit_tpl,
            )
        )
    if script_pat and script_pat in banned_patterns:
        violations.append(
            Violation(
                code=E_AVOID_RULE_VIOLATION,
                message=f"script_pattern_id {script_pat!r} is banned by active avoid_rules for {ch}",
                match=script_pat,
            )
        )

    # Scan script text
    violations.extend(_scan_script_lines(script_text, channel_cfg, cfg, banned_hooks))

    # Check 3 mandatory AI Influencer DBA anchors
    mandatory_anchors = [str(a).strip() for a in (channel_cfg.get("mandatory_dba_anchors") or [])]
    allowed_assets = {str(a).strip() for a in (channel_cfg.get("allowed_dba_assets") or [])}
    declared = meta.get("dba_anchors")
    if not isinstance(declared, dict):
        violations.append(
            Violation(
                code=E_DBA_ANCHOR_MISSING,
                message=f"meta.dba_anchors must be a mapping containing {mandatory_anchors}",
            )
        )
    else:
        for anchor in mandatory_anchors:
            assets = _extract_anchor_assets(declared.get(anchor))
            if not assets:
                violations.append(
                    Violation(
                        code=E_DBA_ANCHOR_MISSING,
                        message=f"missing mandatory DBA anchor {anchor!r} for {ch}",
                        match=anchor,
                    )
                )
            elif allowed_assets:
                bad = [a for a in assets if a not in allowed_assets]
                if bad:
                    violations.append(
                        Violation(
                            code=E_DBA_ANCHOR_MISSING,
                            message=f"DBA anchor {anchor!r} uses invalid asset id(s) {bad} for {ch}; allowed={sorted(allowed_assets)}",
                            match=",".join(bad),
                        )
                    )

    # Optional public caption internal-tag + Human Voice + Rule 7 link + caption pronoun check
    if caption is not None:
        violations.extend(validate_caption_human_voice(caption, channel_cfg, cfg))

    if violations:
        return PreflightResult(ok=False, channel=ch, violations=violations, receipt=None)

    receipt: dict[str, Any] = {
        "version": 1,
        "status": "pass",
        "channel": ch,
        "script_path": str(script_path.resolve()),
        "script_sha256": _sha256_bytes(script_bytes),
        "meta_sha256": _sha256_bytes(meta_bytes),
        "intel_date": intel_date,
        "edit_template_id": edit_tpl,
        "script_pattern_id": script_pat,
        "slot_type": slot_type,
        "checked_at": ref_now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    receipt["receipt_sha256"] = _canonical_receipt_sha(receipt)
    return PreflightResult(ok=True, channel=ch, violations=[], receipt=receipt)


def verify_receipt(
    receipt_path: Path | str,
    *,
    expected_channel: str | None = None,
    expected_script_sha256: str | None = None,
    expected_script_path: Path | str | None = None,
) -> dict[str, Any]:
    path = Path(receipt_path)
    if not path.is_file():
        raise ValueError(f"preflight receipt missing: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("preflight receipt must be a JSON object")
    if data.get("status") != "pass":
        raise ValueError(f"preflight receipt status must be 'pass', got {data.get('status')!r}")
    sig = str(data.get("receipt_sha256") or "").strip().lower()
    if not sig or sig != _canonical_receipt_sha(data):
        raise ValueError("preflight receipt integrity hash mismatch")
    if expected_channel and str(data.get("channel") or "").strip().lower() != expected_channel.strip().lower():
        raise ValueError(f"preflight receipt channel {data.get('channel')!r} != expected {expected_channel!r}")
    if expected_script_sha256:
        rec_sha = str(data.get("script_sha256") or "").strip().lower()
        if rec_sha != expected_script_sha256.strip().lower():
            raise ValueError("preflight receipt script_sha256 mismatch")
    if expected_script_path:
        sp = Path(expected_script_path)
        if not sp.is_file():
            raise ValueError(f"script_path in job not found: {sp}")
        actual_sha = _sha256_bytes(sp.read_bytes())
        rec_sha = str(data.get("script_sha256") or "").strip().lower()
        if rec_sha != actual_sha:
            raise ValueError("preflight receipt does not match current script_path bytes")
    return data


def _read_caption_arg(caption_arg: str | None) -> str | None:
    if caption_arg is None:
        return None
    p = Path(caption_arg)
    if p.is_file():
        return p.read_text(encoding="utf-8")
    return caption_arg


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check", help="Validate script, meta, intel, DBA anchors, and optional caption")
    chk.add_argument("--channel", required=True, help="Channel id (e.g. black_liquidity, mypasakon, jadetally)")
    chk.add_argument("--script", required=True, type=Path, help="Path to SCRIPT.tsv / .md / .txt")
    chk.add_argument("--meta", required=True, type=Path, help="Path to episode metadata .json or .yaml")
    chk.add_argument("--latest-intel", type=Path, default=None, help="Override latest.yaml path")
    chk.add_argument("--require-intel", action="store_true", help="Fail with E_INTEL_MISSING if latest.yaml absent")
    chk.add_argument("--caption", default=None, help="Optional caption text or path to caption file")
    chk.add_argument("--write-receipt", type=Path, default=None, help="Write signed pass receipt JSON here")
    chk.add_argument("--config", type=Path, default=None, help="Override script-preflight.yaml path")
    chk.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    if args.cmd != "check":
        return EXIT_REFUSED

    res = check_preflight(
        channel=args.channel,
        script_path=args.script,
        meta_path=args.meta,
        latest_intel_path=args.latest_intel,
        require_intel=bool(args.require_intel),
        caption=_read_caption_arg(args.caption),
        config_path=args.config,
    )

    if res.ok and args.write_receipt and res.receipt is not None:
        args.write_receipt.parent.mkdir(parents=True, exist_ok=True)
        tmp = args.write_receipt.parent / f".{args.write_receipt.name}.tmp-{os.getpid()}"
        tmp.write_text(json.dumps(res.receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, args.write_receipt)

    if args.as_json:
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
    elif res.ok:
        print(f"PASS {res.channel} intel={res.receipt['intel_date']} sha={res.receipt['script_sha256'][:12]}")
    else:
        for v in res.violations:
            loc = f" line {v.line}" if v.line is not None else ""
            print(f"{v.code}{loc}: {v.message}", file=sys.stderr)
    return EXIT_OK if res.ok else EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
