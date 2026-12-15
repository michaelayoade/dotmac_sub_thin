"""Read-only S2/S5 support history projection; no ticket ownership or storage.

Adapters retain Starter Ticketing's TenantTicket fields and comment.is_internal
semantics. Subscriber scope comes from Sub's tenant ticket-subject link, never
from requested_by_id, assignee, a name match, or a client-supplied subscriber.
Ticketing is not composed by this file: the authenticated route must bind the
identity/permission owner and a tenant-session source adapter before serving it.
Current assignments are preserved for staff; assignment-change history and
S5 capabilities remain explicitly unavailable until their owners are bound.
Attachments are opaque file references, not download capabilities; the files
owner must authorize each subsequent retrieval. Retired CRM is not queried.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Protocol, TypeVar
from uuid import UUID


class Audience(str, Enum):
    CUSTOMER = "customer"
    STAFF = "staff"


class HistoryArea(str, Enum):
    TICKETS = "tickets"
    COMMENTS = "comments"
    ATTACHMENTS = "attachments"
    ASSIGNMENT_HISTORY = "assignment_history"
    ENGAGEMENT = "engagement_history"
    FOLLOW_UPS = "follow_ups"
    CONSENT = "consent"
    SUPPRESSION = "suppression"
    COMPLAINTS_REPORTS = "complaints_reports"


class SupportHistoryDenied(PermissionError):
    """No matching authorization; no source query is permitted."""


class SupportHistoryInvalid(ValueError):
    """Source scope, parent, provenance or duplicate content is inconsistent."""


class SupportSourceUnavailable(RuntimeError):
    """An adapter explicitly reports that its source is unavailable."""


@dataclass(frozen=True, slots=True)
class HistoryRequest:
    tenant_id: UUID
    actor_id: UUID
    subscriber_id: UUID


@dataclass(frozen=True, slots=True)
class HistoryGrant:
    """Issued by the existing identity/permission owner, never request JSON.

    Customer grants require that owner's subscriber membership check. Staff
    grants require its support-history permission, plus separate internal-note
    and attachment permissions where enabled. The projector grants nothing.
    """

    tenant_id: UUID
    actor_id: UUID
    subscriber_id: UUID
    audience: Audience
    internal_notes: bool = False
    attachments: bool = False


class HistoryAuthorizer(Protocol):
    def authorize(self, request: HistoryRequest) -> HistoryGrant | None: ...


@dataclass(frozen=True, slots=True, order=True)
class Provenance:
    owner: str
    source_id: str


@dataclass(frozen=True, slots=True)
class TicketRecord:
    tenant_id: UUID
    subscriber_id: UUID  # from the product-owned subject link
    ticket_id: UUID
    number: str
    title: str
    description: str | None
    status: str  # preserve Ticketing vocabulary; do not derive a lifecycle
    created_at: datetime
    provenance: tuple[Provenance, ...]
    requested_by_id: UUID | None = None
    assigned_to_id: UUID | None = None
    assigned_team_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class CommentRecord:
    tenant_id: UUID
    subscriber_id: UUID
    ticket_id: UUID
    comment_id: UUID
    body: str
    is_internal: bool
    created_at: datetime
    provenance: tuple[Provenance, ...]
    author_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AttachmentRecord:
    tenant_id: UUID
    subscriber_id: UUID
    ticket_id: UUID
    attachment_id: UUID
    file_ref: UUID
    name: str
    is_internal: bool  # the attachment owner's explicit visibility
    created_at: datetime
    provenance: tuple[Provenance, ...]
    comment_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class SourceAvailability:
    area: HistoryArea
    owner: str
    available: bool
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class SupportSnapshot:
    tickets: tuple[TicketRecord, ...] = ()
    comments: tuple[CommentRecord, ...] = ()
    attachments: tuple[AttachmentRecord, ...] = ()
    availability: tuple[SourceAvailability, ...] = ()


class HistoryReader(Protocol):
    def read_snapshot(self, request: HistoryRequest) -> SupportSnapshot:
        """Read in one owner-controlled tenant session, without mutations."""
        ...


@dataclass(frozen=True, slots=True)
class VisibleComment:
    comment_id: UUID
    body: str
    created_at: datetime
    is_internal: bool
    author_id: UUID | None  # exposed only to authorized staff
    provenance: tuple[Provenance, ...]


@dataclass(frozen=True, slots=True)
class VisibleAttachment:
    attachment_id: UUID
    comment_id: UUID | None
    file_ref: UUID
    name: str
    created_at: datetime
    provenance: tuple[Provenance, ...]


@dataclass(frozen=True, slots=True)
class TicketHistory:
    ticket_id: UUID
    number: str
    title: str
    description: str | None
    status: str
    created_at: datetime
    assigned_to_id: UUID | None
    assigned_team_id: UUID | None
    comments: tuple[VisibleComment, ...]
    attachments: tuple[VisibleAttachment, ...]
    provenance: tuple[Provenance, ...]


@dataclass(frozen=True, slots=True)
class SupportHistory:
    tenant_id: UUID
    subscriber_id: UUID
    audience: Audience
    tickets: tuple[TicketHistory, ...]
    availability: tuple[SourceAvailability, ...]


_Record = TypeVar("_Record", TicketRecord, CommentRecord, AttachmentRecord)


def _deduplicate(
    records: tuple[_Record, ...], key: str, request: HistoryRequest,
) -> dict[UUID, _Record]:
    result: dict[UUID, _Record] = {}
    for record in records:
        if (record.tenant_id, record.subscriber_id) != (request.tenant_id, request.subscriber_id):
            raise SupportHistoryInvalid("source scope mismatch")
        if record.created_at.tzinfo is None or record.created_at.utcoffset() is None:
            raise SupportHistoryInvalid("source timestamps require a timezone")
        if not record.provenance or any(
            not p.owner.strip() or not p.source_id.strip() for p in record.provenance
        ):
            raise SupportHistoryInvalid("source provenance is required")
        identity = getattr(record, key)
        if not isinstance(identity, UUID) or not isinstance(record.ticket_id, UUID):
            raise SupportHistoryInvalid("owner record ids must be UUIDs")
        prior = result.get(identity)
        if (prior is not None
            and replace(prior, provenance=()) != replace(record, provenance=())
        ):
            raise SupportHistoryInvalid("conflicting duplicate source record")
        provenance = tuple(sorted(set(record.provenance + (prior.provenance if prior else ()))))
        result[identity] = replace(record, provenance=provenance)
    return result


def read_support_history(
    request: HistoryRequest, *, authorizer: HistoryAuthorizer, reader: HistoryReader,
) -> SupportHistory:
    """Authorize first, validate the full snapshot, then project an allowlist.

    Duplicate canonical owner ids merge provenance only when all other fields
    agree. Equal text, filenames or human ticket numbers never merge identities.
    A mismatch refuses the entire result, including a hidden internal record.
    """
    if any(
        not isinstance(value, UUID)
        for value in (request.tenant_id, request.actor_id, request.subscriber_id)
    ):
        raise SupportHistoryDenied("invalid support history scope")
    grant = authorizer.authorize(request)
    if grant is None or (
        grant.tenant_id, grant.actor_id, grant.subscriber_id
    ) != (request.tenant_id, request.actor_id, request.subscriber_id):
        raise SupportHistoryDenied("support history is not authorized")
    if (
        type(grant.internal_notes) is not bool
        or type(grant.attachments) is not bool
        or not isinstance(grant.audience, Audience)
        or (grant.audience is Audience.CUSTOMER and grant.internal_notes)
    ):
        raise SupportHistoryDenied("invalid support history grant")

    try:
        snapshot = reader.read_snapshot(request)
    except SupportSourceUnavailable:
        snapshot = SupportSnapshot(availability=tuple(
            SourceAvailability(area, "unbound", False, "source_unavailable")
            for area in HistoryArea
        ))
    tickets = _deduplicate(snapshot.tickets, "ticket_id", request)
    comments = _deduplicate(snapshot.comments, "comment_id", request)
    attachments = _deduplicate(snapshot.attachments, "attachment_id", request)
    for comment in comments.values():
        if comment.ticket_id not in tickets or type(comment.is_internal) is not bool:
            raise SupportHistoryInvalid("comment parent or visibility is invalid")
    for attachment in attachments.values():
        if (
            attachment.ticket_id not in tickets
            or type(attachment.is_internal) is not bool
            or not isinstance(attachment.file_ref, UUID)
        ):
            raise SupportHistoryInvalid("attachment parent or visibility is invalid")
        if attachment.comment_id is not None:
            comment = comments.get(attachment.comment_id)
            if comment is None or comment.ticket_id != attachment.ticket_id:
                raise SupportHistoryInvalid("attachment comment parent is invalid")

    availability: dict[HistoryArea, SourceAvailability] = {}
    for item in snapshot.availability:
        if (
            not isinstance(item.area, HistoryArea) or item.area in availability
            or not item.owner.strip() or type(item.available) is not bool
            or (not item.available and item.reason_code not in {
                "source_not_bound", "source_unavailable", "not_retained", "not_imported"
            })
            or (item.available and item.reason_code is not None)
            or (item.available and item.area not in {
                HistoryArea.TICKETS, HistoryArea.COMMENTS, HistoryArea.ATTACHMENTS
            })
        ):
            raise SupportHistoryInvalid("source availability is invalid")
        availability[item.area] = item
    for area, records in ((HistoryArea.TICKETS, tickets), (HistoryArea.COMMENTS, comments),
                          (HistoryArea.ATTACHMENTS, attachments)):
        if records and (area not in availability or not availability[area].available):
            raise SupportHistoryInvalid("source data contradicts its availability")
    for area in HistoryArea:
        availability.setdefault(area, SourceAvailability(area, "unbound", False, "source_not_bound"))

    staff = grant.audience is Audience.STAFF
    visible_comments = {
        key: comment for key, comment in comments.items()
        if not comment.is_internal or (staff and grant.internal_notes)
    }
    visible_attachments = [
        attachment for attachment in attachments.values()
        if grant.attachments
        and (not attachment.is_internal or (staff and grant.internal_notes))
        and (attachment.comment_id is None or attachment.comment_id in visible_comments)
    ]
    histories = []
    for ticket in sorted(tickets.values(), key=lambda r: (r.created_at, str(r.ticket_id))):
        histories.append(TicketHistory(
            ticket.ticket_id, ticket.number, ticket.title, ticket.description,
            ticket.status, ticket.created_at,
            ticket.assigned_to_id if staff else None,
            ticket.assigned_team_id if staff else None,
            tuple(VisibleComment(c.comment_id, c.body, c.created_at, c.is_internal,
                                 c.author_id if staff else None, c.provenance)
                  for c in sorted(visible_comments.values(), key=lambda r: (r.created_at, str(r.comment_id)))
                  if c.ticket_id == ticket.ticket_id),
            tuple(VisibleAttachment(a.attachment_id, a.comment_id, a.file_ref, a.name,
                                    a.created_at, a.provenance)
                  for a in sorted(visible_attachments, key=lambda r: (r.created_at, str(r.attachment_id)))
                  if a.ticket_id == ticket.ticket_id),
            ticket.provenance,
        ))
    return SupportHistory(request.tenant_id, request.subscriber_id, grant.audience,
                          tuple(histories), tuple(availability[area] for area in HistoryArea))
