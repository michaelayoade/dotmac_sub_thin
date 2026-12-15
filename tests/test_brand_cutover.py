"""N3 brand transform: totals reconcile, every reject is named.

Synthetic legacy-shaped rows (no production data). The invariant under
test is the N3 closure shape: extracted == loadable + row_rejected,
and no legacy value disappears without a ledger entry.
"""

from __future__ import annotations

from uuid import UUID

from sub_thin.cutover.brand_profiles import transform_brand_rows

TENANT = UUID("00000000-0000-0000-0000-000000000001")
RESELLER = "11111111-1111-1111-1111-111111111111"


def _report(rows: list[dict]):
    return transform_brand_rows(rows, tenant_id=TENANT, change_revision="r1")


def test_clean_platform_row_loads() -> None:
    report = _report([{
        "id": "row-1", "scope_type": "platform", "scope_id": None,
        "brand_name": "Dotmac", "primary_color": "#112233",
        "secondary_color": "#445566", "support_email": "help@example.io",
        "is_active": True,
    }])
    assert report.reconciled
    assert len(report.loadable) == 1 and report.rejects == ()
    item = report.loadable[0]
    assert item.profile_code.startswith("n3-") and item.activate is True
    assert item.fields["primary_hex"] == "#112233"
    assert item.fields["accent_hex"] == "#445566"


def test_semantic_tones_and_urls_are_named_field_rejects() -> None:
    report = _report([{
        "id": "row-2", "scope_type": "reseller", "scope_id": RESELLER,
        "brand_name": "Reseller One", "primary_color": "#aabbcc",
        "logo_url": "https://cdn.example/logo.png", "tagline": "Fast!",
        "metadata": {"semantic_colors": {"positive": "#00aa00"}, "misc": 1},
    }])
    assert len(report.loadable) == 1  # row loads; values do not
    by_field = {r.field: r.disposition for r in report.rejects}
    assert by_field["logo_url"] == "url_not_a_file_ref"
    assert by_field["tagline"] == "no_tenant_plane_home"
    assert by_field["semantic_positive_color"] == "owned_by_published_token"
    assert by_field["metadata.misc"] == "unsupported_metadata_key"


def test_managed_branding_asset_paths_become_file_ids() -> None:
    file_id = "d513eafd-4b93-4be9-a749-15b93ecfe1b3"
    report = _report([
        {
            "id": "managed", "scope_type": "platform", "scope_id": None,
            "brand_name": "Managed", "logo_url": f"/branding/assets/{file_id}",
            "dark_logo_url": file_id,
            "favicon_url": "/branding/assets/not-a-uuid",
        },
        {
            "id": "static", "scope_type": "platform", "scope_id": None,
            "brand_name": "Static", "logo_url": "/static/logo.png",
        },
    ])
    managed = report.loadable[0]
    assert managed.fields["logo_file_ref"] == file_id
    assert managed.fields["dark_logo_file_ref"] == file_id
    by_source_field = {
        (r.source_id, r.field): r.disposition for r in report.rejects
    }
    assert by_source_field[("managed", "favicon_url")] == "url_not_a_file_ref"
    assert by_source_field[("static", "logo_url")] == "url_not_a_file_ref"


def test_invalid_hex_and_accent_only_rows_reject() -> None:
    report = _report([
        {"id": "bad-hex", "scope_type": "platform", "scope_id": None,
         "brand_name": "Bad", "primary_color": "not-a-color"},
        {"id": "accent-only", "scope_type": "platform", "scope_id": None,
         "brand_name": "Accent", "secondary_color": "#445566"},
    ])
    assert report.loadable == () and report.row_rejected == 2
    assert {r.disposition for r in report.rejects} == {"invalid_brand_values"}


def test_scope_and_duplicate_and_unknown_are_named() -> None:
    report = _report([
        {"id": "ok", "scope_type": "platform", "scope_id": None,
         "brand_name": "Same Name", "surprise_field": "x"},
        {"id": "ok", "scope_type": "reseller", "scope_id": RESELLER,
         "brand_name": "Same Name"},
        {"id": "bad-scope", "scope_type": "organization", "scope_id": None,
         "brand_name": "No Scope"},
    ])
    assert report.reconciled and report.extracted == 3
    assert len(report.loadable) == 1 and report.row_rejected == 2
    dispositions = {(r.source_id, r.disposition) for r in report.rejects}
    assert ("ok", "unknown_legacy_field") in dispositions
    assert ("ok", "invalid_source_identity") in dispositions
    assert ("bad-scope", "invalid_scope") in dispositions
    totals = report.to_dict()["totals"]
    assert totals == {
        "extracted": 3, "loadable": 1, "row_rejected": 2,
        "field_rejects": 3, "reconciled": True,
    }


def test_revision_and_source_identity_are_required() -> None:
    for row, disposition in (
        ({"id": "one", "scope_type": "platform"}, "missing_change_revision"),
        ({"scope_type": "platform", "updated_at": "r1"}, "invalid_source_identity"),
    ):
        report = transform_brand_rows([row], tenant_id=TENANT)
        assert report.reconciled and report.row_rejected == 1
        assert report.loadable == ()
        assert report.rejects[0].disposition == disposition


def test_same_names_have_distinct_stable_source_codes() -> None:
    rows = [{"id": source, "scope_type": "platform", "brand_name": "Same"}
            for source in ("first", "second")]
    report = _report(rows)
    assert len(report.loadable) == 2
    assert len({i.profile_code for i in report.loadable}) == 2
    assert not report.rejects


def test_revision_payload_and_tenant_namespace_command_keys() -> None:
    row = {"id": "one", "scope_type": "platform", "brand_name": "Name",
           "updated_at": "r1"}
    first = transform_brand_rows([row], tenant_id=TENANT).loadable[0]
    retry = transform_brand_rows([dict(reversed(list(row.items())))], tenant_id=TENANT).loadable[0]
    changed = transform_brand_rows([{**row, "brand_name": "Renamed"}], tenant_id=TENANT).loadable[0]
    restored = transform_brand_rows([row], tenant_id=TENANT, change_revision="r3").loadable[0]
    other = transform_brand_rows([row], tenant_id=UUID(int=2)).loadable[0]
    assert first == retry
    assert first.profile_code == changed.profile_code == restored.profile_code
    assert len({i.command_id for i in (first, changed, restored, other)}) == 4
    assert other.profile_code != first.profile_code
    assert first.to_dict()["change_revision"] == "r1"


def test_imported_code_map_is_one_to_one() -> None:
    import pytest

    for codes in ({"a": "same", "b": "same"}, {"a": "INVALID"}):
        with pytest.raises(ValueError, match="profile code map"):
            transform_brand_rows([], tenant_id=TENANT, profile_codes=codes)


def test_partial_imported_code_map_is_rejected() -> None:
    report = transform_brand_rows(
        [{"id": "unmapped", "scope_type": "platform", "updated_at": "r1"}],
        tenant_id=TENANT, profile_codes={"other": "existing-code"},
    )
    assert report.row_rejected == 1 and not report.loadable
    assert report.rejects[0].disposition == "missing_imported_code"
