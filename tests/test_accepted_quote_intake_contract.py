"""CRM-1: Sub Thin consumes ``sales.accepted-quote.v1`` exactly once.

SOURCE-ONLY contract file.  Every test is skipped today and names the missing
interface or gate.  Nothing unreleased is imported; no dependency, writer or
legacy CRM call is introduced.  Un-skip a test only when its gate is closed.

Gates / pending interfaces (CRM1-DESIGN section 6):
  G1  dotmac-sales has no verified ``ModuleReleaseVerifications.v1`` row.
  P1  no consumer helpers (payload parser, digest verifier, golden fixture).
  P2  no commercial-order owner (``dotmac-orders`` authorized, not built).
  P3  no catalogue_ref -> offer_version mapping; Customers has no
      find-by-party-reference lookup.
  D1  Sales composed in Sub Thin's own assembly (Michael).
  D3  which owner opens installation/service orders from a mapped line.
  D4  existing subscriber quote has no Lead, but Sales requires lead_id.
  K   kernel pin a107 -> a110+ (DeliveryTerminal, DeadLetterAware) and
      a111+ (run_once_by_type); OUTBOX_RELAY_V1 binding and relay role;
      IntakeHeld bounded retry then dead-letter plus alert.

The harness fixtures below are placeholders describing the *shape* the real
fixtures must take.  They skip rather than fake anything.  The scenario
payload must be PRODUCED by the released ``accept_quote``, never hand-written;
only the expected values are constants here.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

# Safe in CI today: dotmac_sales is not a Sub Thin dependency, so the module
# skips as a whole unless it is installed (G1).  Not imported beyond this guard.
pytest.importorskip(
    "dotmac_sales",
    reason="G1: dotmac-sales has no verified release/pin in Sub Thin",
)

# --------------------------------------------------------------------------
# Shared synthetic scenario (identical to ERP): two lines, NGN 241.89.
# Documentation-range / synthetic ids only.
# --------------------------------------------------------------------------
TENANT = "00000000-0000-4000-8000-00000000d0d1"
OTHER_TENANT = "00000000-0000-4000-8000-00000000d0d2"
QUOTE_ID = "00000000-0000-4000-8000-0000000a0001"
ACCEPT_COMMAND_ID = "00000000-0000-4000-8000-0000000c0001"
EVENT_TYPE = "sales.accepted-quote.v1"
INTAKE_SCOPE = "sub_thin.sales.accepted-quote-intake.v1"
IDENTITY_SCOPE = "sub_thin.sales.accepted-quote-identity.v1"

NEW_PROSPECT = ("party", "party-9", "3")
EXISTING_SUBJECT = ("party", "party-12", "1")
EXISTING_ACCOUNT_NUMBER = "SYN-0001"

CURRENCY = "NGN"
EXPECTED_TOTALS = {
    "subtotal": Decimal("250.01"),
    "discount_amount": Decimal("25.00"),
    "tax_total": Decimal("16.88"),
    "total": Decimal("241.89"),
}
EXPECTED_LINES = [
    {
        "position": 1,
        "description": "Dedicated internet",
        "quantity": Decimal(2),
        "unit_price": Decimal("100.005"),
        "gross_amount": Decimal("200.01"),
        "discount_amount": Decimal("20.00"),
        "tax_amount": Decimal("13.50"),
        "amount": Decimal("193.51"),
        "catalogue_ref": "offer:dia:v4",
        "pricing_snapshot_ref": "price:dia:2026-08-18",
    },
    {
        "position": 2,
        "description": "Installation",
        "quantity": Decimal(1),
        "unit_price": Decimal(50),
        "gross_amount": Decimal("50.00"),
        "discount_amount": Decimal("5.00"),
        "tax_amount": Decimal("3.38"),
        "amount": Decimal("48.38"),
        "catalogue_ref": None,
        "pricing_snapshot_ref": None,
    },
]


# --------------------------------------------------------------------------
# Placeholder fixtures.  Each skips with its gate; none fakes behaviour.
# Expected real shapes are documented per fixture.
# --------------------------------------------------------------------------
@pytest.fixture
def sales_digest():
    """PENDING P1: the released Sales digest verifier/recomputer.

    Expected shape: .compute(payload) -> 64-hex str.  Deliberately not
    re-implemented here (no copied Sales logic).
    """
    pytest.skip("P1: released Sales digest verifier does not exist yet")


@pytest.fixture
def tenant_db():
    """Postgres, RLS role, TENANT set, kernel ledger migrated (a110+ pin)."""
    pytest.skip("D1/K: Sub Thin has no Sales composition or a110+ kernel pin")


@pytest.fixture
def accepted_quote_event(tenant_db):
    """Staged OutboxEvent produced by the released ``accept_quote`` (P1/G1).

    Must expose .id, .tenant_id, .payload (dict), .correlation_id.
    """
    pytest.skip("P1/G1: no released consumer helpers or golden fixture")


@pytest.fixture
def existing_subscriber(tenant_db):
    """CustomerAccount SYN-0001 linked to party-12 as ACCOUNT_HOLDER."""
    pytest.skip("P3: Customers has no find-by-party-reference lookup")


@pytest.fixture
def intake_transport():
    """Sub Thin DeliveryTransport.deliver(event, tenant_db) -> outcome."""
    pytest.skip("D1/K: intake transport not built; needs DeliveryTerminal (a110+)")


@pytest.fixture
def probe(tenant_db):
    """Read-only counters over tenant_db.

    counts() -> dict with accounts, party_refs, ledger_intake, ledger_identity,
    subscriptions, activated_orders, access_actions;
    dispositions() -> {line position: disposition string};
    ledger(scope) -> list of (key, fingerprint); outbox(event_id) -> row.
    """
    pytest.skip("D1: probe depends on the Sub Thin intake schema")


# --------------------------------------------------------------------------
# Cases A-F
# --------------------------------------------------------------------------
@pytest.mark.skip(
    reason="G1+P1+D1+K+P3: first delivery needs verified Sales, helpers, intake and customer lookup"
)
def test_first_delivery_resolves_one_customer_and_traces_each_line(
    sales_digest, accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case A. Falsifies: wrong totals/line splits, missing or duplicate
    ledger receipts, no/duplicate customer, lost line-to-disposition trace,
    or intake creating service as a side effect."""
    payload = accepted_quote_event.payload
    assert payload["currency"] == CURRENCY
    for name, value in EXPECTED_TOTALS.items():
        assert Decimal(payload[name]) == value
    assert len(payload["lines"]) == len(EXPECTED_LINES)
    for got, want in zip(payload["lines"], EXPECTED_LINES, strict=True):
        for key, value in want.items():
            actual = got.get(key)
            if isinstance(value, Decimal):
                assert Decimal(actual) == value
            else:
                assert actual == value
    digest = payload["accepted_snapshot_sha256"]
    assert len(digest) == 64
    assert sales_digest.compute(payload) == digest

    outcome = intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()
    assert not outcome.replayed

    event_id = str(accepted_quote_event.id)
    assert probe.ledger(INTAKE_SCOPE) == [(event_id, digest)]
    assert probe.ledger(IDENTITY_SCOPE) == [(QUOTE_ID, digest)]
    counts = probe.counts()
    assert counts["accounts"] == 1
    assert counts["party_refs"] == 1
    assert probe.dispositions() == {1: "mapped", 2: "not_catalogue"}
    assert counts["subscriptions"] == 0
    assert counts["activated_orders"] == 0
    assert probe.outbox(accepted_quote_event.id).status == "sent"


@pytest.mark.skip(
    reason="P3+P2+D3: no catalogue_ref->offer mapping and no order owner; non-inference must be proven before any success path"
)
def test_unmapped_installation_line_is_not_catalogue_not_inferred(
    accepted_quote_event, intake_transport, tenant_db, probe
):
    """Negative: unmapped Installation line. Falsifies: inferring a service,
    installation order or subscription from the text 'Installation'."""
    install = accepted_quote_event.payload["lines"][1]
    assert install["description"] == "Installation"
    assert install.get("catalogue_ref") is None

    intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()

    assert probe.dispositions()[2] == "not_catalogue"
    counts = probe.counts()
    assert counts["subscriptions"] == 0
    assert counts["activated_orders"] == 0
    assert counts["access_actions"] == 0


@pytest.mark.skip(
    reason="G1+P1+D1+K: duplicate delivery needs the intake transport and released event"
)
def test_duplicate_delivery_has_no_extra_effect(
    accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case B / negative: repeat delivery. Falsifies: a second customer,
    ledger row, installation, subscription or access action on redelivery."""
    intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()
    before = probe.counts()

    outcome = intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()

    assert outcome.replayed
    assert probe.counts() == before
    assert len(probe.ledger(INTAKE_SCOPE)) == 1
    assert len(probe.ledger(IDENTITY_SCOPE)) == 1
    assert before["subscriptions"] == 0
    assert before["activated_orders"] == 0
    assert before["access_actions"] == 0


@pytest.mark.skip(
    reason="K+D1: lease reclaim needs kernel a111+ run_once_by_type and the OUTBOX_RELAY_V1 binding/relay role"
)
def test_lost_ack_redelivery_replays_without_effect(
    accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case C. Falsifies: a lost acknowledgement (commit, crash before
    record_success, lease expiry, reclaim) producing a second effect or a
    stuck non-sent row."""
    intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()
    after_commit = probe.counts()
    # Worker 'crashes' here: no record_success.  Lease expires; reclaim.
    row = probe.outbox(accepted_quote_event.id)
    assert row.status != "sent"

    outcome = intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()

    assert outcome.replayed
    assert probe.counts() == after_commit
    assert probe.outbox(accepted_quote_event.id).attempts >= 2


@pytest.mark.skip(
    reason="K+D1: C2 rollback proof needs the intake transport on the kernel ledger (a110+ pin)"
)
def test_rollback_before_commit_leaves_no_receipt_and_retry_redrives(
    accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case C2. Falsifies: a success receipt surviving a rolled-back
    transaction, or the retry being swallowed instead of re-driven."""
    intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.rollback()
    assert probe.ledger(INTAKE_SCOPE) == []
    assert probe.ledger(IDENTITY_SCOPE) == []
    assert probe.counts()["accounts"] == 0

    outcome = intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()

    assert not outcome.replayed
    counts = probe.counts()
    assert counts["accounts"] == 1
    assert len(probe.ledger(INTAKE_SCOPE)) == 1


@pytest.mark.skip(
    reason="P1+K: digest verifier is not released (P1) and DeliveryTerminal/DeadLetterAware need kernel a110+"
)
def test_changed_payload_stale_digest_is_dead_lettered(
    sales_digest, accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case D1. Falsifies: accepting a tampered payload whose digest no
    longer matches, or leaving it retryable rather than dead-lettered."""
    tampered = json.loads(json.dumps(accepted_quote_event.payload))
    tampered["lines"][0]["amount"] = "193.52"
    assert sales_digest.compute(tampered) != tampered["accepted_snapshot_sha256"]
    accepted_quote_event.payload = tampered

    with pytest.raises(Exception) as err:  # DeliveryTerminal once released
        intake_transport.deliver(accepted_quote_event, tenant_db)
    assert "accepted_quote_digest_mismatch" in str(err.value)

    row = probe.outbox(accepted_quote_event.id)
    assert row.status == "dead"
    assert row.last_error.startswith("terminal:")
    counts = probe.counts()
    assert counts["accounts"] == 0
    assert probe.ledger(INTAKE_SCOPE) == []


@pytest.mark.skip(
    reason="K+P1: needs IdempotencyConflict->DeliveryTerminal (a110+) and a consistent re-digest helper (P1)"
)
def test_changed_payload_same_event_id_conflicts_and_is_visible(
    sales_digest, accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case D2. Falsifies: silent replay of altered content under the same
    event_id (the process_once failure mode), or an invisible conflict."""
    intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()
    original = probe.ledger(INTAKE_SCOPE)
    before = probe.counts()

    altered = json.loads(json.dumps(accepted_quote_event.payload))
    altered["lines"][0]["amount"] = "193.52"
    altered["accepted_snapshot_sha256"] = sales_digest.compute(altered)
    accepted_quote_event.payload = altered

    with pytest.raises(Exception) as err:
        intake_transport.deliver(accepted_quote_event, tenant_db)
    assert "accepted_quote_identity_conflict" in str(err.value)

    assert probe.outbox(accepted_quote_event.id).status == "dead"
    assert probe.ledger(INTAKE_SCOPE) == original
    assert probe.counts() == before


@pytest.mark.skip(
    reason="K+P1: needs a second released event_id for one quote_id plus DeliveryTerminal (a110+); D5 visibility undecided"
)
def test_second_event_for_same_quote_with_new_digest_conflicts(
    sales_digest, accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case D3. Falsifies: a second event_id for the same quote_id with a
    different digest being accepted, i.e. identity keyed only on event_id."""
    intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()
    identity_before = probe.ledger(IDENTITY_SCOPE)
    before = probe.counts()

    second = accepted_quote_event.__class__(
        **{
            **vars(accepted_quote_event),
            "id": "00000000-0000-4000-8000-0000000e0002",
        }
    )
    payload = json.loads(json.dumps(accepted_quote_event.payload))
    payload["event_id"] = str(second.id)
    payload["lines"][0]["amount"] = "193.52"
    payload["accepted_snapshot_sha256"] = sales_digest.compute(payload)
    second.payload = payload
    assert payload["quote_id"] == QUOTE_ID

    with pytest.raises(Exception) as err:
        intake_transport.deliver(second, tenant_db)
    assert "accepted_quote_identity_conflict" in str(err.value)

    assert probe.ledger(IDENTITY_SCOPE) == identity_before
    assert probe.counts() == before


@pytest.mark.skip(
    reason="P3+D4: no find-by-party-reference lookup; existing-subscriber quote has no Lead but Sales requires lead_id"
)
def test_existing_subscriber_second_service_reuses_account(
    existing_subscriber, accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case E. Falsifies: creating a second account for an already linked
    party, name-only merging, or touching the existing services."""
    assert (
        accepted_quote_event.payload["sales_subject"]["opaque_id"]
        == EXISTING_SUBJECT[1]
    )
    before = probe.counts()

    intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()

    after = probe.counts()
    assert after["accounts"] == before["accounts"]
    assert after["party_refs"] == before["party_refs"]
    assert after["subscriptions"] == before["subscriptions"]
    assert after["activated_orders"] == before["activated_orders"]
    assert len(probe.ledger(INTAKE_SCOPE)) == 1
    assert len(probe.ledger(IDENTITY_SCOPE)) == 1


@pytest.mark.skip(
    reason="P2+D3: no commercial-order owner and no decision on who opens service orders; readiness gate (V2 service-orders) untagged"
)
def test_acceptance_alone_creates_no_subscription_or_activation(
    accepted_quote_event, intake_transport, tenant_db, probe
):
    """Cannot-activate negatives: quote alone, payment alone, missing
    readiness decision. Falsifies: any path activating service from
    acceptance, funding, or an IN_DELIVERY order lacking an
    ACTIVATION_REQUESTED readiness decision."""
    intake_transport.deliver(accepted_quote_event, tenant_db)
    tenant_db.commit()
    counts = probe.counts()
    # Quote alone.
    assert counts["subscriptions"] == 0
    assert counts["activated_orders"] == 0
    assert counts["access_actions"] == 0

    # Payment alone: funding is not a readiness kind (service-orders
    # contracts); recording it must not activate anything.
    tenant_db.record_payment(QUOTE_ID, CURRENCY, EXPECTED_TOTALS["total"])
    tenant_db.commit()
    assert probe.counts()["activated_orders"] == 0
    assert probe.counts()["access_actions"] == 0

    # Missing readiness decision: confirm_activation must refuse while the
    # order is IN_DELIVERY without an ACTIVATION_REQUESTED decision.
    with pytest.raises(Exception, match="activation"):  # service-orders refusal
        tenant_db.confirm_activation(QUOTE_ID)
    assert probe.counts()["activated_orders"] == 0
    assert probe.counts()["subscriptions"] == 0


@pytest.mark.skip(
    reason="D1+K: cross-tenant proof needs the Sub Thin intake on RLS Postgres with two tenant sessions"
)
def test_wrong_tenant_cannot_read_or_apply(
    accepted_quote_event, intake_transport, tenant_db, probe
):
    """Case F. Falsifies: an event for TENANT being applied or visible
    through a session scoped to OTHER_TENANT."""
    assert str(accepted_quote_event.tenant_id) == TENANT
    other_db = tenant_db.for_tenant(OTHER_TENANT)

    with pytest.raises(Exception, match="tenant"):  # tenant refusal
        intake_transport.deliver(accepted_quote_event, other_db)
    other_db.commit()

    assert probe.counts()["accounts"] == 0
    assert probe.ledger(INTAKE_SCOPE) == []
    assert probe.ledger(IDENTITY_SCOPE) == []
    assert other_db.visible_rows_for(TENANT) == 0
