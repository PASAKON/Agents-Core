"""2-Tab per-user Rich Menu manager. Never overrides the channel default menu."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any

EA_TAB_BUTTONS: tuple[str, ...] = (
    "ภาพรวม",
    "บัญชีของฉัน",
    "สถานะ EA",
    "พักเปิดไม้ใหม่/ทำงานต่อ",
    "ความเสี่ยง",
    "ติดต่อแอดมิน",
)

SERVICES_MENU_ID = "richmenu-mxea-tab1-services"
EA_MENU_ID = "richmenu-mxea-tab2-ea"


def build_rich_menu_specs(*, liff_base_url: str = "https://liff.example.invalid/mxea") -> dict[str, dict[str, Any]]:
    tab1_services: dict[str, Any] = {
        "name": "mxea-tab1-services",
        "chatBarText": "เมนูบริการ",
        "selected": True,
        "size": {"width": 2500, "height": 1686},
        "scope": "per_user_only",
        "overridesChannelDefault": False,
        "tab": "services",
        "areas": [
            {"bounds": {"x": 0, "y": 0, "width": 1250, "height": 240}, "action": {"type": "postback", "label": "บริการ", "data": "ns=mxea.v1&action=switch_tab&tab=services"}},
            {"bounds": {"x": 1250, "y": 0, "width": 1250, "height": 240}, "action": {"type": "postback", "label": "EA", "data": "ns=mxea.v1&action=switch_tab&tab=ea"}},
            {"bounds": {"x": 0, "y": 240, "width": 1250, "height": 723}, "action": {"type": "message", "label": "รีเบตของฉัน", "text": "รีเบตของฉัน"}},
            {"bounds": {"x": 1250, "y": 240, "width": 1250, "height": 723}, "action": {"type": "message", "label": "คู่มือใช้งาน", "text": "คู่มือใช้งาน"}},
            {"bounds": {"x": 0, "y": 963, "width": 1250, "height": 723}, "action": {"type": "message", "label": "โปรโมชั่น/ข่าวสาร", "text": "ข่าวสารล่าสุด"}},
            {"bounds": {"x": 1250, "y": 963, "width": 1250, "height": 723}, "action": {"type": "message", "label": "ติดต่อแอดมิน", "text": "#ติดต่อแอดมิน"}},
        ],
    }

    tab2_ea: dict[str, Any] = {
        "name": "mxea-tab2-ea",
        "chatBarText": "เมนู EA",
        "selected": True,
        "size": {"width": 2500, "height": 1686},
        "scope": "per_user_only",
        "overridesChannelDefault": False,
        "tab": "ea",
        "areas": [
            {"bounds": {"x": 0, "y": 0, "width": 1250, "height": 240}, "action": {"type": "postback", "label": "บริการ", "data": "ns=mxea.v1&action=switch_tab&tab=services"}},
            {"bounds": {"x": 1250, "y": 0, "width": 1250, "height": 240}, "action": {"type": "postback", "label": "EA", "data": "ns=mxea.v1&action=switch_tab&tab=ea"}},
            {"bounds": {"x": 0, "y": 240, "width": 833, "height": 723}, "action": {"type": "uri", "label": "ภาพรวม", "uri": f"{liff_base_url}#overview"}},
            {"bounds": {"x": 833, "y": 240, "width": 834, "height": 723}, "action": {"type": "uri", "label": "บัญชีของฉัน", "uri": f"{liff_base_url}#accounts"}},
            {"bounds": {"x": 1667, "y": 240, "width": 833, "height": 723}, "action": {"type": "postback", "label": "สถานะ EA", "data": "ns=mxea.v1&action=status"}},
            {"bounds": {"x": 0, "y": 963, "width": 833, "height": 723}, "action": {"type": "postback", "label": "พักเปิดไม้ใหม่/ทำงานต่อ", "data": "ns=mxea.v1&action=pause_new_entries"}},
            {"bounds": {"x": 833, "y": 963, "width": 834, "height": 723}, "action": {"type": "postback", "label": "ความเสี่ยง", "data": "ns=mxea.v1&action=risk_summary"}},
            {"bounds": {"x": 1667, "y": 963, "width": 833, "height": 723}, "action": {"type": "message", "label": "ติดต่อแอดมิน", "text": "#ติดต่อแอดมิน"}},
        ],
    }

    return {"tab1_services": tab1_services, "tab2_ea": tab2_ea}


@dataclass
class UserMenuRecord:
    previous_menu_id: str | None
    current_menu_id: str
    active_tab: str


class PerUserRichMenuManager:
    """Tracks per-user Rich Menu bindings and guarantees channel default is never mutated."""

    def __init__(self, *, channel_default_menu_id: str = "richmenu-care-default") -> None:
        self._lock = threading.RLock()
        self.channel_default_menu_id = channel_default_menu_id
        self._channel_default_mutations = 0
        self._user_menus: dict[str, str | None] = {}
        self._ea_bindings: dict[str, UserMenuRecord] = {}

    def set_existing_user_menu(self, user_id: str, menu_id: str | None) -> None:
        with self._lock:
            self._user_menus[user_id] = menu_id

    def get_effective_menu(self, user_id: str) -> str:
        with self._lock:
            assigned = self._user_menus.get(user_id)
            return assigned if assigned is not None else self.channel_default_menu_id

    def get_active_tab(self, user_id: str) -> str | None:
        with self._lock:
            rec = self._ea_bindings.get(user_id)
            return rec.active_tab if rec else None

    @property
    def channel_default_mutations(self) -> int:
        return self._channel_default_mutations

    def link_ea_user(self, user_id: str, *, initial_tab: str = "ea") -> UserMenuRecord:
        if initial_tab not in ("services", "ea"):
            raise ValueError(f"Unsupported tab: {initial_tab}")
        with self._lock:
            prev = self._user_menus.get(user_id) if user_id not in self._ea_bindings else self._ea_bindings[user_id].previous_menu_id
            menu_id = EA_MENU_ID if initial_tab == "ea" else SERVICES_MENU_ID
            self._user_menus[user_id] = menu_id
            rec = UserMenuRecord(previous_menu_id=prev, current_menu_id=menu_id, active_tab=initial_tab)
            self._ea_bindings[user_id] = rec
            return rec

    def switch_tab(self, user_id: str, tab: str) -> UserMenuRecord:
        if tab not in ("services", "ea"):
            raise ValueError(f"Unsupported tab: {tab}")
        with self._lock:
            if user_id not in self._ea_bindings:
                raise KeyError(f"User {user_id!r} is not linked to EA rich menu")
            rec = self._ea_bindings[user_id]
            menu_id = EA_MENU_ID if tab == "ea" else SERVICES_MENU_ID
            self._user_menus[user_id] = menu_id
            rec.current_menu_id = menu_id
            rec.active_tab = tab
            return rec

    def unlink_ea_user(self, user_id: str) -> str:
        with self._lock:
            rec = self._ea_bindings.pop(user_id, None)
            if rec is None:
                return self.get_effective_menu(user_id)
            if rec.previous_menu_id is None:
                self._user_menus.pop(user_id, None)
            else:
                self._user_menus[user_id] = rec.previous_menu_id
            return self.get_effective_menu(user_id)

    def restore_all_ea_users(self) -> list[str]:
        with self._lock:
            users = list(self._ea_bindings.keys())
            for uid in users:
                self.unlink_ea_user(uid)
            return users
