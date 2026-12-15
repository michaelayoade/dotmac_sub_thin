"""Correlate a verified reply or quote request to one ISP campaign enrollment.

Only a product-owned read of the original delivery can select the recipient.
The caller must supply authenticated owner evidence. No unsubscription,
delivery, Sales mutation, or inferred match by address occurs here. Composition
waits for the released Campaigns stop_recipient and ca_0003 migration.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID


class CorrelationRefused(ValueError):
    pass


@dataclass(frozen=True)
class Engagement:
    tenant_id: UUID
    event_id: str
    source_owner: str
    reason: str
    customer_ref: str
    original_delivery: UUID
    recorded_at: datetime


@dataclass(frozen=True)
class Enrollment:
    tenant_id: UUID
    delivery_id: UUID
    recipient_id: UUID
    customer_ref: str


class CampaignStops(Protocol):
    def stop_recipient(
        self,
        *,
        tenant_id: UUID,
        recipient_id: UUID,
        reason: str,
        source_owner: str,
        source_event_id: str,
        recorded_at: datetime,
    ) -> bool:
        """Send StopRecipient to Campaigns and return its already_stopped flag.

        The owner serializes against admission and retains the first stop.
        """
        ...


def stop_followup(
    *,
    tenant_id: UUID,
    engagement: Engagement,
    deliveries: Callable[[UUID, UUID], Iterable[Enrollment]],
    campaigns: CampaignStops,
) -> bool:
    """Return whether this recipient was already stopped. Refuse ambiguity."""
    if tenant_id != engagement.tenant_id:
        raise CorrelationRefused("wrong tenant")
    if (engagement.source_owner, engagement.reason) not in {
        ("inbox", "reply"),
        ("sales", "quote_request"),
    }:
        raise CorrelationRefused("unsupported engagement")
    if (
        not engagement.event_id.strip()
        or not engagement.customer_ref.strip()
        or engagement.recorded_at.utcoffset() is None
        or not isinstance(engagement.original_delivery, UUID)
    ):
        raise CorrelationRefused("missing engagement evidence")
    matched = tuple(deliveries(tenant_id, engagement.original_delivery))
    if len(matched) != 1:
        raise CorrelationRefused("expected one delivery enrollment")
    recipient = matched[0]
    if (
        recipient.tenant_id != tenant_id
        or recipient.delivery_id != engagement.original_delivery
        or recipient.customer_ref != engagement.customer_ref
        or not isinstance(recipient.recipient_id, UUID)
    ):
        raise CorrelationRefused("inconsistent delivery evidence")
    return campaigns.stop_recipient(
        tenant_id=tenant_id,
        recipient_id=recipient.recipient_id,
        reason=engagement.reason,
        source_owner=engagement.source_owner,
        source_event_id=engagement.event_id,
        recorded_at=engagement.recorded_at,
    )
