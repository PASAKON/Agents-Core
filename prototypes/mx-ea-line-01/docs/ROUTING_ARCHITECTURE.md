# MX-EA-LINE-01 — Routing Architecture & Event-Split Adapter Contract

## 1. Hard Boundary Principle

Every incoming LINE webhook batch is verified cryptographically over the **raw request bytes BEFORE logging or JSON parsing**.
Only a **signed, single-user `postback` event** carrying the strict namespace **`mxea.v1`** may enter the EA Router.
**100% of typed chat messages** (including `"Buy"`, `"Close All"`, `"#ติดต่อแอดมิน"`, arbitrary text, or text pretending to contain `"mxea.v1"`), media messages, `follow`/`unfollow`/`join`/`leave` events, and `group`/`room` events pass through to **Care/Support** unchanged with **0 EA commands** invoked.

## 2. Routing Diagram

```mermaid
flowchart TD
    A["LINE Webhook POST (raw bytes + X-Line-Signature)"] --> B{"Channel Secret non-empty?"}
    B -- No --> R1["REJECT 500 empty_secret (0 logs of body/PII)"]
    B -- Yes --> C{"HMAC-SHA256(secret, raw_body) valid?"}
    C -- No --> R2["REJECT 401 invalid_signature (0 logs of body/PII)"]
    C -- Yes --> D["Parse JSON + Check destination == tenant_destination"]
    D -- Mismatch --> R3["REJECT 403 wrong_destination"]
    D -- Match --> E["Iterate events[] independently (mixed-batch safe)"]
    E --> F{"Atomic dedup: webhookEventId seen?"}
    F -- Yes --> R4["SKIP duplicate (0 mutations)"]
    F -- No --> G{"type == 'postback' AND strict mxea.v1 prefix?"}
    G -- No --> CARE["Care/Support Pass-Through (100% intact, 0 EA commands)"]
    G -- Yes --> H{"source.type == 'user'?"}
    H -- No --> CARE_GRP["Reject EA command; pass group/room untouched to Care"]
    H -- Yes --> I{"Kill-Switch feature_flag ea_enabled == True?"}
    I -- No --> KS["HALT EA command; reply kill-switch notice (replyToken-only)"]
    I -- Yes --> J{"Tester Allowlist (if enabled)?"}
    J -- No --> R5["REJECT 403 not_allowlisted"]
    J -- Yes --> K["EA Router: Validate opaque nonce / pairing / confirm token"]
    K --> L["IB Gate + Ownership + Broker Server + DEMO/LIVE Check"]
    L --> M["Atomic commandId Claim & State Machine"]
    M --> N["replyToken-only Flex Response (429/5xx retry + text fallback)"]
```

## 3. Event-Split Adapter Matrix

| Event Type / Source | Example Payload | Routed To | EA Commands Invoked | Care/Support Impact |
|---|---|---|---|---|
| `postback` (`source.type=user`) with valid `mxea.v1` | `ns=mxea.v1&action=status&...` | EA Router | Conditional (after all security gates) | None (isolated) |
| `postback` (`source.type=group/room`) with `mxea.v1` | `ns=mxea.v1&action=pause_new_entries` | Care/Support (rejected from EA) | **0** | Passed through untouched |
| `postback` without `mxea.v1` / `mxea.v2` / malformed | `action=help` | Care/Support | **0** | Passed through untouched |
| `message` (`text`) — `"Buy"`, `"Close All"`, `"#ติดต่อแอดมิน"` | Typed chat command | Care/Support | **0** | Passed through untouched |
| `message` (`text`) — `"ns=mxea.v1&action=pause_new_entries"` | Spoofed typed text | Care/Support | **0** | Passed through untouched |
| `message` (`image`, `video`, `audio`, `file`, `sticker`, `location`) | Media | Care/Support | **0** | Passed through untouched |
| `follow`, `unfollow`, `join`, `leave`, `memberJoined`, `beacon`, `accountLink` | Lifecycle | Care/Support | **0** | Passed through untouched |

## 4. Command State Machine

```mermaid
stateDiagram-v2
    [*] --> pending : Action Confirmation issued (60s TTL, opaque nonce)
    pending --> acknowledged : Valid EA/Broker ACK received before expiry
    pending --> rejected : IB revoked / offline >180s / ownership mismatch / EA reject
    pending --> expired : TTL > 60s elapsed before confirm or ACK
    pending --> cancelled : User taps Cancel / Account switched / Kill-switch OFF
    acknowledged --> [*]
    rejected --> [*]
    expired --> [*]
    cancelled --> [*]
```

- **No success before ACK**: `execution_result` never reports success while state is `pending`.
- **At-most-once mutation**: `webhookEventId` and `commandId` are atomically claimed prior to side effects.
- **Immutable terminal states**: Duplicate ACKs, late confirms, or re-enabling the kill-switch never resurrect a terminal command.
- **Stale/Offline (>180s heartbeat)**: Command buttons are omitted/disabled in Flex cards and mutating commands are rejected.

## 5. Account Identity & Privacy

- Canonical account key: `(broker_server, account_number, env)` where `env` is strictly `DEMO` or `LIVE`.
- Same account number on two different broker servers = two distinct accounts.
- Display mask: `****<last4>` (never full account number, never MT5 password).
- Log pseudonym: `u_<12hex>` computed via keyed HMAC-SHA256.
- Unverified webhook payloads, secrets, nonces, pairing codes, and `replyToken` values are never logged.

## 6. Per-User Rich Menu & Kill-Switch

- Never overwrites the channel-wide default Rich Menu.
- On link: stores the user's prior per-user menu ID (`previous_menu_id`, or `None` for channel default).
- On unlink: restores that specific user's `previous_menu_id`.
- On kill-switch OFF:
  1. Immediately halts all new EA commands.
  2. Atomically transitions all `pending` commands to `cancelled` (`reason=kill_switch`).
  3. Restores all linked EA users' previous per-user Rich Menus.
  4. Leaves Care/Support routing and non-EA user menus 100% unaffected.
