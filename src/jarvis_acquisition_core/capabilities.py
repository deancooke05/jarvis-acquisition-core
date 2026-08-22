from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from .enums import Capability


class CapabilityDenied(PermissionError):
    pass


@dataclass(slots=True)
class HumanApproval:
    capability: Capability
    approved_by: str
    reason: str
    expires_at: datetime
    approval_id: str
    used: bool = False

    @classmethod
    def issue(
        cls,
        capability: Capability,
        *,
        approved_by: str,
        reason: str,
        ttl_minutes: int = 10,
    ) -> HumanApproval:
        return cls(
            capability=capability,
            approved_by=approved_by,
            reason=reason,
            expires_at=datetime.now(UTC) + timedelta(minutes=ttl_minutes),
            approval_id=str(uuid4()),
        )


class CapabilityPolicy:
    """Fail-closed authority boundary; financial actions are never grantable."""

    AUTONOMOUS = frozenset(
        {
            Capability.SEARCH,
            Capability.INGEST,
            Capability.NORMALISE,
            Capability.DEDUPE,
            Capability.PARSE,
            Capability.ANALYSE,
            Capability.SCORE,
            Capability.COMPARE,
            Capability.UPDATE_CHAMPION,
            Capability.GENERATE_REPORT,
            Capability.GENERATE_ALERT,
            Capability.GENERATE_SELLER_QUESTION_DRAFT,
            Capability.GENERATE_OFFER_DRAFT,
            Capability.PREPARE_PURCHASE_RECOMMENDATION,
        }
    )
    HUMAN_APPROVAL_REQUIRED = frozenset(
        {
            Capability.SEND_SELLER_MESSAGE,
            Capability.SEND_OFFER,
            Capability.ADD_TO_CART,
            Capability.EXTERNAL_ACCOUNT_WRITE,
        }
    )
    ALWAYS_DENIED = frozenset(
        {
            Capability.PURCHASE,
            Capability.PAYMENT,
            Capability.FINANCIAL_COMMITMENT,
            Capability.BID,
        }
    )

    def assert_allowed(self, capability: Capability, approval: HumanApproval | None = None) -> None:
        if capability in self.ALWAYS_DENIED:
            raise CapabilityDenied(f"{capability} is unconditionally prohibited")
        if capability in self.AUTONOMOUS:
            return
        if capability not in self.HUMAN_APPROVAL_REQUIRED:
            raise CapabilityDenied(f"Unknown capability is denied: {capability}")
        if approval is None:
            raise CapabilityDenied(f"{capability} requires explicit human approval")
        if approval.capability != capability:
            raise CapabilityDenied("Approval capability does not match requested action")
        if approval.used:
            raise CapabilityDenied("Approval has already been used")
        if approval.expires_at <= datetime.now(UTC):
            raise CapabilityDenied("Approval has expired")
        if not approval.approved_by.strip() or not approval.reason.strip():
            raise CapabilityDenied("Approval identity and reason are required")
        approval.used = True
