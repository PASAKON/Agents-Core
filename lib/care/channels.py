"""Per-channel profiles for the unified Care 2-Gear engine (`@mooniex` & `BLACK LIQUIDITY`).

Implements CEO Architecture Order (2026-12-18 16:42 TH):
- `mooniex` (`@587kfqpt` · `MoonieX Officials` · `U1434fa89bc696a8ba3e84e6fd6f8e70b`)
- `black_liquidity` (`@484hmkqs` · `BLACK LIQUIDITY` · `U99c5594629de944663aedf8a57396c14`)

Both channels share the exact same Care 2-Gear engine, Gemini-to-OpenRouter LLM client,
and Winbox `chat.line.biz` (`winbox:9285`) outbound sender (0 LINE Messaging API outbound quota),
strictly isolated by per-channel configuration, SQLite DB, and brand rules.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
from typing import Mapping


WORK_CARE_STATE_DIR = Path("/opt/MoonieXHQ/Work/MoonieXCare/state")


@dataclass(frozen=True)
class CareChannelProfile:
    account_slug: str
    bot_id: str
    channel_basic_id: str
    channel_display_name: str
    channel_account_name: str
    default_db_path: Path
    operating_start_hm: tuple[int, int]
    operating_end_hm: tuple[int, int]
    skill_relpath: str
    brand_isolated: bool = False
    partner_config: Mapping[str, str] = field(default_factory=dict)
    gear1_interval_s: int = 1800
    standby_window_s: int = 900
    standby_hard_cap_s: int = 3600

    @property
    def is_configured_for_oa(self) -> bool:
        return bool((self.bot_id or "").strip())

    @property
    def oa_chat_url(self) -> str:
        return f"https://chat.line.biz/{self.bot_id}"

    def is_within_operating_hours(self, dt_bkk: datetime) -> bool:
        hm = (dt_bkk.hour, dt_bkk.minute)
        return self.operating_start_hm <= hm <= self.operating_end_hm


MOONIEX_PROFILE = CareChannelProfile(
    account_slug="mooniex",
    bot_id="U1434fa89bc696a8ba3e84e6fd6f8e70b",
    channel_basic_id="@587kfqpt",
    channel_display_name="MoonieX Officials",
    channel_account_name="@mooniex",
    default_db_path=WORK_CARE_STATE_DIR / "care_runtime.db",
    operating_start_hm=(0, 0),
    operating_end_hm=(23, 59),
    skill_relpath=".claude/skills/CARE_Rules_MoonieX/SKILL.md",
    brand_isolated=False,
    partner_config={
        "xm_new_code": "MNVIP30",
        "xm_existing_code": "MNFUNDS",
        "sheet_gold1_pdf_url": "https://drive.google.com/file/d/1ioOTJUXGZWfKJVc1RDdmacuQd8S81IsZ/view",
        "mpk_xm_code": "QPHQ7",
        "mpk_xm_link": "https://clicks.pipaffiliates.com/c?c=1371559&l=th&p=1",
        "mpk_exness_code": "111153708",
        "mpk_exness_link": "https://one.exnessonelink.com/a/111153708/?campaign=45775",
        "mpk_exness_partner_link": "https://one.exnessonelink.com/a/111153708",
    },
)

BLACK_LIQUIDITY_PROFILE = CareChannelProfile(
    account_slug="black_liquidity",
    bot_id="U99c5594629de944663aedf8a57396c14",
    channel_basic_id="@484hmkqs",
    channel_display_name="BLACK LIQUIDITY",
    channel_account_name="@black_liquidity",
    default_db_path=WORK_CARE_STATE_DIR / "care_bl_runtime.db",
    operating_start_hm=(0, 0),
    operating_end_hm=(23, 59),
    skill_relpath=".claude/skills/COS_Standard_LunarChatClosing/SKILL.md",
    brand_isolated=True,
    partner_config={
        "xm_code": "898DY",
        "xm_link": "https://clicks.pipaffiliates.com/c?c=1371560&l=th&p=1",
        "exness_link": "https://one.exnessonelink.com/a/111155019/?campaign=45776",
        "exness_partner_link": "https://one.exnessonelink.com/a/111155019",
        "exness_partner_id": "1076642734510546315",
        "bio_link": "https://mooniex.com/c/@blackliquidity",
        "tutorial_video_url": "https://www.tiktok.com/@black_liquidity/video/7720336115638652181",
        "payout_video_url": "https://www.tiktok.com/@black_liquidity/video/7720301193716616468",
    },
)

MYPASAKON_PROFILE = CareChannelProfile(
    account_slug="mypasakon",
    bot_id=os.environ.get("LINE_MYPASAKON_BOT_ID", "").strip(),
    channel_basic_id=os.environ.get("LINE_MYPASAKON_BASIC_ID", "@mypasakon").strip() or "@mypasakon",
    channel_display_name=os.environ.get("LINE_MYPASAKON_DISPLAY_NAME", "MYPASAKON").strip() or "MYPASAKON",
    channel_account_name="@mypasakon",
    default_db_path=WORK_CARE_STATE_DIR / "care_mypasakon_runtime.db",
    operating_start_hm=(0, 0),
    operating_end_hm=(23, 59),
    skill_relpath=".claude/skills/COS_Standard_LunarChatClosing/SKILL.md",
    brand_isolated=True,
    partner_config={
        "xm_code": "QPHQ7",
        "xm_link": "https://clicks.pipaffiliates.com/c?c=1371559&l=th&p=1",
        "exness_code": "111153708",
        "exness_link": "https://one.exnessonelink.com/a/111153708/?campaign=45775",
        "exness_partner_link": "https://one.exnessonelink.com/a/111153708",
        "bio_link": "https://mooniex.com/c/@mypasakon",
        "sheet_gold1_pdf_url": "https://drive.google.com/file/d/1ioOTJUXGZWfKJVc1RDdmacuQd8S81IsZ/view",
    },
)

CARE_CHANNELS: dict[str, CareChannelProfile] = {
    "mooniex": MOONIEX_PROFILE,
    "black_liquidity": BLACK_LIQUIDITY_PROFILE,
    "mypasakon": MYPASAKON_PROFILE,
}

ACCOUNT_ALIASES: dict[str, str] = {
    "mooniex": "mooniex",
    "@mooniex": "mooniex",
    "@587kfqpt": "mooniex",
    "black_liquidity": "black_liquidity",
    "blackliquidity": "black_liquidity",
    "bl": "black_liquidity",
    "@484hmkqs": "black_liquidity",
    "mypasakon": "mypasakon",
    "@mypasakon": "mypasakon",
}


def get_channel_profile(account_slug: str = "mooniex") -> CareChannelProfile:
    key = ACCOUNT_ALIASES.get((account_slug or "mooniex").strip().lower())
    if not key or key not in CARE_CHANNELS:
        raise ValueError(
            f"unknown care account_slug: {account_slug!r} (expected 'mooniex', 'black_liquidity', or 'mypasakon')"
        )
    return CARE_CHANNELS[key]
