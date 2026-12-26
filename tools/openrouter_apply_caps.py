#!/usr/bin/env python3
"""Apply and verify monthly USD caps across OpenRouter API keys (Spend Control §11 Part C).

CEO Q-20261225-2345-1e4a: do NOT pause any key; cap EVERY key so total monthly caps <= $80.
Key table lives in config/openrouter_key_caps.yaml (never hardcoded, Q-20261226-0206-ca69).

Safety:
  - Reads OPENROUTER_API_KEY_ADMIN from env ONLY (never CLI argv).
  - Never prints/logs any API key value, OpenRouter `label` (key fragment), or full key hash.
  - Default mode is --dry-run (read-only GET /api/v1/keys?include_disabled=true).
  - --apply sends PATCH /api/v1/keys/{hash} with {"limit": cap, "limit_reset": "monthly"} only
    (NEVER sets disabled=True), then re-fetches GET /api/v1/keys to verify read-back.
  - Fail-closed on unknown/unlisted active keys unless --allow-unlisted is passed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable, Mapping

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.spend_guard import OPENROUTER, urllib_http  # noqa: E402

ADMIN_ENV = "OPENROUTER_API_KEY_ADMIN"
DEFAULT_CONFIG_PATH = ROOT / "config" / "openrouter_key_caps.yaml"
HARD_MAX_TOTAL_MONTHLY_USD = 80.0
ALLOWED_RESETS = ("monthly",)

EXIT_OK = 0
EXIT_UNLISTED = 2
EXIT_VERIFY_FAILED = 3
EXIT_CONFIG_OR_ENV = 4
EXIT_HTTP_ERROR = 5

HttpFn = Callable[[str, str, dict[str, str], Any], tuple[int, Any]]


class CapError(RuntimeError):
    pass


def _auth_headers(admin_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {admin_key}"}


def _safe_name(entry: Mapping[str, Any]) -> str:
    """Return the provider-page key `name` (NEVER `label`, which is a key fragment)."""
    name = str(entry.get("name") or "").strip()
    return name or f"unnamed-{str(entry.get('hash') or '')[:8]}"


def _hash8(entry: Mapping[str, Any]) -> str:
    return str(entry.get("hash") or "")[:8]


def _num(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return float(val)


def load_caps_config(path: str | Path = DEFAULT_CONFIG_PATH) -> tuple[float, dict[str, dict[str, Any]]]:
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise CapError(f"config file not found: {cfg_path}")
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise CapError(f"expected YAML mapping in {cfg_path}")

    max_total = _num(raw.get("max_total_monthly_usd", HARD_MAX_TOTAL_MONTHLY_USD))
    if max_total is None or max_total <= 0 or max_total > HARD_MAX_TOTAL_MONTHLY_USD:
        raise CapError(
            f"max_total_monthly_usd must be in (0, {HARD_MAX_TOTAL_MONTHLY_USD:.2f}], got {raw.get('max_total_monthly_usd')!r}"
        )

    raw_keys = raw.get("keys")
    if not isinstance(raw_keys, dict) or not raw_keys:
        raise CapError("config 'keys' mapping must be non-empty")

    caps: dict[str, dict[str, Any]] = {}
    total = 0.0
    for key_name, spec in raw_keys.items():
        name = str(key_name).strip()
        if not name:
            raise CapError("empty key name in config")
        if not isinstance(spec, dict):
            raise CapError(f"key {name!r} spec must be a mapping")
        limit = _num(spec.get("limit_usd"))
        reset = str(spec.get("limit_reset") or "").strip().lower()
        if limit is None or limit <= 0:
            raise CapError(f"key {name!r} limit_usd must be > 0, got {spec.get('limit_usd')!r}")
        if reset not in ALLOWED_RESETS:
            raise CapError(f"key {name!r} limit_reset must be one of {ALLOWED_RESETS}, got {reset!r}")
        caps[name] = {"limit_usd": round(limit, 4), "limit_reset": reset}
        total += limit

    total = round(total, 4)
    if total > max_total or total > HARD_MAX_TOTAL_MONTHLY_USD:
        raise CapError(
            f"sum of configured monthly caps ({total:.2f}) exceeds ceiling ({min(max_total, HARD_MAX_TOTAL_MONTHLY_USD):.2f})"
        )
    return total, caps


def fetch_all_keys(admin_key: str, http: HttpFn) -> list[dict[str, Any]]:
    seen_hashes: set[str] = set()
    rows: list[dict[str, Any]] = []
    offset = 0
    for _ in range(50):
        status, body = http(
            "GET",
            f"{OPENROUTER}/keys?include_disabled=true&offset={offset}",
            _auth_headers(admin_key),
            None,
        )
        if status != 200 or not isinstance(body, dict):
            raise CapError(f"GET /keys HTTP {status}")
        page = body.get("data") or []
        if not isinstance(page, list) or not page:
            break
        added = 0
        for item in page:
            if not isinstance(item, dict):
                continue
            hsh = str(item.get("hash") or "").strip()
            if not hsh or hsh in seen_hashes:
                continue
            seen_hashes.add(hsh)
            rows.append(item)
            added += 1
        if added == 0 or len(page) < 100:
            break
        offset += len(page)
    return rows


def run_apply_caps(
    *,
    config_path: str | Path = DEFAULT_CONFIG_PATH,
    apply: bool = False,
    allow_unlisted: bool = False,
    env: Mapping[str, str] | None = None,
    http: HttpFn = urllib_http,
) -> tuple[int, dict[str, Any]]:
    eff_env = os.environ if env is None else env
    admin_key = (eff_env.get(ADMIN_ENV) or "").strip()
    if not admin_key:
        return EXIT_CONFIG_OR_ENV, {
            "ok": False,
            "error": f"{ADMIN_ENV} is missing from environment (never pass key value on CLI argv)",
        }

    try:
        total_usd, target_caps = load_caps_config(config_path)
    except CapError as exc:
        return EXIT_CONFIG_OR_ENV, {"ok": False, "error": str(exc)}

    try:
        remote_keys = fetch_all_keys(admin_key, http)
    except CapError as exc:
        return EXIT_HTTP_ERROR, {"ok": False, "error": str(exc).replace(admin_key, "<REDACTED>")}

    matched: list[dict[str, Any]] = []
    unlisted_active: list[dict[str, str]] = []
    seen_target_names: set[str] = set()

    for rk in remote_keys:
        name = _safe_name(rk)
        h8 = _hash8(rk)
        disabled = bool(rk.get("disabled"))
        if name in target_caps:
            seen_target_names.add(name)
            matched.append(
                {
                    "name": name,
                    "hash": str(rk.get("hash") or ""),
                    "hash8": h8,
                    "disabled": disabled,
                    "current_limit": _num(rk.get("limit")),
                    "current_reset": rk.get("limit_reset"),
                    "target_limit": target_caps[name]["limit_usd"],
                    "target_reset": target_caps[name]["limit_reset"],
                }
            )
        elif not disabled:
            unlisted_active.append({"name": name, "hash8": h8})

    missing_from_account = sorted(set(target_caps) - seen_target_names)

    if unlisted_active and not allow_unlisted:
        return EXIT_UNLISTED, {
            "ok": False,
            "mode": "apply" if apply else "dry_run",
            "total_configured_usd": total_usd,
            "error": "unlisted active OpenRouter keys detected (fail-closed; pass --allow-unlisted to override)",
            "unlisted_active": unlisted_active,
            "missing_from_account": missing_from_account,
        }

    if not apply:
        plan = [
            {
                "name": m["name"],
                "hash8": m["hash8"],
                "disabled": m["disabled"],
                "current_limit": m["current_limit"],
                "current_reset": m["current_reset"],
                "target_limit": m["target_limit"],
                "target_reset": m["target_reset"],
                "would_patch": (
                    m["current_limit"] is None
                    or abs(m["current_limit"] - m["target_limit"]) > 1e-6
                    or str(m["current_reset"] or "").lower() != m["target_reset"]
                ),
            }
            for m in matched
        ]
        return EXIT_OK, {
            "ok": True,
            "mode": "dry_run",
            "total_configured_usd": total_usd,
            "matched_count": len(matched),
            "unlisted_active": unlisted_active,
            "missing_from_account": missing_from_account,
            "keys": plan,
        }

    patched: list[str] = []
    patch_errors: list[dict[str, str]] = []
    for m in matched:
        payload = {"limit": m["target_limit"], "limit_reset": m["target_reset"]}
        assert "disabled" not in payload  # hard invariant: never pause any key
        status, _body = http(
            "PATCH",
            f"{OPENROUTER}/keys/{m['hash']}",
            _auth_headers(admin_key),
            payload,
        )
        if status != 200:
            patch_errors.append({"name": m["name"], "hash8": m["hash8"], "error": f"HTTP {status}"})
        else:
            patched.append(m["name"])

    if patch_errors:
        return EXIT_HTTP_ERROR, {
            "ok": False,
            "mode": "apply",
            "total_configured_usd": total_usd,
            "patched": patched,
            "patch_errors": patch_errors,
            "unlisted_active": unlisted_active,
            "missing_from_account": missing_from_account,
        }

    try:
        verified_rows = fetch_all_keys(admin_key, http)
    except CapError as exc:
        return EXIT_HTTP_ERROR, {
            "ok": False,
            "mode": "apply",
            "patched": patched,
            "error": f"read-back failed: {str(exc).replace(admin_key, '<REDACTED>')}",
        }

    by_hash = {str(r.get("hash") or ""): r for r in verified_rows}
    limit_mismatch: list[dict[str, Any]] = []
    needs_ui_reset_window: list[str] = []
    verified_ok: list[str] = []

    for m in matched:
        after = by_hash.get(m["hash"]) or {}
        got_limit = _num(after.get("limit"))
        got_reset = str(after.get("limit_reset") or "").strip().lower()
        limit_ok = got_limit is not None and abs(got_limit - m["target_limit"]) <= 1e-6
        reset_ok = got_reset == m["target_reset"]
        if not limit_ok:
            limit_mismatch.append(
                {
                    "name": m["name"],
                    "hash8": m["hash8"],
                    "expected_limit": m["target_limit"],
                    "actual_limit": got_limit,
                }
            )
        if not reset_ok:
            needs_ui_reset_window.append(m["name"])
        if limit_ok and reset_ok:
            verified_ok.append(m["name"])

    ok = not limit_mismatch and not needs_ui_reset_window
    code = EXIT_OK if ok else EXIT_VERIFY_FAILED
    return code, {
        "ok": ok,
        "mode": "apply",
        "total_configured_usd": total_usd,
        "patched_count": len(patched),
        "verified_ok": verified_ok,
        "limit_mismatch": limit_mismatch,
        "needs_ui_reset_window": needs_ui_reset_window,
        "unlisted_active": unlisted_active,
        "missing_from_account": missing_from_account,
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="path to openrouter_key_caps.yaml")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="read-only check (default)")
    mode.add_argument("--apply", action="store_true", help="PATCH limits and verify read-back")
    ap.add_argument(
        "--allow-unlisted",
        action="store_true",
        help="do not fail closed when unlisted active keys exist on the account",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code, payload = run_apply_caps(
        config_path=args.config,
        apply=bool(args.apply),
        allow_unlisted=bool(args.allow_unlisted),
    )
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
