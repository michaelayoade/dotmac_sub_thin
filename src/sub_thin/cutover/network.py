"""S3 offline network comparison. No readers, writers, allocators or I/O.

Extractors must use explicit legacy-to-canonical identity mappings, never
labels. These values are an evidence projection, not replacement IPAM APIs.
Contract basis: dotmac-ipam-v0.2.0a1 (72e62c67): dotmac_ipam.contracts
{Pool,Block,Address,Assignment}Snapshot and dotmac_ipam.models (IpPool,
IpBlock, IPv4Address, IPv6Address, IPAssignment and their constraints). IPAM
has no address space, routing domain or address state. The Site and Nas parts
cite dotmac-network-inventory-v0.1.0a1 (SiteSnapshot.code) and
dotmac-network-access-v0.1.0a1 (RegisterNasAttachment); Nas.site_ref/node_ref
are supplemental links those tags do not promise (UNVERIFIED). Pins/publication
are NOT verified here. NAS/site/subscriber links are product-owned
supplemental extract evidence: IPAM does not promise those relationships. Do
not fabricate missing links.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address, ip_network


@dataclass(frozen=True)
class Pool:
    ref: str
    tenant_id: str
    ip_version: str  # "ipv4" | "ipv6"
    cidr: str
    purpose: str  # customer | infrastructure | management
    is_active: bool
    site_ref: str | None = None  # opaque inventory site; required for customer
    delegation_prefix_length: int | None = None


@dataclass(frozen=True)
class Block:
    ref: str
    tenant_id: str
    pool_ref: str
    cidr: str
    is_active: bool


@dataclass(frozen=True)
class IPv4Address:
    ref: str
    tenant_id: str
    address: str
    pool_ref: str | None = None
    is_reserved: bool = False
    allocation_type: str | None = None
    device_ref: str | None = None
    reserved_until: str | None = None


@dataclass(frozen=True)
class IPv6Address:
    ref: str
    tenant_id: str
    address: str
    pool_ref: str | None = None
    is_reserved: bool = False
    reserved_until: str | None = None


@dataclass(frozen=True)
class Assignment:
    ref: str
    tenant_id: str
    ip_version: str
    is_active: bool
    is_primary: bool = False
    subscription_ref: str | None = None
    subscriber_ref: str | None = None
    ipv4_address_ref: str | None = None
    ipv6_address_ref: str | None = None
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
    subscription_ref: str
    subscriber_ref: str


@dataclass(frozen=True)
class NetworkExtract:
    tenant_id: str
    evidence_ref: str
    captured_at: datetime
    complete: bool
    pools: tuple[Pool, ...]
    blocks: tuple[Block, ...]
    ipv4_addresses: tuple[IPv4Address, ...]
    ipv6_addresses: tuple[IPv6Address, ...]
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


_KINDS = ("pools", "blocks", "ipv4_addresses", "ipv6_addresses", "assignments",
          "sites", "nas", "service_links")
_FAMILIES = ("ipv4", "ipv6")
_PURPOSES = ("customer", "infrastructure", "management")  # ck_ip_pools_purpose
_ALLOCATION_TYPES = (None, "management", "wan", "static", "device")
_LIMITATIONS = (
    "Offline supplied evidence only; no proof of extract authenticity or live writer absence.",
    "Release pins, service continuity, recovery rehearsal and 14-day clean window unverified.",
    "ADR-0038 reverse procedure versus forward-only deployment policy remains an owner decision.",
    "No table retirement, operational switch or deployment authorization is produced.",
    "Multi-homed (dual-BNG) access is not supported: an active subscription whose active assignments link to more than one NAS blocks; coverage is per subscription.",
    "Subscriber ownership uses supplied explicit mappings; subscriber existence is not independently verified.",
    "Several active assignments per subscription and family (secondaries) are legal in Starter and not flagged; only a second active primary IPv4, or several active IPv4 with no primary, is.",
    "Routed prefixes, gateways, address-derived assigned state and pool/site existence are not carried; those IPAM audit checks are not reproduced.",
    "Duplicate-address detection normalises \"a\" and \"a/32\" to one IP, as Starter's bare() does, which is slightly stricter than the text-unique index.",
    "Only database constraints and queries.audit_consistency are re-checked. Command-only rules (pool/block family, block overlap, delegation prefix length, device reservations, release timestamps on active/released rows) are not, because imported rows bypass commands.",
    "Pool site_ref versus the serving NAS site (ff.md 14b selection rule) is not enforced here; network access coverage is per subscription, as uq_netaccess_projection_subject.",
)


def _fresh(value: datetime, as_of: datetime, maximum_age: timedelta) -> bool:
    return (
        value.tzinfo is not None
        and value.utcoffset() is not None
        and timedelta(0) <= as_of - value <= maximum_age
    )


_TIMESTAMPS = ("released_at", "reserved_until")


def _bare(value: object) -> str:
    """Strip whitespace and a stored /32 or /128 host suffix (_common.bare)."""
    text = str(value or "").strip()
    host, sep, length = text.partition("/")
    return host if sep and length in ("32", "128") else text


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
    for name in ("cidr", "address"):
        if name in result:
            try:  # Starter stores pool cidrs normalised (strict=False).
                value = result[name]
                result[name] = str(ip_network(str(value).strip(), strict=False) if name == "cidr"
                                   else ip_address(_bare(value)))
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

    def network(cidr):
        try:  # strict=False: create_pool/add_block normalise host bits.
            return ip_network(str(cidr).strip(), strict=False)
        except ValueError:
            return None

    pools = index["pools"]
    pool_networks = {}
    for ref, pool in pools.items():
        if pool.ip_version not in _FAMILIES:
            fail("pools", ref, "invalid_version")  # ck_ip_pools_version
        if pool.purpose not in _PURPOSES:
            fail("pools", ref, "invalid_purpose")  # ck_ip_pools_purpose
        elif pool.purpose == "customer" and not (pool.site_ref or "").strip():
            fail("pools", ref, "customer_pool_missing_site")  # ck_ip_pools_customer_site
        net = network(pool.cidr)
        if net is None:
            fail("pools", ref, "invalid_prefix")
            continue
        pool_networks[ref] = net
    # Starter forbids overlap between ACTIVE pools of one family, tenant-wide
    # (pools.py:108-118); it has no routing domain, so none is modelled here.
    live = [(ref, net) for ref, net in pool_networks.items() if pools[ref].is_active]
    for i, (ref, net) in enumerate(live):
        for other_ref, other in live[i + 1:]:
            if (pools[ref].ip_version == pools[other_ref].ip_version
                    and net.version == other.version and net.overlaps(other)):
                fail("pools", ref, "overlapping_pool")
                fail("pools", other_ref, "overlapping_pool")
    block_networks = {}
    for ref, block in index["blocks"].items():
        if block.pool_ref not in pools:
            fail("blocks", ref, "missing_pool")
        net = network(block.cidr)
        if net is None:
            fail("blocks", ref, "invalid_prefix")
            continue
        block_networks[ref] = net

    def contains(pool_ref, value):
        # Active blocks first; the pool cidr only when it defines none
        # (_common.pool_networks / pool_contains).
        nets = [block_networks[ref] for ref, block in index["blocks"].items()
                if block.pool_ref == pool_ref and block.is_active and ref in block_networks]
        nets = nets or ([pool_networks[pool_ref]] if pool_ref in pool_networks else [])
        return any(value.version == net.version and value in net for net in nets)

    for kind, family in (("ipv4_addresses", "ipv4"), ("ipv6_addresses", "ipv6")):
        seen = set()  # uq_ipv4_addresses_address / uq_ipv6_addresses_address
        for ref, address in index[kind].items():
            if address.pool_ref is not None and address.pool_ref not in pools:
                fail(kind, ref, "missing_pool")
            if address.reserved_until is not None and _instant(address.reserved_until) is None:
                fail(kind, ref, "invalid_timestamp", "reserved_until")
            if family == "ipv4":
                if address.allocation_type not in _ALLOCATION_TYPES:
                    fail(kind, ref, "invalid_allocation_type")  # ck_ipv4_addresses_allocation_type
            try:
                value = ip_address(_bare(address.address))
            except ValueError:
                fail(kind, ref, "invalid_address")
                continue
            if getattr(value, "scope_id", None) is not None:
                fail(kind, ref, "scoped_address_unsupported")
            if f"ipv{value.version}" != family:
                fail(kind, ref, "family_mismatch")
            elif str(value) in seen:
                fail(kind, ref, "duplicate_address")
            seen.add(str(value))
    active = {"ipv4": Counter(), "ipv6": Counter()}
    primaries = Counter()
    served = Counter()  # active IPv4 rows per subscription (queries.py:273-277)
    for ref, assignment in index["assignments"].items():
        v4, v6 = assignment.ipv4_address_ref, assignment.ipv6_address_ref
        if assignment.is_active:
            if v4 is not None:
                active["ipv4"][v4] += 1
            if v6 is not None:
                active["ipv6"][v6] += 1
            # uq_ip_assignments_primary_ipv4_active (_PRIMARY_WHERE)
            if v4 is not None and (assignment.subscription_ref or "").strip():
                served[assignment.subscription_ref] += 1
                if assignment.is_primary:
                    primaries[assignment.subscription_ref] += 1
    for ref, assignment in index["assignments"].items():
        v4, v6 = assignment.ipv4_address_ref, assignment.ipv6_address_ref
        if assignment.ip_version not in _FAMILIES:
            fail("assignments", ref, "invalid_version")  # ck_ip_assignments_version
        elif (v4 is None) == (v6 is None) or (v4 is None) != (assignment.ip_version == "ipv6"):
            fail("assignments", ref, "version_address_mismatch")  # ck_ip_assignments_version_address
        v4_row = index["ipv4_addresses"].get(v4) if v4 is not None else None
        for address_ref, row in ((v4, v4_row), (v6, index["ipv6_addresses"].get(v6) if v6 is not None else None)):
            if address_ref is not None and row is None:
                fail("assignments", ref, "missing_address")
        if assignment.released_at is not None and _instant(assignment.released_at) is None:
            fail("assignments", ref, "invalid_timestamp", "released_at")
        if assignment.is_active:
            if not (assignment.subscription_ref or "").strip():
                fail("assignments", ref, "active_unbound_assignment")  # queries.py:226-236
            if v4_row is not None:  # audit_consistency covers IPv4 only (queries.py:238-258)
                pool = pools.get(v4_row.pool_ref) if v4_row.pool_ref is not None else None
                try:
                    value = ip_address(_bare(v4_row.address))
                except ValueError:
                    value = None
                if pool is None or value is None or not contains(v4_row.pool_ref, value):
                    fail("assignments", ref, "assignment_address_unpooled")
                if v4_row.is_reserved or v4_row.device_ref is not None:
                    fail("assignments", ref, "assignment_on_reserved_address")
            sub = assignment.subscription_ref
            if v4 is not None and primaries[sub] > 1 and assignment.is_primary:
                fail("assignments", ref, "duplicate_active_primary")
            if v4 is not None and served[sub] > 1 and not primaries[sub]:
                fail("assignments", ref, "primary_ambiguous")  # queries.py:273-277
    for kind, family in (("ipv4_addresses", "ipv4"), ("ipv6_addresses", "ipv6")):
        for ref in index[kind]:
            if active[family][ref] > 1:
                fail(kind, ref, "duplicate_active_assignment")  # uq_ip_assignments_*_active
    _relationships(side, extract, index, findings)


def _relationships(side, extract, index, findings):
    def fail(kind, ref, code):
        findings.append(Finding(side, kind, ref, code))

    if not extract.relationships_supported:
        if extract.sites or extract.nas or extract.service_links:
            fail("relationships", "", "relationship_evidence_not_declared")
        return
    site_codes = Counter(site.code.strip() for site in index["sites"].values() if site.code.strip())
    for ref, site in index["sites"].items():
        if not site.code.strip():
            fail("sites", ref, "missing_site_identity")
        elif site_codes[site.code.strip()] > 1:
            fail("sites", ref, "duplicate_site_code")
    for ref, nas in index["nas"].items():
        if nas.site_ref not in index["sites"]:
            fail("nas", ref, "missing_site")
        if not all(value.strip() for value in (
            nas.node_ref, nas.access_server_ref, nas.capability_code, nas.source_ref
        )):
            fail("nas", ref, "missing_access_identity")
    access = {}  # subscription -> distinct nas_ref (uq_netaccess_projection_subject)
    relationships = set()
    for ref, link in index["service_links"].items():
        assignment = index["assignments"].get(link.assignment_ref)
        address = None
        if assignment is not None:
            address = (index["ipv4_addresses"].get(assignment.ipv4_address_ref)
                       or index["ipv6_addresses"].get(assignment.ipv6_address_ref))
        nas = index["nas"].get(link.nas_ref)
        if assignment is None:
            fail("service_links", ref, "missing_assignment")
        else:
            if assignment.subscription_ref != link.subscription_ref:
                fail("service_links", ref, "subscription_mismatch")
            if assignment.is_active:  # a released row's old NAS is history, not coverage
                access.setdefault(assignment.subscription_ref, set()).add(link.nas_ref)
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
    # Coverage is per active subscription, not per assignment: secondaries and
    # IPv6 rows of one service share its single access projection.
    subscriptions = {a.subscription_ref for a in index["assignments"].values()
                     if a.is_active and (a.subscription_ref or "").strip()}
    for sub in sorted(subscriptions):
        if sub not in access:
            fail("subscriptions", sub, "missing_access_relationship")
        elif len(access[sub]) > 1:
            fail("subscriptions", sub, "multiple_access_relationships")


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
