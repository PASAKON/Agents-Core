"""Dry-run operator plan & per-user rollback builder for MX-EA-LINE-01 Stage B / CEO pilot.

Zero raw tokens, zero live HTTP calls, zero mutation of channel default menu,
existing webhook, family/groups, or trades.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PILOT_DIR = Path(__file__).resolve().parent

# Endpoints strictly forbidden for single-user pilot / Stage B menu operations.
FORBIDDEN_ENDPOINTS: tuple[str, ...] = (
    "/v2/bot/user/all/richmenu",
    "/v2/bot/channel/webhook/endpoint",
    "/v2/bot/message/push",
    "/v2/bot/message/broadcast",
    "/v2/bot/message/multicast",
)


@dataclass(frozen=True)
class PilotPlan:
    mode: str
    target_oa_label: str
    tester_user_id_masked: str
    previous_menu_id: str | None
    demo_https_uri: str
    apply_steps: list[dict[str, Any]]
    rollback_steps: list[dict[str, Any]]
    forbidden_endpoints_checked: tuple[str, ...]


def validate_line_richmenu_spec(spec: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    size = spec.get("size") or {}
    w, h = size.get("width"), size.get("height")
    if (w, h) != (2500, 1686):
        errors.append(f"invalid size: {w}x{h} (expected 2500x1686)")
    chat_bar = str(spec.get("chatBarText") or "")
    if not (1 <= len(chat_bar) <= 14):
        errors.append(f"chatBarText length {len(chat_bar)} out of 1..14")
    areas = spec.get("areas") or []
    if not (1 <= len(areas) <= 20):
        errors.append(f"areas count {len(areas)} out of 1..20")
    for idx, area in enumerate(areas):
        b = area.get("bounds") or {}
        x, y, aw, ah = b.get("x", -1), b.get("y", -1), b.get("width", 0), b.get("height", 0)
        if x < 0 or y < 0 or aw <= 0 or ah <= 0 or (x + aw) > w or (y + ah) > h:
            errors.append(f"area[{idx}] bounds out of canvas: {b}")
        action = area.get("action") or {}
        label = str(action.get("label") or "")
        if len(label) > 20:
            errors.append(f"area[{idx}] label exceeds 20 chars: {label!r}")
        if action.get("type") == "postback" and len(str(action.get("data") or "")) > 300:
            errors.append(f"area[{idx}] postback data exceeds 300 chars")
        if action.get("type") == "uri" and len(str(action.get("uri") or "")) > 1000:
            errors.append(f"area[{idx}] uri exceeds 1000 chars")
    return errors


def _mask_uid(uid: str) -> str:
    cleaned = uid.strip()
    return f"{cleaned[:4]}...{cleaned[-4:]}" if len(cleaned) >= 8 else "****"


def build_dry_run_plan(
    *,
    tester_user_id: str,
    previous_menu_id: str | None,
    demo_https_uri: str,
    target_oa_label: str = "MoonieX EA Lab (staging — awaiting CTO scope confirmation)",
) -> PilotPlan:
    if not tester_user_id or not tester_user_id.strip():
        raise ValueError("tester_user_id is required")
    if not demo_https_uri.startswith("https://"):
        raise ValueError("demo_https_uri must use https://")

    uid = tester_user_id.strip()
    apply_steps: list[dict[str, Any]] = [
        {
            "step": 1,
            "op": "snapshot_previous_menu",
            "method": "GET",
            "endpoint": f"/v2/bot/user/{uid}/richmenu",
            "note": "Save exact previous per-user menu ID (or null if channel default) before linking.",
        },
        {
            "step": 2,
            "op": "create_tab1_services",
            "method": "POST",
            "endpoint": "/v2/bot/richmenu",
            "payload_file": "line_richmenu_tab1_services.json",
        },
        {
            "step": 3,
            "op": "create_tab2_ea",
            "method": "POST",
            "endpoint": "/v2/bot/richmenu",
            "payload_file": "line_richmenu_tab2_ea.json",
            "uri_override": demo_https_uri,
        },
        {
            "step": 4,
            "op": "create_alias_services",
            "method": "POST",
            "endpoint": "/v2/bot/richmenu/alias",
            "richMenuAliasId": "richmenu-alias-mxea-services",
        },
        {
            "step": 5,
            "op": "create_alias_ea",
            "method": "POST",
            "endpoint": "/v2/bot/richmenu/alias",
            "richMenuAliasId": "richmenu-alias-mxea-ea",
        },
        {
            "step": 6,
            "op": "link_single_tester_per_user",
            "method": "POST",
            "endpoint": f"/v2/bot/user/{uid}/richmenu/{{tab2_ea_menu_id}}",
            "scope": "single_user_only",
        },
    ]

    if previous_menu_id:
        rollback_steps = [
            {
                "step": 1,
                "op": "restore_previous_per_user_menu",
                "method": "POST",
                "endpoint": f"/v2/bot/user/{uid}/richmenu/{previous_menu_id}",
                "note": "Restores tester's exact prior per-user menu ID; never touches default or other users.",
            }
        ]
    else:
        rollback_steps = [
            {
                "step": 1,
                "op": "unlink_to_channel_default",
                "method": "DELETE",
                "endpoint": f"/v2/bot/user/{uid}/richmenu",
                "note": "Tester had no prior per-user menu; unlinking returns them cleanly to channel default.",
            }
        ]

    # Safety assertion: ensure no forbidden endpoint appears anywhere.
    for step in apply_steps + rollback_steps:
        ep = step["endpoint"]
        for bad in FORBIDDEN_ENDPOINTS:
            if bad in ep:
                raise RuntimeError(f"forbidden endpoint detected: {ep}")

    return PilotPlan(
        mode="DRY_RUN_ONLY",
        target_oa_label=target_oa_label,
        tester_user_id_masked=_mask_uid(uid),
        previous_menu_id=previous_menu_id,
        demo_https_uri=demo_https_uri,
        apply_steps=apply_steps,
        rollback_steps=rollback_steps,
        forbidden_endpoints_checked=FORBIDDEN_ENDPOINTS,
    )


if __name__ == "__main__":
    plan = build_dry_run_plan(
        tester_user_id="U_CEO_PILOT_PLACEHOLDER",
        previous_menu_id="richmenu-prev-ceo-001",
        demo_https_uri="https://staging-demo.example.invalid/mx-ea-line-01/demo",
    )
    print(
        json.dumps(
            {
                "mode": plan.mode,
                "target_oa_label": plan.target_oa_label,
                "tester_user_id_masked": plan.tester_user_id_masked,
                "previous_menu_id": plan.previous_menu_id,
                "demo_https_uri": plan.demo_https_uri,
                "apply_steps": plan.apply_steps,
                "rollback_steps": plan.rollback_steps,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
