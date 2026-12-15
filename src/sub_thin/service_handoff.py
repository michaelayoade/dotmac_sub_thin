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
    # Derived by the adapter PURELY from the IPAM assignment row for
    # (tenant, subscription_id, family): an active row whose subscriber_id
    # equals view.subscriber_id = SUCCEEDED; an active row carrying any other
    # (or no) subscriber_id = FAILED (support, never re-requested); no row =
    # None (the handoff then requests one). Never derive it from a ledger row
    # or an outbox entry: a lost ack would then read PENDING forever. IPAM has
    # no pending/retryable state and AllocateAddress is synchronous, so
    # PENDING/RETRYABLE here is refused (access_progress_without_owner_state).
    # SUCCEEDED is never re-requested; FAILED goes to support.
    access_assignment: Evidence | None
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
    # Inputs of the access (IP) allocation request. All four come from owners,
    # never from a request field; any None refuses (fail closed) when an
    # allocation is needed.
    #   subscription_id: the service-instance id of option (d), minted by Sub
    #     once at order open (PENDING MICHAEL'S DECISION; not a released
    #     Subscriptions link, which only exists after activation).
    #     NEXT MISSING LINK: nothing supplies it today, and Subscriptions
    #     creates the subscription only after activation, later than this
    #     step. The id must come from an owner, not be minted by an adapter.
    #     Recommended option (d): Sub mints a product-owned service-instance
    #     id once at order open (stored in Service Orders service_reference,
    #     linked at establish_subscription via product_link_ref; migrated
    #     services reuse their legacy subscription id). PENDING MICHAEL'S
    #     DECISION; until then subscription_unknown fails closed. Pool-set
    #     divergence across orders on the same service id (e.g. a site move)
    #     also depends on that decision.
    #   subscriber_id: the subscriber of that subscription.
    #   nas_reference: the NAS serving the service, from the network_access
    #     owner record (never a label or location name).
    #   access_family: "ipv4" or "ipv6". One family per view; offers needing
    #     both are an open question.
    subscription_id: UUID | None = None
    subscriber_id: UUID | None = None
    nas_reference: str | None = None
    access_family: str | None = None


@dataclass(frozen=True)
class HandoffOutcome:
    status: str
    reference: str
    reason: str | None = None


@dataclass(frozen=True)
class AccessRequest:
    """Input of IPAM AllocateAddress(pool_ids, subscription_id, subscriber_id,
    family, mark_primary, ...) as issued by a future adapter. Not in the
    fingerprint and fixed by the adapter: mark_primary=True for ipv4 (False
    for ipv6); cooldown and occupied come from IPAM configuration/queries, not
    from the handoff. IPAM is idempotent per
    (tenant, subscription_id, family) but has no content fingerprint (C-2), so
    Sub fingerprints the content itself. pool_ids must be the deterministic
    set (C-1), sorted by id."""
    subscription_id: UUID
    subscriber_id: UUID
    family: str
    pool_ids: tuple[UUID, ...]

    def __post_init__(self) -> None:
        if self.family not in ("ipv4", "ipv6"):
            raise HandoffRefused("invalid:access_family")
        if not self.pool_ids:
            raise HandoffRefused("invalid:empty_pool_ids")
        if list(self.pool_ids) != sorted(set(self.pool_ids), key=str):
            raise HandoffRefused("invalid:pool_ids_not_sorted_unique")

    def fingerprint(self) -> str:
        parts = (str(self.subscription_id), str(self.subscriber_id), self.family,
                 *sorted(str(pool) for pool in set(self.pool_ids)))
        return sha256("\0".join(parts).encode()).hexdigest()

    def identity_digest(self) -> str:
        """The IPAM identity: sha256(subscription_id, family). IPAM dedupes on
        (tenant, subscription_id, family), so records with different digests
        belong to different allocations and must never be self-healed."""
        # Same canonical encoding as fingerprint(): NUL-joined, UTF-8.
        return sha256("\0".join((str(self.subscription_id), self.family)).encode()
                      ).hexdigest()


@dataclass(frozen=True)
class AccessAssignment:
    """What the access port returns: the IPAM assignment reference and the
    subscriber_id the assignment row actually carries."""
    reference: str
    subscriber_id: UUID


class AccessAssignmentMismatch(Exception):
    """The returned assignment does not carry the requested subscriber_id.

    IPAM returns an existing active row for (tenant, subscription_id, family)
    without overwriting it (it overwrites only on reactivation of a released
    row), so a mismatch means the subscription's own active row still carries
    an older subscriber: support, never completed or abandoned."""


@dataclass(frozen=True)
class AccessPools:
    """Result of the network-owned pool selection (ff spec 14b)."""
    site_ref: UUID
    family: str
    pool_ids: tuple[UUID, ...]
    evidence_ref: str


class AccessPoolRefused(ValueError):
    """Typed refusal of the pool port, e.g. access.no_customer_pool,
    access.nas_unknown, access.nas_without_site, access.nas_site_ambiguous,
    access.wrong_tenant. Routed to support; never a cross-site fallback."""

    def __init__(self, code: str, evidence_reference: str = ""):
        super().__init__(code)
        self.code = code
        self.evidence_reference = evidence_reference


class AccessAllocationRefused(Exception):
    """Raised by the access port ONLY when IPAM refused and rolled back (e.g.
    pool_exhausted, pool_not_allocatable): nothing was allocated. The handoff
    abandons the ledger record and opens one retryable support item."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class AccessPoolSelector(Protocol):
    """Owned by the network side (projects-ff). Read only. Same input gives
    the same pool set. Refusal evidence text (and AccessPools.evidence_ref) is
    a deterministic function of (tenant, nas_ref, family, code) plus the row
    identities (NAS attachment id, site_ref, sorted pool ids): no timestamps,
    counters, request ids, versions or free-text errors (ff.md section 14e).
    It is hashed into the support incident key, so the same text gives one
    item and new text a new item. Open: multi-NAS/site services (refused upstream) and
    pool priority (until decided, id order is the contract)."""

    def select_access_pools(self, *, tenant_id: UUID, nas_ref: str,
                            family: str) -> AccessPools: ...


@dataclass(frozen=True)
class AccessRecord:
    fingerprint: str
    identity_digest: str | None  # None/missing (legacy row) never self-heals
    result: str | None = None


class AccessLedger(Protocol):
    """Sub's own durable content record per access key (C-2); the key is
    identity.key(f"access:{family}"). Adapter backs it with the existing
    handoff idempotency storage, under the tenant.
    begin(key, fingerprint, identity_digest) atomically inserts the record if
    absent and returns the stored record either way; it blocks (or reports
    busy) while another call for the key is in flight and NEVER returns an
    in-flight record. The stored identity_digest (=
    AccessRequest.identity_digest(), sha256 of subscription_id and family) is
    immutable for the life of the record. complete() stores the owner result (repeating
    the same result is allowed). abandon(key, fingerprint) is a compare-and-set
    on the fingerprint ONLY (no result condition): it deletes the record when
    the stored fingerprint matches; it is used after an IPAM refusal. A stored
    result may be stale (the address
    can be released while the order is still IN_DELIVERY and the re-issue then
    refused), so the result must not block an abandon.

    replace(key, old_fingerprint, new_fingerprint, identity_digest) is an atomic
    compare-and-set under the same lease or transaction: it swaps the record
    only if the stored fingerprint is old_fingerprint AND the stored
    identity_digest equals identity_digest, clears the result, and returns
    True; otherwise it changes nothing and returns False. It replaces
    abandon-then-begin in the self-heal, so no window exists where a
    concurrent begin can interleave. The one-transaction-with-row-lock option
    below meets this automatically.

    REQUIRED: begin, the owner call and complete/abandon/replace are serialised per
    key, so an abandon can never race an in-flight call with a disjoint pool
    set. Either (1) begin takes a per-key lock/lease that ends when the
    advance call ends, whatever its outcome (complete, abandon, replace,
    mismatch, revision change or exception), or expires, so a path that calls
    neither complete nor abandon can never hold it forever; or (2) when IPAM
    and the ledger share one database, all three run in ONE transaction under
    a per-key row lock (preferred: no begun-but-not-completed state survives
    a failed call, except the subscriber-mismatch path, which deliberately
    keeps its record for support).

    The stored result is NOT a source of truth for "allocated": while the view
    shows no access assignment the handoff re-issues the request (IPAM is
    idempotent per (tenant, subscription_id, family) and reactivates the
    service's own released address)."""

    def begin(self, key: str, fingerprint: str,
              identity_digest: str) -> AccessRecord: ...
    def replace(self, key: str, old_fingerprint: str, new_fingerprint: str,
                identity_digest: str) -> bool: ...
    def complete(self, key: str, result: str) -> None: ...
    def abandon(self, key: str, fingerprint: str) -> None: ...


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
    # Maps to IPAM AllocateAddress (never AssignAddress) in a future adapter;
    # key is identity.key(f"access:{family}"). Synchronous and in-process (the
    # exception to the outbox rule): it returns the AccessAssignment (reference
    # and the subscriber_id the row carries) or
    # raises AccessAllocationRefused when IPAM refused and rolled back. Like
    # every command the adapter MUST recheck `view` (order revision and
    # IN_DELIVERY) in the same transaction and refuse if it changed, so a
    # cancelled order never gets an address. IPAM dedupes on (tenant,
    # subscription_id, family), not on this key.
    def request_access_assignment(self, view: ServiceView, *, key: str,
                                  request: AccessRequest) -> AccessAssignment: ...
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


# Typed refusals of the network-owned pool port (ff §14b). Anything else is an
# unknown contract and refuses; access.wrong_tenant is an integrity break.
_POOL_REFUSAL_CODES = frozenset({
    "access.nas_unknown", "access.nas_without_site", "access.nas_site_ambiguous",
    "access.no_customer_pool", "access.wrong_tenant",
})


def _aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise HandoffRefused("timezone_required")


class ServiceHandoff:
    def __init__(self, owners: HandoffOwners, *,
                 access_pools: AccessPoolSelector | None = None,
                 access_ledger: AccessLedger | None = None):
        self.owners = owners
        self.access_pools = access_pools
        self.access_ledger = access_ledger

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
            if item is None:  # only access_assignment may be absent
                if names[index] != "access_assignment":
                    raise HandoffRefused("wrong_or_missing_evidence_identity")
                if view.order_status != "IN_DELIVERY":
                    raise HandoffRefused("activated_without_access_assignment")
                return self._request_access(view)
            if (names[index] == "access_assignment"
                    and item.progress in (Progress.PENDING, Progress.RETRYABLE)):
                raise HandoffRefused("access_progress_without_owner_state")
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

    def _request_access(self, view: ServiceView) -> HandoffOutcome:
        identity = view.identity
        # Refuse before any effect when an owner input is missing.
        if view.subscription_id is None:
            raise HandoffRefused("subscription_unknown")
        if view.subscriber_id is None:
            raise HandoffRefused("subscriber_unknown")
        if not view.nas_reference:
            raise HandoffRefused("access_nas_unknown")
        if view.access_family not in ("ipv4", "ipv6"):
            raise HandoffRefused("access_family_unknown")
        if self.access_pools is None or self.access_ledger is None:
            raise HandoffRefused("access_ports_unconfigured")
        pool_scope = f"{view.nas_reference}:{view.access_family}"
        try:
            pools = self.access_pools.select_access_pools(
                tenant_id=identity.tenant_id, nas_ref=view.nas_reference,
                family=view.access_family)
        except AccessPoolRefused as refusal:
            if refusal.code == "access.wrong_tenant":
                # Integrity break, like the handoff's own wrong_tenant.
                raise HandoffRefused("wrong_tenant") from refusal
            if refusal.code not in _POOL_REFUSAL_CODES:
                raise HandoffRefused("access_pool_refusal_unknown") from refusal
            reason = ("no_access_pool_for_site" if refusal.code == "access.no_customer_pool"
                      else refusal.code)
            # Incident keyed by NAS and family; the selector's evidence text is
            # audit payload only (it must be stable per incident, because
            # owners dedupe support by key AND exact content).
            return self._support(view, reason, pool_scope, False,
                                 detail=refusal.evidence_reference or None)
        if pools.family != view.access_family:
            raise HandoffRefused("access_pools_wrong_family")
        pool_ids = tuple(sorted(set(pools.pool_ids), key=str))
        if not pool_ids:
            # One support item, no cross-site fallback.
            return self._support(view, "no_access_pool_for_site", pool_scope, False,
                                 detail=pools.evidence_ref or None)
        request = AccessRequest(view.subscription_id, view.subscriber_id,
                                view.access_family, pool_ids)
        fingerprint = request.fingerprint()
        key = identity.key(f"access:{view.access_family}")
        conflict = self._resolve_access_record(view, key, request)
        if conflict is not None:
            return conflict
        # Always (re-)issue while the view shows no assignment: a begun record
        # without result is a lost ack or crash; IPAM returns the same row.
        try:
            assignment = self.owners.request_access_assignment(
                view, key=key, request=request)
            if assignment.subscriber_id != request.subscriber_id:
                raise AccessAssignmentMismatch(assignment.reference)
        except AccessAssignmentMismatch:
            # Do NOT abandon or complete: a foreign row holds the identity.
            return self._support(view, "access_assignment_subscriber_mismatch",
                                 fingerprint, False)
        except AccessAllocationRefused as refusal:
            # IPAM rolled back: free the key so changed pools can retry.
            self.access_ledger.abandon(key, fingerprint)
            return self._support(view, f"access_{refusal.code}", fingerprint, True)
        self.access_ledger.complete(key, assignment.reference)
        return HandoffOutcome("access_requested", assignment.reference)

    def _resolve_access_record(self, view: ServiceView, key: str,
                               request: AccessRequest) -> HandoffOutcome | None:
        """Begin the ledger record; self-heal a stale one.

        Precondition: the view was read after the owner commit, under the
        per-key serialisation the AccessLedger requires. Access evidence derives
        only from the IPAM row for (subscription_id, family), so with no access
        assignment in the view nothing is allocated for THAT identity. A record
        with different content AND the same identity_digest differs only in
        pool_ids and/or subscriber_id (IPAM overwrites subscriber_id on
        reactivation) and is stale: replace() it atomically and let the caller
        re-issue, with no support item.

        A differing identity_digest (another subscription_id) is NOT healed:
        the view shows no row for the new subscription while the old one may
        still hold an address, so a re-issue would allocate a second address
        and orphan the first. It opens access_request_conflict. A record with a
        MISSING digest is treated the same: conflict, no replace, no owner call.
        An identity-change conflict is deliberately NON-retryable support: it
        is a real business event, not a transient fault. Serialising orders
        across (tenant, identity_digest) waits on Michael's sequencing decision
        (option d, service-instance id minted at order open). The same
        applies to any difference while an assignment is present, and when the
        replace loses to a concurrent writer. The normal entry only runs
        without an assignment; that guard is defensive."""
        fingerprint, digest = request.fingerprint(), request.identity_digest()
        record = self.access_ledger.begin(key, fingerprint, digest)
        if record.fingerprint == fingerprint:
            return None
        if (view.access_assignment is None and record.identity_digest == digest
                and self.access_ledger.replace(key, record.fingerprint, fingerprint,
                                               digest)):
            return None
        # Keyed by both fingerprints so one incident opens one item.
        return self._support(view, "access_request_conflict",
                             f"{record.fingerprint}:{fingerprint}", False)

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
                 retryable: bool, detail: str | None = None) -> HandoffOutcome:
        # Distinct owner evidence can represent a new incident. Re-delivery
        # of the same failure cannot open another ticket or schedule a retry.
        # detail (audit evidence text) is hashed in: same text, one item; new
        # text, a new item.
        incident = sha256(f"{reason}\0{evidence}\0{detail or ''}".encode()).hexdigest()
        ref = self.owners.support(view, key=view.identity.key(f"support:{incident}"),
                                  reason=reason,
                                  evidence_reference=(evidence if not detail
                                                      else f"{evidence}|{detail}"),
                                  retryable=retryable)
        return HandoffOutcome("support_required", ref, reason)
