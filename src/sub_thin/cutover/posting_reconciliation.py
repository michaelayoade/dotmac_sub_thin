"""Read-only comparison of one Billing export and Accounting intake snapshot.

Adapters must supply the same scoped, closed window on both sides. Rows here
are normalized evidence, not the wire protocol. Never infer posting from a
delivery acknowledgment. Consume only verified producer and receiver data.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from uuid import UUID

_HEX = re.compile(r"[0-9a-f]{64}")
_STATES = {"received", "waiting", "refused", "posted", "no_posting"}


@dataclass(frozen=True)
class Window:
    tenant: UUID
    deployment: str
    reference: str
    currency: str


@dataclass(frozen=True)
class Fact:
    window: Window
    document_id: str
    version: str
    fingerprint: str
    digest: str
    owner: str = "billing"
    document_kind: str = "accounting_fact"

    @property
    def key(self) -> tuple[str, str]:
        return self.document_id, self.version


@dataclass(frozen=True)
class Emitted:
    fact: Fact
    sequence: tuple[str, ...]
    disposition: str


@dataclass(frozen=True)
class Intake:
    fact: Fact
    state: str
    journal_id: UUID | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Reconciliation:
    counts: dict[str, int]
    delivery_attempts: int
    unresolved: tuple[tuple[str, str], ...]


def reconcile(
    window: Window,
    emitted: Iterable[Emitted],
    attempts: Iterable[Fact],
    intake: Iterable[Intake],
    *,
    expected_count: int,
    expected_chain: str,
    summary_chain_digest: Callable[[Iterable[tuple[str, str, str]]], str],
) -> Reconciliation:
    """Use the pinned Billing summary function, never a parallel digest algorithm.

    Attempts are per transmission. Intake is the current snapshot, one row
    per source identity. A missing receiver row can be an unacknowledged
    retry, so classify it as unobserved, never as proof of non-delivery.
    """
    if (
        not isinstance(window.tenant, UUID)
        or not window.deployment.strip()
        or not window.reference.strip()
        or not re.fullmatch("[A-Z]{3}", window.currency)
    ):
        raise ValueError("invalid window")
    if (
        type(expected_count) is not int
        or expected_count < 0
        or not _HEX.fullmatch(expected_chain)
    ):
        raise ValueError("invalid source controls")
    source = {}
    sequences = set()
    for row in emitted:
        fact = row.fact
        if (
            fact.window != window
            or fact.owner != "billing"
            or fact.document_kind != "accounting_fact"
            or not fact.document_id.strip()
            or not fact.version.strip()
            or not _HEX.fullmatch(fact.digest)
            or not _HEX.fullmatch(fact.fingerprint)
            or row.disposition not in {"post", "opening", "no_posting"}
        ):
            raise ValueError("invalid source fact")
        if not row.sequence or not all(isinstance(v, str) and v for v in row.sequence):
            raise ValueError("invalid sequence")
        if fact.key in source or row.sequence in sequences:
            raise ValueError("ambiguous source population")
        source[fact.key] = row
        sequences.add(row.sequence)
    ordered = sorted(source.values(), key=lambda row: row.sequence)
    if (
        len(source) != expected_count
        or summary_chain_digest(
            (row.fact.document_id, row.fact.version, row.fact.fingerprint)
            for row in ordered
        )
        != expected_chain
    ):
        raise ValueError("source population differs from summary")

    def match(fact: Fact) -> Emitted:
        if fact.key not in source or source[fact.key].fact != fact:
            raise ValueError("foreign or altered fact")
        return source[fact.key]

    attempt_count = 0
    for fact in attempts:
        match(fact)
        attempt_count += 1

    seen = {}
    for receipt in intake:
        row = match(receipt.fact)
        if receipt.fact.key in seen:
            raise ValueError("multiple current intake rows")
        if receipt.state not in _STATES:
            raise ValueError("invalid intake state")
        if (
            (receipt.state == "posted" and not isinstance(receipt.journal_id, UUID))
            or (receipt.state != "posted" and receipt.journal_id is not None)
            or (row.disposition == "no_posting" and receipt.state == "posted")
        ):
            raise ValueError("inconsistent journal evidence")
        if (
            receipt.state in {"refused", "waiting"}
            and not (receipt.reason or "").strip()
        ):
            raise ValueError("missing exception reason")
        seen[receipt.fact.key] = receipt.state

    counts = Counter()
    unresolved = []
    for row in ordered:
        key = row.fact.key
        state = seen.get(key, "unobserved")
        counts[state] += 1
        if state not in {"posted", "no_posting"}:
            unresolved.append(key)
    return Reconciliation(dict(counts), attempt_count, tuple(unresolved))
