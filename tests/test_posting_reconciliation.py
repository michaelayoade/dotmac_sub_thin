from dataclasses import replace
from uuid import UUID

import pytest

from sub_thin.cutover.posting_reconciliation import (
    Emitted,
    Fact,
    Intake,
    Window,
    reconcile,
)

WINDOW = Window(UUID(int=1), "sub", "day-1", "NGN")
A = Fact(WINDOW, "credit", "1", "a" * 64, "b" * 64)
B = replace(A, document_id="sale", fingerprint="c" * 64, digest="d" * 64)
SOURCE = (Emitted(A, ("9",), "post"), Emitted(B, ("10",), "no_posting"))
JOURNAL = UUID(int=2)


def compare(intake=(), attempts=(), source=SOURCE, count=2, chain="e" * 64):
    def summary(rows):
        # Verify code-point order at the owner's API boundary, including "10" before "9".
        assert list(rows) == [
            ("sale", "1", B.fingerprint),
            ("credit", "1", A.fingerprint),
        ]
        return "e" * 64

    return reconcile(
        WINDOW,
        source,
        attempts,
        intake,
        expected_count=count,
        expected_chain=chain,
        summary_chain_digest=summary,
    )


def test_retry_and_lost_ack_never_become_an_extra_posting():
    result = compare([Intake(A, "posted", JOURNAL), Intake(B, "no_posting")], [B, A, A])
    assert result.counts == {"posted": 1, "no_posting": 1}
    assert result.delivery_attempts == 3
    assert result.unresolved == ()


@pytest.mark.parametrize("state", ["refused", "waiting", "received"])
def test_delivered_does_not_mean_resolved(state):
    result = compare([Intake(A, state, reason="closed_period")], [A, B])
    assert result.counts == {state: 1, "unobserved": 1}
    assert result.unresolved == (B.key, A.key)


@pytest.mark.parametrize(
    "bad",
    [
        replace(A, window=replace(WINDOW, tenant=UUID(int=3))),
        replace(A, window=replace(WINDOW, currency="USD")),
        replace(A, digest="f" * 64),
        replace(A, fingerprint="f" * 64),
        replace(A, version="2"),
        replace(A, owner="other"),
    ],
)
def test_altered_attempt_or_receipt_cannot_match(bad):
    with pytest.raises(ValueError, match="altered"):
        compare(attempts=[bad])
    with pytest.raises(ValueError, match="altered"):
        compare([Intake(bad, "posted", JOURNAL)])


@pytest.mark.parametrize(
    "receipts",
    [
        [Intake(A, "posted")],
        [Intake(A, "posted", JOURNAL)] * 2,
        [Intake(B, "posted", JOURNAL)],
        [Intake(B, "no_posting", JOURNAL)],
        [Intake(B, "unknown")],
        [Intake(A, "waiting")],
    ],
)
def test_inconsistent_receiver_snapshot_refused(receipts):
    with pytest.raises(ValueError):
        compare(receipts)


def test_duplicate_truncated_and_forged_source():
    with pytest.raises(ValueError, match="ambiguous"):
        compare(source=SOURCE + SOURCE)
    with pytest.raises(ValueError, match="summary"):
        compare(source=SOURCE[:1])
    with pytest.raises(ValueError, match="summary"):
        compare(chain="0" * 64)
