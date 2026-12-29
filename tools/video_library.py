"""VQC-1228 4-Class Video Asset Library & 4-Layer Fail-Closed Permission Gate.

Primary spec: /opt/MoonieXHQ/Work/vqc-1228/design-01a2bcef-v1/Human-Review.md
Secondary spec: /opt/MoonieXHQ/Work/cgo-audit-283133/cgo-take1-prior-and-6d-attribution-spec-2026-12-29.md

Zero new Video Design QC rules live here — this module only manages versioned
library entries, revision pinning/rollback, and strict 4-layer permission checks.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ASSET_CLASSES = ("template", "module", "sfx", "transition")
FORMATS = ("9x16", "16x9")
STATUSES = ("proposed", "approved", "retired")
MODULE_KINDS = ("fixed", "movable", "reusable_style")
TRANSITION_KINDS = ("global_standard", "channel_themed")
GLOBAL_STANDARD_TRANSITIONS = {
    "cut": "Cut",
    "dissolve": "Dissolve",
    "fade": "Fade",
    "wipe": "Wipe",
}
PERMISSION_LAYERS = ("direction_choice", "library_save", "permanent_rule", "clip_approval")

# Hard invariants (CEO rulings 2026-12-29 23:02-23:18 TH).
AUTO_PASS_ALLOWED = False
EMPTY_ANSWER_COUNTS_AS_APPROVAL = False

AUDIT_KEYS = (
    "channel",
    "format",
    "asset_class",
    "template_version",
    "module_id",
    "revision",
    "file_hash",
    "approval_card",
    "approver",
    "approved_at",
    "source",
    "licensed",
    "preview",
    "editable_fields",
    "movable_bounds",
    "status",
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONFLICT_WORDS = ("ผสม", "mix", "both", "hybrid", "และ", "+")
_APPROVE_TOKENS = {
    "library_save": frozenset({"เก็บ", "save", "save_to_library", "save เข้าคลังตรงรุ่น", "keep"}),
    "permanent_rule": frozenset({"บังคับใช้ถาวร", "approve_rule", "permanent_rule", "adopt_permanent"}),
    "clip_approval": frozenset({"รับโดยไม่แก้", "approve", "accept", "accept_unmodified"}),
}
_REVISE_TOKENS = frozenset({"แก้", "revise", "needs_revision", "edit"})
_REJECT_TOKENS = frozenset({"ไม่ใช้", "ไม่รับ", "reject", "rejected", "drop"})


class LibraryError(ValueError):
    """Raised when a library operation violates versioning, licensing, or isolation rules."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _norm_channel(channel: str) -> str:
    c = (channel or "").strip().lower().lstrip("@")
    if not c:
        raise LibraryError("channel is required")
    return c


def _norm_hash(file_hash: str) -> str:
    h = (file_hash or "").strip().lower()
    if not _SHA256_RE.fullmatch(h):
        raise LibraryError("file_hash must be a 64-char lowercase hex sha256")
    return h


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _empty_store() -> dict[str, Any]:
    return {"schema_version": 1, "entries": [], "pins": {}}


def load_store(store_path: Path) -> dict[str, Any]:
    if not store_path.is_file():
        return _empty_store()
    data = json.loads(store_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "entries" not in data or "pins" not in data:
        raise LibraryError(f"invalid library store format: {store_path}")
    return data


def _asset_key(entry: dict[str, Any]) -> str:
    return "|".join([
        entry["asset_class"],
        entry["channel"],
        entry["format"],
        entry.get("template_version") or "-",
        entry.get("module_id") or "-",
    ])


def _validate_bounds(bounds: Any) -> dict[str, float]:
    if not isinstance(bounds, dict):
        raise LibraryError("movable module requires movable_bounds dict {x_min, x_max, y_min, y_max}")
    req = ("x_min", "x_max", "y_min", "y_max")
    out: dict[str, float] = {}
    for k in req:
        val = bounds.get(k)
        if not isinstance(val, (int, float)) or isinstance(val, bool):
            raise LibraryError(f"movable_bounds.{k} must be numeric")
        out[k] = float(val)
    if out["x_min"] > out["x_max"] or out["y_min"] > out["y_max"]:
        raise LibraryError("movable_bounds min must be <= max")
    return out


def validate_module_placement(entry: dict[str, Any], x: float, y: float) -> bool:
    """True iff `(x, y)` sits inside an approved movable module's bounding box."""
    if entry.get("asset_class") != "module":
        raise LibraryError("validate_module_placement applies to asset_class=module only")
    kind = entry.get("module_kind")
    if kind != "movable":
        return False
    bounds = _validate_bounds(entry.get("movable_bounds"))
    return bounds["x_min"] <= float(x) <= bounds["x_max"] and bounds["y_min"] <= float(y) <= bounds["y_max"]


def validate_reusable_style_edit(entry: dict[str, Any], edited_fields: dict[str, Any]) -> tuple[bool, str]:
    """Allow edits only inside `editable_fields`; reject changes to locked font/frame fields."""
    if entry.get("asset_class") != "module" or entry.get("module_kind") != "reusable_style":
        return False, "not_reusable_style_module"
    editable = set(entry.get("editable_fields") or ())
    locked = set(entry.get("locked_fields") or ("font", "frame"))
    for field in edited_fields:
        if field in locked:
            return False, f"locked_field_forbidden:{field}"
        if field not in editable:
            return False, f"field_not_editable:{field}"
    return True, "ok"


def classify_card_decision(
    answer: Any,
    *,
    layer: str,
    expected_layer: str,
    expired: bool = False,
    file_hash: str | None = None,
    expected_file_hash: str | None = None,
    revision: int | None = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """Fail-closed 4-layer permission classifier.

    1) direction_choice != 2) library_save != 3) permanent_rule != 4) clip_approval.
    Empty, blank, expired, ambiguous, conflicting, or multi-choice answers return `waiting`.
    """
    base = {
        "layer": layer,
        "expected_layer": expected_layer,
        "auto_pass_allowed": AUTO_PASS_ALLOWED,
        "empty_answer_counts_as_approval": EMPTY_ANSWER_COUNTS_AS_APPROVAL,
        "publish_allowed": False,
    }
    if layer not in PERMISSION_LAYERS or expected_layer not in PERMISSION_LAYERS:
        return {**base, "status": "waiting", "approved": False, "reason": "unknown_permission_layer"}
    if expired:
        return {**base, "status": "waiting", "approved": False, "reason": "card_expired"}
    if answer is None:
        return {**base, "status": "waiting", "approved": False, "reason": "empty_answer"}
    if isinstance(answer, (list, tuple, set)):
        cleaned_items = [str(x).strip() for x in answer if str(x).strip()]
        if not cleaned_items:
            return {**base, "status": "waiting", "approved": False, "reason": "empty_answer"}
        if len(set(x.lower() for x in cleaned_items)) > 1:
            return {**base, "status": "waiting", "approved": False, "reason": "multi_choice_ambiguous"}
        text = cleaned_items[0]
    elif isinstance(answer, dict):
        return {**base, "status": "waiting", "approved": False, "reason": "ambiguous_structured_answer"}
    else:
        text = str(answer).strip()

    if not text:
        return {**base, "status": "waiting", "approved": False, "reason": "empty_answer"}

    low = text.lower()
    # Direction choice can never grant library save, permanent rule, or clip approval.
    if layer != expected_layer:
        return {
            **base,
            "status": "waiting",
            "approved": False,
            "reason": f"wrong_permission_layer:{layer}!={expected_layer}",
        }
    if layer == "direction_choice":
        # Choosing a visual direction is never an approval for library/rule/clip.
        return {
            **base,
            "status": "direction_selected",
            "approved": False,
            "reason": "direction_choice_is_not_library_or_clip_approval",
        }

    # Multi-option / mixed / conflicting phrasing stays waiting.
    if any(tok in low for tok in _CONFLICT_WORDS) or ("," in low and len([p for p in low.split(",") if p.strip()]) > 1):
        return {**base, "status": "waiting", "approved": False, "reason": "ambiguous_or_mixed_answer"}

    if low in _REVISE_TOKENS:
        return {**base, "status": "revise", "approved": False, "reason": "revision_requested"}
    if low in _REJECT_TOKENS:
        return {**base, "status": "rejected", "approved": False, "reason": "rejected"}

    allowed_tokens = _APPROVE_TOKENS[expected_layer]
    if low not in allowed_tokens:
        return {**base, "status": "waiting", "approved": False, "reason": "unrecognized_or_ambiguous_answer"}

    if expected_layer == "library_save":
        if expected_revision is None or revision != expected_revision:
            return {**base, "status": "waiting", "approved": False, "reason": "revision_pin_mismatch"}
        if not expected_file_hash or not file_hash or file_hash.strip().lower() != expected_file_hash.strip().lower():
            return {**base, "status": "waiting", "approved": False, "reason": "file_hash_pin_mismatch"}
        if not _SHA256_RE.fullmatch(expected_file_hash.strip().lower()):
            return {**base, "status": "waiting", "approved": False, "reason": "invalid_file_hash"}
    elif expected_layer == "clip_approval":
        if not expected_file_hash or not file_hash or file_hash.strip().lower() != expected_file_hash.strip().lower():
            return {**base, "status": "waiting", "approved": False, "reason": "file_hash_pin_mismatch"}
        if not _SHA256_RE.fullmatch(expected_file_hash.strip().lower()):
            return {**base, "status": "waiting", "approved": False, "reason": "invalid_file_hash"}

    return {
        **base,
        "status": "approved",
        "approved": True,
        "reason": "explicit_single_layer_approval",
        "publish_allowed": False,  # clip approval != publish release
    }


def propose_entry(
    store_path: Path,
    *,
    asset_class: str,
    channel: str,
    fmt: str,
    template_version: str,
    module_id: str,
    file_hash: str,
    source: str,
    licensed: bool,
    preview: str,
    editable_fields: list[str] | None = None,
    movable_bounds: dict[str, float] | None = None,
    module_kind: str | None = None,
    locked_fields: list[str] | None = None,
    transition_kind: str | None = None,
    prior_approval_card: str | None = None,
    standalone_audio_proof: str | None = None,
    in_clip_audio_proof: str | None = None,
    before_after_proof: str | None = None,
    duration_s: float | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Append a new `proposed` revision to the library store (never overwrites prior revisions)."""
    if asset_class not in ASSET_CLASSES:
        raise LibraryError(f"asset_class must be one of {ASSET_CLASSES}")
    norm_hash = _norm_hash(file_hash)
    if not (source or "").strip():
        raise LibraryError("source is required")
    if not (preview or "").strip():
        raise LibraryError("preview is required")

    norm_ch = _norm_channel(channel)
    norm_fmt = (fmt or "").strip().lower()
    if asset_class == "sfx":
        norm_ch = "global"
        if norm_fmt not in ("all", *FORMATS):
            raise LibraryError("sfx format must be 'all', '9x16', or '16x9'")
        if not (standalone_audio_proof or "").strip() or not (in_clip_audio_proof or "").strip():
            raise LibraryError("sfx proposal requires both standalone_audio_proof and in_clip_audio_proof")
    elif asset_class == "transition":
        if transition_kind not in TRANSITION_KINDS:
            raise LibraryError(f"transition_kind must be one of {TRANSITION_KINDS}")
        if transition_kind == "global_standard":
            canon = GLOBAL_STANDARD_TRANSITIONS.get((module_id or "").strip().lower())
            if not canon:
                raise LibraryError(
                    f"global_standard transition must be one of {sorted(GLOBAL_STANDARD_TRANSITIONS.values())}"
                )
            module_id = canon
            norm_ch = "global"
            if norm_fmt not in ("all", *FORMATS):
                raise LibraryError("global_standard transition format must be 'all', '9x16', or '16x9'")
        else:
            if norm_ch == "global":
                raise LibraryError("channel_themed transition cannot use channel='global'")
            if norm_fmt not in FORMATS:
                raise LibraryError(f"channel_themed transition format must be one of {FORMATS}")
        if not (before_after_proof or "").strip():
            raise LibraryError("transition proposal requires before_after_proof")
        if duration_s is None or isinstance(duration_s, bool) or float(duration_s) <= 0:
            raise LibraryError("transition proposal requires duration_s > 0")
    else:
        if norm_ch == "global":
            raise LibraryError(f"{asset_class} must be scoped to a single channel, never 'global'")
        if norm_fmt not in FORMATS:
            raise LibraryError(f"{asset_class} format must be one of {FORMATS} (strictly separated)")

    clean_editable = [str(f).strip() for f in (editable_fields or []) if str(f).strip()]
    clean_locked = [str(f).strip() for f in (locked_fields or ["font", "frame"]) if str(f).strip()]
    clean_bounds: dict[str, float] | None = None
    if asset_class == "module":
        if module_kind not in MODULE_KINDS:
            raise LibraryError(f"module_kind must be one of {MODULE_KINDS}")
        if module_kind == "fixed":
            if clean_editable or movable_bounds is not None:
                raise LibraryError("fixed module cannot declare editable_fields or movable_bounds")
        elif module_kind == "movable":
            clean_bounds = _validate_bounds(movable_bounds)
        elif module_kind == "reusable_style":
            if not clean_editable:
                raise LibraryError("reusable_style module requires editable_fields")
            if set(clean_editable) & set(clean_locked):
                raise LibraryError("reusable_style editable_fields cannot overlap locked_fields")

    store = load_store(store_path)
    probe = {
        "asset_class": asset_class,
        "channel": norm_ch,
        "format": norm_fmt,
        "template_version": (template_version or "").strip(),
        "module_id": (module_id or "").strip(),
    }
    key = _asset_key(probe)
    existing = [e for e in store["entries"] if _asset_key(e) == key]
    next_rev = (max(int(e["revision"]) for e in existing) + 1) if existing else 1
    if next_rev > 1:
        if not (prior_approval_card or "").strip():
            raise LibraryError("revision > 1 requires prior_approval_card referencing the previous revision")
        if not (before_after_proof or "").strip():
            raise LibraryError("revision > 1 requires before_after_proof showing old vs new")

    entry: dict[str, Any] = {
        "channel": norm_ch,
        "format": norm_fmt,
        "asset_class": asset_class,
        "template_version": probe["template_version"],
        "module_id": probe["module_id"],
        "revision": next_rev,
        "file_hash": norm_hash,
        "approval_card": "",
        "approver": "",
        "approved_at": "",
        "source": source.strip(),
        "licensed": bool(licensed),
        "preview": preview.strip(),
        "editable_fields": clean_editable,
        "movable_bounds": clean_bounds,
        "status": "proposed",
        "module_kind": module_kind,
        "locked_fields": clean_locked if (asset_class == "module" and module_kind == "reusable_style") else [],
        "transition_kind": transition_kind,
        "prior_approval_card": (prior_approval_card or "").strip() or None,
        "standalone_audio_proof": (standalone_audio_proof or "").strip() or None,
        "in_clip_audio_proof": (in_clip_audio_proof or "").strip() or None,
        "before_after_proof": (before_after_proof or "").strip() or None,
        "duration_s": float(duration_s) if duration_s is not None else None,
        "notes": notes.strip(),
    }
    store["entries"].append(entry)
    _atomic_write_json(store_path, store)
    return entry


def approve_entry(
    store_path: Path,
    *,
    asset_class: str,
    channel: str,
    fmt: str,
    template_version: str,
    module_id: str,
    revision: int,
    approval_card: str,
    approver: str,
    answer: Any,
    layer: str = "library_save",
    file_hash: str | None = None,
    expired: bool = False,
) -> dict[str, Any]:
    """Transition a `proposed` revision to `approved` after strict fail-closed checks."""
    if not (approval_card or "").strip():
        raise LibraryError("approval_card is required")
    if not (approver or "").strip():
        raise LibraryError("approver is required")
    store = load_store(store_path)
    norm_ch = "global" if (asset_class == "sfx") else _norm_channel(channel)
    norm_fmt = (fmt or "").strip().lower()
    if asset_class == "transition" and module_id.strip().lower() in GLOBAL_STANDARD_TRANSITIONS:
        norm_ch = "global"
        module_id = GLOBAL_STANDARD_TRANSITIONS[module_id.strip().lower()]
    key = _asset_key({
        "asset_class": asset_class,
        "channel": norm_ch,
        "format": norm_fmt,
        "template_version": (template_version or "").strip(),
        "module_id": (module_id or "").strip(),
    })
    match = next((e for e in store["entries"] if _asset_key(e) == key and int(e["revision"]) == int(revision)), None)
    if match is None:
        raise LibraryError(f"entry not found: {key} rev={revision}")
    if match["status"] != "proposed":
        raise LibraryError(f"cannot approve entry in status={match['status']} (revisions are immutable)")
    if not match.get("licensed"):
        raise LibraryError("cannot approve unlicensed asset (licensed=True required)")

    verdict = classify_card_decision(
        answer,
        layer=layer,
        expected_layer="library_save",
        expired=expired,
        file_hash=file_hash,
        expected_file_hash=match["file_hash"],
        revision=int(revision),
        expected_revision=int(match["revision"]),
    )
    if not verdict["approved"]:
        raise LibraryError(f"approval refused ({verdict['reason']}); status remains proposed")

    match["approval_card"] = approval_card.strip()
    match["approver"] = approver.strip()
    match["approved_at"] = _utc_now()
    match["status"] = "approved"
    _atomic_write_json(store_path, store)
    return match


def retire_entry(
    store_path: Path,
    *,
    asset_class: str,
    channel: str,
    fmt: str,
    template_version: str,
    module_id: str,
    revision: int,
) -> dict[str, Any]:
    """Retire an approved revision without deleting history (allows instant rollback)."""
    store = load_store(store_path)
    norm_ch = "global" if (asset_class == "sfx") else _norm_channel(channel)
    norm_fmt = (fmt or "").strip().lower()
    if asset_class == "transition" and module_id.strip().lower() in GLOBAL_STANDARD_TRANSITIONS:
        norm_ch = "global"
        module_id = GLOBAL_STANDARD_TRANSITIONS[module_id.strip().lower()]
    key = _asset_key({
        "asset_class": asset_class,
        "channel": norm_ch,
        "format": norm_fmt,
        "template_version": (template_version or "").strip(),
        "module_id": (module_id or "").strip(),
    })
    match = next((e for e in store["entries"] if _asset_key(e) == key and int(e["revision"]) == int(revision)), None)
    if match is None:
        raise LibraryError(f"entry not found: {key} rev={revision}")
    if match["status"] != "approved":
        raise LibraryError(f"can only retire approved entry (got status={match['status']})")
    match["status"] = "retired"
    _atomic_write_json(store_path, store)
    return match


def query_library(
    store_path: Path,
    *,
    channel: str,
    fmt: str,
    asset_class: str | None = None,
    status: str = "approved",
) -> list[dict[str, Any]]:
    """Return strictly isolated entries usable by `(channel, fmt)`.

    Zero cross-channel inheritance: a new channel starts empty for `template`,
    `module`, and `channel_themed` `transition`. Only `sfx` and `global_standard`
    `transition` entries are shared across channels.
    """
    norm_ch = _norm_channel(channel)
    norm_fmt = (fmt or "").strip().lower()
    store = load_store(store_path)
    out: list[dict[str, Any]] = []
    for e in store["entries"]:
        if status and e["status"] != status:
            continue
        if asset_class and e["asset_class"] != asset_class:
            continue
        if e["asset_class"] == "sfx":
            if e["format"] in ("all", norm_fmt):
                out.append(e)
        elif e["asset_class"] == "transition" and e.get("transition_kind") == "global_standard":
            if e["format"] in ("all", norm_fmt):
                out.append(e)
        else:
            if e["channel"] == norm_ch and e["format"] == norm_fmt:
                out.append(e)
    return out


def pin_project_version(
    store_path: Path,
    *,
    project_id: str,
    channel: str,
    fmt: str,
    asset_class: str,
    template_version: str,
    module_id: str,
    revision: int,
    allow_previously_approved_retired: bool = False,
) -> dict[str, Any]:
    """Pin a project to an exact approved revision (or previously approved revision on rollback)."""
    if not (project_id or "").strip():
        raise LibraryError("project_id is required")
    norm_ch = _norm_channel(channel)
    norm_fmt = (fmt or "").strip().lower()
    lookup_ch = "global" if (asset_class == "sfx") else norm_ch
    if asset_class == "transition" and module_id.strip().lower() in GLOBAL_STANDARD_TRANSITIONS:
        lookup_ch = "global"
        module_id = GLOBAL_STANDARD_TRANSITIONS[module_id.strip().lower()]
    store = load_store(store_path)
    key = _asset_key({
        "asset_class": asset_class,
        "channel": lookup_ch,
        "format": norm_fmt,
        "template_version": (template_version or "").strip(),
        "module_id": (module_id or "").strip(),
    })
    match = next((e for e in store["entries"] if _asset_key(e) == key and int(e["revision"]) == int(revision)), None)
    if match is None:
        raise LibraryError(f"entry not found: {key} rev={revision}")
    # Cross-channel guard (only global sfx / global_standard transitions bypass channel match).
    is_global_shared = match["asset_class"] == "sfx" or (
        match["asset_class"] == "transition" and match.get("transition_kind") == "global_standard"
    )
    if not is_global_shared and (match["channel"] != norm_ch or match["format"] != norm_fmt):
        raise LibraryError("cross-channel or cross-format pin forbidden")

    was_approved = bool(match.get("approval_card") and match.get("approver") and match.get("approved_at"))
    if match["status"] == "approved":
        pass
    elif allow_previously_approved_retired and match["status"] == "retired" and was_approved:
        pass
    else:
        raise LibraryError(f"cannot pin unapproved revision (status={match['status']})")

    pin = {
        "project_id": project_id.strip(),
        "asset_key": key,
        "channel": norm_ch,
        "format": norm_fmt,
        "revision": int(match["revision"]),
        "file_hash": match["file_hash"],
        "approval_card": match["approval_card"],
        "pinned_at": _utc_now(),
    }
    store["pins"].setdefault(project_id.strip(), {})[key] = pin
    _atomic_write_json(store_path, store)
    return pin


def rollback_project_version(
    store_path: Path,
    *,
    project_id: str,
    channel: str,
    fmt: str,
    asset_class: str,
    template_version: str,
    module_id: str,
    target_revision: int,
) -> dict[str, Any]:
    """Instant rollback to a prior approved revision by re-pointing the project pin."""
    return pin_project_version(
        store_path,
        project_id=project_id,
        channel=channel,
        fmt=fmt,
        asset_class=asset_class,
        template_version=template_version,
        module_id=module_id,
        revision=target_revision,
        allow_previously_approved_retired=True,
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="VQC-1228 4-class video library & 4-layer permission gate")
    sub = p.add_subparsers(dest="cmd", required=True)

    pl = sub.add_parser("list", help="list usable library entries for one channel+format")
    pl.add_argument("--store", required=True)
    pl.add_argument("--channel", required=True)
    pl.add_argument("--format", dest="fmt", required=True)
    pl.add_argument("--asset-class", default=None)
    pl.add_argument("--status", default="approved")

    pc = sub.add_parser("check-permission", help="evaluate one card answer under 4-layer fail-closed rules")
    pc.add_argument("--answer", default="")
    pc.add_argument("--layer", required=True, choices=PERMISSION_LAYERS)
    pc.add_argument("--expected-layer", required=True, choices=PERMISSION_LAYERS)
    pc.add_argument("--expired", action="store_true")
    pc.add_argument("--file-hash", default=None)
    pc.add_argument("--expected-file-hash", default=None)
    pc.add_argument("--revision", type=int, default=None)
    pc.add_argument("--expected-revision", type=int, default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "list":
        rows = query_library(
            Path(args.store), channel=args.channel, fmt=args.fmt,
            asset_class=args.asset_class, status=args.status,
        )
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "check-permission":
        out = classify_card_decision(
            args.answer,
            layer=args.layer,
            expected_layer=args.expected_layer,
            expired=args.expired,
            file_hash=args.file_hash,
            expected_file_hash=args.expected_file_hash,
            revision=args.revision,
            expected_revision=args.expected_revision,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out["approved"] else 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
