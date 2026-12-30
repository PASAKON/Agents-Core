# MX-EA-LINE-01 — Stage A Offline Prototype

Offline prototype, contracts, UI fixtures, cryptographic webhook router simulator, and 6 mandatory pytest suites for **ExpertAdvisorLine (`MX-EA-LINE-01`)**.

> **Stage A Hard Isolation**
> - Zero spend, zero live network calls, zero production credentials.
> - Zero touch to MT5 directories/processes (`mt5-bt`, `mt5-xm-micro`, `ea-v846`, `terminal64.exe`, `dota2.exe`) or Browser Homes (`:9285`, `:9286`).
> - Zero touch to the 4 live production LINE OAs (`@587kfqpt` / `@mooniex`, `@484hmkqs`, `@590jexxd`, `@mypasakon`). Stage B requires a separate staging OA (`MoonieX EA Lab`) approved via CTO + `/run`.
> - Zero `.mq5`, `.mqh`, `.ex5`, or `.set` files in this public repo.

## Layout

- `docs/ROUTING_ARCHITECTURE.md` — Event-split routing diagram, state machine, kill-switch & privacy rules.
- `contracts/event_split_adapter.schema.json` — Ingress event-split adapter contract.
- `contracts/mxea_v1_postback.schema.json` — Strict `mxea.v1` postback payload contract.
- `mx_ea_line/` — Pure-stdlib Python 3.14 prototype modules:
  - `time_utils.py` — Thai timezone (`Asia/Bangkok`, UTC+7) formatting & clock abstraction.
  - `models.py` — Domain types, strict command state machine, account identity & masking, pseudonymizer.
  - `ib_verifier.py` — IB verification gate (`pending` | `verified` | `denied` | `unavailable`) + XM fixture loader.
  - `rich_menu.py` — 2-tab per-user rich menu manager (no channel-wide default override; per-user restore on unlink/kill-switch).
  - `flex_messages.py` — 6 Flex message sets (`start_pairing`, `pending_verification`, `ea_status`, `action_confirmation`, `execution_result`, `offline_stale`) + plain-text fallback.
  - `liff_auth.py` — Server-side LIFF ID token verification (`aud`/`iss`/`exp`/`nonce`/signature) + CSRF `no-store` session manager.
  - `retry_client.py` — Bounded exponential backoff for HTTP `429`/`5xx`, fast-fail for other `4xx`, Flex-to-text fallback.
  - `router.py` — Fail-closed HMAC-SHA256 webhook verifier, event-split adapter, atomic dedup, account isolation, kill-switch.
  - `simulator.py` — Offline end-to-end scenario runner tying webhook, IB gate, rich menu, Flex sender, and EA ACK bridge together.
- `liff/` — Self-contained offline mobile LIFF dashboard prototype (zero external CDN or npm deps).
- `fixtures/` — Exported JSON fixtures for all 6 Flex sets, 2 Rich Menu tabs, and synthetic XM IB fixture.

## Running Tests & Deterministic Simulator

Tests live under `tests/test_mx_ea_line_01_suite*.py` so GitHub CI (`pytest-shard`) discovers and executes all 6 mandatory suites automatically:

```bash
pytest tests/test_mx_ea_line_01_suite*.py
python prototypes/mx-ea-line-01/run_simulator.py
```

## Visual Previews (Offline SVG)

- `previews/flex_6_states.svg` — 6 Flex Message sets
- `previews/rich_menu_2tab.svg` — 2-Tab per-user Rich Menu
- `previews/liff_responsive_ab.svg` — Responsive LIFF Dashboard A/B (populated vs empty/`ยังไม่มีข้อมูล` + stale >180s)
