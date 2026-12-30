# MX-EA-LINE-01 — Operations, Kill-Switch & Rollback Runbook

## 1. Hard Separation Rules

- **Production OAs off-limits in Stage A/B:** `@mooniex` (`@587kfqpt`), `@484hmkqs`, `@mypasakon`.
- **SomPong (`@590jexxd`) fallback launcher** (`sompong_launcher/`) has **NO EA webhook, NO aliases, NO postbacks, NO message triggers** — 1 flat `2500x843` `uri` menu opening a validated real public HTTPS demo URL only. Execute ONLY after CTO confirms scoped GO.
- **Isolated staging (`MoonieX EA Lab`, grant `Q-20261230-0958-2b7a`)** uses CTO's 6-verb scoped proxy (`bot-info`, `validate-flex`, `reply-tester`, `richmenu-tester`, `mock-reset`, `logs`) — zero raw secrets handed to agents.

## 2. Pre-Change Snapshot (Mandatory Before Any Live Per-User Bind)

1. Call `bot-info` on staging OA and run `check_bot_id_collision()` against all known prod `basicId`/`premiumId`/`userId` values. Stop immediately on any collision.
2. Snapshot the pilot tester's current per-user menu ID (`GET /v2/bot/user/{uid}/richmenu` -> record `previous_menu_id` or `null`).
3. Record screenshots of staging OA default menu, welcome message, auto-reply, keyword reply, and chat mode.

## 3. Kill-Switch Procedure (`ea_enabled = false`)

1. Toggle feature flag `ea_enabled` to `false`.
2. Verify all `pending` commands transition atomically to `cancelled` (`reason=kill_switch`).
3. Verify linked EA users' previous per-user Rich Menus are restored (`overridesChannelDefault=false`).
4. Verify Care/Support typed chat (`#ติดต่อแอดมิน`, arbitrary text, media, `follow`) continues 100% unaffected.
5. **Re-enable safety:** setting `ea_enabled` back to `true` **never replays** cancelled commands.
6. **Open-position risk reminder:** disabling EA commands, IB expiry, or a LINE outage never disables risk rules on existing open MT5 positions.

## 4. Per-User Rich Menu Rollback

- If `previous_menu_id` was recorded: `POST /v2/bot/user/{uid}/richmenu/{previous_menu_id}`.
- If `previous_menu_id` was `null`: `DELETE /v2/bot/user/{uid}/richmenu`.
- Never call `/v2/bot/user/all/richmenu`, `/v2/bot/channel/webhook/endpoint`, `/v2/bot/message/push`, or `/v2/bot/message/broadcast`.

## 5. Stage B Execution Checklist (Once CTO Sends Proxy Endpoint)

- [ ] `bot-info` returns staging IDs with `collision_free == True`
- [ ] `validate-flex` passes for all 6 JSON fixtures under `fixtures/flex/` + `stage_b_pilot/flex_mobile_launcher.json`
- [ ] `richmenu-tester` `snapshot` -> `bind` -> `switch` -> `restore` preserves exact prior menu
- [ ] `reply-tester` confirms `replyToken`-only delivery (zero push)
- [ ] `logs` confirms pseudonymized entries (`u_<12hex>`, `****1234`, zero raw tokens/nonces/passwords)
- [ ] `mock-reset` leaves staging clean
