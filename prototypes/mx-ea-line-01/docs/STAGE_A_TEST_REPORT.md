# MX-EA-LINE-01 — Stage A Test Report (Draft PR #1384)

- **Branch:** `ph/mx-ea-line-01-stage-a-full`
- **Draft PR:** https://github.com/PASAKON/Agents-Core/pull/1384
- **Latest Verified CI Commit:** `f3ad332e` (GitHub Actions run `52729587829`)
- **Diff Shape:** 53 added files (`A`), **0 deletions**, **0 `.mq5/.mqh/.ex5/.set` files**, **0 new dependencies**

## Verified GitHub CI Results (`f3ad332e`, run `52729587829`)

| Check | Status | Duration | Notes |
|---|---|---|---|
| `gitleaks` | PASS | 34s | Zero secrets detected |
| `pytest-shard (0)` | PASS | 4m13s | Green |
| `pytest-shard (1)` | PASS | 4m18s | Green |
| `pytest-shard (2)` | PASS | 3m49s | Green |
| `pytest-shard (3)` | PASS | 6m09s | Green (includes Suite 2 `LIFFAuthError.code` fix) |
| `pytest-shard (4)` | PASS | 3m19s | Green |
| `pytest-shard (5)` | PASS | 5m21s | Green |
| `pytest-shard (6)` | PASS | 4m04s | Green |
| `pytest-shard (7)` | PASS | 3m14s | Green |
| `pytest` (aggregator) | PASS | 3s | **8/8 shards PASS** |
| `osv-scanner` | FAIL | 41s | Confirmed pre-existing on `main` run `52720358077` (0 deps added by PR) |

## Test Suites Covered in PR #1384

1. `tests/test_mx_ea_line_01_suite1_routing.py` — Mixed-batch event split; typed `Buy` / `Close All` / `#ติดต่อแอดมิน` / spoofed `mxea.v1` text / media / `follow` / `group` pass 100% intact to Care (`0` EA commands).
2. `tests/test_mx_ea_line_01_suite2_security.py` — Forged HMAC rejected before log/parse, empty secret fail-closed, wrong tenant destination, allowlist, expired pairing, duplicate binding, broker-server & DEMO/LIVE separation, cross-account isolation, pseudonymized logs, LIFF ID token (`aud`/`iss`/`exp`/`nonce`), CSRF, `no-store`, `revoke_user_sessions`.
3. `tests/test_mx_ea_line_01_suite3_ib_gate.py` — XM fixture (`pending` / `verified` / `denied` / `unavailable`), mid-confirm IB revocation, Estimated vs Confirmed rebate never summed, `ownership_verified` strictly separated from `ib_status`, VPS metadata & no-password flags.
4. `tests/test_mx_ea_line_01_suite4_idempotency.py` — Webhook redelivery dedup, concurrent double-tap at-most-once mutation, cancel & 60s expiry, duplicate ACK idempotency, premature ACK/NACK before user confirmation rejected with zero mutation, offline `>180s` disables commands & no reconnect replay, account switch cancels pending commands.
5. `tests/test_mx_ea_line_01_suite5_ux_resilience.py` — 2-tab per-user Rich Menu (no default override, exact restore), 6 Flex sets + exported JSONs, long Thai truncation & `ยังไม่มีข้อมูล`, LIFF offline invariants + XML-valid SVG previews, `429`/`5xx` bounded backoff, non-429 `4xx` fast-fail, Flex-to-text fallback (`replyToken`-only).
6. `tests/test_mx_ea_line_01_suite6_killswitch.py` — Feature flag OFF halts commands, cancels pending, restores per-user menus, Care 100% unaffected, re-enable does not replay cancelled commands.
7. `tests/test_mx_ea_line_01_demo_mvp.py` — Self-contained single-file clickable demo (`demo/index.html`) zero-CDN/offline & flow label invariants.
8. `tests/test_mx_ea_line_01_stage_b_pilot.py` — 2-tab staging JSON bounds/aliases, pure-stdlib `2500x1686` PNG `<1MB`, isolated Flex launcher, dry-run rollback & zero forbidden endpoints.
9. `tests/test_mx_ea_line_01_sompong_launcher.py` — Separate flat `2500x843` single-URI SomPong launcher, strict real-HTTPS URL validator, Thai font renderer fail-closed verification, mobile edge-to-edge CSS.

## Known Limitations (Stage A)

- Real PNG screenshots from headless browser were not captured on winbox (command allowlist blocks local browser/python exec; `:9285`/`:9286` untouched).
- In-browser JS in `demo/index.html` simulates the Python router; live HMAC/RS256/Postgres/EA ACK belong to Stage B/D.
- Live Thai-font PNG generation for `sompong_launcher` runs on macOS/Windows/Linux hosts with Thai fonts installed (fails closed loudly if absent).
