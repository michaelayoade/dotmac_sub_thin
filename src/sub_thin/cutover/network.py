"""S3 offline network comparison. No readers, writers, allocators or I/O.

Extractors must use explicit legacy-to-canonical identity mappings, never
labels. These values are an evidence projection, not replacement IPAM APIs.
Contract basis: Starter 7a133895, dotmac_ipam.contracts {AddressSpace,Pool,
Address,Assignment}Snapshot; network_inventory {Site,Node}Snapshot; and
network_access RegisterNasAttachment. Pins/publication are NOT verified here.
NAS/site/subscriber links are product-owned supplemental extract evidence:
IPAM does not promise those relationships. Do not fabricate missing links.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address, ip_network


@dataclass(frozen=True)
class Space:
    ref: str
    tenant_id: str
    family: str
    prefix: str
    routing_domain_ref: str | None


@dataclass(frozen=True)
class Pool:
    ref: str
    tenant_id: str
    space_ref: str
    prefix: str
    allocation_prefix_length: int
    purpose: str


@dataclass(frozen=True)
class Address:
    ref: str
    tenant_id: str
    pool_ref: str
    address: str
    state: str
    reservation_purpose: str | None = None
    reservation_ref: str | None = None
    reserved_until: str | None = None


@dataclass(frozen=True)
class Assignment:
    ref: str
    tenant_id: str
    address_ref: str
    subject_ref: str
    assignment_kind: str
    source_ref: str
    state: str
    assigned_at: str
    valid_until: str | None = None
    released_at: str | None = None
    release_reason: str | None = None


@dataclass(frozen=True)
class Site:
    ref: str
    tenant_id: str
    code: str


@dataclass(frozen=True)
class Nas:
    ref: str
    tenant_id: str
    site_ref: str
    node_ref: str
    access_server_ref: str
    capability_code: str
    source_ref: str


@dataclass(frozen=True)
class ServiceLink:
    ref: str
    tenant_id: str
    assignment_ref: str
    pool_ref: str
    nas_ref: str
    site_ref: str
    subject_ref: str
    subscriber_ref: str


@dataclass(frozen=True)
class NetworkExtract:
    tenant_id: str
    evidence_ref: str
    captured_at: datetime
    complete: bool
    spaces: tuple[Space, ...]
    pools: tuple[Pool, ...]
    addresses: tuple[Address, ...]
    assignments: tuple[Assignment, ...]
    # False means W2 relationships are UNPROVEN, not a vacuous pass.
    relationships_supported: bool = False
    sites: tuple[Site, ...] = ()
    nas: tuple[Nas, ...] = ()
    service_links: tuple[ServiceLink, ...] = ()


@dataclass(frozen=True)
class WriterObservation:
    writer_ref: str
    evidence_ref: str
    checked_at: datetime
    active_write_paths: tuple[str, ...]
    drained: bool


@dataclass(frozen=True)
class RetirementEvidence:
    inventory_ref: str
    inventory_complete: bool
    expected_writers: tuple[str, ...]
    observations: tuple[WriterObservation, ...]


@dataclass(frozen=True, order=True)
class Finding:
    side: str
    kind: str
    ref: str
    code: str
    field: str = ""


@dataclass(frozen=True)
class NetworkReport:
    tenant_id: str
    source_evidence_ref: str
    target_evidence_ref: str
    evaluated_at: datetime
    findings: tuple[Finding, ...]
    source_counts: tuple[tuple[str, int], ...]
    target_counts: tuple[tuple[str, int], ...]
    relationships_checked: bool
    limitations: tuple[str, ...]

    @property
    def content_matches(self) -> bool:
        return not any(f.side != "retirement" for f in self.findings)

    @property
    def retirement_evidence_complete(self) -> bool:
        # This evaluates supplied observations, not their authenticity.
        return not any(f.side == "retirement" for f in self.findings)

    def to_dict(self) -> dict[str, object]:
        # Diagnostics contain field names/opaque references, not raw address
        # values or subscriber details from the compared extracts.
        return {
            "tenant_id": self.tenant_id,
            "source_evidence_ref": self.source_evidence_ref,
            "target_evidence_ref": self.target_evidence_ref,
            "evaluated_at": self.evaluated_at.isoformat(),
            "content_matches": self.content_matches,
            "retirement_evidence_complete": self.retirement_evidence_complete,
            "relationships_checked": self.relationships_checked,
            "source_counts": dict(self.source_counts),
            "target_counts": dict(self.target_counts),
            "findings": [asdict(finding) for finding in self.findings],
            "limitations": list(self.limitations),
        }


_KINDS = ("spaces", "pools", "addresses", "assignments", "sites", "nas", "service_links")
_LIMITATIONS = (
    "Offline supplied evidence only; no proof of extract authenticity or live writer absence.",
    "Release pins, service continuity, recovery rehearsal and 14-day clean window unverified.",
    "ADR-0038 reverse procedure versus forward-only deployment policy remains an owner decision.",
    "No table retirement, operational switch or deployment authorization is produced.",
    "Subscriber ownership uses supplied explicit mappings; subscriber existence is not independently verified.",
)


def _fresh(value: datetime, as_of: datetime, maximum_age: timedelta) -> bool:
    return (
        value.tzinfo is not None
        and value.utcoffset() is not None
        and timedelta(0) <= as_of - value <= maximum_age
    )


_TIMESTAMPS = ("assigned_at", "valid_until", "released_at", "reserved_until")


def _instant(value: object) -> datetime | None:
    """Timezone-aware ISO-8601 as a UTC instant; None if invalid or naive."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)  # Python >=3.11 accepts "Z".
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _facts(row: object) -> dict[str, object]:
    result = asdict(row)
    for name in _TIMESTAMPS:
        instant = _instant(result.get(name))
        if instant is not None:
            result[name] = instant.isoformat()  # Same instant, same fact.
    for name in ("prefix", "address"):
        if name in result:
            try:
                parser = ip_network if name == "prefix" else ip_address
                result[name] = str(parser(result[name]))
            except ValueError:
                pass  # Validation adds the blocker without exposing the value.
    return result


def reconcile_network(
    source: NetworkExtract,
    target: NetworkExtract,
    *,
    tenant_id: str,
    as_of: datetime,
    maximum_age: timedelta,
    retirement: RetirementEvidence | None = None,
) -> NetworkReport:
    """Compare complete snapshots and validate each independently.

    Caller supplies the observation time/freshness policy. Matching invalid
    snapshots, empty/incomplete evidence, duplicates and foreign rows block
    content_matches. IDs must already be explicitly mapped to stable refs.
    Data parity and retirement evidence are separate; neither proves adoption.
    """
    if not tenant_id.strip() or as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("explicit tenant and timezone-aware as_of required")
    if maximum_age <= timedelta(0):
        raise ValueError("positive maximum_age required")
    findings: list[Finding] = []
    indexes = []
    for side, extract in (("source", source), ("target", target)):
        if extract.tenant_id != tenant_id:
            findings.append(Finding(side, "extract", "", "tenant_mismatch"))
        if not extract.complete or not extract.evidence_ref.strip():
            findings.append(Finding(side, "extract", "", "incomplete_extract"))
        if not _fresh(extract.captured_at, as_of, maximum_age):
            findings.append(Finding(side, "extract", "", "stale_or_invalid_observation"))
        index = {}
        for kind in _KINDS:
            rows = getattr(extract, kind)
            counts = Counter(row.ref for row in rows)
            index[kind] = {}
            for row in rows:
                if not row.ref.strip():
                    findings.append(Finding(side, kind, "", "missing_identity"))
                elif counts[row.ref] != 1:
                    findings.append(Finding(side, kind, row.ref, "duplicate_identity"))
                elif row.tenant_id != tenant_id:
                    findings.append(Finding(side, kind, row.ref, "tenant_mismatch"))
                else:
                    index[kind][row.ref] = row
        _validate(side, extract, index, findings)
        indexes.append(index)

    for kind in _KINDS:
        left, right = indexes[0][kind], indexes[1][kind]
        for ref in sorted(left.keys() | right.keys()):
            if ref not in left:
                findings.append(Finding("comparison", kind, ref, "unexpected_target"))
            elif ref not in right:
                findings.append(Finding("comparison", kind, ref, "missing_target"))
            else:
                before, after = _facts(left[ref]), _facts(right[ref])
                for name in before:
                    if before[name] != after[name]:
                        findings.append(Finding("comparison", kind, ref, "content_mismatch", name))
    if source.relationships_supported != target.relationships_supported:
        findings.append(Finding("comparison", "relationships", "", "support_mismatch"))
    _retirement(retirement, as_of, maximum_age, findings)
    relationships_checked = source.relationships_supported and target.relationships_supported
    limitations = _LIMITATIONS
    if not relationships_checked:
        limitations += ("W2 site/NAS/access/subscriber relationships not proven by both extracts.",)
    return NetworkReport(
        tenant_id,
        source.evidence_ref,
        target.evidence_ref,
        as_of,
        tuple(sorted(set(findings))),
        tuple((kind, len(getattr(source, kind))) for kind in _KINDS),
        tuple((kind, len(getattr(target, kind))) for kind in _KINDS),
        relationships_checked,
        limitations,
    )


def _validate(side, extract, index, findings):
    def fail(kind, ref, code, field=""):
        findings.append(Finding(side, kind, ref, code, field))

    networks = {}
    for ref, space in index["spaces"].items():
        try:
            network = ip_network(space.prefix)
            if space.family != f"ipv{network.version}":
                fail("spaces", ref, "family_mismatch")
            if space.routing_domain_ref is not None and not space.routing_domain_ref.strip():
                fail("spaces", ref, "invalid_routing_domain")
            for other_ref, other in networks.items():
                if (
                    index["spaces"][other_ref].routing_domain_ref == space.routing_domain_ref
                    and network.version == other.version
                    and network.overlaps(other)
                ):
                    fail("spaces", ref, "overlapping_space")
            networks[ref] = network
        except ValueError:
            fail("spaces", ref, "invalid_prefix")
    pool_networks = {}

    def domain(pool):
        # None is one routing domain, as in the duplicate-address key. A pool
        # with a missing space can only be compared with its own space_ref.
        space = index["spaces"].get(pool.space_ref)
        return ("domain", space.routing_domain_ref) if space else ("space", pool.space_ref)

    for ref, pool in index["pools"].items():
        if pool.space_ref not in index["spaces"]:
            fail("pools", ref, "missing_space")
        try:
            network = ip_network(pool.prefix)
            parent = networks.get(pool.space_ref)
            if parent is not None:
                if network.version != parent.version:
                    fail("pools", ref, "family_mismatch")
                elif not network.subnet_of(parent):
                    fail("pools", ref, "outside_space")
            if not network.prefixlen <= pool.allocation_prefix_length <= network.max_prefixlen:
                fail("pools", ref, "invalid_allocation_prefix_length")
            if not pool.purpose.strip():
                fail("pools", ref, "missing_purpose")
            for other_ref, other in pool_networks.items():
                if (
                    domain(index["pools"][other_ref]) == domain(pool)
                    and network.version == other.version
                    and network.overlaps(other)
                ):
                    fail("pools", ref, "overlapping_pool")
            pool_networks[ref] = network
        except ValueError:
            fail("pools", ref, "invalid_prefix")
    seen_addresses = {}
    for ref, address in index["addresses"].items():
        pool = index["pools"].get(address.pool_ref)
        if pool is None:
            fail("addresses", ref, "missing_pool")
        if address.state not in {"available", "reserved", "assigned", "quarantined"}:
            fail("addresses", ref, "invalid_state")
        elif address.state == "reserved":
            # Starter reserve_address requires non-blank purpose and ref;
            # reserved_until is optional.
            for name in ("reservation_purpose", "reservation_ref"):
                value = getattr(address, name)
                if value is None or not value.strip():
                    fail("addresses", ref, "missing_reservation", name)
        else:
            # Starter assign_address clears all three when leaving reserved.
            for name in ("reservation_purpose", "reservation_ref", "reserved_until"):
                if getattr(address, name) is not None:
                    fail("addresses", ref, "unexpected_reservation", name)
        if address.reserved_until is not None and _instant(address.reserved_until) is None:
            fail("addresses", ref, "invalid_timestamp", "reserved_until")
        try:
            value = ip_address(address.address)
            if getattr(value, "scope_id", None) is not None:
                fail("addresses", ref, "scoped_address_unsupported")
            network = pool_networks.get(address.pool_ref)
            if network is not None:
                if value.version != network.version:
                    fail("addresses", ref, "family_mismatch")
                elif value not in network:
                    fail("addresses", ref, "outside_pool")
            space = index["spaces"].get(pool.space_ref) if pool else None
            if space is not None:
                # Separate spaces in one VRF do not excuse duplicate actual
                # addresses. Other VRFs and tenants remain independent.
                key = (space.routing_domain_ref, value.version, str(value))
                if key in seen_addresses:
                    fail("addresses", ref, "duplicate_address_in_routing_domain")
                seen_addresses[key] = ref
        except ValueError:
            fail("addresses", ref, "invalid_address")
    active = Counter()
    for ref, assignment in index["assignments"].items():
        address = index["addresses"].get(assignment.address_ref)
        if address is None:
            fail("assignments", ref, "missing_address")
        if not all((assignment.subject_ref.strip(), assignment.assignment_kind.strip(),
                    assignment.source_ref.strip(), assignment.assigned_at.strip())):
            fail("assignments", ref, "missing_ownership_or_provenance")
        instants = {}
        for name in ("assigned_at", "valid_until", "released_at"):
            value = getattr(assignment, name)
            if name == "assigned_at" or value is not None:
                instants[name] = _instant(value)
                if instants[name] is None:
                    fail("assignments", ref, "invalid_timestamp", name)
        start = instants.get("assigned_at")
        for name in ("valid_until", "released_at"):
            if start is not None and instants.get(name) is not None and instants[name] < start:
                fail("assignments", ref, "timestamp_order", name)
        if assignment.state not in {"active", "released"}:
            fail("assignments", ref, "invalid_state")
        elif assignment.state == "active":
            active[assignment.address_ref] += 1
            if assignment.released_at is not None:
                fail("assignments", ref, "active_with_release_timestamp")
            if address is not None and address.state != "assigned":
                fail("assignments", ref, "address_state_mismatch")
        elif not assignment.released_at:
            fail("assignments", ref, "missing_release_timestamp")
    for ref, address in index["addresses"].items():
        if active[ref] > 1:
            fail("addresses", ref, "duplicate_active_assignment")
        if address.state == "assigned" and active[ref] != 1:
            fail("addresses", ref, "assigned_without_one_active_assignment")
    _relationships(side, extract, index, findings)


def _relationships(side, extract, index, findings):
    def fail(kind, ref, code):
        findings.append(Finding(side, kind, ref, code))

    if not extract.relationships_supported:
        if extract.sites or extract.nas or extract.service_links:
            fail("relationships", "", "relationship_evidence_not_declared")
        return
    site_codes = Counter(site.code for site in index["sites"].values() if site.code.strip())
    for ref, site in index["sites"].items():
        if not site.code.strip():
            fail("sites", ref, "missing_site_identity")
        elif site_codes[site.code] > 1:
            fail("sites", ref, "duplicate_site_code")
    servers = Counter(nas.access_server_ref for nas in index["nas"].values()
                      if nas.access_server_ref.strip())
    for ref, nas in index["nas"].items():
        if nas.site_ref not in index["sites"]:
            fail("nas", ref, "missing_site")
        if not all(value.strip() for value in (
            nas.node_ref, nas.access_server_ref, nas.capability_code, nas.source_ref
        )):
            fail("nas", ref, "missing_access_identity")
        elif servers[nas.access_server_ref] > 1:
            fail("nas", ref, "duplicate_access_server")
    covered = Counter()
    relationships = set()
    for ref, link in index["service_links"].items():
        assignment = index["assignments"].get(link.assignment_ref)
        address = index["addresses"].get(assignment.address_ref) if assignment else None
        nas = index["nas"].get(link.nas_ref)
        if assignment is None:
            fail("service_links", ref, "missing_assignment")
        elif assignment.subject_ref != link.subject_ref:
            fail("service_links", ref, "subject_mismatch")
        if not link.subscriber_ref.strip():
            fail("service_links", ref, "missing_subscriber")
        if address is None or address.pool_ref != link.pool_ref:
            fail("service_links", ref, "pool_mismatch")
        if nas is None or nas.site_ref != link.site_ref:
            fail("service_links", ref, "nas_site_mismatch")
        if link.site_ref not in index["sites"]:
            fail("service_links", ref, "missing_site")
        identity = (link.assignment_ref, link.nas_ref, link.pool_ref)
        if identity in relationships:
            fail("service_links", ref, "duplicate_relationship")
        relationships.add(identity)
        covered[link.assignment_ref] += 1
    for ref, assignment in index["assignments"].items():
        if assignment.state == "active" and ref not in covered:
            fail("assignments", ref, "missing_access_relationship")
        elif assignment.state == "active" and covered[ref] > 1:
            fail("assignments", ref, "multiple_access_relationships")


def _retirement(evidence, as_of, maximum_age, findings):
    def fail(ref, code):
        findings.append(Finding("retirement", "writers", ref, code))

    if evidence is None:
        fail("", "writer_evidence_missing")
        return
    if not evidence.inventory_complete or not evidence.inventory_ref.strip():
        fail("", "writer_inventory_incomplete")
    expected = evidence.expected_writers
    if not expected or any(not ref.strip() for ref in expected) or len(set(expected)) != len(expected):
        fail("", "invalid_writer_inventory")
    observed = Counter(row.writer_ref for row in evidence.observations)
    for ref in set(expected):
        if observed[ref] != 1:
            fail(ref, "writer_observation_missing_or_duplicate")
    for row in evidence.observations:
        if row.writer_ref not in expected:
            fail(row.writer_ref, "unexpected_writer")
        if not row.evidence_ref.strip() or not _fresh(row.checked_at, as_of, maximum_age):
            fail(row.writer_ref, "writer_observation_invalid")
        if row.active_write_paths:
            fail(row.writer_ref, "displaced_writer_still_present")
        if not row.drained:
            fail(row.writer_ref, "writer_not_drained")
