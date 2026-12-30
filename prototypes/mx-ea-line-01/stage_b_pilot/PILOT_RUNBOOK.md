# MX-EA-LINE-01 — Stage B / Private Pilot Package (Dry-Run Only)

> **BOUNDARY STATUS: DO NOT EXECUTE LIVE UNTIL CTO SCOPE IS CONFIRMED.**
> - CEO approved Stage B grant `Q-20261230-0958-2b7a` (`MoonieX EA Lab` + scoped test proxy).
> - Mac advisor noted CEO verbally requested private pilot on SomPong `@590jexxd`; **do NOT execute against `@590jexxd` until CTO explicitly confirms scope replacing the prior restriction**.
> - Zero raw keys/tokens in this folder. Single operator coordinates with CTO via scoped proxy (`bot-info`, `validate-flex`, `reply-tester`, `richmenu-tester`, `mock-reset`, `logs`).

## Hard Safety Guarantees

- **NEVER** calls `/v2/bot/user/all/richmenu` (channel default untouched).
- **NEVER** calls `/v2/bot/channel/webhook/endpoint` (existing webhook untouched).
- **NEVER** calls `/v2/bot/message/push`, `/broadcast`, or `/multicast` (`replyToken`-only).
- **NEVER** touches family/groups, other users, or live MT5 trades.
- **ALWAYS** snapshots the single pilot tester's exact prior per-user menu ID (`GET /v2/bot/user/{uid}/richmenu`) before linking, and restores it verbatim on rollback.

## Contents

- `line_richmenu_tab1_services.json` — valid LINE Messaging API Rich Menu JSON (`2500x1686`, native `richmenuswitch` alias).
- `line_richmenu_tab2_ea.json` — valid LINE Messaging API Rich Menu JSON (`2500x1686`, 6 EA buttons, labels `<=20` chars, `chatBarText <=14` chars).
- `line_richmenu_aliases.json` — native alias map (`richmenu-alias-mxea-services` ↔ `richmenu-alias-mxea-ea`).
- `richmenu_tab1_services_2500x1686.svg` & `richmenu_tab2_ea_2500x1686.svg` — visual vector templates with Thai typography.
- `generate_richmenu_pngs.py` — pure-stdlib `2500x1686` RGB PNG generator (`<1 MB`, zero Pillow dependency) matching JSON hitboxes.
- `flex_mobile_launcher.json` — valid LINE Flex Message launching the isolated HTTPS demo URI (`DEMO` badge, masked account, no-MT5-password warning, `replyToken`-only).
- `pilot_operator.py` — strictly dry-run apply & per-user rollback plan builder asserting zero forbidden endpoints.

## Dry-Run Commands

```bash
python prototypes/mx-ea-line-01/stage_b_pilot/generate_richmenu_pngs.py
python prototypes/mx-ea-line-01/stage_b_pilot/pilot_operator.py
pytest tests/test_mx_ea_line_01_stage_b_pilot.py
```

## Rollback

- If tester had a prior per-user menu ID (`previous_menu_id`): `POST /v2/bot/user/{uid}/richmenu/{previous_menu_id}`.
- If tester had no prior per-user menu (`previous_menu_id = null`): `DELETE /v2/bot/user/{uid}/richmenu`.
