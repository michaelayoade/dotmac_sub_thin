"""Synthetic S2/S5 support projection tests; no database, network or writers."""

from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID

import pytest

from sub_thin.support_history import (
    AttachmentRecord, Audience, CommentRecord, HistoryArea, HistoryGrant,
    HistoryRequest, Provenance, SourceAvailability, SupportHistoryDenied,
    SupportHistoryInvalid, SupportSnapshot, SupportSourceUnavailable,
    TicketRecord, read_support_history,
)

TENANT, ACTOR, SUBSCRIBER = (UUID(int=i) for i in (1, 2, 3))
TICKET, PUBLIC_NOTE, INTERNAL_NOTE = (UUID(int=i) for i in (4, 5, 6))
WHEN = datetime(2026, 12, 15, tzinfo=timezone.utc)
REQUEST = HistoryRequest(TENANT, ACTOR, SUBSCRIBER)
ORIGIN = (Provenance("dotmac-ticketing", "ticket-4"),)
TICKET_ROW = TicketRecord(
    TENANT, SUBSCRIBER, TICKET, "TKT-4", "Connection", "Intermittent", "open",
    WHEN, ORIGIN, requested_by_id=UUID(int=20), assigned_to_id=UUID(int=21),
    assigned_team_id=UUID(int=22),
)
PUBLIC = CommentRecord(TENANT, SUBSCRIBER, TICKET, PUBLIC_NOTE, "Public update",
                       False, WHEN, (Provenance("dotmac-ticketing", "note-5"),), ACTOR)
INTERNAL = replace(PUBLIC, comment_id=INTERNAL_NOTE, body="Private diagnostics",
                   is_internal=True, provenance=(Provenance("dotmac-ticketing", "note-6"),))
PUBLIC_FILE = AttachmentRecord(
    TENANT, SUBSCRIBER, TICKET, UUID(int=7), UUID(int=8), "public.txt", False,
    WHEN, (Provenance("dotmac-files", "file-8"),), PUBLIC_NOTE,
)
# Even if an attachment itself says public, its internal parent wins.
INTERNAL_FILE = replace(PUBLIC_FILE, attachment_id=UUID(int=9), file_ref=UUID(int=10),
                        name="private.txt", comment_id=INTERNAL_NOTE)
AVAILABLE = tuple(SourceAvailability(area, owner, True) for area, owner in (
    (HistoryArea.TICKETS, "dotmac-ticketing"),
    (HistoryArea.COMMENTS, "dotmac-ticketing"),
    (HistoryArea.ATTACHMENTS, "dotmac-files"),
))
SNAPSHOT = SupportSnapshot((TICKET_ROW,), (PUBLIC, INTERNAL),
                           (PUBLIC_FILE, INTERNAL_FILE), AVAILABLE)


class Authorizer:
    def __init__(self, grant):
        self.grant = grant
        self.requests = []

    def authorize(self, request):
        self.requests.append(request)
        return self.grant


class Reader:
    def __init__(self, snapshot=SNAPSHOT, unavailable=False):
        self.snapshot = snapshot
        self.unavailable = unavailable
        self.requests = []

    def read_snapshot(self, request):
        self.requests.append(request)
        if self.unavailable:
            raise SupportSourceUnavailable("private adapter diagnostics")
        return self.snapshot


def grant(audience=Audience.CUSTOMER, **kwargs):
    return HistoryGrant(TENANT, ACTOR, SUBSCRIBER, audience, **kwargs)


def project(snapshot=SNAPSHOT, authorized=None):
    return read_support_history(REQUEST, authorizer=Authorizer(authorized or grant()),
                                reader=Reader(snapshot))


def test_customer_and_staff_have_separate_note_attachment_and_assignment_views():
    customer = project(authorized=grant(attachments=True))
    ticket = customer.tickets[0]
    assert ticket.status == TICKET_ROW.status
    assert ticket.assigned_to_id is None and ticket.assigned_team_id is None
    assert [c.comment_id for c in ticket.comments] == [PUBLIC_NOTE]
    assert ticket.comments[0].author_id is None
    assert [a.file_ref for a in ticket.attachments] == [PUBLIC_FILE.file_ref]
    assert INTERNAL.body not in repr(customer)
    assert INTERNAL_FILE.name not in repr(customer)
    assert str(INTERNAL_FILE.file_ref) not in repr(customer)

    staff = project(authorized=grant(Audience.STAFF, internal_notes=True, attachments=True))
    ticket = staff.tickets[0]
    assert ticket.assigned_to_id == TICKET_ROW.assigned_to_id
    assert ticket.assigned_team_id == TICKET_ROW.assigned_team_id
    assert {c.comment_id for c in ticket.comments} == {PUBLIC_NOTE, INTERNAL_NOTE}
    assert {a.file_ref for a in ticket.attachments} == {PUBLIC_FILE.file_ref, INTERNAL_FILE.file_ref}
    assert ticket.comments[0].author_id == ACTOR


def test_staff_without_internal_permission_cannot_infer_internal_attachment():
    result = project(authorized=grant(Audience.STAFF, attachments=True))
    assert [c.comment_id for c in result.tickets[0].comments] == [PUBLIC_NOTE]
    assert [a.file_ref for a in result.tickets[0].attachments] == [PUBLIC_FILE.file_ref]
    assert INTERNAL_FILE.name not in repr(result)


def test_attachment_permission_is_independent_of_internal_note_permission():
    result = project(authorized=grant(Audience.STAFF, internal_notes=True))
    assert len(result.tickets[0].comments) == 2
    assert result.tickets[0].attachments == ()


@pytest.mark.parametrize("authorization", [None, replace(grant(), actor_id=UUID(int=99)),
    replace(grant(), tenant_id=UUID(int=99)), replace(grant(), subscriber_id=UUID(int=99)),
    grant(internal_notes=True), replace(grant(), attachments="false"),
    replace(grant(), audience="staff")])
def test_no_read_before_exact_tenant_actor_subscriber_authorization(authorization):
    reader = Reader()
    with pytest.raises(SupportHistoryDenied):
        read_support_history(REQUEST, authorizer=Authorizer(authorization), reader=reader)
    assert reader.requests == []


@pytest.mark.parametrize("kind", ["tickets", "comments", "attachments"])
@pytest.mark.parametrize("field", ["tenant_id", "subscriber_id"])
def test_every_record_refuses_wrong_tenant_or_subscriber_even_when_hidden(kind, field):
    records = getattr(SNAPSHOT, kind)
    bad = replace(records[-1], **{field: UUID(int=99)})
    snapshot = replace(SNAPSHOT, **{kind: (*records[:-1], bad)})
    with pytest.raises(SupportHistoryInvalid, match="scope mismatch"):
        project(snapshot)


@pytest.mark.parametrize("snapshot", [
    replace(SNAPSHOT, comments=(replace(PUBLIC, ticket_id=UUID(int=99)),)),
    replace(SNAPSHOT, attachments=(replace(PUBLIC_FILE, comment_id=UUID(int=99)),)),
    replace(SNAPSHOT, attachments=(replace(PUBLIC_FILE, ticket_id=UUID(int=99)),)),
    replace(SNAPSHOT, attachments=(replace(PUBLIC_FILE, file_ref="https://private.example/file"),)),
    replace(SNAPSHOT, comments=(replace(PUBLIC, is_internal=None),)),
])
def test_parent_scope_and_explicit_visibility_are_required(snapshot):
    with pytest.raises(SupportHistoryInvalid):
        project(snapshot)


def test_dedup_uses_canonical_owner_id_and_preserves_all_provenance():
    imported = replace(TICKET_ROW, provenance=(Provenance("legacy-sub", "old-104"),))
    repeated_note = replace(PUBLIC, provenance=(Provenance("legacy-sub", "old-comment"),))
    snapshot = replace(SNAPSHOT, tickets=(TICKET_ROW, imported, TICKET_ROW),
                       comments=(PUBLIC, repeated_note, INTERNAL),
                       attachments=(PUBLIC_FILE, PUBLIC_FILE, INTERNAL_FILE))
    result = project(snapshot, grant(attachments=True))
    assert len(result.tickets) == 1
    ticket = result.tickets[0]
    assert set(ticket.provenance) == {*TICKET_ROW.provenance, *imported.provenance}
    assert set(ticket.comments[0].provenance) == {*PUBLIC.provenance, *repeated_note.provenance}
    assert len(ticket.comments) == len(ticket.attachments) == 1
    assert snapshot.tickets == (TICKET_ROW, imported, TICKET_ROW)  # no mutation


@pytest.mark.parametrize("kind,record", [
    ("tickets", replace(TICKET_ROW, title="Conflicting")),
    ("comments", replace(INTERNAL, is_internal=False)),
    ("attachments", replace(INTERNAL_FILE, file_ref=UUID(int=99))),
])
def test_conflicting_duplicate_cannot_launder_visibility_or_overwrite_content(kind, record):
    snapshot = replace(SNAPSHOT, **{kind: (*getattr(SNAPSHOT, kind), record)})
    with pytest.raises(SupportHistoryInvalid, match="conflicting duplicate"):
        project(snapshot)


def test_equal_text_numbers_and_names_do_not_merge_distinct_owner_records():
    other = replace(TICKET_ROW, ticket_id=UUID(int=99))
    result = project(replace(SNAPSHOT, tickets=(other, TICKET_ROW)))
    assert [t.ticket_id for t in result.tickets] == [TICKET, other.ticket_id]


def test_unbound_retired_history_is_explicit_and_not_assumed_empty_or_available():
    result = project()
    availability = {a.area: a for a in result.availability}
    for area in (HistoryArea.ASSIGNMENT_HISTORY, HistoryArea.ENGAGEMENT, HistoryArea.CONSENT, HistoryArea.SUPPRESSION,
                 HistoryArea.FOLLOW_UPS, HistoryArea.COMPLAINTS_REPORTS):
        assert availability[area] == SourceAvailability(area, "unbound", False, "source_not_bound")
    assert availability[HistoryArea.TICKETS].available


def test_known_source_unavailability_has_no_private_diagnostics_or_fake_empty_success():
    result = read_support_history(REQUEST, authorizer=Authorizer(grant()),
                                  reader=Reader(unavailable=True))
    assert result.tickets == ()
    assert all(not a.available and a.reason_code == "source_unavailable" for a in result.availability)
    assert "private adapter diagnostics" not in repr(result)


def test_explicit_not_retained_and_available_empty_are_distinct():
    snapshot = SupportSnapshot(availability=(
        SourceAvailability(HistoryArea.TICKETS, "dotmac-ticketing", True),
        SourceAvailability(HistoryArea.ENGAGEMENT, "legacy-sub", False, "not_retained"),
    ))
    result = project(snapshot)
    assert result.tickets == ()
    assert result.availability[0].available
    assert next(a for a in result.availability if a.area == HistoryArea.ENGAGEMENT).reason_code == "not_retained"


def test_available_records_require_explicit_source_completeness_and_provenance():
    for snapshot in (replace(SNAPSHOT, availability=()),
                     replace(SNAPSHOT, tickets=(replace(TICKET_ROW, provenance=()),)),
                     replace(SNAPSHOT, tickets=(replace(TICKET_ROW, created_at=WHEN.replace(tzinfo=None)),))):
        with pytest.raises(SupportHistoryInvalid):
            project(snapshot)


def test_attachment_cannot_cross_an_existing_comment_parent():
    other_ticket = replace(TICKET_ROW, ticket_id=UUID(int=100))
    other_comment = replace(PUBLIC, ticket_id=other_ticket.ticket_id, comment_id=UUID(int=101))
    mismatched_attachment = replace(PUBLIC_FILE, comment_id=other_comment.comment_id)
    snapshot = replace(SNAPSHOT, tickets=(TICKET_ROW, other_ticket),
                       comments=(PUBLIC, other_comment), attachments=(mismatched_attachment,))
    with pytest.raises(SupportHistoryInvalid, match="comment parent"):
        project(snapshot)


def test_unexpected_source_failure_is_not_downgraded_to_empty_history():
    class BrokenReader:
        def read_snapshot(self, request):
            raise RuntimeError("unexpected source failure")

    with pytest.raises(RuntimeError, match="unexpected source failure"):
        read_support_history(REQUEST, authorizer=Authorizer(grant()), reader=BrokenReader())


def test_customer_internal_attachment_flag_wins_even_on_public_parent():
    snapshot = replace(SNAPSHOT, attachments=(replace(PUBLIC_FILE, is_internal=True),))
    result = project(snapshot, grant(attachments=True))
    assert result.tickets[0].attachments == ()


def test_unimplemented_history_cannot_claim_available_without_a_projection():
    snapshot = replace(SNAPSHOT, availability=(*AVAILABLE,
        SourceAvailability(HistoryArea.ENGAGEMENT, "unknown", True)))
    with pytest.raises(SupportHistoryInvalid, match="availability"):
        project(snapshot)
