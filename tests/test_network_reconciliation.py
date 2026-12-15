"""Synthetic S3 content checks; no DB, provider, device or allocation calls.

These cases falsify count-only reconciliation, broken scope/relationship
checks, and treating missing retirement observations as proof of absence.
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from sub_thin.cutover.network import (
    Assignment,
    Block,
    IPv4Address,
    IPv6Address,
    Nas,
    NetworkExtract,
    Pool,
    RetirementEvidence,
    ServiceLink,
    Site,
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
    pools=(
        Pool("pool-v4", TENANT, "ipv4", "192.0.2.0/25", "customer", True, "site-1"),
        Pool("pool-v6", TENANT, "ipv6", "2001:db8:1::/48", "infrastructure", True),
    ),
    blocks=(Block("block-v4", TENANT, "pool-v4", "192.0.2.0/25", True),),
    ipv4_addresses=(
        IPv4Address("address-v4", TENANT, "192.0.2.10", "pool-v4"),
        IPv4Address("address-v4-device", TENANT, "192.0.2.5", "pool-v4", True, "device",
                    "synthetic-device", "2026-12-16T00:00:00+00:00"),
    ),
    ipv6_addresses=(
        IPv6Address("address-v6", TENANT, "2001:db8:1::10", "pool-v6", True,
                    "2026-12-16T00:00:00+00:00"),
    ),
    assignments=(
        Assignment("assignment-1", TENANT, "ipv4", True, True, "service-1", "subscriber-1",
                   "address-v4"),
        Assignment("assignment-history", TENANT, "ipv4", False, False, "service-old",
                   "subscriber-old", "address-v4", released_at=STAMP,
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
    assert dict(report.source_counts)["ipv4_addresses"] == 2
    assert repr(SOURCE) == before
    assert any("service continuity" in item for item in report.limitations)
    assert "192.0.2.10" not in str(report.to_dict())
    assert "subscriber-1" not in str(report.to_dict())


@pytest.mark.parametrize("kind,position,changes,field", [
    ("ipv4_addresses", 0, {"address": "192.0.2.11"}, "address"),
    ("ipv4_addresses", 1, {"device_ref": "different-device"}, "device_ref"),
    ("ipv6_addresses", 0, {"reserved_until": "2026-12-17T00:00:00+00:00"}, "reserved_until"),
    ("pools", 0, {"purpose": "management"}, "purpose"),
    ("pools", 0, {"cidr": "192.0.2.0/26"}, "cidr"),
    ("pools", 0, {"site_ref": "different-site"}, "site_ref"),
    ("pools", 0, {"is_active": False}, "is_active"),
    ("blocks", 0, {"is_active": False}, "is_active"),
    ("assignments", 0, {"subscription_ref": "different-service"}, "subscription_ref"),
    ("assignments", 0, {"is_primary": False}, "is_primary"),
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
    target = changed("ipv6_addresses", 0, address="2001:0db8:0001:0000:0000:0000:0000:0010")
    target = replace(target, ipv4_addresses=tuple(reversed(target.ipv4_addresses)),
                     assignments=tuple(reversed(target.assignments)))
    assert compare(target).content_matches
    # Pool cidrs are stored normalised (strict=False): host bits are not drift.
    host_bits = changed("pools", 0, cidr="192.0.2.5/25")
    assert compare(host_bits).content_matches
    assert compare(host_bits, source=host_bits).findings == ()


@pytest.mark.parametrize("kind,changes,code", [
    ("pools", {"ip_version": "ipv5"}, "invalid_version"),
    ("pools", {"cidr": "not-a-prefix"}, "invalid_prefix"),
    ("pools", {"purpose": "bogus"}, "invalid_purpose"),
    ("pools", {"site_ref": None}, "customer_pool_missing_site"),
    ("pools", {"site_ref": " "}, "customer_pool_missing_site"),
    ("blocks", {"pool_ref": "missing"}, "missing_pool"),
    ("blocks", {"cidr": "not-a-prefix"}, "invalid_prefix"),
    ("ipv4_addresses", {"address": "2001:db8::1"}, "family_mismatch"),
    ("ipv4_addresses", {"address": "192.0.2.200"}, "assignment_address_unpooled"),
    ("ipv4_addresses", {"address": "invalid"}, "invalid_address"),
    ("ipv4_addresses", {"address": "192.0.2.200/32"}, "assignment_address_unpooled"),
    ("ipv4_addresses", {"address": "192.0.2.10/31"}, "invalid_address"),
    ("ipv4_addresses", {"pool_ref": "missing"}, "missing_pool"),
    ("ipv4_addresses", {"pool_ref": None}, "assignment_address_unpooled"),
    ("ipv4_addresses", {"pool_ref": "pool-v6"}, "assignment_address_unpooled"),
    ("ipv4_addresses", {"allocation_type": "bogus"}, "invalid_allocation_type"),
    ("ipv4_addresses", {"is_reserved": True}, "assignment_on_reserved_address"),
    ("ipv4_addresses", {"device_ref": "synthetic-device"}, "assignment_on_reserved_address"),
    ("ipv6_addresses", {"address": "192.0.2.1"}, "family_mismatch"),
    ("assignments", {"ipv4_address_ref": "missing"}, "missing_address"),
    ("assignments", {"subscription_ref": ""}, "active_unbound_assignment"),
    ("assignments", {"subscription_ref": None}, "active_unbound_assignment"),
    ("assignments", {"ip_version": "ipv6"}, "version_address_mismatch"),
    ("assignments", {"ipv6_address_ref": "address-v6"}, "version_address_mismatch"),
    ("assignments", {"ip_version": "other"}, "invalid_version"),
    ("nas", {"site_ref": "missing"}, "missing_site"),
    ("service_links", {"pool_ref": "pool-v6"}, "pool_mismatch"),
    ("service_links", {"nas_ref": "missing"}, "nas_site_mismatch"),
    ("service_links", {"subscription_ref": "different"}, "subscription_mismatch"),
    ("service_links", {"subscriber_ref": ""}, "missing_subscriber"),
])
def test_matching_invalid_snapshots_are_not_a_pass(kind, changes, code):
    invalid = changed(kind, **changes)
    report = compare(invalid, source=invalid)
    assert not report.content_matches
    assert code in codes(report)


def test_duplicate_identity_and_duplicate_active_assignment_are_visible():
    duplicate = replace(SOURCE, ipv4_addresses=SOURCE.ipv4_addresses + (SOURCE.ipv4_addresses[0],))
    matching_defect(duplicate, "duplicate_identity")
    extra = replace(SOURCE.assignments[0], ref="second-active-assignment", is_primary=False)
    target = replace(SOURCE, assignments=SOURCE.assignments + (extra,))
    matching_defect(target, "duplicate_active_assignment")
    assert "duplicate_active_primary" not in codes(compare(target, source=target))
    v6 = Assignment("assignment-v6", TENANT, "ipv6", True, False, "service-1", "subscriber-1",
                    ipv6_address_ref="address-v6")
    twice = replace(SOURCE, assignments=SOURCE.assignments + (v6, replace(v6, ref="assignment-v6-2")))
    matching_defect(twice, "duplicate_active_assignment")


def test_duplicate_actual_address_in_one_family_table_is_blocked():
    # Starter has no routing domain: the key is (tenant, address) per table.
    same = IPv4Address("address-dup", TENANT, "192.0.2.10", "pool-v4")
    matching_defect(replace(SOURCE, ipv4_addresses=SOURCE.ipv4_addresses + (same,)), "duplicate_address")
    spelled = IPv6Address("address-v6-dup", TENANT, "2001:0db8:0001::10", "pool-v6")
    matching_defect(replace(SOURCE, ipv6_addresses=SOURCE.ipv6_addresses + (spelled,)), "duplicate_address")
    other = IPv4Address("address-other", TENANT, "192.0.2.11", "pool-v4")
    clean = replace(SOURCE, ipv4_addresses=SOURCE.ipv4_addresses + (other,))
    assert compare(clean, source=clean).findings == ()


def test_pool_overlap_and_cross_tenant_parent_are_not_resolved_by_matching_labels():
    pool = replace(SOURCE.pools[0], ref="overlapping-pool")
    target = replace(SOURCE, pools=SOURCE.pools + (pool,))
    matching_defect(target, "overlapping_pool")
    foreign = changed("pools", tenant_id="other-tenant")
    assert {"tenant_mismatch", "missing_pool"} <= codes(compare(foreign))


def test_missing_assignment_and_missing_access_link_are_detected():
    matching_defect(replace(SOURCE, assignments=()), "missing_assignment")
    matching_defect(replace(SOURCE, service_links=()), "missing_access_relationship")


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


def matching_defect(extract, code, field=None):
    report = compare(extract, source=extract)
    assert not report.content_matches
    assert any(f.code == code and (field is None or f.field == field) for f in report.findings)


def test_pool_overlap_is_per_family_among_active_pools_only():
    pool = replace(SOURCE.pools[0], ref="pool-other", cidr="192.0.2.0/26")
    matching_defect(replace(SOURCE, pools=SOURCE.pools + (pool,)), "overlapping_pool")
    # Negative controls: a retired pool and a pool of another family may overlap.
    retired = replace(pool, is_active=False)
    quiet = replace(SOURCE, pools=SOURCE.pools + (retired,))
    assert compare(quiet, source=quiet).findings == ()
    v6 = Pool("pool-v6b", TENANT, "ipv6", "2001:db8:1::/64", "infrastructure", True)
    matching_defect(replace(SOURCE, pools=SOURCE.pools + (v6,)), "overlapping_pool")
    apart = replace(SOURCE, pools=SOURCE.pools + (replace(v6, ip_version="ipv4", cidr="198.51.100.0/24"),))
    assert "overlapping_pool" not in codes(compare(apart, source=apart))


def test_pool_containment_follows_active_blocks():
    block = Block("block-other", TENANT, "pool-v4", "192.0.2.0/26", True)
    # Command-only rule: overlapping active blocks are not re-checked on extracts.
    both = replace(SOURCE, blocks=SOURCE.blocks + (block,))
    assert compare(both, source=both).findings == ()
    # With an active block, only the block defines the pool: the assigned address leaves it.
    narrow = replace(SOURCE, blocks=(replace(SOURCE.blocks[0], cidr="192.0.2.64/26"),))
    matching_defect(narrow, "assignment_address_unpooled")
    # With no active block the pool cidr applies.
    retired = replace(SOURCE, blocks=(replace(SOURCE.blocks[0], cidr="192.0.2.64/26", is_active=False),))
    assert compare(retired, source=retired).findings == ()
    # Whitespace is stripped before parsing (pools.py:58).
    padded = replace(SOURCE, blocks=(replace(SOURCE.blocks[0], cidr=" 192.0.2.0/25 "),))
    assert compare(padded, source=padded).findings == ()


def test_subscription_with_links_to_two_distinct_nas_is_blocked():
    nas = replace(SOURCE.nas[0], ref="nas-2", access_server_ref="access-server-2")
    link = replace(SOURCE.service_links[0], ref="link-2", nas_ref="nas-2",
                   subscriber_ref="subscriber-2")
    two = replace(SOURCE, nas=SOURCE.nas + (nas,), service_links=SOURCE.service_links + (link,))
    matching_defect(two, "multiple_access_relationships")
    # Negative control: a second, non-duplicate link to the SAME nas_ref (on the
    # secondary assignment) is still one projection subject.
    sec = with_secondary()
    again = replace(SOURCE.service_links[0], ref="link-3", assignment_ref="assignment-secondary")
    same = replace(sec, service_links=sec.service_links + (again,))
    assert compare(same, source=same).findings == ()


def test_links_of_released_assignments_are_not_access_coverage():
    # The service moved NAS: the released row keeps its old link to nas-2.
    nas = replace(SOURCE.nas[0], ref="nas-2", access_server_ref="access-server-2")
    old = replace(SOURCE.service_links[0], ref="link-old", assignment_ref="assignment-history",
                  nas_ref="nas-2", subscriber_ref="subscriber-old")
    moved = replace(SOURCE, nas=SOURCE.nas + (nas,),
                    assignments=(SOURCE.assignments[0],
                                 replace(SOURCE.assignments[1], subscription_ref="service-1")),
                    service_links=SOURCE.service_links + (old,))
    assert compare(moved, source=moved).findings == ()
    # Only the released link remains: the active subscription is NOT covered.
    bare = replace(moved, service_links=(old,))
    matching_defect(bare, "missing_access_relationship")


SECONDARY = (
    IPv4Address("address-v4-secondary", TENANT, "192.0.2.11", "pool-v4"),
    Assignment("assignment-secondary", TENANT, "ipv4", True, False, "service-1",
               "subscriber-1", "address-v4-secondary"),
)


def with_secondary(**changes):
    address, assignment = SECONDARY
    return replace(SOURCE, ipv4_addresses=SOURCE.ipv4_addresses + (address,),
                   assignments=SOURCE.assignments + (replace(assignment, **changes),))


def test_primary_plus_secondary_ipv4_for_one_subscription_is_legal():
    # AssignAddress legitimately creates secondaries (allocator.py:714-747); the
    # subscription needs ONE access link, not one per assignment.
    legal = with_secondary()
    assert compare(legal, source=legal).findings == ()
    assert any("secondaries" in item for item in compare().limitations)
    free6 = IPv6Address("address-v6-free", TENANT, "2001:db8:1::11", "pool-v6")
    v6 = Assignment("assignment-v6", TENANT, "ipv6", True, False, "service-1", "subscriber-1",
                    ipv6_address_ref="address-v6-free")
    full = replace(legal, ipv6_addresses=legal.ipv6_addresses + (free6,),
                   assignments=legal.assignments + (v6,))
    assert compare(full, source=full).findings == ()


def test_two_active_primaries_for_one_subscription_are_blocked():
    both = with_secondary(is_primary=True)
    matching_defect(both, "duplicate_active_primary")
    report = compare(both, source=both)
    flagged = {f.ref for f in report.findings if f.code == "duplicate_active_primary"}
    assert flagged == {"assignment-1", "assignment-secondary"}
    # Negative controls: another subscription (with its own link) and a released primary.
    other = with_secondary(is_primary=True, subscription_ref="service-2")
    link = replace(other.service_links[0], ref="link-2", assignment_ref="assignment-secondary",
                   subscription_ref="service-2")
    other = replace(other, service_links=other.service_links + (link,))
    assert compare(other, source=other).findings == ()
    history = changed("assignments", 1, is_primary=True)
    assert compare(history, source=history).findings == ()


def test_several_active_ipv4_without_a_primary_are_ambiguous():
    # Mirrors audit_consistency primary_ambiguous (queries.py:273-277).
    sec = with_secondary()
    both = replace(sec, assignments=(replace(sec.assignments[0], is_primary=False),) + sec.assignments[1:])
    matching_defect(both, "primary_ambiguous")
    # Negative controls: a sole non-primary active IPv4 is served, as is primary + secondary.
    sole = changed("assignments", 0, is_primary=False)
    assert compare(sole, source=sole).findings == ()
    assert "primary_ambiguous" not in codes(compare(sec, source=sec))


def test_customer_pool_without_site_is_blocked_other_purposes_need_none():
    matching_defect(changed("pools", 0, site_ref=None), "customer_pool_missing_site")
    assert SOURCE.pools[1].site_ref is None and compare().findings == ()
    unsited = changed("pools", 0, purpose="management", site_ref=None)
    assert compare(unsited, source=unsited).findings == ()


def test_reservation_rules_are_only_database_backed():
    matching_defect(changed("ipv4_addresses", 1, allocation_type="bogus"), "invalid_allocation_type")
    # Imported rows bypass commands: a device hold without device_ref, no expiry
    # and plain/management holds are all legal.
    for optional in ({"reserved_until": None},
                     {"allocation_type": None, "device_ref": None},
                     {"allocation_type": "device", "device_ref": None},
                     {"allocation_type": "management", "device_ref": None}):
        spare = changed("ipv4_addresses", 1, **optional)
        assert compare(spare, source=spare).findings == ()


def test_leftover_markers_on_unassigned_addresses_are_not_a_starter_rule():
    # Release/repair leave these behind; is_reserved/reserved_until are not coupled.
    spare = IPv4Address("address-spare", TENANT, "192.0.2.20", "pool-v4",
                        False, "wan", None, "2026-12-16T00:00:00+00:00")
    leftover = replace(SOURCE, ipv4_addresses=SOURCE.ipv4_addresses + (spare,))
    assert compare(leftover, source=leftover).findings == ()
    unpooled = IPv4Address("address-unpooled", TENANT, "198.51.100.1")
    free = replace(SOURCE, ipv4_addresses=SOURCE.ipv4_addresses + (unpooled,))
    assert compare(free, source=free).findings == ()  # unassigned: audit does not check
    v6_reserved = changed("ipv6_addresses", 0, reserved_until=None)
    assert compare(v6_reserved, source=v6_reserved).findings == ()


@pytest.mark.parametrize("kind,position,name", [
    ("assignments", 1, "released_at"), ("ipv4_addresses", 1, "reserved_until"),
    ("ipv6_addresses", 0, "reserved_until"),
])
@pytest.mark.parametrize("bad", ["not-a-time", "2026-12-15T11:30:00", ""])
def test_invalid_or_naive_timestamps_are_blocked(kind, position, name, bad):
    matching_defect(changed(kind, position, **{name: bad}), "invalid_timestamp", name)


def test_release_timestamp_pairing_is_a_command_rule_not_rechecked():
    # Neither the database nor audit_consistency couples is_active and released_at.
    for case in (changed("assignments", 1, released_at=None),
                 changed("assignments", 0, released_at=STAMP),
                 changed("assignments", 1, release_reason=None)):
        assert compare(case, source=case).findings == ()
    assert any("Command-only" in item for item in compare().limitations)
    assert any("ff.md 14b" in item for item in compare().limitations)


def test_stored_host_suffix_and_whitespace_are_accepted_like_starter_bare():
    # _common.bare strips whitespace and a stored /32 or /128 suffix.
    for kind, position, value in (("ipv4_addresses", 0, " 192.0.2.10/32 "),
                                  ("ipv6_addresses", 0, "2001:db8:1::10/128")):
        suffixed = changed(kind, position, address=value)
        assert compare(suffixed, source=suffixed).findings == ()
        report = compare(suffixed)  # same address, different spelling: not drift
        assert report.content_matches and report.findings == ()
    other = changed("ipv4_addresses", 0, address="192.0.2.11/32")
    assert any(f.code == "content_mismatch" and f.field == "address"
               for f in compare(other).findings)


def test_same_instant_in_different_spelling_is_not_drift_but_other_instant_is():
    same = changed("assignments", 1, released_at="2026-12-15T11:30:00Z")
    assert compare(same).content_matches
    offset = changed("assignments", 1, released_at="2026-12-15T12:30:00+01:00")
    assert compare(offset).content_matches
    other = changed("assignments", 1, released_at="2026-12-15T11:31:00Z")
    report = compare(other)
    assert any(f.code == "content_mismatch" and f.field == "released_at" for f in report.findings)


def test_duplicate_site_code_is_blocked_after_strip():
    site = replace(SOURCE.sites[0], ref="site-2")
    matching_defect(replace(SOURCE, sites=SOURCE.sites + (site,)), "duplicate_site_code")
    padded = replace(SOURCE.sites[0], ref="site-2", code=" " + SOURCE.sites[0].code)
    matching_defect(replace(SOURCE, sites=SOURCE.sites + (padded,)), "duplicate_site_code")


def test_many_nas_on_one_access_server_is_legal():
    nas = replace(SOURCE.nas[0], ref="nas-2")
    extra = replace(SOURCE, nas=SOURCE.nas + (nas,))
    assert compare(extra, source=extra).content_matches


def test_multi_homed_limitation_is_stated():
    assert any("Multi-homed" in item for item in compare().limitations)


def test_released_assignment_keeping_links_has_no_findings():
    link = replace(SOURCE.service_links[0], ref="link-old", assignment_ref="assignment-history",
                   subscription_ref="service-old")
    released = replace(SOURCE, service_links=SOURCE.service_links + (link,))
    assert compare(released, source=released).findings == ()
