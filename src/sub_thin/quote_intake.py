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
    """Recoverable business prerequisite; never a successful intake receipt."""


class LedgerConflict(Exception):
    """Adapter translation of kernel IdempotencyConflict, never silent replay."""


@dataclass(frozen=True)
class Subject:
    system: str
    opaque_id: str
    revision: str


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
    disposition: Literal["mapped", "refused:no_catalogue_mapping"]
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
        self, actor: IntakeActor, subject: Subject
    ) -> CustomerResolution | None:
        """Use canonical Customers services and a tenant-scoped party lookup.

        Reuse an existing ACCOUNT_HOLDER link. Only create with an explicit
        verified subject and configured account-number policy; unresolved
        identity returns None. Never merge by name or activate an account.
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
            customer = ledger.customers.resolve_or_create(actor, quote.subject)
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
        if quote.subject.system != "party" or not all(
            value.strip() for value in (quote.subject.opaque_id, quote.subject.revision)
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
        mapping = self.mappings.find_offer(tenant_id, line) if line.catalogue_ref else None
        if mapping is None:
            return LineDisposition(line.line_id, line.position, "refused:no_catalogue_mapping")
        if (
            mapping.tenant_id != tenant_id
            or mapping.catalogue_ref != line.catalogue_ref
            or mapping.pricing_snapshot_ref != line.pricing_snapshot_ref
            or not mapping.offer_version_id.strip()
        ):
            raise IntakeRefused("accepted_quote_offer_mapping_mismatch")
        return LineDisposition(line.line_id, line.position, "mapped", mapping.offer_version_id)
