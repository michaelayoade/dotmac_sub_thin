"""Named, visible integration gates for quote intake (not synthetic proof).

Holds (IntakeHeld) rely on bounded relay retry with backoff, then dead-letter
and an alert; that relay behaviour is gated by kernel a110/a111, not here.
IntakeConfigurationError is terminal with an alert and is redriven after the
fix; it is never retried as a hold.
"""

import pytest


@pytest.mark.skip(
    reason=(
        "GATE customers-ensure-account-holder: concurrent first quotes for one new "
        "party need the Starter Customers ensure_party_account_holder (PartyHolder "
        "created/reopened, typed refusals, reopen_account), proposed in Starter PR "
        "#1244. Stays skipped until a RELEASED Customers successor exists, then "
        "needs a hosted Postgres two-session test. Sub must not serialize this "
        "itself."
    )
)
def test_concurrent_first_quotes_for_one_party_create_exactly_one_account():
    raise AssertionError("integration gate: unimplemented until Customers ships the API")
