"""Isolated BLACK LIQUIDITY LINE Official Account (@484hmkqs) 2-Gear LuNar Responder.

Operates strictly on `https://chat.line.biz/U99c5594629de944663aedf8a57396c14` via
`winbox:9285` CDP tunnel (`127.0.0.1:19285 -> winbox:9285`) without ever touching
`@mooniex`'s existing tab (`U1434fa89bc696a8ba3e84e6fd6f8e70b`) or spending LINE API quota.
"""
from __future__ import annotations

BL_BOT_ID = "U99c5594629de944663aedf8a57396c14"
BL_BASIC_ID = "@484hmkqs"
BL_DISPLAY_NAME = "BLACK LIQUIDITY"
MOONIEX_BOT_ID = "U1434fa89bc696a8ba3e84e6fd6f8e70b"
BL_OA_CHAT_URL = f"https://chat.line.biz/{BL_BOT_ID}"
