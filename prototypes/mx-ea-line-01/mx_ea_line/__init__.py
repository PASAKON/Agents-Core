"""MX-EA-LINE-01 Stage A offline prototype package."""

from .models import (
    AccountEnv,
    AccountKey,
    AccountRecord,
    AccountSnapshot,
    CommandRecord,
    CommandState,
    CommandType,
    IBStatus,
    EMPTY_DATA_TEXT,
    HEARTBEAT_STALE_SECONDS,
    CONFIRM_EXPIRY_SECONDS,
    PAIRING_EXPIRY_SECONDS,
    mask_account,
    pseudonymize_user,
)
from .ib_verifier import IBVerifier, IBVerificationResult
from .rich_menu import PerUserRichMenuManager, build_rich_menu_specs
from .flex_messages import (
    build_start_pairing_flex,
    build_pending_verification_flex,
    build_ea_status_flex,
    build_action_confirmation_flex,
    build_execution_result_flex,
    build_offline_stale_flex,
    build_text_fallback,
)
from .liff_auth import LIFFAuthService, LIFFAuthError, LIFFSession
from .retry_client import RetryableLineClient, LineSendError, LineSendResult
from .router import WebhookRouter, RouterConfig, RoutingDecision
from .simulator import OfflineSimulator

__all__ = [
    "AccountEnv",
    "AccountKey",
    "AccountRecord",
    "AccountSnapshot",
    "CommandRecord",
    "CommandState",
    "CommandType",
    "IBStatus",
    "EMPTY_DATA_TEXT",
    "HEARTBEAT_STALE_SECONDS",
    "CONFIRM_EXPIRY_SECONDS",
    "PAIRING_EXPIRY_SECONDS",
    "mask_account",
    "pseudonymize_user",
    "IBVerifier",
    "IBVerificationResult",
    "PerUserRichMenuManager",
    "build_rich_menu_specs",
    "build_start_pairing_flex",
    "build_pending_verification_flex",
    "build_ea_status_flex",
    "build_action_confirmation_flex",
    "build_execution_result_flex",
    "build_offline_stale_flex",
    "build_text_fallback",
    "LIFFAuthService",
    "LIFFAuthError",
    "LIFFSession",
    "RetryableLineClient",
    "LineSendError",
    "LineSendResult",
    "WebhookRouter",
    "RouterConfig",
    "RoutingDecision",
    "OfflineSimulator",
]
