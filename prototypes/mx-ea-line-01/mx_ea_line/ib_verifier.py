"""IB verification gate with XM offline fixture loader."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path

from .models import AccountEnv, AccountKey, IBStatus

DEFAULT_XM_FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "xm_ib_fixture.json"


@dataclass(frozen=True)
class IBVerificationResult:
    key: AccountKey
    status: IBStatus
    campaign: str | None = None
    estimated_rebate_usd: float | None = None
    confirmed_rebate_usd: float | None = None
    reason: str | None = None

    @property
    def allows_ea_actions(self) -> bool:
        return self.status == IBStatus.VERIFIED


class IBVerifier:
    """Thread-safe offline IB verification adapter supporting pending/verified/denied/unavailable."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, IBVerificationResult] = {}

    @classmethod
    def from_xm_fixture(cls, path: Path | str | None = None) -> "IBVerifier":
        fixture_path = Path(path) if path is not None else DEFAULT_XM_FIXTURE
        payload = json.loads(fixture_path.read_text(encoding="utf-8"))
        verifier = cls()
        for row in payload.get("records", []):
            key = AccountKey(
                broker_server=row["broker_server"],
                account_number=str(row["account_number"]),
                env=AccountEnv(row["env"]),
            )
            verifier.set_status(
                key,
                IBStatus(row["ib_status"]),
                campaign=row.get("campaign"),
                estimated_rebate_usd=row.get("estimated_rebate_usd"),
                confirmed_rebate_usd=row.get("confirmed_rebate_usd"),
                reason=f"fixture:{payload.get('broker', 'XM')}",
            )
        return verifier

    def set_status(
        self,
        key: AccountKey,
        status: IBStatus,
        *,
        campaign: str | None = None,
        estimated_rebate_usd: float | None = None,
        confirmed_rebate_usd: float | None = None,
        reason: str | None = None,
    ) -> IBVerificationResult:
        res = IBVerificationResult(
            key=key,
            status=status,
            campaign=campaign,
            estimated_rebate_usd=estimated_rebate_usd,
            confirmed_rebate_usd=confirmed_rebate_usd,
            reason=reason,
        )
        with self._lock:
            self._records[key.canonical_id] = res
        return res

    def check(self, key: AccountKey) -> IBVerificationResult:
        with self._lock:
            found = self._records.get(key.canonical_id)
            if found is None:
                return IBVerificationResult(
                    key=key,
                    status=IBStatus.UNAVAILABLE,
                    reason="not_found_in_ib_registry",
                )
            return found

    def revoke(self, key: AccountKey, *, status: IBStatus = IBStatus.DENIED, reason: str = "revoked") -> IBVerificationResult:
        if status == IBStatus.VERIFIED:
            raise ValueError("revoke cannot set status to VERIFIED")
        with self._lock:
            prev = self._records.get(key.canonical_id)
            res = IBVerificationResult(
                key=key,
                status=status,
                campaign=prev.campaign if prev else None,
                estimated_rebate_usd=None,
                confirmed_rebate_usd=prev.confirmed_rebate_usd if prev else None,
                reason=reason,
            )
            self._records[key.canonical_id] = res
            return res
