"""Cryptographic webhook router, event-split adapter, dedup, isolation, and kill-switch."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from .flex_messages import (
    build_action_confirmation_flex,
    build_ea_status_flex,
    build_execution_result_flex,
    build_offline_stale_flex,
    build_pending_verification_flex,
    build_start_pairing_flex,
)
from .ib_verifier import IBVerifier
from .models import (
    CONFIRM_EXPIRY_SECONDS,
    PAIRING_EXPIRY_SECONDS,
    AccountEnv,
    AccountKey,
    AccountRecord,
    AccountSnapshot,
    CommandRecord,
    CommandState,
    CommandType,
    IBStatus,
    PairingSession,
    make_opaque_token,
    make_pairing_code,
    pseudonymize_user,
)
from .rich_menu import PerUserRichMenuManager
from .time_utils import ClockFn, format_thai_time

MXEA_NAMESPACE = "mxea.v1"
ALLOWED_POSTBACK_ACTIONS: frozenset[str] = frozenset(
    {
        "start_pairing",
        "check_verification",
        "status",
        "pause_new_entries",
        "resume_ea",
        "confirm_command",
        "cancel_command",
        "switch_account",
        "unlink_account",
        "risk_summary",
        "switch_tab",
    }
)
ALLOWED_POSTBACK_KEYS: frozenset[str] = frozenset(
    {"ns", "action", "nonce", "command_id", "account_ref", "env", "tab", "code"}
)


def compute_line_signature(raw_body: bytes, channel_secret: str) -> str:
    digest = hmac.new(channel_secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def parse_strict_mxea_postback(data: str | None) -> dict[str, str] | None:
    if not isinstance(data, str) or not data.strip():
        return None
    raw = data.strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(obj, dict):
            return None
        parsed = {str(k): str(v) for k, v in obj.items() if isinstance(k, str) and isinstance(v, str)}
    else:
        pairs = urllib.parse.parse_qsl(raw, keep_blank_values=False, strict_parsing=False)
        parsed = {}
        for k, v in pairs:
            if k in parsed:
                return None
            parsed[k] = v

    if parsed.get("ns") != MXEA_NAMESPACE:
        return None
    action = parsed.get("action")
    if action not in ALLOWED_POSTBACK_ACTIONS:
        return None
    if not set(parsed.keys()).issubset(ALLOWED_POSTBACK_KEYS):
        return None
    return parsed


@dataclass
class RouterConfig:
    channel_secret: str
    tenant_destination: str
    log_hmac_key: str
    ea_enabled: bool = True
    allowlist_mode: bool = True
    tester_allowlist: set[str] = field(default_factory=set)


@dataclass
class RoutingDecision:
    http_status: int
    accepted: bool
    reason: str
    ea_replies: list[tuple[str | None, dict[str, Any]]] = field(default_factory=list)
    care_events: list[dict[str, Any]] = field(default_factory=list)
    deduplicated_event_ids: list[str] = field(default_factory=list)
    ea_commands_triggered: int = 0
    rejected_ea_events: list[dict[str, Any]] = field(default_factory=list)


class WebhookRouter:
    def __init__(
        self,
        config: RouterConfig,
        *,
        ib_verifier: IBVerifier,
        rich_menu: PerUserRichMenuManager,
        clock_fn: ClockFn | None = None,
    ) -> None:
        self.config = config
        self.ib_verifier = ib_verifier
        self.rich_menu = rich_menu
        self._clock = clock_fn
        self._lock = threading.RLock()

        self._seen_webhook_events: set[str] = set()
        self._accounts_by_ref: dict[str, AccountRecord] = {}
        self._account_ref_by_canonical: dict[str, str] = {}
        self._active_account_by_user: dict[str, str] = {}
        self._pairing_sessions: dict[str, PairingSession] = {}
        self._commands_by_id: dict[str, CommandRecord] = {}
        self._executed_command_ids: set[str] = set()
        self._care_inbox: list[dict[str, Any]] = []
        self._logs: list[dict[str, Any]] = []
        self._command_seq = 0

    def _now(self) -> float:
        if self._clock is not None:
            return float(self._clock())
        import time

        return time.time()

    def _log(self, event: str, *, user_id: str | None = None, masked_account: str | None = None, **safe_fields: Any) -> None:
        entry: dict[str, Any] = {"ts_th": format_thai_time(self._now()), "event": event}
        if user_id is not None:
            entry["user_pseudo"] = pseudonymize_user(user_id, self.config.log_hmac_key)
        if masked_account is not None:
            entry["masked_account"] = masked_account
        for k, v in safe_fields.items():
            entry[k] = v
        with self._lock:
            self._logs.append(entry)

    @property
    def logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._logs)

    @property
    def care_inbox(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._care_inbox)

    def set_ea_enabled(self, enabled: bool) -> dict[str, Any]:
        now_ts = self._now()
        cancelled_ids: list[str] = []
        restored_users: list[str] = []
        with self._lock:
            self.config.ea_enabled = bool(enabled)
            if not enabled:
                for cmd in self._commands_by_id.values():
                    if cmd.state == CommandState.PENDING:
                        cmd.transition(CommandState.CANCELLED, now_ts=now_ts, reason="kill_switch")
                        cancelled_ids.append(cmd.command_id)
                restored_users = self.rich_menu.restore_all_ea_users()
        self._log(
            "kill_switch_toggled",
            ea_enabled=bool(enabled),
            cancelled_count=len(cancelled_ids),
            restored_menu_count=len(restored_users),
        )
        return {
            "ea_enabled": bool(enabled),
            "cancelled_command_ids": cancelled_ids,
            "restored_user_count": len(restored_users),
        }

    def _next_command_id(self) -> str:
        self._command_seq += 1
        return f"cmd_{self._command_seq:06d}_{make_opaque_token(4)}"

    def issue_pairing_session(
        self,
        *,
        user_id: str,
        broker_server: str,
        account_number: str,
        env: AccountEnv,
    ) -> tuple[PairingSession, dict[str, Any]]:
        now_ts = self._now()
        key = AccountKey(broker_server=broker_server, account_number=account_number, env=env)
        with self._lock:
            if key.canonical_id in self._account_ref_by_canonical:
                raise ValueError("duplicate_account_binding")
            code = make_pairing_code()
            session = PairingSession(
                code=code,
                user_id=user_id,
                key=key,
                created_at=now_ts,
                expires_at=now_ts + PAIRING_EXPIRY_SECONDS,
            )
            self._pairing_sessions[code] = session
        flex = build_start_pairing_flex(
            pairing_code=code,
            account_number=account_number,
            broker_server=broker_server,
            env=env.value,
            now_ts=now_ts,
            expires_at_ts=session.expires_at,
        )
        self._log("pairing_issued", user_id=user_id, masked_account=key.masked, env=env.value, broker_server=broker_server)
        return session, flex

    def complete_pairing(self, *, user_id: str, code: str, label: str | None = None) -> AccountRecord:
        now_ts = self._now()
        with self._lock:
            session = self._pairing_sessions.get(code)
            if session is None:
                raise PermissionError("invalid_pairing_code")
            if session.user_id != user_id:
                raise PermissionError("pairing_owner_mismatch")
            if session.consumed:
                raise PermissionError("pairing_code_replayed")
            if session.is_expired(now_ts):
                raise PermissionError("pairing_code_expired")
            if session.key.canonical_id in self._account_ref_by_canonical:
                raise ValueError("duplicate_account_binding")

            ib_res = self.ib_verifier.check(session.key)
            account_ref = f"acc_{make_opaque_token(9)}"
            acct = AccountRecord(
                account_ref=account_ref,
                owner_user_id=user_id,
                key=session.key,
                ib_status=ib_res.status,
                ownership_verified=True,  # Proven via single-use 5-min pairing session owned by user_id
                label=label or f"{session.key.env.value} {session.key.broker_server}",
                snapshot=AccountSnapshot(
                    ea_state="running" if ib_res.status == IBStatus.VERIFIED else None,
                    vps_state="online" if ib_res.status == IBStatus.VERIFIED else None,
                    vps_owner_mode="own" if ib_res.status == IBStatus.VERIFIED else None,
                    period_label="รอบปัจจุบัน (DEMO fixture)" if ib_res.status == IBStatus.VERIFIED else None,
                    currency="USD" if ib_res.status == IBStatus.VERIFIED else None,
                    data_source="offline_xm_fixture" if ib_res.status == IBStatus.VERIFIED else None,
                    last_heartbeat_ts=now_ts if ib_res.status == IBStatus.VERIFIED else None,
                    estimated_rebate_usd=ib_res.estimated_rebate_usd,
                    confirmed_rebate_usd=ib_res.confirmed_rebate_usd,
                ),
            )
            session.consumed = True
            self._accounts_by_ref[account_ref] = acct
            self._account_ref_by_canonical[session.key.canonical_id] = account_ref
            self._active_account_by_user[user_id] = account_ref
            self.rich_menu.link_ea_user(user_id, initial_tab="ea")

        self._log(
            "pairing_completed",
            user_id=user_id,
            masked_account=acct.key.masked,
            env=acct.key.env.value,
            broker_server=acct.key.broker_server,
            ib_status=acct.ib_status.value,
        )
        return acct

    def update_snapshot(self, account_ref: str, snapshot: AccountSnapshot) -> None:
        with self._lock:
            acct = self._accounts_by_ref.get(account_ref)
            if acct is None:
                raise KeyError("account_not_found")
            acct.snapshot = snapshot

    def get_account_for_user(self, user_id: str, account_ref: str) -> AccountRecord:
        with self._lock:
            acct = self._accounts_by_ref.get(account_ref)
            if acct is None or not acct.active:
                raise PermissionError("account_not_found")
            if acct.owner_user_id != user_id:
                raise PermissionError("cross_account_denied")
            return acct

    def get_command(self, command_id: str) -> CommandRecord | None:
        with self._lock:
            return self._commands_by_id.get(command_id)

    def get_user_command_history(self, user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [c.to_history_dict() for c in self._commands_by_id.values() if c.user_id == user_id]

    def get_user_dashboard(self, user_id: str, *, account_ref: str | None = None) -> dict[str, Any]:
        now_ts = self._now()
        with self._lock:
            ref = account_ref or self._active_account_by_user.get(user_id)
            if ref is None:
                raise PermissionError("no_linked_account")
            acct = self.get_account_for_user(user_id, ref)
            ib_res = self.ib_verifier.check(acct.key)
            acct.ib_status = ib_res.status
            acct.snapshot.estimated_rebate_usd = ib_res.estimated_rebate_usd
            acct.snapshot.confirmed_rebate_usd = ib_res.confirmed_rebate_usd
            summary = acct.public_summary(now_ts=now_ts)
            all_user_accounts = [
                {
                    "account_ref": a.account_ref,
                    "masked_account": a.key.masked,
                    "broker_server": a.key.broker_server,
                    "env": a.key.env.value,
                    "ib_status": a.ib_status.value,
                    "selected": a.account_ref == ref,
                }
                for a in self._accounts_by_ref.values()
                if a.owner_user_id == user_id and a.active
            ]
        return {
            "active_account": summary,
            "accounts": all_user_accounts,
            "command_history": self.get_user_command_history(user_id),
            "ea_enabled": self.config.ea_enabled,
            "server_time_th": format_thai_time(now_ts),
        }

    def expire_stale_commands(self) -> list[str]:
        now_ts = self._now()
        expired: list[str] = []
        with self._lock:
            for cmd in self._commands_by_id.values():
                if cmd.state == CommandState.PENDING and cmd.is_expired(now_ts):
                    cmd.transition(CommandState.EXPIRED, now_ts=now_ts, reason="expired_60s")
                    expired.append(cmd.command_id)
        return expired

    def receive_ea_ack(
        self,
        command_id: str,
        *,
        accepted: bool,
        reason: str = "ea_ack",
    ) -> tuple[CommandRecord, bool, dict[str, Any]]:
        now_ts = self._now()
        with self._lock:
            cmd = self._commands_by_id.get(command_id)
            if cmd is None:
                raise KeyError("command_not_found")
            if cmd.is_terminal:
                return cmd, False, build_execution_result_flex(command=cmd, now_ts=now_ts)
            if cmd.is_expired(now_ts):
                cmd.transition(CommandState.EXPIRED, now_ts=now_ts, reason="ack_after_expiry")
                return cmd, True, build_execution_result_flex(command=cmd, now_ts=now_ts)
            if not cmd.confirmed or command_id not in self._executed_command_ids or cmd.executed_count < 1:
                # Reject premature ACK before user confirmation & dispatch; zero state or account mutation.
                self._log(
                    "ea_ack_rejected_unconfirmed",
                    user_id=cmd.user_id,
                    masked_account=cmd.account_key.masked,
                    command_id=cmd.command_id,
                    state=cmd.state.value,
                    reason="ack_before_confirm",
                )
                return cmd, False, build_execution_result_flex(command=cmd, now_ts=now_ts)
            if accepted:
                cmd.transition(CommandState.ACKNOWLEDGED, now_ts=now_ts, reason=reason)
                acct = self._accounts_by_ref.get(cmd.account_ref)
                if acct and acct.active:
                    if cmd.command_type == CommandType.PAUSE_NEW_ENTRIES:
                        acct.snapshot.ea_state = "paused"
                    elif cmd.command_type == CommandType.RESUME_EA:
                        acct.snapshot.ea_state = "running"
                    elif cmd.command_type == CommandType.UNLINK_ACCOUNT:
                        acct.active = False
                        self._account_ref_by_canonical.pop(acct.key.canonical_id, None)
                        if self._active_account_by_user.get(cmd.user_id) == acct.account_ref:
                            self._active_account_by_user.pop(cmd.user_id, None)
                        self.rich_menu.unlink_ea_user(cmd.user_id)
            else:
                cmd.transition(CommandState.REJECTED, now_ts=now_ts, reason=reason)

            self._log(
                "ea_ack_processed",
                user_id=cmd.user_id,
                masked_account=cmd.account_key.masked,
                command_id=cmd.command_id,
                state=cmd.state.value,
                reason=reason,
            )
            return cmd, True, build_execution_result_flex(command=cmd, now_ts=now_ts)

    def switch_user_account(self, *, user_id: str, target_account_ref: str) -> dict[str, Any]:
        now_ts = self._now()
        with self._lock:
            target = self.get_account_for_user(user_id, target_account_ref)
            self._active_account_by_user[user_id] = target.account_ref
            cancelled: list[str] = []
            for cmd in self._commands_by_id.values():
                if cmd.user_id == user_id and cmd.state == CommandState.PENDING and cmd.account_ref != target.account_ref:
                    cmd.transition(CommandState.CANCELLED, now_ts=now_ts, reason="account_switched")
                    cancelled.append(cmd.command_id)
        self._log(
            "account_switched",
            user_id=user_id,
            masked_account=target.key.masked,
            env=target.key.env.value,
            cancelled_pending=len(cancelled),
        )
        return {
            "active_account_ref": target.account_ref,
            "masked_account": target.key.masked,
            "cancelled_command_ids": cancelled,
        }

    def handle_webhook(self, raw_body: bytes, signature: str | None) -> RoutingDecision:
        if not self.config.channel_secret or not self.config.channel_secret.strip():
            return RoutingDecision(http_status=500, accepted=False, reason="empty_secret")

        if not signature or not isinstance(raw_body, (bytes, bytearray)):
            return RoutingDecision(http_status=401, accepted=False, reason="invalid_signature")
        expected_sig = compute_line_signature(bytes(raw_body), self.config.channel_secret)
        if not hmac.compare_digest(signature.strip(), expected_sig):
            return RoutingDecision(http_status=401, accepted=False, reason="invalid_signature")

        try:
            payload = json.loads(bytes(raw_body).decode("utf-8"))
        except Exception:
            return RoutingDecision(http_status=400, accepted=False, reason="invalid_json")
        if not isinstance(payload, dict):
            return RoutingDecision(http_status=400, accepted=False, reason="invalid_payload")

        if payload.get("destination") != self.config.tenant_destination:
            self._log("webhook_rejected", reason="wrong_destination")
            return RoutingDecision(http_status=403, accepted=False, reason="wrong_destination")

        events = payload.get("events")
        if not isinstance(events, list):
            return RoutingDecision(http_status=400, accepted=False, reason="invalid_events")

        decision = RoutingDecision(http_status=200, accepted=True, reason="ok")
        for event in events:
            if isinstance(event, dict):
                self._route_single_event(event, decision)
        return decision

    def _route_single_event(self, event: dict[str, Any], decision: RoutingDecision) -> None:
        event_id = str(event.get("webhookEventId") or "").strip()
        if event_id:
            with self._lock:
                if event_id in self._seen_webhook_events:
                    decision.deduplicated_event_ids.append(event_id)
                    return
                self._seen_webhook_events.add(event_id)

        ev_type = event.get("type")
        source = event.get("source") if isinstance(event.get("source"), dict) else {}
        source_type = source.get("type")
        reply_token = event.get("replyToken")

        if ev_type != "postback":
            self._pass_to_care(event, decision)
            return

        postback_data = (event.get("postback") or {}).get("data") if isinstance(event.get("postback"), dict) else None
        parsed = parse_strict_mxea_postback(postback_data)
        if parsed is None:
            self._pass_to_care(event, decision)
            return

        if source_type != "user":
            decision.rejected_ea_events.append({"webhookEventId": event_id, "reason": "non_user_source"})
            self._pass_to_care(event, decision)
            return

        user_id = str(source.get("userId") or "").strip()
        if not user_id:
            decision.rejected_ea_events.append({"webhookEventId": event_id, "reason": "missing_user_id"})
            return

        if not self.config.ea_enabled:
            decision.rejected_ea_events.append({"webhookEventId": event_id, "reason": "kill_switch_off"})
            self._log("ea_event_blocked", user_id=user_id, reason="kill_switch_off", action=parsed["action"])
            decision.ea_replies.append(
                (
                    reply_token,
                    {
                        "type": "text",
                        "text": "ระบบ EA ปิดปรับปรุงชั่วคราว (Kill-Switch) กรุณาใช้งานแชทบริการปกติหรือติดต่อแอดมิน",
                        "transport": "replyToken_only",
                        "push_allowed": False,
                    },
                )
            )
            return

        if self.config.allowlist_mode and user_id not in self.config.tester_allowlist:
            decision.rejected_ea_events.append({"webhookEventId": event_id, "reason": "not_allowlisted"})
            self._log("ea_event_blocked", user_id=user_id, reason="not_allowlisted", action=parsed["action"])
            return

        self._handle_ea_postback(user_id=user_id, parsed=parsed, reply_token=reply_token, decision=decision)

    def _pass_to_care(self, event: dict[str, Any], decision: RoutingDecision) -> None:
        decision.care_events.append(event)
        with self._lock:
            self._care_inbox.append(event)

    def _handle_ea_postback(
        self,
        *,
        user_id: str,
        parsed: dict[str, str],
        reply_token: str | None,
        decision: RoutingDecision,
    ) -> None:
        action = parsed["action"]
        now_ts = self._now()

        if action == "switch_tab":
            tab = parsed.get("tab")
            if tab in ("services", "ea"):
                try:
                    self.rich_menu.switch_tab(user_id, tab)
                    self._log("rich_menu_tab_switched", user_id=user_id, tab=tab)
                except KeyError:
                    decision.rejected_ea_events.append({"reason": "user_not_linked"})
            return

        if action == "check_verification":
            code = parsed.get("code")
            if code:
                with self._lock:
                    sess = self._pairing_sessions.get(code)
                if sess is None or sess.user_id != user_id or sess.consumed or sess.is_expired(now_ts):
                    decision.rejected_ea_events.append({"reason": "invalid_or_expired_pairing"})
                    return
                try:
                    acct = self.complete_pairing(user_id=user_id, code=code)
                except (PermissionError, ValueError) as exc:
                    decision.rejected_ea_events.append({"reason": str(exc)})
                    return
            else:
                acc_ref = parsed.get("account_ref") or self._active_account_by_user.get(user_id)
                if not acc_ref:
                    decision.rejected_ea_events.append({"reason": "account_not_found"})
                    return
                try:
                    acct = self.get_account_for_user(user_id, acc_ref)
                except PermissionError as exc:
                    decision.rejected_ea_events.append({"reason": str(exc)})
                    return
            ib_res = self.ib_verifier.check(acct.key)
            acct.ib_status = ib_res.status
            if ib_res.status == IBStatus.VERIFIED:
                flex = build_ea_status_flex(account=acct, now_ts=now_ts)
            else:
                flex = build_pending_verification_flex(account=acct, ib_status=ib_res.status, now_ts=now_ts, note=ib_res.reason)
            decision.ea_replies.append((reply_token, flex))
            return

        if action in ("status", "risk_summary"):
            acc_ref = parsed.get("account_ref") or self._active_account_by_user.get(user_id)
            if not acc_ref:
                decision.rejected_ea_events.append({"reason": "no_linked_account"})
                return
            try:
                acct = self.get_account_for_user(user_id, acc_ref)
            except PermissionError as exc:
                decision.rejected_ea_events.append({"reason": str(exc)})
                return
            ib_res = self.ib_verifier.check(acct.key)
            acct.ib_status = ib_res.status
            if ib_res.status != IBStatus.VERIFIED:
                flex = build_pending_verification_flex(account=acct, ib_status=ib_res.status, now_ts=now_ts, note=ib_res.reason)
            else:
                note = f"Drawdown ปัจจุบัน: {acct.snapshot.drawdown_pct}%" if action == "risk_summary" and acct.snapshot.drawdown_pct is not None else None
                flex = build_ea_status_flex(account=acct, now_ts=now_ts, extra_note=note)
            decision.ea_replies.append((reply_token, flex))
            return

        if action in ("pause_new_entries", "resume_ea", "unlink_account"):
            self._issue_confirmation(user_id=user_id, action=action, parsed=parsed, reply_token=reply_token, decision=decision)
            return

        if action == "switch_account":
            target_ref = parsed.get("account_ref")
            if not target_ref:
                decision.rejected_ea_events.append({"reason": "missing_account_ref"})
                return
            try:
                self.switch_user_account(user_id=user_id, target_account_ref=target_ref)
                acct = self.get_account_for_user(user_id, target_ref)
            except PermissionError as exc:
                decision.rejected_ea_events.append({"reason": str(exc)})
                return
            decision.ea_replies.append((reply_token, build_ea_status_flex(account=acct, now_ts=now_ts)))
            return

        if action == "confirm_command":
            self._confirm_command(user_id=user_id, parsed=parsed, reply_token=reply_token, decision=decision)
            return

        if action == "cancel_command":
            self._cancel_command(user_id=user_id, parsed=parsed, reply_token=reply_token, decision=decision)
            return

    def _issue_confirmation(
        self,
        *,
        user_id: str,
        action: str,
        parsed: dict[str, str],
        reply_token: str | None,
        decision: RoutingDecision,
    ) -> None:
        now_ts = self._now()
        acc_ref = parsed.get("account_ref") or self._active_account_by_user.get(user_id)
        if not acc_ref:
            decision.rejected_ea_events.append({"reason": "no_linked_account"})
            return
        try:
            acct = self.get_account_for_user(user_id, acc_ref)
        except PermissionError as exc:
            decision.rejected_ea_events.append({"reason": str(exc)})
            return

        req_env = parsed.get("env")
        if req_env and req_env != acct.key.env.value:
            decision.rejected_ea_events.append({"reason": "env_mismatch"})
            self._log("env_mismatch_blocked", user_id=user_id, masked_account=acct.key.masked, expected=acct.key.env.value, got=req_env)
            return

        # Verified IB alone NEVER proves account ownership.
        if not acct.ownership_verified:
            decision.rejected_ea_events.append({"reason": "ownership_unverified"})
            decision.ea_replies.append(
                (reply_token, build_pending_verification_flex(account=acct, ib_status=acct.ib_status, now_ts=now_ts, note="ต้องยืนยันความเป็นเจ้าของบัญชีแยกจากสถานะ IB"))
            )
            return

        ib_res = self.ib_verifier.check(acct.key)
        acct.ib_status = ib_res.status
        if not ib_res.allows_ea_actions:
            decision.rejected_ea_events.append({"reason": f"ib_{ib_res.status.value}"})
            decision.ea_replies.append(
                (reply_token, build_pending_verification_flex(account=acct, ib_status=ib_res.status, now_ts=now_ts, note=ib_res.reason))
            )
            return

        if action in ("pause_new_entries", "resume_ea") and acct.snapshot.is_stale(now_ts):
            decision.rejected_ea_events.append({"reason": "offline_stale"})
            decision.ea_replies.append((reply_token, build_offline_stale_flex(account=acct, now_ts=now_ts)))
            return

        with self._lock:
            cmd = CommandRecord(
                command_id=self._next_command_id(),
                nonce=make_opaque_token(24),
                user_id=user_id,
                account_ref=acct.account_ref,
                account_key=acct.key,
                command_type=CommandType(action),
                created_at=now_ts,
                expires_at=now_ts + CONFIRM_EXPIRY_SECONDS,
                updated_at=now_ts,
            )
            self._commands_by_id[cmd.command_id] = cmd
        self._log("confirmation_issued", user_id=user_id, masked_account=acct.key.masked, command_id=cmd.command_id, action=action)
        decision.ea_replies.append((reply_token, build_action_confirmation_flex(command=cmd, now_ts=now_ts)))

    def _confirm_command(
        self,
        *,
        user_id: str,
        parsed: dict[str, str],
        reply_token: str | None,
        decision: RoutingDecision,
    ) -> None:
        now_ts = self._now()
        cmd_id = parsed.get("command_id") or ""
        nonce = parsed.get("nonce") or ""

        with self._lock:
            cmd = self._commands_by_id.get(cmd_id)
            if cmd is None:
                decision.rejected_ea_events.append({"reason": "command_not_found"})
                return
            if cmd.user_id != user_id:
                decision.rejected_ea_events.append({"reason": "cross_account_denied"})
                self._log("cross_account_confirm_blocked", user_id=user_id, command_id=cmd_id)
                return
            if not nonce or not hmac.compare_digest(nonce, cmd.nonce):
                decision.rejected_ea_events.append({"reason": "invalid_nonce"})
                return
            if cmd_id in self._executed_command_ids or cmd.confirmed:
                decision.rejected_ea_events.append({"reason": "already_confirmed"})
                decision.ea_replies.append((reply_token, build_execution_result_flex(command=cmd, now_ts=now_ts)))
                return
            if cmd.is_terminal:
                decision.rejected_ea_events.append({"reason": f"already_{cmd.state.value}"})
                decision.ea_replies.append((reply_token, build_execution_result_flex(command=cmd, now_ts=now_ts)))
                return
            if cmd.is_expired(now_ts):
                cmd.transition(CommandState.EXPIRED, now_ts=now_ts, reason="expired_60s")
                decision.rejected_ea_events.append({"reason": "expired_60s"})
                decision.ea_replies.append((reply_token, build_execution_result_flex(command=cmd, now_ts=now_ts)))
                return

            acct = self._accounts_by_ref.get(cmd.account_ref)
            if acct is None or not acct.active or acct.owner_user_id != user_id or not acct.ownership_verified:
                cmd.transition(CommandState.REJECTED, now_ts=now_ts, reason="account_invalid")
                decision.rejected_ea_events.append({"reason": "account_invalid"})
                decision.ea_replies.append((reply_token, build_execution_result_flex(command=cmd, now_ts=now_ts)))
                return

            ib_res = self.ib_verifier.check(acct.key)
            acct.ib_status = ib_res.status
            if not ib_res.allows_ea_actions:
                cmd.transition(CommandState.REJECTED, now_ts=now_ts, reason="ib_revoked")
                decision.rejected_ea_events.append({"reason": "ib_revoked"})
                self._log("confirm_rejected_ib_revoked", user_id=user_id, masked_account=acct.key.masked, command_id=cmd_id, ib_status=ib_res.status.value)
                decision.ea_replies.append((reply_token, build_execution_result_flex(command=cmd, now_ts=now_ts)))
                return

            if cmd.command_type in (CommandType.PAUSE_NEW_ENTRIES, CommandType.RESUME_EA) and acct.snapshot.is_stale(now_ts):
                cmd.transition(CommandState.REJECTED, now_ts=now_ts, reason="offline_stale")
                decision.rejected_ea_events.append({"reason": "offline_stale"})
                decision.ea_replies.append((reply_token, build_offline_stale_flex(account=acct, now_ts=now_ts)))
                return

            self._executed_command_ids.add(cmd_id)
            cmd.confirmed = True
            cmd.executed_count += 1
            cmd.updated_at = now_ts
            decision.ea_commands_triggered += 1

        self._log("command_confirmed_awaiting_ack", user_id=user_id, masked_account=acct.key.masked, command_id=cmd_id)
        decision.ea_replies.append((reply_token, build_execution_result_flex(command=cmd, now_ts=now_ts)))

    def _cancel_command(
        self,
        *,
        user_id: str,
        parsed: dict[str, str],
        reply_token: str | None,
        decision: RoutingDecision,
    ) -> None:
        now_ts = self._now()
        cmd_id = parsed.get("command_id") or ""
        nonce = parsed.get("nonce") or ""
        with self._lock:
            cmd = self._commands_by_id.get(cmd_id)
            if cmd is None:
                decision.rejected_ea_events.append({"reason": "command_not_found"})
                return
            if cmd.user_id != user_id:
                decision.rejected_ea_events.append({"reason": "cross_account_denied"})
                return
            if not nonce or not hmac.compare_digest(nonce, cmd.nonce):
                decision.rejected_ea_events.append({"reason": "invalid_nonce"})
                return
            if not cmd.is_terminal:
                cmd.transition(CommandState.CANCELLED, now_ts=now_ts, reason="user_cancelled")
            flex = build_execution_result_flex(command=cmd, now_ts=now_ts)
        self._log("command_cancelled", user_id=user_id, masked_account=cmd.account_key.masked, command_id=cmd_id)
        decision.ea_replies.append((reply_token, flex))
