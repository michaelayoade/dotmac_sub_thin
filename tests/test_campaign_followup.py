from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID
from unittest.mock import Mock

import pytest

from sub_thin.campaign_followup import (
    CampaignStops,
    CorrelationRefused,
    Engagement,
    Enrollment,
    stop_followup,
)

TENANT, OTHER, DELIVERY, RECIPIENT = (UUID(int=n) for n in range(1, 5))
REPLY = Engagement(
    TENANT,
    "event-1",
    "inbox",
    "reply",
    "party-1",
    DELIVERY,
    datetime(2026, 12, 14, tzinfo=UTC),
)
ROW = Enrollment(TENANT, DELIVERY, RECIPIENT, "party-1")


@pytest.mark.parametrize(
    "owner,reason", [("inbox", "reply"), ("sales", "quote_request")]
)
def test_stop_exact_enrollment_preserves_first_stop(owner, reason):
    owner_api = Mock(spec_set=CampaignStops)
    owner_api.stop_recipient.side_effect = [False, True]
    read = Mock(return_value=[ROW])
    event = replace(REPLY, reason=reason, source_owner=owner)
    for replayed in (False, True):
        assert (
            stop_followup(
                tenant_id=TENANT, engagement=event, deliveries=read, campaigns=owner_api
            )
            is replayed
        )
        read.assert_called_with(TENANT, DELIVERY)
        owner_api.stop_recipient.assert_called_with(
            tenant_id=TENANT,
            recipient_id=RECIPIENT,
            source_owner=owner,
            reason=reason,
            source_event_id=event.event_id,
            recorded_at=event.recorded_at,
        )
    assert len(owner_api.method_calls) == 2


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [ROW, ROW],
        [replace(ROW, tenant_id=OTHER)],
        [replace(ROW, customer_ref="party-2")],
        [replace(ROW, delivery_id=OTHER)],
    ],
)
def test_missing_or_ambiguous_delivery_is_not_a_stop(rows):
    api = Mock(spec_set=CampaignStops)
    with pytest.raises(CorrelationRefused):
        stop_followup(
            tenant_id=TENANT,
            engagement=REPLY,
            deliveries=lambda *_: rows,
            campaigns=api,
        )
    api.stop_recipient.assert_not_called()


@pytest.mark.parametrize(
    "event",
    [
        replace(REPLY, tenant_id=OTHER),
        replace(REPLY, reason="unsubscribe"),
        replace(REPLY, source_owner="sales"),
        replace(REPLY, event_id=""),
        replace(REPLY, recorded_at=REPLY.recorded_at.replace(tzinfo=None)),
    ],
)
def test_unrelated_event_refused_before_lookup(event):
    read, api = Mock(), Mock(spec_set=CampaignStops)
    with pytest.raises(CorrelationRefused):
        stop_followup(
            tenant_id=TENANT, engagement=event, deliveries=read, campaigns=api
        )
    read.assert_not_called()
    api.stop_recipient.assert_not_called()
