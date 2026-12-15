"""ISP disposition of a verified accepted quote, without provisioning.

This is application orchestration, not a Sales parser or a Customers writer.
No concrete adapters are installed or wired by this module. In particular,
implementing these ports requires verified released Sales consumer helpers,
Customers party-reference lookup, and the fingerprinted kernel ledger.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Literal, Protocol

EVENT_TYPE = "sales.accepted-quote.v1"
INTAKE_SCOPE = "sub_thin.sales.accepted-quote-intake.v1"
IDENTITY_SCOPE = "sub_thin.sales.accepted-quote-identity.v1"


class IntakeRefused(ValueError):
    """Permanent input refusal; a future relay adapter must mark it terminal."""


class IntakeHeld(RuntimeError):
    """Recoverable business prerequisite; never a successful intake receipt.

    Relay contract: a hold relies on BOUNDED relay retry with backoff, then
    dead-letter (kernel DeliveryTerminal) and an alert. Config gaps (for
    example an unmapped catalogue line) heal by redelivery inside that budget.
    Holds the payload can never heal (an ambiguous party, or an empty subject
    label on a new party) are business decisions that surface via the
    dead-letter alert. A hold must never be retried forever or silently.
    """


class CustomerAmbiguous(Exception):
    """Customers `Conflict`: several accounts hold one party reference.

    A Customers adapter maps the released `Conflict` from
    `get_account_by_party_reference` to this. It is a real business decision
    for a person, so intake holds (recoverable) rather than refusing.
    """


class LedgerConflict(Exception):
    """Adapter translation of kernel IdempotencyConflict, never silent replay."""


@dataclass(frozen=True)
class Subject:
    system: str
    opaque_id: str
    # Released Sales allows `SalesSubjectRef.version` to be None. Absence is
    # accepted here; a blank (non-None) revision is still refused.
    revision: str | None


@dataclass(frozen=True)
class QuoteLine:
    line_id: str
    position: int
    catalogue_ref: str | None
    pricing_snapshot_ref: str | None


@dataclass(frozen=True)
class VerifiedQuote:
    tenant_id: str
    event_id: str
    quote_id: str
    subject: Subject
    digest: str
    lines: tuple[QuoteLine, ...]
    # Exact producer snapshot retained for audit/amount tracing. Sales owns
    # parsing, decimal validation, schema and canonical digest computation.
    snapshot: bytes
    # Sales `sales_subject_label`, carried so account creation never has to
    # invent or fetch a display name. No default: a verifier that forgets it
    # must fail to compile. Empty means unknown and blocks account CREATION
    # only; reuse of an existing ACCOUNT_HOLDER must not depend on it.
    subject_label: str


@dataclass(frozen=True)
class Delivery:
    tenant_id: str
    event_id: str
    event_type: str
    payload: Mapping[str, object]


@dataclass(frozen=True)
class IntakeActor:
    tenant_id: str
    actor_id: str


@dataclass(frozen=True)
class OfferMapping:
    tenant_id: str
    catalogue_ref: str
    pricing_snapshot_ref: str | None
    offer_version_id: str


@dataclass(frozen=True)
class CustomerResolution:
    tenant_id: str
    subject: Subject
    account_id: str
    disposition: Literal["created", "reused"]


@dataclass(frozen=True)
class LineDisposition:
    line_id: str
    position: int
    # "mapped": explicit catalogue mapping found. "not_catalogue": the line
    # carries no catalogue_ref (free text, discount); nothing to map and
    # nothing inferred. A catalogue line WITHOUT a mapping is never recorded:
    # it raises IntakeHeld so redelivery heals once configuration exists.
    # `not_catalogue` is not a billing or fulfilment decision: the line and
    # its amount stay in the Sales snapshot for the commercial-order owner;
    # Sub never bills, drops or infers it.
    disposition: Literal["mapped", "not_catalogue"]
    offer_version_id: str | None = None


@dataclass(frozen=True)
class IntakeReceipt:
    tenant_id: str
    quote_id: str
    source_event_id: str
    digest: str
    account_id: str
    customer_disposition: Literal["created", "reused"]
    lines: tuple[LineDisposition, ...]
    snapshot: bytes


@dataclass(frozen=True)
class IntakeOutcome:
    receipt: IntakeReceipt
    replayed: bool = False


class SalesVerifier(Protocol):
    def parse_and_verify(self, delivery: Delivery) -> VerifiedQuote:
        """Use released Sales helpers; reject stale digest/schema/envelope.

        Must preserve producer IDs, ordered lines and exact decimal strings
        in snapshot. Invalid content raises IntakeRefused. No writes.
        """
        ...


class IntakeAuthorization(Protocol):
    def require_intake(self, actor: IntakeActor) -> None:
        """Require the independently authenticated actor's intake permission."""
        ...


class ProductMappings(Protocol):
    def find_offer(self, tenant_id: str, line: QuoteLine) -> OfferMapping | None:
        """Read explicit catalogue/pricing mapping; never infer from a label."""
        ...


class Customers(Protocol):
    def resolve_or_create(
        self, actor: IntakeActor, subject: Subject, display_name: str
    ) -> CustomerResolution | None:
        """Use canonical Customers services and a tenant-scoped party lookup.

        Reuse an existing ACCOUNT_HOLDER link. Only create with an explicit
        verified subject and configured account-number policy; unresolved
        identity returns None. An empty display_name blocks CREATION only
        (returns None -> IntakeHeld); reuse of an existing ACCOUNT_HOLDER link
        is unaffected. Never merge by name or activate an account.

        Mapping of released lookup outcomes: a found ACCOUNT_HOLDER link is
        reused (caller checks account status); `NotFound` is the create/None
        path; Customers `Conflict` (more than one account) must be raised as
        CustomerAmbiguous, which intake turns into IntakeHeld.

        NOT guaranteed here: party-level serialization. Two concurrent first
        quotes for one new party can both miss the lookup and both create an
        account. That requires an owner-side atomic "ensure account holder
        for party" in Customers; see the named gate in
        tests/test_quote_intake_integration_gates.py.
        All mutations share the ledger transaction, without a commit.
        """
        ...


class IntakeLedger(Protocol):
    tenant_id: str
    # Bound to this unit of work's database session, not a second session.
    customers: Customers

    def atomic(self) -> AbstractContextManager[None]:
        """SAVEPOINT/transaction shared by Customers and both ledger scopes.

        Roll back every effect on an exception. Do not commit: the caller
        owns commit/rollback and acknowledgment after commit. Concurrent
        execute_once calls must serialize and preserve fingerprint checks.
        """
        ...

    def execute_once(
        self,
        *,
        scope: str,
        key: str,
        fingerprint: str,
        operation: Callable[[], IntakeOutcome],
    ) -> IntakeOutcome:
        """Tenant-scoped kernel execute_once adapter, never process_once.

        Store the operation result atomically. On matching replay return
        that receipt with replayed=True; changed content raises LedgerConflict.
        """
        ...


@dataclass(frozen=True)
class QuoteIntake:
    sales: SalesVerifier
    authorization: IntakeAuthorization
    mappings: ProductMappings

    def deliver(
        self, delivery: Delivery, actor: IntakeActor, ledger: IntakeLedger
    ) -> IntakeOutcome:
        if not actor.actor_id.strip() or not actor.tenant_id.strip():
            raise IntakeRefused("accepted_quote_actor_required")
        if delivery.tenant_id != actor.tenant_id or ledger.tenant_id != actor.tenant_id:
            raise IntakeRefused("accepted_quote_tenant_mismatch")
        self.authorization.require_intake(actor)
        if delivery.event_type != EVENT_TYPE:
            raise IntakeRefused("accepted_quote_event_type")
        quote = self.sales.parse_and_verify(delivery)
        self._validate(quote, delivery)

        def apply() -> IntakeOutcome:
            lines = tuple(self._map_line(quote.tenant_id, line) for line in quote.lines)
            try:
                customer = ledger.customers.resolve_or_create(
                    actor, quote.subject, quote.subject_label
                )
            except CustomerAmbiguous as exc:
                raise IntakeHeld("accepted_quote_subject_ambiguous") from exc
            if customer is None:
                raise IntakeHeld("accepted_quote_subject_unresolved")
            if (
                customer.tenant_id != quote.tenant_id
                or customer.subject != quote.subject
                or not customer.account_id.strip()
                or customer.disposition not in {"created", "reused"}
            ):
                raise IntakeRefused("accepted_quote_customer_mismatch")
            # Mapped means a selected offer only. There is deliberately no
            # orders/subscriptions/access port: readiness and verified
            # activation belong to later, independently authorized owners.
            return IntakeOutcome(
                IntakeReceipt(
                    tenant_id=quote.tenant_id,
                    quote_id=quote.quote_id,
                    source_event_id=quote.event_id,
                    digest=quote.digest,
                    account_id=customer.account_id,
                    customer_disposition=customer.disposition,
                    lines=lines,
                    snapshot=quote.snapshot,
                )
            )

        try:
            with ledger.atomic():
                return ledger.execute_once(
                    scope=INTAKE_SCOPE,
                    key=quote.event_id,
                    fingerprint=quote.digest,
                    operation=lambda: ledger.execute_once(
                        scope=IDENTITY_SCOPE,
                        key=quote.quote_id,
                        fingerprint=quote.digest,
                        operation=apply,
                    ),
                )
        except LedgerConflict as exc:
            raise IntakeRefused("accepted_quote_identity_conflict") from exc

    @staticmethod
    def _validate(quote: VerifiedQuote, delivery: Delivery) -> None:
        if quote.tenant_id != delivery.tenant_id:
            raise IntakeRefused("accepted_quote_tenant_mismatch")
        if not delivery.event_id or quote.event_id != delivery.event_id:
            raise IntakeRefused("accepted_quote_event_identity_mismatch")
        if not quote.quote_id.strip() or not quote.snapshot:
            raise IntakeRefused("accepted_quote_snapshot_required")
        if len(quote.digest) != 64 or any(c not in "0123456789abcdef" for c in quote.digest):
            raise IntakeRefused("accepted_quote_digest_invalid")
        if (
            quote.subject.system != "party"
            or not quote.subject.opaque_id.strip()
            # PENDING MICHAEL F4 RULING: a None version is accepted because
            # released Sales allows it (version: str | None). If Michael rules
            # that Sales must require a version for kind="party", refuse None
            # here and drop the None-version acceptance test.
            or (quote.subject.revision is not None and not quote.subject.revision.strip())
        ):
            raise IntakeRefused("accepted_quote_subject_invalid")
        if (
            not quote.lines
            or len({line.line_id for line in quote.lines}) != len(quote.lines)
            or tuple(line.position for line in quote.lines)
            != tuple(range(1, len(quote.lines) + 1))
            or any(not line.line_id.strip() for line in quote.lines)
        ):
            raise IntakeRefused("accepted_quote_lines_invalid")

    def _map_line(self, tenant_id: str, line: QuoteLine) -> LineDisposition:
        if not line.catalogue_ref:
            return LineDisposition(line.line_id, line.position, "not_catalogue")
        mapping = self.mappings.find_offer(tenant_id, line)
        if mapping is None:
            # Configuration gap, not a permanent input fault: no receipt is
            # stored, so redelivery after the mapping exists heals the quote.
            raise IntakeHeld("accepted_quote_offer_unmapped")
        if (
            mapping.tenant_id != tenant_id
            or mapping.catalogue_ref != line.catalogue_ref
            or mapping.pricing_snapshot_ref != line.pricing_snapshot_ref
            or not mapping.offer_version_id.strip()
        ):
            raise IntakeRefused("accepted_quote_offer_mapping_mismatch")
        return LineDisposition(line.line_id, line.position, "mapped", mapping.offer_version_id)
