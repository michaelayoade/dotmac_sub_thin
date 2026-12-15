"""Synthetic orchestration tests, not released producer/DB/relay evidence.

The verifier returns an already-verified projection. It neither implements
Sales parsing nor invents a golden event/digest. Real integration coverage
remains gated in test_accepted_quote_intake_contract.py.
"""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace

import pytest

from sub_thin.quote_intake import (
    EVENT_TYPE,
    IDENTITY_SCOPE,
    INTAKE_SCOPE,
    CustomerAmbiguous,
    CustomerResolution,
    Delivery,
    IntakeActor,
    IntakeHeld,
    IntakeRefused,
    LedgerConflict,
    OfferMapping,
    QuoteIntake,
    QuoteLine,
    Subject,
    VerifiedQuote,
)

TENANT = "synthetic-tenant-a"
SUBJECT = Subject("party", "synthetic-party-9", "3")
ACTOR = IntakeActor(TENANT, "synthetic-intake-operator")
DELIVERY = Delivery(TENANT, "synthetic-event-1", EVENT_TYPE, {})
QUOTE = VerifiedQuote(
    TENANT,
    DELIVERY.event_id,
    "synthetic-quote-1",
    SUBJECT,
    "a" * 64,  # Synthetic ledger fingerprint, NOT a Sales-computed digest.
    (
        QuoteLine("synthetic-line-dia", 1, "offer:dia:v4", "price:dia:2026-08-18"),
        QuoteLine("synthetic-line-install", 2, None, None),
    ),
    b"synthetic opaque verified snapshot; no Sales schema reproduced",
    "Synthetic Subscriber",
)


class SyntheticVerifier:
    quote = QUOTE
    failure = None

    def parse_and_verify(self, delivery):
        if self.failure:
            raise self.failure
        return self.quote


class SyntheticAuthorization:
    denied = False
    calls = 0

    def require_intake(self, actor):
        self.calls += 1
        if self.denied:
            raise IntakeRefused("accepted_quote_permission_denied")


class SyntheticMappings:
    wrong_tenant = False
    calls = 0
    missing = False

    def find_offer(self, tenant_id, line):
        self.calls += 1
        if self.missing:
            return None
        return OfferMapping(
            "synthetic-tenant-b" if self.wrong_tenant else tenant_id,
            line.catalogue_ref,
            line.pricing_snapshot_ref,
            f"synthetic-offer-version-{line.position}",
        )


class SyntheticStore:
    """Single-threaded fake of shared transaction semantics, not kernel/RLS."""

    tenant_id = TENANT

    def __init__(self):
        self.customers = self
        self.rows = {"accounts": {}, "ledger": {}}
        self.committed = deepcopy(self.rows)
        self.customer_calls = 0
        self.unresolved = False
        self.fail_after_customer = False
        self.bad_customer = False
        self.ambiguous = False
        self.display_names = []

    def commit(self):
        self.committed = deepcopy(self.rows)

    def rollback(self):
        self.rows = deepcopy(self.committed)

    @contextmanager
    def atomic(self):
        before = deepcopy(self.rows)
        try:
            yield
        except Exception:
            self.rows = before
            raise

    def execute_once(self, *, scope, key, fingerprint, operation):
        identity = (self.tenant_id, scope, key)
        previous = self.rows["ledger"].get(identity)
        if previous:
            digest, outcome = previous
            if fingerprint != digest:
                raise LedgerConflict()
            return replace(outcome, replayed=True)
        outcome = operation()
        self.rows["ledger"][identity] = (fingerprint, outcome)
        return outcome

    def resolve_or_create(self, actor, subject, display_name):
        self.customer_calls += 1
        self.display_names.append(display_name)
        if self.ambiguous:
            raise CustomerAmbiguous()
        if self.unresolved:
            return None
        identity = (actor.tenant_id, subject.system, subject.opaque_id)
        disposition = "reused" if identity in self.rows["accounts"] else "created"
        self.rows["accounts"].setdefault(identity, "synthetic-account-1")
        if self.fail_after_customer:
            raise RuntimeError("synthetic failure after customer write")
        return CustomerResolution(
            "synthetic-tenant-b" if self.bad_customer else actor.tenant_id,
            subject,
            self.rows["accounts"][identity],
            disposition,
        )


@pytest.fixture
def harness():
    store = SyntheticStore()
    verifier = SyntheticVerifier()
    authorization = SyntheticAuthorization()
    mappings = SyntheticMappings()
    intake = QuoteIntake(verifier, authorization, mappings)
    return intake, store, verifier, authorization, mappings


def test_first_delivery_records_customer_two_identities_and_line_trace(harness):
    intake, store, _, _, mappings = harness
    outcome = intake.deliver(DELIVERY, ACTOR, store)
    assert not outcome.replayed
    assert outcome.receipt.customer_disposition == "created"
    assert outcome.receipt.snapshot is QUOTE.snapshot
    assert [line.line_id for line in outcome.receipt.lines] == [line.line_id for line in QUOTE.lines]
    assert [line.disposition for line in outcome.receipt.lines] == [
        "mapped", "not_catalogue"
    ]
    assert outcome.receipt.lines[0].offer_version_id == "synthetic-offer-version-1"
    assert outcome.receipt.lines[1].offer_version_id is None
    assert mappings.calls == 1  # No lookup/inference for the unreferenced line.
    assert set(store.rows["ledger"]) == {
        (TENANT, INTAKE_SCOPE, QUOTE.event_id),
        (TENANT, IDENTITY_SCOPE, QUOTE.quote_id),
    }
    assert all(row[0] == QUOTE.digest for row in store.rows["ledger"].values())
    assert len(store.rows["accounts"]) == 1
    # The coordinator's complete effect surface excludes service/order/access
    # writers. The harness has only customer and ledger mutation capabilities.
    assert set(store.rows) == {"accounts", "ledger"}
    assert store.committed == {"accounts": {}, "ledger": {}}


def test_fully_mapped_projection_keeps_two_mapped_dispositions(harness):
    intake, store, verifier, _, _ = harness
    verifier.quote = replace(QUOTE, lines=(QUOTE.lines[0], QuoteLine(
        "synthetic-line-install", 2, "offer:install:v1", "price:install:v1"
    )))
    outcome = intake.deliver(DELIVERY, ACTOR, store)
    assert [line.disposition for line in outcome.receipt.lines] == ["mapped", "mapped"]
    assert store.customer_calls == 1


def test_lost_ack_replay_keeps_counts_and_does_not_resolve_customer_again(harness):
    intake, store, _, _, _ = harness
    first = intake.deliver(DELIVERY, ACTOR, store)
    store.commit()  # Simulate commit followed by lost relay acknowledgment.
    before = deepcopy(store.rows)
    again = intake.deliver(DELIVERY, ACTOR, store)
    assert again.replayed
    assert again.receipt == first.receipt
    assert store.rows == before
    assert store.customer_calls == 1


def test_caller_rollback_removes_receipts_and_customer_then_retry_redrives(harness):
    intake, store, _, _, _ = harness
    intake.deliver(DELIVERY, ACTOR, store)
    store.rollback()
    assert store.rows == {"accounts": {}, "ledger": {}}
    assert not intake.deliver(DELIVERY, ACTOR, store).replayed
    assert store.customer_calls == 2


@pytest.mark.parametrize("new_event", [False, True])
def test_changed_verified_digest_conflicts_under_event_or_quote_identity(harness, new_event):
    intake, store, verifier, _, _ = harness
    intake.deliver(DELIVERY, ACTOR, store)
    store.commit()
    before = deepcopy(store.rows)
    delivery = replace(DELIVERY, event_id="synthetic-event-2") if new_event else DELIVERY
    verifier.quote = replace(QUOTE, event_id=delivery.event_id, digest="b" * 64)
    with pytest.raises(IntakeRefused, match="accepted_quote_identity_conflict"):
        intake.deliver(delivery, ACTOR, store)
    assert store.rows == before
    assert store.customer_calls == 1


def test_verifier_stale_digest_refusal_is_propagated_before_any_write(harness):
    intake, store, verifier, _, _ = harness
    verifier.failure = IntakeRefused("accepted_quote_digest_mismatch")
    with pytest.raises(IntakeRefused, match="accepted_quote_digest_mismatch"):
        intake.deliver(DELIVERY, ACTOR, store)
    assert store.rows == {"accounts": {}, "ledger": {}}
    assert store.customer_calls == 0


def test_existing_party_reuses_account_for_a_second_quote(harness):
    intake, store, verifier, _, _ = harness
    first = intake.deliver(DELIVERY, ACTOR, store)
    store.commit()
    second_delivery = replace(DELIVERY, event_id="synthetic-event-2")
    verifier.quote = replace(QUOTE, event_id=second_delivery.event_id, quote_id="synthetic-quote-2")
    second = intake.deliver(second_delivery, ACTOR, store)
    assert second.receipt.account_id == first.receipt.account_id
    assert second.receipt.customer_disposition == "reused"
    assert len(store.rows["accounts"]) == 1
    assert len(store.rows["ledger"]) == 4


@pytest.mark.parametrize("failure", ["unresolved", "after_customer", "bad_customer"])
def test_failure_leaves_no_partial_customer_or_receipt(harness, failure):
    intake, store, _, _, _ = harness
    store.unresolved = failure == "unresolved"
    store.fail_after_customer = failure == "after_customer"
    store.bad_customer = failure == "bad_customer"
    expected = {"unresolved": IntakeHeld, "after_customer": RuntimeError,
                "bad_customer": IntakeRefused}[failure]
    with pytest.raises(expected):
        intake.deliver(DELIVERY, ACTOR, store)
    assert store.rows == {"accounts": {}, "ledger": {}}
    store.unresolved = store.fail_after_customer = store.bad_customer = False
    assert not intake.deliver(DELIVERY, ACTOR, store).replayed
    assert len(store.rows["accounts"]) == 1
    assert len(store.rows["ledger"]) == 2


@pytest.mark.parametrize("failure", ["actor", "tenant", "ledger_tenant", "permission"])
def test_actor_and_tenant_refusals_precede_customer_access(harness, failure):
    intake, store, _, authorization, _ = harness
    actor = replace(ACTOR, actor_id="") if failure == "actor" else ACTOR
    delivery = replace(DELIVERY, tenant_id="synthetic-tenant-b") if failure == "tenant" else DELIVERY
    if failure == "ledger_tenant":
        store.tenant_id = "synthetic-tenant-b"
    authorization.denied = failure == "permission"
    with pytest.raises(IntakeRefused):
        intake.deliver(delivery, actor, store)
    assert store.customer_calls == 0
    assert store.rows == {"accounts": {}, "ledger": {}}


@pytest.mark.parametrize("change", [
    {"tenant_id": "synthetic-tenant-b"},
    {"event_id": "synthetic-other-event"},
    {"subject": Subject("label", "Synthetic Subscriber", "1")},
    {"subject": Subject("party", "", "1")},
    {"subject": Subject("party", "synthetic-party-9", "  ")},
    {"digest": "invalid"},
    {"lines": (QUOTE.lines[0], QUOTE.lines[0])},
    {"snapshot": b""},
])
def test_invalid_verified_projection_is_refused_before_effects(harness, change):
    intake, store, verifier, _, _ = harness
    verifier.quote = replace(QUOTE, **change)
    with pytest.raises(IntakeRefused):
        intake.deliver(DELIVERY, ACTOR, store)
    assert store.customer_calls == 0
    assert store.rows == {"accounts": {}, "ledger": {}}


def test_foreign_offer_mapping_is_refused_before_customer_creation(harness):
    intake, store, _, _, mappings = harness
    mappings.wrong_tenant = True
    with pytest.raises(IntakeRefused, match="accepted_quote_offer_mapping_mismatch"):
        intake.deliver(DELIVERY, ACTOR, store)
    assert store.customer_calls == 0
    assert store.rows == {"accounts": {}, "ledger": {}}


def test_unmapped_catalogue_line_holds_without_receipt_then_heals_on_redelivery(harness):
    intake, store, _, _, mappings = harness
    mappings.missing = True
    with pytest.raises(IntakeHeld, match="accepted_quote_offer_unmapped"):
        intake.deliver(DELIVERY, ACTOR, store)
    # Held, not a stored (replayable) refusal: no receipt, no customer.
    assert store.rows == {"accounts": {}, "ledger": {}}
    assert store.customer_calls == 0
    mappings.missing = False  # configuration added later
    outcome = intake.deliver(DELIVERY, ACTOR, store)
    assert not outcome.replayed
    assert [line.disposition for line in outcome.receipt.lines] == [
        "mapped", "not_catalogue"]
    assert len(store.rows["accounts"]) == 1 and len(store.rows["ledger"]) == 2


def test_line_without_catalogue_ref_is_not_catalogue_and_never_looked_up(harness):
    intake, store, _, _, mappings = harness
    mappings.missing = True  # would hold if the free-text line were looked up
    verifier_quote = replace(QUOTE, lines=(
        QuoteLine("synthetic-line-install", 1, None, None),
        QuoteLine("synthetic-line-discount", 2, None, None),
    ))
    intake.sales.quote = verifier_quote
    outcome = intake.deliver(DELIVERY, ACTOR, store)
    assert [line.disposition for line in outcome.receipt.lines] == [
        "not_catalogue", "not_catalogue"]
    assert mappings.calls == 0


def test_subject_without_version_is_accepted_as_released_sales_allows(harness):
    intake, store, verifier, _, _ = harness
    verifier.quote = replace(QUOTE, subject=Subject("party", "synthetic-party-9", None))
    outcome = intake.deliver(DELIVERY, ACTOR, store)
    assert outcome.receipt.customer_disposition == "created"


def test_customers_conflict_holds_and_leaves_no_effect(harness):
    intake, store, _, _, _ = harness
    store.ambiguous = True
    with pytest.raises(IntakeHeld, match="accepted_quote_subject_ambiguous"):
        intake.deliver(DELIVERY, ACTOR, store)
    assert store.rows == {"accounts": {}, "ledger": {}}
    store.ambiguous = False  # a person resolved the duplicate
    assert not intake.deliver(DELIVERY, ACTOR, store).replayed
    assert len(store.rows["accounts"]) == 1 and len(store.rows["ledger"]) == 2


def test_subject_label_is_carried_to_customers_as_display_name(harness):
    intake, store, _, _, _ = harness
    intake.deliver(DELIVERY, ACTOR, store)
    assert store.display_names == ["Synthetic Subscriber"]
