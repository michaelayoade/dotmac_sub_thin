"""Synthetic S3 content checks; no DB, provider, device or allocation calls.

These cases falsify count-only reconciliation, broken scope/relationship
checks, and treating missing retirement observations as proof of absence.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from sub_thin.cutover.network import (
    Address,
    Assignment,
    Nas,
    NetworkExtract,
    Pool,
    RetirementEvidence,
    ServiceLink,
    Site,
    Space,
    WriterObservation,
    reconcile_network,
)

TENANT = "synthetic-tenant"
NOW = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
AGE = timedelta(hours=1)
STAMP = "2026-12-15T11:30:00+00:00"
SOURCE = NetworkExtract(
    tenant_id=TENANT,
    evidence_ref="synthetic-extract-receipt",
    captured_at=NOW - timedelta(minutes=5),
    complete=True,
    spaces=(
        Space("space-v4", TENANT, "ipv4", "192.0.2.0/24", "vrf-blue"),
        Space("space-v6", TENANT, "ipv6", "2001:db8::/32", "vrf-blue"),
    ),
    pools=(
        Pool("pool-v4", TENANT, "space-v4", "192.0.2.0/25", 32, "subscriber"),
        Pool("pool-v6", TENANT, "space-v6", "2001:db8:1::/48", 128, "wan"),
    ),
    addresses=(
        Address("address-v4", TENANT, "pool-v4", "192.0.2.10", "assigned"),
        Address("address-v6", TENANT, "pool-v6", "2001:db8:1::10", "reserved",
                "wan", "synthetic-reservation", "2026-12-16T00:00:00+00:00"),
    ),
    assignments=(
        Assignment("assignment-1", TENANT, "address-v4", "service-1", "primary",
                   "synthetic-import-1", "active", STAMP),
        Assignment("assignment-history", TENANT, "address-v4", "service-old", "primary",
                   "synthetic-import-old", "released", STAMP, released_at=STAMP,
                   release_reason="synthetic historical release"),
    ),
    relationships_supported=True,
    sites=(Site("site-1", TENANT, "synthetic-site"),),
    nas=(Nas("nas-1", TENANT, "site-1", "node-1", "access-server-1",
             "pppoe", "synthetic-nas-source"),),
    service_links=(ServiceLink("link-1", TENANT, "assignment-1", "pool-v4", "nas-1",
                               "site-1", "service-1", "subscriber-1"),),
)
RETIREMENT = RetirementEvidence(
    "synthetic-writer-census", True, ("legacy-ipam-api", "legacy-ipam-job"),
    (
        WriterObservation("legacy-ipam-api", "synthetic-api-receipt", NOW, (), True),
        WriterObservation("legacy-ipam-job", "synthetic-job-receipt", NOW, (), True),
    ),
)


def compare(target=SOURCE, *, source=SOURCE, retirement=RETIREMENT):
    return reconcile_network(source, target, tenant_id=TENANT, as_of=NOW,
                             maximum_age=AGE, retirement=retirement)


def changed(kind, position=0, **changes):
    rows = list(getattr(SOURCE, kind))
    rows[position] = replace(rows[position], **changes)
    return replace(SOURCE, **{kind: tuple(rows)})


def codes(report):
    return {finding.code for finding in report.findings}


def test_equal_actual_facts_and_relationships_match_without_mutating_inputs():
    before = repr(SOURCE)
    report = compare()
    assert report.content_matches
    assert report.retirement_evidence_complete
    assert report.relationships_checked
    assert report.findings == ()
    assert dict(report.source_counts)["addresses"] == 2
    assert repr(SOURCE) == before
    assert any("service continuity" in item for item in report.limitations)
    assert "192.0.2.10" not in str(report.to_dict())
    assert "subscriber-1" not in str(report.to_dict())


@pytest.mark.parametrize("kind,position,changes,field", [
    ("addresses", 0, {"address": "192.0.2.11"}, "address"),
    ("addresses", 1, {"reservation_ref": "different-reservation"}, "reservation_ref"),
    ("pools", 0, {"purpose": "management"}, "purpose"),
    ("pools", 0, {"prefix": "192.0.2.0/26"}, "prefix"),
    ("spaces", 0, {"routing_domain_ref": "vrf-red"}, "routing_domain_ref"),
    ("assignments", 0, {"subject_ref": "different-service"}, "subject_ref"),
    ("assignments", 0, {"source_ref": "different-source"}, "source_ref"),
    ("assignments", 1, {"release_reason": "different-history"}, "release_reason"),
    ("service_links", 0, {"subscriber_ref": "different-subscriber"}, "subscriber_ref"),
    ("nas", 0, {"access_server_ref": "different-server"}, "access_server_ref"),
])
def test_equal_row_counts_do_not_hide_changed_content(kind, position, changes, field):
    report = compare(changed(kind, position, **changes))
    assert report.source_counts == report.target_counts
    assert not report.content_matches
    assert any(finding.code == "content_mismatch" and finding.field == field
               for finding in report.findings)


def test_order_and_equivalent_ipv6_spelling_do_not_create_false_drift():
    target = changed("addresses", 1, address="2001:0db8:0001:0000:0000:0000:0000:0010")
    target = replace(target, addresses=tuple(reversed(target.addresses)),
                     assignments=tuple(reversed(target.assignments)))
    assert compare(target).content_matches


@pytest.mark.parametrize("kind,changes,code", [
    ("spaces", {"family": "ipv6"}, "family_mismatch"),
    ("spaces", {"prefix": "192.0.2.1/24"}, "invalid_prefix"),
    ("pools", {"space_ref": "missing"}, "missing_space"),
    ("pools", {"prefix": "198.51.100.0/24"}, "outside_space"),
    ("pools", {"allocation_prefix_length": 24}, "invalid_allocation_prefix_length"),
    ("addresses", {"address": "2001:db8::1"}, "family_mismatch"),
    ("addresses", {"address": "192.0.2.200"}, "outside_pool"),
    ("addresses", {"address": "invalid"}, "invalid_address"),
    ("addresses", {"pool_ref": "missing"}, "missing_pool"),
    ("assignments", {"address_ref": "missing"}, "missing_address"),
    ("assignments", {"subject_ref": ""}, "missing_ownership_or_provenance"),
    ("assignments", {"released_at": STAMP}, "active_with_release_timestamp"),
    ("nas", {"site_ref": "missing"}, "missing_site"),
    ("service_links", {"pool_ref": "pool-v6"}, "pool_mismatch"),
    ("service_links", {"nas_ref": "missing"}, "nas_site_mismatch"),
    ("service_links", {"subject_ref": "different"}, "subject_mismatch"),
    ("service_links", {"subscriber_ref": ""}, "missing_subscriber"),
])
def test_matching_invalid_snapshots_are_not_a_pass(kind, changes, code):
    invalid = changed(kind, **changes)
    report = compare(invalid, source=invalid)
    assert not report.content_matches
    assert code in codes(report)


def test_duplicate_identity_and_duplicate_active_assignment_are_visible():
    duplicate = replace(SOURCE, addresses=SOURCE.addresses + (SOURCE.addresses[0],))
    assert "duplicate_identity" in codes(compare(duplicate))
    extra = replace(SOURCE.assignments[0], ref="second-active-assignment")
    target = replace(SOURCE, assignments=SOURCE.assignments + (extra,))
    assert "duplicate_active_assignment" in codes(compare(target))


def test_actual_duplicate_across_spaces_in_same_vrf_is_blocked_but_other_vrf_is_allowed():
    space = replace(SOURCE.spaces[0], ref="space-other")
    pool = replace(SOURCE.pools[0], ref="pool-other", space_ref=space.ref)
    address = Address("address-other", TENANT, pool.ref, "192.0.2.10", "available")
    expanded = replace(SOURCE, spaces=SOURCE.spaces + (space,), pools=SOURCE.pools + (pool,),
                       addresses=SOURCE.addresses + (address,))
    assert "duplicate_address_in_routing_domain" in codes(compare(expanded, source=expanded))
    separate = replace(expanded, spaces=SOURCE.spaces + (replace(space, routing_domain_ref="vrf-red"),))
    assert compare(separate, source=separate).content_matches


def test_pool_overlap_and_cross_tenant_parent_are_not_resolved_by_matching_labels():
    pool = replace(SOURCE.pools[0], ref="overlapping-pool")
    target = replace(SOURCE, pools=SOURCE.pools + (pool,))
    assert "overlapping_pool" in codes(compare(target))
    foreign = changed("pools", tenant_id="other-tenant")
    assert {"tenant_mismatch", "missing_pool"} <= codes(compare(foreign))


def test_missing_assignment_and_missing_access_link_are_detected():
    assert "assigned_without_one_active_assignment" in codes(compare(replace(SOURCE, assignments=())))
    assert "missing_access_relationship" in codes(compare(replace(SOURCE, service_links=())))


def test_w1_does_not_claim_w2_relationship_evidence():
    ipam_only = replace(SOURCE, relationships_supported=False, sites=(), nas=(), service_links=())
    report = compare(ipam_only, source=ipam_only)
    assert report.content_matches
    assert not report.relationships_checked
    assert any("W2" in item for item in report.limitations)
    assert "support_mismatch" in codes(compare(ipam_only))


@pytest.mark.parametrize("changes", [
    {"complete": False}, {"evidence_ref": ""}, {"tenant_id": "foreign"},
    {"captured_at": NOW - timedelta(hours=2)},
    {"captured_at": NOW + timedelta(seconds=1)},
    {"captured_at": NOW.replace(tzinfo=None)},
])
def test_equal_incomplete_foreign_or_stale_extracts_cannot_pass(changes):
    invalid = replace(SOURCE, **changes)
    assert not compare(invalid, source=invalid).content_matches


def test_retirement_is_a_separate_evidence_result_and_missing_is_not_absence():
    report = compare(retirement=None)
    assert report.content_matches
    assert not report.retirement_evidence_complete
    assert "writer_evidence_missing" in codes(report)
    observed = replace(RETIREMENT.observations[0], active_write_paths=("synthetic-old-worker",))
    present = replace(RETIREMENT, observations=(observed, RETIREMENT.observations[1]))
    assert "displaced_writer_still_present" in codes(compare(retirement=present))


@pytest.mark.parametrize("evidence,code", [
    (replace(RETIREMENT, observations=()), "writer_observation_missing_or_duplicate"),
    (replace(RETIREMENT, inventory_complete=False), "writer_inventory_incomplete"),
    (replace(RETIREMENT, expected_writers=()), "invalid_writer_inventory"),
    (replace(RETIREMENT, observations=RETIREMENT.observations + (RETIREMENT.observations[0],)),
     "writer_observation_missing_or_duplicate"),
    (replace(RETIREMENT, observations=(replace(RETIREMENT.observations[0], drained=False),
                                      RETIREMENT.observations[1])), "writer_not_drained"),
    (replace(RETIREMENT, observations=(replace(RETIREMENT.observations[0], checked_at=NOW - timedelta(days=1)),
                                      RETIREMENT.observations[1])), "writer_observation_invalid"),
])
def test_writer_inventory_requires_each_fresh_drained_observation(evidence, code):
    report = compare(retirement=evidence)
    assert report.content_matches
    assert not report.retirement_evidence_complete
    assert code in codes(report)


def test_wrong_reconciliation_scope_and_invalid_freshness_policy_are_refused():
    with pytest.raises(ValueError, match="tenant"):
        reconcile_network(SOURCE, SOURCE, tenant_id="", as_of=NOW, maximum_age=AGE)
    with pytest.raises(ValueError, match="maximum_age"):
        reconcile_network(SOURCE, SOURCE, tenant_id=TENANT, as_of=NOW, maximum_age=timedelta(0))
