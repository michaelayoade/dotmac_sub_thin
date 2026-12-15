"""Synthetic coordinator checks; owner fakes are not deployment/DB proof."""
from dataclasses import replace
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from sub_thin.service_handoff import (
    AccessPoolRefused, AccessPools, AccessRecord, AccessRequest, Coverage, Evidence, HandoffRefused, Progress, ServiceHandoff,
    ServiceIdentity, ServiceView,
)

NOW = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
IDENTITY = ServiceIdentity(
    UUID(int=1), "customer-synthetic", "commercial-synthetic", "line-1",
    "a" * 64, "offer:v4", "location-synthetic", UUID(int=2),
)


def evidence(ref, progress=Progress.SUCCEEDED, identity=IDENTITY):
    return Evidence(identity, ref, progress)


def ready_view(**changes):
    return replace(ServiceView(
        identity=IDENTITY, mapped=True, serviceable=True,
        order_status="IN_DELIVERY", revision_reference="revision-1",
        delivery_run=evidence("run-1"), delivery_plan=evidence("plan-1"),
        activation_task=evidence("task-1"), field_work=evidence("work-1"),
        access_assignment=evidence("access-1"), equipment=evidence("equipment-1"),
        coverage=Coverage(IDENTITY, "coverage-1", NOW, NOW + timedelta(days=1), True),
        funding_required=True, funding=evidence("funding-1"),
    ), **changes)


class Owners:
    """Content-aware durable-owner simulation, shared across coordinator restarts.

    Deliberately does not automatically advance state: commands are requests;
    a later snapshot must prove completion. Production adapters need real
    transaction, concurrency, RLS and outbox verification separately.
    """
    def __init__(self, view):
        self.view = view
        self.effects = {}
        self.calls = []
        self.lose_ack = False

    def snapshot(self, identity):
        self.calls.append(("snapshot", identity))
        return self.view

    def write(self, action, view, key, detail=None):
        content = (action, view.identity, detail)
        if key in self.effects:
            if self.effects[key][0] != content:
                raise HandoffRefused("owner_content_conflict")
            return self.effects[key][1]
        # Real adapters must validate revisions in their transaction.
        if view != self.view:
            raise HandoffRefused("owner_revision_changed")
        ref = f"{action}-{len(self.effects) + 1}"
        self.effects[key] = (content, ref)
        if self.lose_ack:
            self.lose_ack = False
            raise TimeoutError("commit followed by lost acknowledgement")
        return ref

    def request_readiness(self, view, *, key):
        return self.write("readiness", view, key)

    def request_provisioning(self, view, *, key):
        return self.write("provision", view, key)

    def confirm_activation(self, view, *, key):
        return self.write("activate", view, key)

    def establish_subscription(self, view, *, key):
        return self.write("subscription", view, key)

    def request_acceptance(self, view, *, key):
        return self.write("acceptance-request", view, key)

    def accept_handoff(self, view, *, key):
        return self.write("accept", view, key)

    def support(self, view, *, key, reason, evidence_reference, retryable):
        return self.write("support", view, key, (reason, evidence_reference, retryable))

    # Access port: IPAM AllocateAddress semantics, idempotent per
    # (subscription_id, family) with NO content fingerprint (C-2).
    allocations = None

    def request_access_assignment(self, key, request):
        if self.allocations is None:
            self.allocations = {}
        self.calls.append(("access", key, request))
        slot = (request.subscription_id, request.family)
        if slot not in self.allocations:
            self.allocations[slot] = f"address-{len(self.allocations) + 1}"
        if self.lose_ack:
            self.lose_ack = False
            raise TimeoutError("allocation committed, acknowledgement lost")
        return self.allocations[slot]


def advance(owners, identity=IDENTITY, tenant_id=IDENTITY.tenant_id, now=NOW):
    return ServiceHandoff(owners).advance(tenant_id=tenant_id, identity=identity, now=now)


def activated_view(**changes):
    return ready_view(
        order_status="ACTIVATED", readiness_reference="readiness-1",
        readiness_status="ACTIVATED", provisioning=evidence("provision-1"),
        provisioning_readiness_reference="readiness-1", **changes,
    )


def test_journey_requires_a_new_verified_owner_snapshot_for_each_action():
    owners = Owners(ready_view())
    assert advance(owners).status == "readiness_requested"
    assert advance(owners).status == "readiness_requested"
    assert len(owners.effects) == 1
    owners.view = replace(owners.view, readiness_reference="readiness-1",
                          readiness_status="ACTIVATION_REQUESTED")
    assert advance(owners).status == "provisioning_requested"
    owners.view = replace(owners.view, provisioning=evidence("provision-1"),
                          provisioning_readiness_reference="readiness-1")
    assert advance(owners).status == "activation_confirmed"
    assert all("subscription" not in key for key in owners.effects)
    owners.view = replace(owners.view, order_status="ACTIVATED", readiness_status="ACTIVATED")
    assert advance(owners).status == "subscription_established"
    owners.view = replace(owners.view, subscription_reference="subscription-1")
    assert advance(owners).status == "acceptance_requested"
    owners.view = replace(owners.view, acceptance=evidence("cx-1"),
                          acceptance_subscription_reference="subscription-1")
    assert advance(owners).status == "accepted"
    assert len(owners.effects) == 6
    assert advance(owners).status == "accepted"
    assert len(owners.effects) == 6


def test_lost_ack_replays_same_natural_identity_after_coordinator_restart():
    owners = Owners(ready_view())
    owners.lose_ack = True
    with pytest.raises(TimeoutError):
        advance(owners)
    assert len(owners.effects) == 1
    first = next(iter(owners.effects.values()))[1]
    assert advance(owners).reference == first
    assert len(owners.effects) == 1


@pytest.mark.parametrize("field", [
    "delivery_run", "delivery_plan", "activation_task", "field_work",
    "access_assignment", "equipment", "funding",
])
@pytest.mark.parametrize("progress", [Progress.PENDING, Progress.RETRYABLE, Progress.FAILED])
def test_incomplete_implementation_or_funding_never_requests_activation(field, progress):
    owners = Owners(ready_view(**{field: evidence("bad-evidence", progress)}))
    result = advance(owners)
    assert result.status == ("waiting" if progress == Progress.PENDING else "support_required")
    assert all(value[0][0] == "support" for value in owners.effects.values())
    before = dict(owners.effects)
    advance(owners)
    assert owners.effects == before
    if progress != Progress.PENDING:
        detail = next(iter(owners.effects.values()))[0][2]
        assert detail[1] == "bad-evidence"
        assert detail[2] == (progress == Progress.RETRYABLE)


@pytest.mark.parametrize("coverage", [
    None,
    Coverage(IDENTITY, "revoked", NOW, NOW + timedelta(days=1), False),
    Coverage(IDENTITY, "expired", NOW - timedelta(days=1), NOW, True),
    Coverage(IDENTITY, "future", NOW + timedelta(seconds=1), NOW + timedelta(days=1), True),
])
def test_quote_and_funding_success_do_not_replace_valid_coverage(coverage):
    owners = Owners(ready_view(coverage=coverage))
    assert advance(owners).status == "support_required"
    assert all(value[0][0] == "support" for value in owners.effects.values())


def test_missing_required_funding_is_actionable_without_creating_billing():
    owners = Owners(ready_view(funding=None))
    assert advance(owners).reason == "funding_missing"
    assert len(owners.effects) == 1


@pytest.mark.parametrize("status", [None, "ACTIVATED"])
def test_readiness_reference_alone_is_insufficient(status):
    owners = Owners(ready_view(readiness_reference="decision-1", readiness_status=status))
    with pytest.raises(HandoffRefused, match="readiness_not_authorized"):
        advance(owners)
    assert not owners.effects


def test_provisioning_must_belong_to_exact_authorized_readiness():
    owners = Owners(ready_view(readiness_reference="decision-2",
                              readiness_status="ACTIVATION_REQUESTED",
                              provisioning=evidence("provision-1"),
                              provisioning_readiness_reference="decision-1"))
    with pytest.raises(HandoffRefused, match="wrong_readiness"):
        advance(owners)
    assert not owners.effects


@pytest.mark.parametrize("progress", [Progress.RETRYABLE, Progress.FAILED])
def test_activation_failure_goes_to_support_with_retry_class(progress):
    owners = Owners(ready_view(readiness_reference="decision-1",
                              readiness_status="ACTIVATION_REQUESTED",
                              provisioning=evidence("provision-1", progress),
                              provisioning_readiness_reference="decision-1"))
    assert advance(owners).reason == f"provisioning_{progress.value}"
    assert next(iter(owners.effects.values()))[0][0] == "support"


def test_wrong_tenant_refuses_before_owner_read():
    owners = Owners(ready_view())
    with pytest.raises(HandoffRefused, match="wrong_tenant"):
        advance(owners, tenant_id=UUID(int=99))
    assert not owners.calls


@pytest.mark.parametrize("field", [
    "customer_reference", "commercial_order_reference", "accepted_line_reference",
    "offer_version_reference", "location_reference", "service_order_id", "tenant_id",
])
def test_other_service_identity_never_causes_effects(field):
    value = UUID(int=98) if field.endswith("_id") else "other"
    other = replace(IDENTITY, **{field: value})
    owners = Owners(ready_view(field_work=evidence("work-other", identity=other)))
    with pytest.raises(HandoffRefused, match="evidence_identity"):
        advance(owners)
    assert not owners.effects


def test_owner_snapshot_cannot_substitute_another_account():
    owners = Owners(ready_view(identity=replace(IDENTITY, customer_reference="other")))
    with pytest.raises(HandoffRefused, match="wrong_service_identity"):
        advance(owners)
    assert not owners.effects


def test_changed_terms_do_not_get_a_new_effect_key():
    owners = Owners(ready_view())
    advance(owners)
    changed = replace(IDENTITY, accepted_snapshot_sha256="b" * 64)
    # Same technical service identity must conflict at the owner even when
    # every upstream normalized fact has been changed consistently.
    view = owners.view
    fields = {field: replace(getattr(view, field), identity=changed) for field in (
        "delivery_run", "delivery_plan", "activation_task", "field_work",
        "access_assignment", "equipment", "funding",
    )}
    owners.view = replace(view, identity=changed,
                          coverage=replace(view.coverage, identity=changed), **fields)
    with pytest.raises(HandoffRefused, match="owner_content_conflict"):
        advance(owners, identity=changed)
    assert len(owners.effects) == 1


def test_acceptance_requires_current_subscription_and_failure_is_visible():
    owners = Owners(activated_view(subscription_reference="subscription-2",
                                  acceptance=evidence("cx-1"),
                                  acceptance_subscription_reference="subscription-1"))
    with pytest.raises(HandoffRefused, match="wrong_subscription"):
        advance(owners)
    owners.view = replace(owners.view, acceptance=evidence("cx-2", Progress.FAILED),
                          acceptance_subscription_reference="subscription-2")
    assert advance(owners).reason == "acceptance_failed"


def test_existing_customer_second_service_is_scoped_to_its_own_service_order():
    first = Owners(ready_view())
    advance(first)
    second_id = replace(IDENTITY, accepted_line_reference="line-2", service_order_id=UUID(int=3))
    second = Owners(ready_view())
    view = second.view
    fields = {field: replace(getattr(view, field), identity=second_id) for field in (
        "delivery_run", "delivery_plan", "activation_task", "field_work",
        "access_assignment", "equipment", "funding",
    )}
    second.view = replace(view, identity=second_id,
                          coverage=replace(view.coverage, identity=second_id), **fields)
    advance(second, identity=second_id)
    assert set(first.effects).isdisjoint(second.effects)
    assert first.view.identity.customer_reference == second.view.identity.customer_reference


@pytest.mark.parametrize("changes", [
    {"mapped": False}, {"serviceable": False}, {"order_status": "CANCELLED"},
    {"order_status": "DRAFT"}, {"revision_reference": ""},
])
def test_invalid_mapped_order_has_no_side_effect(changes):
    owners = Owners(ready_view(**changes))
    with pytest.raises(HandoffRefused):
        advance(owners)
    assert not owners.effects


def test_naive_clock_refuses_before_snapshot():
    owners = Owners(ready_view())
    with pytest.raises(HandoffRefused, match="timezone"):
        advance(owners, now=NOW.replace(tzinfo=None))
    assert not owners.calls


def test_wrong_coverage_identity_is_refused_even_when_delivery_failed():
    other = replace(IDENTITY, customer_reference="other")
    owners = Owners(ready_view(field_work=evidence("failed-work", Progress.FAILED),
                              coverage=Coverage(other, "other-coverage", NOW,
                                                NOW + timedelta(days=1), True)))
    with pytest.raises(HandoffRefused, match="wrong_coverage_identity"):
        advance(owners)
    assert not owners.effects


def test_owner_failure_before_commit_is_retryable_without_local_success_receipt():
    class Unavailable(Owners):
        fail = True

        def request_readiness(self, view, *, key):
            if self.fail:
                self.fail = False
                raise ConnectionError("owner temporarily unavailable")
            return super().request_readiness(view, key=key)

    owners = Unavailable(ready_view())
    with pytest.raises(ConnectionError):
        advance(owners)
    assert not owners.effects
    assert advance(owners).status == "readiness_requested"
    assert len(owners.effects) == 1


def test_owner_revision_race_is_not_treated_as_success():
    class ConcurrentCancellation(Owners):
        def request_readiness(self, view, *, key):
            self.view = replace(self.view, order_status="CANCELLED",
                                revision_reference="revision-2")
            return super().request_readiness(view, key=key)

    owners = ConcurrentCancellation(ready_view())
    with pytest.raises(HandoffRefused, match="revision_changed"):
        advance(owners)
    assert not owners.effects


def test_coverage_revocation_between_activation_and_acceptance_blocks_handoff():
    owners = Owners(activated_view(subscription_reference="subscription-1",
                                  acceptance=evidence("cx-1"),
                                  acceptance_subscription_reference="subscription-1"))
    owners.view = replace(owners.view, coverage=replace(owners.view.coverage, authorized=False))
    assert advance(owners).reason == "coverage_invalid"
    assert all(value[0][0] == "support" for value in owners.effects.values())


def test_failed_readiness_routes_actionable_support_without_provisioning():
    owners = Owners(ready_view(readiness_reference="decision-1", readiness_status="FAILED"))
    result = advance(owners)
    assert result.reason == "readiness_failed"
    assert result.status == "support_required"
    assert all(value[0][0] == "support" for value in owners.effects.values())


def test_blocked_readiness_with_persisting_blocker_routes_support_not_a_retry():
    owners = Owners(ready_view(readiness_reference="decision-1", readiness_status="BLOCKED",
                              field_work=evidence("work-1", Progress.FAILED)))
    result = advance(owners)
    assert result.status == "support_required"
    assert result.reason == "delivery_failed"
    assert all(value[0][0] == "support" for value in owners.effects.values())


def test_blocked_readiness_is_superseded_by_a_fresh_decision_once_blocker_clears():
    owners = Owners(ready_view(readiness_reference="decision-1", readiness_status="BLOCKED",
                              readiness_decided_by_handoff=False))
    result = advance(owners)
    assert result.status == "readiness_requested"
    assert [value[0][0] for value in owners.effects.values()] == ["readiness"]
    key = next(iter(owners.effects))
    assert key.endswith(":readiness:" + sha256(b"decision-1").hexdigest())
    assert len(key) < 200
    assert advance(owners).reference == result.reference  # idempotent per blocked decision
    assert len(owners.effects) == 1
    # The new decision is authorized: the journey continues.
    owners.view = replace(owners.view, readiness_reference="decision-2",
                          readiness_status="ACTIVATION_REQUESTED")
    assert advance(owners).status == "provisioning_requested"


def test_a_second_blocked_decision_gets_its_own_retry_key():
    owners = Owners(ready_view(readiness_reference="decision-1", readiness_status="BLOCKED",
                              readiness_decided_by_handoff=False))
    advance(owners)
    owners.view = replace(owners.view, readiness_reference="decision-2",
                          readiness_status="BLOCKED")
    advance(owners)
    assert len(owners.effects) == 2


@pytest.mark.parametrize("field", ["delivery_plan", "activation_task", "field_work"])
def test_not_applicable_readiness_kind_is_honest_evidence_not_a_faked_success(field):
    owners = Owners(ready_view(**{field: evidence("owner-na-ref", Progress.NOT_APPLICABLE)}))
    result = advance(owners)
    assert result.status == "readiness_requested"
    assert [value[0][0] for value in owners.effects.values()] == ["readiness"]


@pytest.mark.parametrize("field", [
    "delivery_run", "access_assignment", "equipment", "funding", "provisioning", "acceptance",
])
def test_not_applicable_is_refused_for_non_readiness_evidence(field):
    changes = {field: evidence("owner-na-ref", Progress.NOT_APPLICABLE)}
    if field == "provisioning":
        view = ready_view(readiness_reference="decision-1",
                          readiness_status="ACTIVATION_REQUESTED",
                          provisioning_readiness_reference="decision-1", **changes)
    elif field == "acceptance":
        view = activated_view(subscription_reference="subscription-1",
                              acceptance_subscription_reference="subscription-1",
                              **changes)
    else:
        view = ready_view(**changes)
    owners = Owners(view)
    with pytest.raises(HandoffRefused, match="not_applicable_not_allowed"):
        advance(owners)
    assert not owners.effects


def test_own_blocked_readiness_despite_passing_evidence_opens_one_support_not_a_chain():
    owners = Owners(ready_view(readiness_reference="decision-1", readiness_status="BLOCKED",
                              readiness_decided_by_handoff=False))
    assert advance(owners).status == "readiness_requested"  # foreign BLOCKED: one retry
    owners.view = replace(owners.view, readiness_reference="decision-2",
                          readiness_status="BLOCKED", readiness_decided_by_handoff=True)
    result = advance(owners)
    assert result.status == "support_required"
    assert result.reason == "readiness_blocked_despite_passing_evidence"
    kinds = [value[0][0] for value in owners.effects.values()]
    assert kinds == ["readiness", "support"]
    assert advance(owners).status == "support_required"
    assert len(owners.effects) == 2
    detail = list(owners.effects.values())[1][0][2]
    assert detail[2] is False  # non-retryable


def test_blocked_readiness_on_an_activated_order_issues_no_command():
    owners = Owners(ready_view(order_status="ACTIVATED", readiness_reference="readiness-1",
                              readiness_status="BLOCKED"))
    with pytest.raises(HandoffRefused, match="blocked_readiness_requires_in_delivery"):
        advance(owners)
    assert not owners.effects


def test_blocked_readiness_with_unknown_actor_fails_closed():
    owners = Owners(ready_view(readiness_reference="decision-1", readiness_status="BLOCKED"))
    assert owners.view.readiness_decided_by_handoff is None
    with pytest.raises(HandoffRefused, match="readiness_actor_unknown"):
        advance(owners)
    assert not owners.effects


# --- access allocation request (PM15) ---------------------------------------
SUB_ID, SUBSCRIBER_ID = UUID(int=50), UUID(int=51)
POOL_A, POOL_B, POOL_C = UUID(int=61), UUID(int=62), UUID(int=63)


class Ledger:
    def __init__(self):
        self.records = {}

    def begin(self, key, fingerprint):
        return self.records.setdefault(key, AccessRecord(fingerprint))

    def complete(self, key, result):
        self.records[key] = AccessRecord(self.records[key].fingerprint, result)


class Pools:
    def __init__(self, pool_ids=(POOL_B, POOL_A, POOL_C), refusal=None):
        self.pool_ids, self.refusal, self.calls = pool_ids, refusal, []

    def select_access_pools(self, *, tenant_id, nas_ref, family):
        self.calls.append((tenant_id, nas_ref, family))
        if self.refusal:
            raise self.refusal
        return AccessPools(UUID(int=70), family, tuple(self.pool_ids), "pools-evidence")


def access_view(**changes):
    base = dict(access_assignment=None, subscription_id=SUB_ID,
                subscriber_id=SUBSCRIBER_ID, nas_reference="nas-1", access_family="ipv4")
    base.update(changes)
    return ready_view(**base)


def access_advance(owners, pools=None, ledger=None):
    return ServiceHandoff(owners, access_pools=pools or Pools(),
                          access_ledger=ledger or Ledger()).advance(
        tenant_id=IDENTITY.tenant_id, identity=IDENTITY, now=NOW)


def allocations(owners):
    return [c for c in owners.calls if c[0] == "access"]


def test_first_request_issues_exactly_one_allocation_with_sorted_pools():
    owners = Owners(access_view())
    result = access_advance(owners)
    assert result.status == "access_requested"
    (call,) = allocations(owners)
    assert call[1] == IDENTITY.key("access")
    assert call[2].pool_ids == (POOL_A, POOL_B, POOL_C)
    assert not owners.effects  # no readiness or other command yet


def test_replay_after_lost_ack_issues_no_second_allocation_and_same_result():
    owners, ledger = Owners(access_view()), Ledger()
    owners.lose_ack = True
    with pytest.raises(TimeoutError):
        access_advance(owners, ledger=ledger)
    replay = access_advance(owners, ledger=ledger)
    assert len(owners.allocations) == 1
    assert replay.reference == "address-1"
    # Once stored, a further replay does not even reach the owner.
    before = len(allocations(owners))
    assert access_advance(owners, ledger=ledger).reference == "address-1"
    assert len(allocations(owners)) == before


def test_conflicting_content_under_same_key_is_refused_with_no_effect():
    owners, ledger = Owners(access_view()), Ledger()
    access_advance(owners, ledger=ledger)
    before = len(allocations(owners))
    with pytest.raises(HandoffRefused, match="access_request_conflict"):
        access_advance(owners, pools=Pools((POOL_A, POOL_B)), ledger=ledger)
    assert len(allocations(owners)) == before
    owners.view = access_view(subscriber_id=UUID(int=99))
    with pytest.raises(HandoffRefused, match="access_request_conflict"):
        access_advance(owners, ledger=ledger)
    assert len(allocations(owners)) == 1
    assert not owners.effects


def test_conflict_on_first_attempt_lost_ack_is_also_refused():
    owners, ledger = Owners(access_view()), Ledger()
    owners.lose_ack = True
    with pytest.raises(TimeoutError):
        access_advance(owners, ledger=ledger)
    with pytest.raises(HandoffRefused, match="access_request_conflict"):
        access_advance(owners, pools=Pools((POOL_A,)), ledger=ledger)
    assert len(allocations(owners)) == 1


@pytest.mark.parametrize("refusal", [None, AccessPoolRefused("access.no_customer_pool", "ev-1")])
def test_no_pool_opens_exactly_one_support_item_and_never_allocates(refusal):
    owners = Owners(access_view())
    pools = Pools(pool_ids=(), refusal=refusal)
    for _ in range(2):
        result = access_advance(owners, pools=pools)
        assert (result.status, result.reason) == ("support_required", "no_access_pool_for_site")
    assert not allocations(owners)
    assert [v[0][0] for v in owners.effects.values()] == ["support"]
    assert next(iter(owners.effects.values()))[0][2][2] is False


@pytest.mark.parametrize("field,match", [
    ("subscription_id", "subscription_unknown"),
    ("subscriber_id", "subscriber_unknown"),
    ("nas_reference", "access_nas_unknown"),
    ("access_family", "access_family_unknown"),
])
def test_missing_owner_input_refuses_before_any_effect(field, match):
    owners = Owners(access_view(**{field: None}))
    pools = Pools()
    with pytest.raises(HandoffRefused, match=match):
        access_advance(owners, pools=pools)
    assert not allocations(owners) and not owners.effects and not pools.calls


def test_unconfigured_access_ports_fail_closed():
    owners = Owners(access_view())
    with pytest.raises(HandoffRefused, match="access_ports_unconfigured"):
        advance(owners)
    assert not allocations(owners)


def test_shuffled_pool_order_gives_identical_fingerprint_and_request():
    a = AccessRequest(SUB_ID, SUBSCRIBER_ID, "ipv4", (POOL_A, POOL_B, POOL_C))
    assert a.fingerprint() == sha256("\0".join(
        [str(SUB_ID), str(SUBSCRIBER_ID), "ipv4", *map(str, (POOL_A, POOL_B, POOL_C))]
    ).encode()).hexdigest()
    first, second = Owners(access_view()), Owners(access_view())
    ledger_1, ledger_2 = Ledger(), Ledger()
    access_advance(first, pools=Pools((POOL_C, POOL_A, POOL_B)), ledger=ledger_1)
    access_advance(second, pools=Pools((POOL_B, POOL_C, POOL_A, POOL_A)), ledger=ledger_2)
    assert allocations(first)[0][2] == allocations(second)[0][2] == a
    assert ledger_1.records == ledger_2.records
    with pytest.raises(HandoffRefused):
        AccessRequest(SUB_ID, SUBSCRIBER_ID, "ipv4", (POOL_B, POOL_A))


@pytest.mark.parametrize("progress", [Progress.SUCCEEDED, Progress.PENDING])
def test_no_request_when_access_assignment_exists(progress):
    owners = Owners(access_view(access_assignment=evidence("access-1", progress)))
    pools = Pools()
    result = ServiceHandoff(owners, access_pools=pools, access_ledger=Ledger()).advance(
        tenant_id=IDENTITY.tenant_id, identity=IDENTITY, now=NOW)
    assert not allocations(owners) and not pools.calls
    assert result.status == ("readiness_requested" if progress == Progress.SUCCEEDED
                             else "waiting")


def test_failed_access_assignment_goes_to_support_without_a_new_request():
    owners = Owners(access_view(access_assignment=evidence("access-1", Progress.FAILED)))
    assert access_advance(owners).status == "support_required"
    assert not allocations(owners)


def test_activated_order_without_access_assignment_refuses():
    owners = Owners(access_view(order_status="ACTIVATED", readiness_reference="r-1",
                                readiness_status="ACTIVATED"))
    with pytest.raises(HandoffRefused, match="activated_without_access_assignment"):
        access_advance(owners)
    assert not allocations(owners)
