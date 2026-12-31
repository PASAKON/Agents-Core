# MX-EA-LINE-01 — Clickable Mobile MVP Demo

Single-file, zero-dependency, offline clickable demo (**fake data only, `DEMO` badge everywhere**).

## Open Directly on Mac / Windows

```bash
# Mac
open prototypes/mx-ea-line-01/demo/index.html

# Or serve locally (optional)
python3 -m http.server 8765 -d prototypes/mx-ea-line-01/demo
# then open http://localhost:8765
```

No `npm install`, no CDN, no LINE OA token, no MT5 process, no network calls required.

## End-to-End Clickable Flow (60 seconds)

1. Switch the **2-Tab Per-User Rich Menu** (`บริการ` ↔ `EA`).
2. Tap **`สถานะ EA`** → Flex Status card appears (`DEMO`, TH time, masked account, separate EA vs VPS, separate Estimated vs Confirmed rebate with `ห้ามบวกซ้ำ`).
3. Tap **`ภาพรวม`** or **`บัญชีของฉัน`** → LIFF Dashboard opens → switch **Account A (`****1234` Demo1)** ↔ **Account B (`****5678` Demo1)** (revokes LIFF session + cancels pending on old account).
4. Tap **`พักเปิดไม้ใหม่`** → Action Confirmation card (**60s live countdown**) → tap **Cancel** or **Confirm** → test **Simulated EA ACK (Success / Reject / Duplicate ACK / Double-Tap Dedup)**.
5. Send typed chat (`Buy`, `Close All`, `#ติดต่อแอดมิน`, `ns=mxea.v1&action=pause_new_entries`) → confirms **100% Care pass-through (0 EA commands)**.
6. Toggle **`Heartbeat >180s`** (disables command buttons, warns about existing-position risk) and **`Kill-Switch`** (cancels pending, restores prior menu `richmenu-vip-old`, Care unaffected).

## Limitations

- Uses in-browser JavaScript state simulating the Python router in `prototypes/mx-ea-line-01/mx_ea_line/` (authoritative tests run via `pytest tests/test_mx_ea_line_01_suite*.py` and `test_mx_ea_line_01_demo_mvp.py`).
- No real LINE HMAC verification, RS256 JWKS, Postgres dedup, or live EA ACK bridge in this Stage A preview (Stage B awaits CTO/CEO `/run` approval for isolated `MoonieX EA Lab` staging OA).
- Browser screenshot capture on winbox is skipped here if no isolated headless browser is permitted; the Mac advisor/CEO can open `demo/index.html` directly.
