"""Pending portal brand cases (PD-*), as skip stubs.

Each stub names the gate that must clear before the case can be written
as a real test. Source: PORTAL-BRANDING-CASES.md section 3b (PM14
projects-0d item 3). The runnable cases live in
`test_portal_brand_contract.py` (RT-1..RT-10).

When a gate clears, replace the stub body with the real assertions and
remove the skip in the same PR; do not delete a stub to silence it.
"""

from __future__ import annotations

import pytest

GATE_BRAND_PROFILES_SUCCESSOR = "Brand Profiles successor release (tagline, fresh build with verified row) then Sub Thin repin with expected_heads -> bp_0002_tagline"
GATE_FILES = "verified dotmac-files a7 (floor kernel a98) composed TENANT with a storage provider, the S9 files wave (legacy UUIDs preserved) and a portal surface"
GATE_DOMAIN = "Michael's TenantDomain-vs-platform-mirror decision (F-2), a portal surface, and Postgres in CI or the composed rehearsal"
GATE_RENDER = "Foundation 0.4.0a2 release -> L4b render -> Sub-thin L3, plus the first-surface choice (packet step 7) and deploy #1/#2"
GATE_FLIP = (
    "the flip window: read-only check at the legacy SHA in effect before the flip"
)
GATE_ONE_EDITOR = "the flip go: legacy branding admin retired in the same one-way step"


def test_pd_t1_tagline_absent() -> None:
    """PD-T1: Tagline absent: the key is missing from the resolved brand and the page has no tagline element."""
    pytest.skip(GATE_BRAND_PROFILES_SUCCESSOR)


def test_pd_t2_tagline_blank() -> None:
    """PD-T2: Blank tagline: '' is stored but not resolved, so the lower layer or nothing shows."""
    pytest.skip(GATE_BRAND_PROFILES_SUCCESSOR)


def test_pd_t3_tagline_changed() -> None:
    """PD-T3: Changed tagline: a new command id changes the value; the same id with different content raises IdempotencyConflict."""
    pytest.skip(GATE_BRAND_PROFILES_SUCCESSOR)


def test_pd_t4_tagline_too_long() -> None:
    """PD-T4: 256-character tagline raises ProfileRefusedError before the idempotency ledger."""
    pytest.skip(GATE_BRAND_PROFILES_SUCCESSOR)


def test_pd_t5_tagline_set_and_clear() -> None:
    """PD-T5: Setting a tagline together with clear_fields=('tagline',) is refused."""
    pytest.skip(GATE_BRAND_PROFILES_SUCCESSOR)


def test_pd_t6_tagline_cleared() -> None:
    """PD-T6: Clearing removes the override and inheritance from the lower layer remains. Transform and completion map tagline instead of naming it."""
    pytest.skip(GATE_BRAND_PROFILES_SUCCESSOR)


def test_pd_f1_logo_missing() -> None:
    """PD-F1: Missing file: get_file(scope=TenantScope(T_A)) raises StoredFileNotFound; the logo is omitted and the warning is named."""
    pytest.skip(GATE_FILES)


def test_pd_f2_logo_wrong_tenant() -> None:
    """PD-F2: F_B1 requested under T_A raises StoredFileNotFound and B's bytes are never served."""
    pytest.skip(GATE_FILES)


def test_pd_f3_logo_changed() -> None:
    """PD-F3: A new file id plus a new command id changes the URL; the old file stays readable until purge."""
    pytest.skip(GATE_FILES)


def test_pd_f4_logo_purged() -> None:
    """PD-F4: download_target raises InvalidFileState and the logo is omitted without failing the page."""
    pytest.skip(GATE_FILES)


def test_pd_d1_host_resolves_own_brand() -> None:
    """PD-D1: Host A (verified TenantDomain) renders T_A's brand."""
    pytest.skip(GATE_DOMAIN)


def test_pd_d2_host_of_other_tenant() -> None:
    """PD-D2: A host bound to T_B is refused 404 by the single-tenant _allow, with no brand in the body."""
    pytest.skip(GATE_DOMAIN)


def test_pd_d3_unknown_host() -> None:
    """PD-D3: An unknown host returns 404 tenant_not_found with no brand."""
    pytest.skip(GATE_DOMAIN)


def test_pd_d4_unverified_domain() -> None:
    """PD-D4: A TenantDomain with verified_at NULL is not resolved."""
    pytest.skip(GATE_DOMAIN)


def test_pd_d5_rls_cross_tenant() -> None:
    """PD-D5: Under Postgres RLS a T_B session cannot read or activate a T_A profile by id."""
    pytest.skip(GATE_DOMAIN)


def test_pd_r1_golden_first_page() -> None:
    """PD-R1: A page rendered entirely in Sub Thin equals the saved golden fixture from an approved extract."""
    pytest.skip(GATE_RENDER)


def test_pd_r2_no_kernel_brand_leak() -> None:
    """PD-R2: Planted kernel brand.json, environment and ui_branding values never appear in the page (no second source, no second editor)."""
    pytest.skip(GATE_RENDER)


def test_pd_r3_override_via_allowlist() -> None:
    """PD-R3: BrandOverride is built through BRAND_OVERRIDE_INPUTS and the render result is_clean."""
    pytest.skip(GATE_RENDER)


def test_pd_r4_rejects_accounted() -> None:
    """PD-R4: Every rejected legacy field is accounted for: 5 semantic tones owned by tokens; tagline mapped or named."""
    pytest.skip(GATE_RENDER)


def test_pd_l1_legacy_never_calls_thin() -> None:
    """PD-L1: A read-only grep at the legacy SHA finds no Sub Thin host or client, beyond the classified dormant shadow references."""
    pytest.skip(GATE_FLIP)


def test_pd_e1_one_editor() -> None:
    """PD-E1: At the flip the legacy branding admin is retired in the same step and no Sub Thin admin opens before that."""
    pytest.skip(GATE_ONE_EDITOR)
