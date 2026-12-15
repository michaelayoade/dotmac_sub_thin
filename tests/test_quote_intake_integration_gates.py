"""Named, visible integration gates for quote intake (not synthetic proof).

Holds (IntakeHeld) rely on bounded relay retry with backoff, then dead-letter
and an alert; that relay behaviour is gated by kernel a110/a111, not here.
"""

import pytest


@pytest.mark.skip(
    reason=(
        "GATE customers-ensure-account-holder: concurrent first quotes for one new "
        "party can create two ACCOUNT_HOLDER accounts, after which every later "
        "intake for that party hits Customers Conflict. Needs a released Starter "
        "Customers API ensure_party_account_holder(db, scope, party_system, "
        "party_reference, account_number, display_name) -> (account, created) under "
        "a tenant+party lock, and a hosted Postgres two-session test. Sub must not "
        "serialize this itself."
    )
)
def test_concurrent_first_quotes_for_one_party_create_exactly_one_account():
    raise AssertionError("integration gate: unimplemented until Customers ships the API")
