"""ISP policy between mapped orders and the existing delivery owners.

No persistence, provider calls or financial decisions live here. Owner ports
must load under the selected tenant, verify provenance (never trust request
booleans), and durably deduplicate each command by key AND exact content.
Commands stage local work/outbox messages atomically; Integrator delivers
external effects. Lost acknowledgements are retried with the same key.

These are binding contracts, not release claims: Sub Thin does not yet pin
Service Orders, Fulfillment, Subscriptions, coverage or Ticketing. A future
assembly adapter must supply them before this coordinator can receive traffic.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from hashlib import sha256
from typing import Protocol
from uuid import UUID


class HandoffRefused(ValueError):
    """Missing, stale or mismatched owner evidence; no next action allowed."""


@dataclass(frozen=True)
class ServiceIdentity:
    tenant_id: UUID
    customer_reference: str
    commercial_order_reference: str
    accepted_line_reference: str
    accepted_snapshot_sha256: str
    offer_version_reference: str
    location_reference: str
    service_order_id: UUID

    def __post_init__(self) -> None:
        for name in (
            "customer_reference", "commercial_order_reference",
            "accepted_line_reference", "offer_version_reference", "location_reference",
        ):
            if not getattr(self, name).strip():
                raise HandoffRefused(f"missing:{name}")
        digest = self.accepted_snapshot_sha256
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise HandoffRefused("invalid:accepted_snapshot_sha256")

    def key(self, action: str) -> str:
        # Natural service-order identity, NOT caller command id or mutable
        # snapshot: changed terms must conflict in the owner, never re-key.
        return f"sub.service-handoff.v1:{self.tenant_id}:{self.service_order_id}:{action}"


class Progress(str, Enum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    # Owner-reported "this check does not apply" (e.g. no field work on a
    # reconnect). Maps to Starter ReadinessCheckResult.NOT_APPLICABLE, so no
    # evidence has to be faked as SUCCEEDED. Allowed only for delivery_plan,
    # activation_task and field_work. Never for delivery_run or the access
    # (IP) assignment, equipment, funding, provisioning or acceptance.
    NOT_APPLICABLE = "not_applicable"
    RETRYABLE = "retryable"
    FAILED = "failed"


@dataclass(frozen=True)
class Evidence:
    identity: ServiceIdentity
    reference: str
    progress: Progress

    def __post_init__(self) -> None:
        if not isinstance(self.progress, Progress):
            raise HandoffRefused("unknown_progress")


@dataclass(frozen=True)
class Coverage:
    identity: ServiceIdentity
    reference: str
    valid_from: datetime
    valid_until: datetime
    authorized: bool


@dataclass(frozen=True)
class ServiceView:
    identity: ServiceIdentity
    mapped: bool
    serviceable: bool
    order_status: str
    revision_reference: str
    delivery_run: Evidence
    delivery_plan: Evidence
    activation_task: Evidence
    field_work: Evidence
    access_assignment: Evidence
    equipment: Evidence
    coverage: Coverage | None
    # Funding decisions are owned by Billing/Money Flows, not payment callbacks.
    funding_required: bool
    funding: Evidence | None = None
    readiness_reference: str | None = None
    readiness_status: str | None = None
    provisioning: Evidence | None = None
    provisioning_readiness_reference: str | None = None
    subscription_reference: str | None = None
    acceptance: Evidence | None = None
    acceptance_subscription_reference: str | None = None
    # Set by the adapter from the released latest_readiness().actor: True when
    # the latest readiness decision was made by this handoff's own actor,
    # False when made by anyone else. None (unset) FAILS CLOSED on a BLOCKED
    # decision (readiness_actor_unknown). Adapter conditions:
    #   1. the handoff uses its own actor string, which no other writer or
    #      human shares;
    #   2. the comparison uses the same normalised value Starter stores;
    #   3. the adapter leaves decided_at empty, so Starter orders decisions by
    #      its own clock.
    readiness_decided_by_handoff: bool | None = None


@dataclass(frozen=True)
class HandoffOutcome:
    status: str
    reference: str
    reason: str | None = None


class HandoffOwners(Protocol):
    """All writes require identity/key fingerprint conflict checks.

    Snapshot references must represent current owner revisions. Commands must
    atomically revalidate the supplied view (CAS/lock or equivalent) before
    recording the effect; a concurrent cancellation/revocation must refuse.
    The adapter translates request_readiness to Starter DecideReadiness with
    all five kinds: DELIVERY_RUN, DELIVERY_PLAN_BINDING, ACTIVATION_TASK,
    FIELD_WORK, ACCESS_ASSIGNMENT, each PASSED for SUCCEEDED evidence. Only
    DELIVERY_PLAN_BINDING, ACTIVATION_TASK and FIELD_WORK may be
    NOT_APPLICABLE. When view.readiness_status is BLOCKED the request is a
    fresh decision superseding the blocked one (the order is still
    IN_DELIVERY), keyed by a hash of the blocked reference.

    snapshot() must read the latest readiness decision AFTER any prior
    command commits; a stale BLOCKED view would replay the same request
    without end (no new effect, but no progress). Confirmation uses ConfirmActivation only
    after provisioning of that exact readiness decision has succeeded.
    Subscription creation delegates to Subscriptions after verified activation;
    it must never recreate an account or alter another service for that account.
    """

    def snapshot(self, identity: ServiceIdentity) -> ServiceView: ...
    def request_readiness(self, view: ServiceView, *, key: str) -> str: ...
    def request_provisioning(self, view: ServiceView, *, key: str) -> str: ...
    def confirm_activation(self, view: ServiceView, *, key: str) -> str: ...
    def establish_subscription(self, view: ServiceView, *, key: str) -> str: ...
    def request_acceptance(self, view: ServiceView, *, key: str) -> str: ...
    def accept_handoff(self, view: ServiceView, *, key: str) -> str: ...
    def support(self, view: ServiceView, *, key: str, reason: str,
                evidence_reference: str, retryable: bool) -> str: ...


# Delivery evidence names in the order of the `delivery` tuple in advance().
_DELIVERY_NAMES = ("delivery_run", "delivery_plan", "activation_task",
                   "field_work", "access_assignment", "equipment")
# Starter readiness kinds that may legitimately be NOT_APPLICABLE.
_NA_ALLOWED = frozenset({"delivery_plan", "activation_task", "field_work"})


def _aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise HandoffRefused("timezone_required")


class ServiceHandoff:
    def __init__(self, owners: HandoffOwners):
        self.owners = owners

    def advance(self, *, tenant_id: UUID, identity: ServiceIdentity,
                now: datetime) -> HandoffOutcome:
        """Perform at most one durable owner command, safe to resume/retry.

        The caller supplies only identity and clock; all business evidence is
        fetched from owners. No quote/payment input is an activation command.
        """
        _aware(now)
        if tenant_id != identity.tenant_id:
            raise HandoffRefused("wrong_tenant")
        view = self.owners.snapshot(identity)
        if view.identity != identity:
            raise HandoffRefused("wrong_service_identity")
        if not view.revision_reference:
            raise HandoffRefused("missing_owner_revision")
        if not view.mapped or not view.serviceable:
            raise HandoffRefused("mapped_serviceable_offer_location_required")
        if view.order_status not in {"IN_DELIVERY", "ACTIVATED"}:
            raise HandoffRefused("order_not_deliverable")

        delivery = (
            view.delivery_run, view.delivery_plan, view.activation_task,
            view.field_work, view.access_assignment, view.equipment,
        )
        # Validate EVERY identity before even routing a failure to support.
        for item in (*delivery, view.funding, view.provisioning, view.acceptance):
            if item is not None and (item.identity != identity or not item.reference):
                raise HandoffRefused("wrong_or_missing_evidence_identity")
        coverage = view.coverage
        if coverage is not None and (coverage.identity != identity or not coverage.reference):
            raise HandoffRefused("wrong_coverage_identity")
        names = _DELIVERY_NAMES
        for index, item in enumerate(delivery):
            outcome = self._check(view, item, "delivery",
                                  allow_not_applicable=names[index] in _NA_ALLOWED)
            if outcome is not None:
                return outcome
        if coverage is None:
            return self._support(view, "coverage_missing", "coverage", False)
        _aware(coverage.valid_from)
        _aware(coverage.valid_until)
        if not (coverage.authorized and coverage.valid_from <= now < coverage.valid_until):
            return self._support(view, "coverage_invalid", coverage.reference, False)
        if view.funding_required:
            if view.funding is None:
                return self._support(view, "funding_missing", "funding", False)
            outcome = self._check(view, view.funding, "funding")
            if outcome is not None:
                return outcome

        if view.readiness_reference is None:
            if view.order_status == "ACTIVATED":
                raise HandoffRefused("activated_without_readiness")
            ref = self.owners.request_readiness(view, key=identity.key("readiness"))
            return HandoffOutcome("readiness_requested", ref)
        if not view.readiness_reference:
            raise HandoffRefused("empty_readiness_reference")
        if view.readiness_status == "BLOCKED":
            if view.order_status != "IN_DELIVERY":
                raise HandoffRefused("blocked_readiness_requires_in_delivery")
            if view.readiness_decided_by_handoff is None:
                raise HandoffRefused("readiness_actor_unknown")
            if view.readiness_decided_by_handoff:
                # Our own request came back BLOCKED although every check
                # passed: a contract break, not a clearing blocker. Open one
                # non-retryable support item instead of an unbounded chain.
                return self._support(view, "readiness_blocked_despite_passing_evidence",
                                     view.readiness_reference, False)
            # Every delivery, coverage and funding check above passed in THIS
            # snapshot, so the blocker has cleared (a persisting blocker would
            # have returned support/waiting already). Starter allows a fresh
            # decision while the order is IN_DELIVERY; key it by the blocked
            # decision so it is neither the stale fixed key nor a new key per
            # call, and a later BLOCKED decision gets its own retry.
            blocked = sha256(view.readiness_reference.encode()).hexdigest()
            ref = self.owners.request_readiness(
                view, key=identity.key(f"readiness:{blocked}"))
            return HandoffOutcome("readiness_requested", ref, "readiness_blocked_cleared")
        if view.readiness_status == "FAILED":
            return self._support(view, "readiness_failed",
                                 view.readiness_reference, False)
        expected_readiness = ("ACTIVATED" if view.order_status == "ACTIVATED"
                              else "ACTIVATION_REQUESTED")
        if view.readiness_status != expected_readiness:
            raise HandoffRefused("activation_readiness_not_authorized")
        if view.provisioning is None:
            if view.order_status == "ACTIVATED":
                raise HandoffRefused("activated_without_provisioning")
            ref = self.owners.request_provisioning(view, key=identity.key("provision"))
            return HandoffOutcome("provisioning_requested", ref)
        if view.provisioning_readiness_reference != view.readiness_reference:
            raise HandoffRefused("provisioning_for_wrong_readiness")
        outcome = self._check(view, view.provisioning, "provisioning")
        if outcome is not None:
            return outcome
        if view.order_status != "ACTIVATED":
            ref = self.owners.confirm_activation(view, key=identity.key("activate"))
            return HandoffOutcome("activation_confirmed", ref)
        if not view.subscription_reference:
            ref = self.owners.establish_subscription(view, key=identity.key("subscription"))
            return HandoffOutcome("subscription_established", ref)
        if view.acceptance is None:
            ref = self.owners.request_acceptance(view, key=identity.key("acceptance-request"))
            return HandoffOutcome("acceptance_requested", ref)
        if view.acceptance_subscription_reference != view.subscription_reference:
            raise HandoffRefused("acceptance_for_wrong_subscription")
        outcome = self._check(view, view.acceptance, "acceptance")
        if outcome is not None:
            return outcome
        ref = self.owners.accept_handoff(view, key=identity.key("accept"))
        return HandoffOutcome("accepted", ref)

    def _check(self, view: ServiceView, item: Evidence, stage: str,
               allow_not_applicable: bool = False) -> HandoffOutcome | None:
        if item.progress == Progress.SUCCEEDED:
            return None
        if item.progress == Progress.NOT_APPLICABLE:
            if not allow_not_applicable:
                raise HandoffRefused(f"not_applicable_not_allowed:{stage}")
            return None
        if item.progress == Progress.PENDING:
            return HandoffOutcome("waiting", item.reference, f"{stage}_pending")
        if item.progress not in {Progress.RETRYABLE, Progress.FAILED}:
            raise HandoffRefused("unknown_progress")
        return self._support(view, f"{stage}_{item.progress.value}", item.reference,
                             item.progress == Progress.RETRYABLE)

    def _support(self, view: ServiceView, reason: str, evidence: str,
                 retryable: bool) -> HandoffOutcome:
        # Distinct owner evidence can represent a new incident. Re-delivery
        # of the same failure cannot open another ticket or schedule a retry.
        incident = sha256(f"{reason}\0{evidence}".encode()).hexdigest()
        ref = self.owners.support(view, key=view.identity.key(f"support:{incident}"),
                                  reason=reason, evidence_reference=evidence,
                                  retryable=retryable)
        return HandoffOutcome("support_required", ref, reason)
