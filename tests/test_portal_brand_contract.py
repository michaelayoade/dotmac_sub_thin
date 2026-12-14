"""Portal brand acceptance cases RT-1..RT-10 against the LOCKED pins.

Pins under test: dotmac-kernel 0.1.0a107, dotmac-brand-profiles 0.1.0a1
(legacy-unverified: no verification row, so results are evidence about the
locked a1 bytes, not about a verified release) and dotmac-ui 0.1.0a9.

Source of the cases: PORTAL-BRANDING-CASES.md (PM14 projects-0d item 3).
Synthetic data only (RFC 2606 `.example` hosts, fixed UUIDs). DB cases use
an in-memory SQLite engine with the brand schema attached, the fixture
shape of the Starter canary `test_brand_two_brand_isolation.py`. This is
a service-level filter test: it does NOT prove Postgres RLS (see PD-D5).

Tests that characterise a1 behaviour (replay on a reused command id,
unaudited host re-point, unchecked file refs) are meant to FAIL on the
a2 repin so the repin PR must revisit them deliberately.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dotmac_brand_profiles import (
    BRAND_OVERRIDE_INPUTS,
    DISPLAY_FIELDS,
    Disposition,
    HostBindingRefusedError,
    ProfileFields,
    UpsertPlatformProfileCommand,
    UpsertTenantProfileCommand,
    activate_platform_profile,
    activate_tenant_profile,
    bind_host,
    brand_override_fields,
    module,
    resolve_by_host,
    resolve_for_tenant,
    translate_legacy_brand_values,
    upsert_platform_profile,
    upsert_tenant_profile,
    validate_brand_values,
)
from dotmac_brand_profiles.models import BrandProfile, ProfileStatus
from dotmac_kernel import audit_actions
from dotmac_kernel.audit_actions import AuditActionRegistry
from dotmac_kernel.models import Base
from dotmac_kernel.models_platform import PlatformAuditEvent
from dotmac_ui import (
    SEMANTIC_INTENTS,
    TOKEN_PREFIX,
    TOKENS,
    BrandOverride,
    render_brand_css,
)
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from sub_thin.assembly import assembly
from sub_thin.cutover.brand_profiles import apply_load_plan, transform_brand_rows

T_A = uuid.UUID("00000000-0000-0000-0000-00000000000a")
T_B = uuid.UUID("00000000-0000-0000-0000-00000000000b")
T_NONE = uuid.UUID("00000000-0000-0000-0000-00000000000c")

A = {"primary_hex": "#206a07", "accent_hex": "#06b6d4"}
B = {"primary_hex": "#7c2d12", "accent_hex": "#a21caf"}

F_A1 = "d513eafd-4b93-4be9-a749-15b93ecfe1b3"
F_A2 = "d513eafd-4b93-4be9-a749-15b93ecfe1b4"
F_B1 = "d513eafd-4b93-4be9-a749-15b93ecfe1b5"
F_MISSING = "ffffffff-4b93-4be9-a749-15b93ecfe1b3"

HOST_A = "portal-a.example"
HOST_B = "portal-b.example"

CHAIN = [("platform", None)]
SRC = Path(__file__).resolve().parents[1] / "src" / "sub_thin"

ROW: dict[str, Any] = {
    "id": "p1",
    "scope_type": "platform",
    "scope_id": None,
    "brand_name": "Alpha Net",
    "product_name": "Alpha Selfcare",
    "legal_name": "Alpha Ltd",
    "support_email": "help@alpha.example",
    "support_phone": "+2340000000001",
    "from_email": "no-reply@alpha.example",
    "from_name": "Alpha",
    "app_url": "https://portal-a.example",
    "primary_color": A["primary_hex"],
    "secondary_color": A["accent_hex"],
    "logo_url": f"/branding/assets/{F_A1}",
    "favicon_url": F_A2,
    "is_active": True,
}


# --- fixtures and helpers ---------------------------------------------------


@pytest.fixture(autouse=True)
def _audit_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install the brand module's audit vocabulary for this test only.

    The registry is process-global in the kernel, so it is set through
    monkeypatch and restored afterwards rather than left installed.
    """
    monkeypatch.setattr(
        audit_actions,
        "_active_registry",
        AuditActionRegistry.from_manifests([module]),
    )


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://",
        future=True,
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _attach(dbapi_conn: Any, _record: Any) -> None:
        # pysqlite SAVEPOINT recipe plus the module schema as an attached DB.
        dbapi_conn.isolation_level = None
        dbapi_conn.execute("ATTACH DATABASE ':memory:' AS mod_brand")

    @event.listens_for(engine, "begin")
    def _begin(conn: Any) -> None:
        conn.exec_driver_sql("BEGIN")

    keep = {
        "idempotency_records",
        "platform_idempotency_records",
        "platform_audit_events",
        "platform_admins",
        "tenants",
    }
    tables = [
        t
        for t in Base.metadata.tables.values()
        if t.schema == "mod_brand" or t.name in keep
    ]
    Base.metadata.create_all(engine, tables=tables)
    session = sessionmaker(bind=engine, autoflush=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _cmd() -> str:
    return f"cmd-{uuid.uuid4().hex[:12]}"


def _load_tenant(
    db: Session,
    tenant: uuid.UUID,
    fields: dict[str, Any],
    *,
    code: str = "default",
    activate: bool = True,
    command_id: str | None = None,
) -> uuid.UUID:
    profile_id = upsert_tenant_profile(
        db,
        UpsertTenantProfileCommand(
            command_id=command_id or _cmd(),
            tenant_id=tenant,
            scope_type="platform",
            profile_code=code,
            fields=ProfileFields(**fields),
        ),
    )
    if activate:
        activate_tenant_profile(
            db, command_id=_cmd(), tenant_id=tenant, profile_id=profile_id
        )
    return profile_id


def _load_platform(db: Session, code: str, fields: dict[str, Any]) -> uuid.UUID:
    profile_id = upsert_platform_profile(
        db,
        UpsertPlatformProfileCommand(
            command_id=_cmd(), profile_code=code, fields=ProfileFields(**fields)
        ),
    )
    activate_platform_profile(db, command_id=_cmd(), profile_id=profile_id)
    return profile_id


def _audit_count(db: Session) -> int:
    return db.execute(select(func.count()).select_from(PlatformAuditEvent)).scalar_one()


def _src_files() -> list[Path]:
    return sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)


# --- RT-1 / RT-2: existing fields ------------------------------------------


def test_rt1_transform_output_is_the_pinned_field_contract() -> None:
    """Falsifies: drift between the Sub Thin mapping and the pinned module.

    Without this the drift would surface only at `apply_load_plan` on a
    database. Every loadable key must be a real `ProfileFields` field and
    the values must pass the module's own validation.
    """
    report = transform_brand_rows([ROW], tenant_id=T_A)
    assert report.reconciled and len(report.loadable) == 1
    item = report.loadable[0]
    pinned = {f.name for f in dataclasses.fields(ProfileFields)}
    assert set(item.fields) <= pinned
    validate_brand_values(ProfileFields(**item.fields).as_dict())


def test_rt2_existing_fields_resolve_with_source_and_draft_is_invisible(
    db: Session,
) -> None:
    """Falsifies: a field lost between loader and resolution; a draft brand
    reaching customers.

    Loads through the real `apply_load_plan`. A draft (never activated)
    profile must resolve to an empty brand.
    """
    item = transform_brand_rows([ROW], tenant_id=T_A).loadable[0]

    draft_id = _load_tenant(db, T_B, dict(item.fields), activate=False)
    assert draft_id is not None
    assert dict(resolve_for_tenant(db, tenant_id=T_B, chain=CHAIN).values) == {}

    apply_load_plan(db, transform_brand_rows([ROW], tenant_id=T_A))
    resolved = resolve_for_tenant(db, tenant_id=T_A, chain=CHAIN)
    assert set(item.fields) <= set(resolved.values)
    for name, value in item.fields.items():
        assert resolved.get(name) == value, name
        assert resolved.source_of(name) == "platform", name


# --- RT-3: a changed field (finding F-1) -----------------------------------


def test_rt3a_same_command_id_with_changed_content_replays_at_a1(
    db: Session,
) -> None:
    """Falsifies: the N4 claim that re-load on change is idempotent.

    a1 characterisation: the loader command id is content-blind and a1
    stores no fingerprint, so the same id with a changed `support_email`
    replays silently and the OLD value stays. Must flip on the a2 repin,
    where the reuse raises `IdempotencyConflict`.
    """
    first = transform_brand_rows([ROW], tenant_id=T_A)
    changed = transform_brand_rows(
        [{**ROW, "support_email": "care@alpha.example"}], tenant_id=T_A
    )
    assert first.loadable[0].command_id == changed.loadable[0].command_id

    ids_first = apply_load_plan(db, first)
    ids_again = apply_load_plan(db, changed)
    assert ids_again == ids_first  # replayed, no new row
    resolved = resolve_for_tenant(db, tenant_id=T_A, chain=CHAIN)
    assert resolved.get("support_email") == "help@alpha.example"


def test_rt3b_fresh_command_id_updates_the_value(db: Session) -> None:
    """Falsifies: the claim that a changed brand can be loaded at all.

    A fresh command id updates the value in place and bumps
    `record_version`, so the content-derived id fix (RT-3c) is viable.
    """
    item = transform_brand_rows([ROW], tenant_id=T_A).loadable[0]
    profile_id = _load_tenant(
        db, T_A, dict(item.fields), code=item.profile_code, command_id="v1"
    )
    before = db.get(BrandProfile, profile_id).record_version

    updated = {**item.fields, "support_email": "care@alpha.example"}
    same_id = _load_tenant(
        db,
        T_A,
        updated,
        code=item.profile_code,
        command_id="v2",
        activate=False,
    )
    assert same_id == profile_id
    resolved = resolve_for_tenant(db, tenant_id=T_A, chain=CHAIN)
    assert resolved.get("support_email") == "care@alpha.example"
    assert db.get(BrandProfile, profile_id).record_version == before + 1


@pytest.mark.xfail(
    strict=True,
    reason=(
        "F-1 (HIGH): loader command ids are content-blind (n3-brand-{source_id}) "
        "and profile_code is a slug of brand_name, so a changed row replays and "
        "a renamed brand leaves a second ACTIVE profile (47fe3c75). Remove the "
        "xfail when the fix lands."
    ),
)
def test_rt3c_changed_row_gets_new_command_id_and_stable_code() -> None:
    """Falsifies: nondeterministic double-active profiles after a rename.

    Desired contract: a changed row yields a different command id and a
    renamed brand keeps its profile_code. Fails today, recording F-1.
    """
    v1 = transform_brand_rows([ROW], tenant_id=T_A).loadable[0]
    v2 = transform_brand_rows(
        [{**ROW, "brand_name": "Alpha Fibre", "support_email": "care@alpha.example"}],
        tenant_id=T_A,
    ).loadable[0]
    assert v1.command_id != v2.command_id
    assert v1.profile_code == v2.profile_code


# --- RT-3d: changed then renamed row, replayed (finding F-1) ----------------
#
# Missing public operation (named, not worked around): the pinned a1 module has
# no retire command (`ProfileStatus.RETIRED` exists but nothing sets it), and no
# public "list/count profiles by status". The active count is therefore read
# with a plain SELECT on `BrandProfile`, the same model RT-3b already reads.
# The "re-key" below replays what an operator re-key or the completion id
# (`...-completed-v1`) does: a fresh `command_id` on the same LoadItem.


def _active_count(db: Session, tenant: uuid.UUID) -> int:
    return db.execute(
        select(func.count())
        .select_from(BrandProfile)
        .where(
            BrandProfile.tenant_id == tenant,
            BrandProfile.scope_type == "platform",
            BrandProfile.scope_id.is_(None),
            BrandProfile.status == ProfileStatus.ACTIVE.value,
        )
    ).scalar_one()


def _rows(db: Session, tenant: uuid.UUID) -> list[tuple[str, str, int]]:
    return sorted(
        (r.profile_code, r.status, r.record_version)
        for r in db.execute(
            select(BrandProfile).where(BrandProfile.tenant_id == tenant)
        ).scalars()
    )


def _resolved(db: Session, tenant: uuid.UUID) -> dict[str, Any]:
    return dict(resolve_for_tenant(db, tenant_id=tenant, chain=CHAIN).values)


def _rekey(report: Any, suffix: str) -> Any:
    items = tuple(
        dataclasses.replace(i, command_id=f"{i.command_id}-{suffix}")
        for i in report.loadable
    )
    return dataclasses.replace(report, loadable=items)


def _rt3d_setup(db: Session) -> tuple[Any, tuple[Any, ...], dict[str, Any]]:
    """T1 loaded once through the real path, plus an untouched control T2."""
    v0 = transform_brand_rows([ROW], tenant_id=T_A)
    apply_load_plan(db, v0)
    _load_tenant(db, T_B, {"display_name": "Control", **B}, code="control")
    control = (_rows(db, T_B), _resolved(db, T_B), _active_count(db, T_B))
    assert _active_count(db, T_A) == 1
    return v0, control, dict(v0.loadable[0].fields)


def _rt3d_rows() -> tuple[dict[str, Any], dict[str, Any]]:
    changed = {**ROW, "support_email": "care@alpha.example"}
    renamed = {**changed, "brand_name": "Alpha Fibre"}
    return changed, renamed


class BrandInvariantViolation(Exception):
    """Raised ONLY by the intended-invariant helpers on a brand mismatch.

    Deliberately not an AssertionError: a strict xfail scoped to this class
    cannot mask a failed setup or T2 control check, which are plain asserts.
    """


def _assert_t2_unchanged(db: Session, control: tuple[Any, ...]) -> None:
    assert (_rows(db, T_B), _resolved(db, T_B), _active_count(db, T_B)) == control


def test_rt3d_current_behaviour_changed_then_renamed_row(db: Session) -> None:
    """Records F-1 as it behaves today; passes today, flips with the fix.

    Step 1 (content change, same source and code, real transform): the
    content-blind command id replays, so ONE active profile with ALL OLD
    field values (a stale replay, not a mixed or duplicate profile).
    Step 2 (rename, real transform): same source id, so it replays too; the
    new profile_code is never even looked up. Still one stale active.
    Step 2b (operator re-key + rename): the new slug misses the code lookup,
    a second DRAFT is inserted and activated: TWO actives, and resolution
    merges them field by field (a mixed brand). A replay of 2b is a no-op.
    T2 is byte-identical throughout.
    """
    v0, control, old = _rt3d_setup(db)
    old_rows = _rows(db, T_A)
    changed_row, renamed_row = _rt3d_rows()

    # Step 1: changed content, same source/code.
    step1 = transform_brand_rows([changed_row], tenant_id=T_A)
    assert step1.loadable[0].command_id == v0.loadable[0].command_id
    assert step1.loadable[0].profile_code == v0.loadable[0].profile_code
    assert step1.loadable[0].fields["support_email"] == "care@alpha.example"
    apply_load_plan(db, step1)
    assert _active_count(db, T_A) == 1  # currently 1: replay, no new row
    assert _rows(db, T_A) == old_rows  # record_version unchanged: not applied
    got = _resolved(db, T_A)
    for name, value in old.items():  # currently ALL fields are the old ones
        assert got.get(name) == value, name
    assert got["support_email"] == "help@alpha.example"  # stale replay
    _assert_t2_unchanged(db, control)

    # Step 2: rename, real transform (same source id).
    step2 = transform_brand_rows([renamed_row], tenant_id=T_A)
    assert step2.loadable[0].command_id == v0.loadable[0].command_id
    assert step2.loadable[0].profile_code != v0.loadable[0].profile_code
    apply_load_plan(db, step2)
    assert _active_count(db, T_A) == 1  # currently 1: still replayed
    assert _rows(db, T_A) == old_rows
    assert _resolved(db, T_A)["display_name"] == old["display_name"]
    _assert_t2_unchanged(db, control)

    # Step 2b: operator re-key (fresh command id) with the rename.
    new = step2.loadable[0].fields
    differing = {k for k, v in new.items() if old.get(k) != v}
    assert {"display_name", "support_email"} <= differing
    rekeyed = _rekey(step2, "rekey1")
    apply_load_plan(db, rekeyed)
    assert _active_count(db, T_A) == 2  # currently 2 actives after rename
    assert {c for c, s, _ in _rows(db, T_A) if s == "active"} == {
        v0.loadable[0].profile_code,
        step2.loadable[0].profile_code,
    }
    got = _resolved(db, T_A)
    for name, value in new.items():
        if name in differing:  # which brand wins is planner order: either
            assert got.get(name) in (old.get(name), value), name
        else:
            assert got.get(name) == value, name
    _assert_t2_unchanged(db, control)

    # Step 3: replay of the re-keyed load changes nothing.
    before = _rows(db, T_A)
    apply_load_plan(db, rekeyed)
    assert _rows(db, T_A) == before
    assert _active_count(db, T_A) == 2
    _assert_t2_unchanged(db, control)


def _assert_one_active_with(db: Session, new: dict[str, Any]) -> None:
    """The INTENDED invariant; the only place the xfail may be raised."""
    if _active_count(db, T_A) != 1:
        raise BrandInvariantViolation("duplicate active profiles")
    got = _resolved(db, T_A)
    for name, value in new.items():
        if got.get(name) != value:
            raise BrandInvariantViolation(f"{name}: stale or mixed")


_F1 = (
    "F-1 (HIGH): loader command ids are content-blind (n3-brand-{source_id}) "
    "and profile_code follows brand_name; a changed row replays stale and a "
    "renamed re-keyed row leaves two ACTIVE profiles (a107 models.py:232-242 "
    "claims one per scope but does not enforce it). Remove when fixed."
)


@pytest.mark.xfail(strict=True, raises=BrandInvariantViolation, reason=_F1)
def test_rt3d_reload_of_changed_and_renamed_row_leaves_one_active_profile(
    db: Session,
) -> None:
    """Falsifies: silent replay of changed content, double-active profiles
    and field-level brand mixing after a rename.

    Intended: after the change and after the rename, exactly one active
    profile whose resolved fields all equal the new content; T2 untouched.
    Only `_assert_one_active_with` may fail; the load and control checks run
    outside it, so any other error is a real failure.
    """
    _, control, _ = _rt3d_setup(db)
    changed_row, renamed_row = _rt3d_rows()

    changed = transform_brand_rows([changed_row], tenant_id=T_A)
    apply_load_plan(db, changed)
    _assert_t2_unchanged(db, control)
    _assert_one_active_with(db, dict(changed.loadable[0].fields))

    renamed = transform_brand_rows([renamed_row], tenant_id=T_A)
    apply_load_plan(db, renamed)
    _assert_t2_unchanged(db, control)
    _assert_one_active_with(db, dict(renamed.loadable[0].fields))


@pytest.mark.xfail(strict=True, raises=BrandInvariantViolation, reason=_F1)
def test_rt3d_rekeyed_rename_leaves_one_active_profile(db: Session) -> None:
    """Falsifies: a second ACTIVE profile after a re-keyed rename.

    Isolates the double-active defect from the stale-replay one: with a
    fresh command id the rename is written, and the old profile stays
    active (no retire command at a1).
    """
    _, control, _ = _rt3d_setup(db)
    _, renamed_row = _rt3d_rows()
    renamed = _rekey(transform_brand_rows([renamed_row], tenant_id=T_A), "rekey1")
    apply_load_plan(db, renamed)
    _assert_t2_unchanged(db, control)
    _assert_one_active_with(db, dict(renamed.loadable[0].fields))


# --- RT-3e: A -> B -> A on the same source and tenant (finding F-1) ---------
#
# Durable change revision: NONE reachable. The legacy row carries
# `created_at`/`updated_at` (listed in `_KNOWN`) but the transform discards
# them, and `LoadItem` has no revision/version/updated_at field; the loader
# input is therefore only {source_id, content}. Nothing durable orders
# "A (first)" before "A (restored)". The contrast key below uses a revision
# that the TEST supplies (a counter); the source does not provide one today.
# Not assumed to work: rename, retire, clearing a field (no public support
# at a1). A, B differ only in values of fields that are set on both sides.
#
# Record versions at a1: insert = 1, each changed upsert +1, each fresh
# activation +1, so a fully applied load step moves a profile by +2.


def _rt3e_rows() -> tuple[dict[str, Any], dict[str, Any]]:
    a = {**ROW}
    b = {**ROW, "support_email": "care@alpha.example", "app_url": "https://b.example"}
    return a, b


def _content_hash(item: Any) -> str:
    blob = json.dumps(dict(item.fields), sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _keyed(report: Any, key: str) -> Any:
    """Re-key every item, as RT-3d does through dataclasses.replace."""
    items = tuple(dataclasses.replace(i, command_id=key) for i in report.loadable)
    return dataclasses.replace(report, loadable=items)


def _version(db: Session, tenant: uuid.UUID) -> int:
    return max(v for _, _, v in _rows(db, tenant))


def _rt3e_control(db: Session) -> tuple[Any, ...]:
    _load_tenant(db, T_B, {"display_name": "Control", **B}, code="control")
    return (_rows(db, T_B), _resolved(db, T_B), _active_count(db, T_B))


def _assert_aba_restored(db: Session, expected: dict[str, Any], floor: int) -> None:
    """The INTENDED invariant for RT-3e; the only place its xfail may fire."""
    if _active_count(db, T_A) != 1:
        raise BrandInvariantViolation("duplicate or missing active profile")
    got = _resolved(db, T_A)
    for name, value in expected.items():
        if got.get(name) != value:
            raise BrandInvariantViolation(f"{name}: B left in place of restored A")
    if _version(db, T_A) < floor:
        raise BrandInvariantViolation("record_version did not progress")


def test_rt3e_current_behaviour_aba_through_the_real_loader(db: Session) -> None:
    """Records A -> B -> A through the real transform as it behaves today.

    The command id is `n3-brand-{source_id}` for A, B and A, so B and the
    restored A both replay: every step leaves A, active count 1, and
    record_version never moves (silent drop of B, not a false restore).
    """
    row_a, row_b = _rt3e_rows()
    control = _rt3e_control(db)
    a1 = transform_brand_rows([row_a], tenant_id=T_A)
    b = transform_brand_rows([row_b], tenant_id=T_A)
    a2 = transform_brand_rows([row_a], tenant_id=T_A)
    assert a1.loadable[0].command_id == b.loadable[0].command_id
    assert a1.loadable[0].command_id == a2.loadable[0].command_id
    expect_a = dict(a1.loadable[0].fields)

    apply_load_plan(db, a1)
    v_a = _version(db, T_A)
    assert v_a == 2  # insert + activate
    assert _active_count(db, T_A) == 1
    assert _resolved(db, T_A) == expect_a
    _assert_t2_unchanged(db, control)

    for step in (b, a2, a2):  # B, A again, identical retry of final A
        apply_load_plan(db, step)
        assert _version(db, T_A) == v_a  # no progression: all replayed
        assert _active_count(db, T_A) == 1
        assert _resolved(db, T_A) == expect_a  # B never landed
        _assert_t2_unchanged(db, control)


def test_rt3e_hazard_content_only_key_falsely_replays_first_a(db: Session) -> None:
    """Falsifies: a "just derive the id from content" fix for F-1.

    Re-keyed LoadItems use command id = hash(content). A (key kA), B (key
    kB) load and apply; the third step is A again, whose key equals the
    FIRST A's key, so upsert and activate both replay and B stays.
    """
    row_a, row_b = _rt3e_rows()
    control = _rt3e_control(db)
    plan_a = transform_brand_rows([row_a], tenant_id=T_A)
    plan_b = transform_brand_rows([row_b], tenant_id=T_A)
    key_a = f"content-{_content_hash(plan_a.loadable[0])}"
    key_b = f"content-{_content_hash(plan_b.loadable[0])}"
    assert key_a != key_b
    expect_a, expect_b = (
        dict(plan_a.loadable[0].fields),
        dict(plan_b.loadable[0].fields),
    )

    apply_load_plan(db, _keyed(plan_a, key_a))
    assert (_version(db, T_A), _resolved(db, T_A)) == (2, expect_a)
    _assert_t2_unchanged(db, control)

    apply_load_plan(db, _keyed(plan_b, key_b))
    assert (_version(db, T_A), _resolved(db, T_A)) == (4, expect_b)
    assert _active_count(db, T_A) == 1
    _assert_t2_unchanged(db, control)

    # Third step: A again. Same content hash as step 1 => replay.
    for _ in range(2):  # the second pass is the identical final retry
        apply_load_plan(db, _keyed(plan_a, key_a))
        assert _version(db, T_A) == 4  # nothing applied
        assert _active_count(db, T_A) == 1
        assert _resolved(db, T_A) == expect_b  # B remains: false replay
        _assert_t2_unchanged(db, control)


def test_rt3e_contrast_revision_key_restores_a(db: Session) -> None:
    """Contrast: a key carrying a durable change revision restores A.

    The revision here is a test-supplied counter (the source has none, see
    the block comment). Key = source id + revision; A(r1), B(r2), A(r3).
    The identical retry of r3 is a replay and changes nothing.
    """
    row_a, row_b = _rt3e_rows()
    control = _rt3e_control(db)
    plan_a = transform_brand_rows([row_a], tenant_id=T_A)
    plan_b = transform_brand_rows([row_b], tenant_id=T_A)
    expect_a, expect_b = (
        dict(plan_a.loadable[0].fields),
        dict(plan_b.loadable[0].fields),
    )

    steps = [
        (plan_a, 1, 2, expect_a),
        (plan_b, 2, 4, expect_b),
        (plan_a, 3, 6, expect_a),
    ]
    for plan, rev, version, expect in steps:
        apply_load_plan(db, _keyed(plan, f"n3-brand-p1-rev{rev}"))
        assert _version(db, T_A) == version
        assert _active_count(db, T_A) == 1
        assert _resolved(db, T_A) == expect
        _assert_t2_unchanged(db, control)

    apply_load_plan(db, _keyed(plan_a, "n3-brand-p1-rev3"))  # identical retry
    assert _version(db, T_A) == 6
    assert _resolved(db, T_A) == expect_a
    _assert_t2_unchanged(db, control)


_F1E = (
    "F-1 (HIGH): the real loader id is content-blind and the loader input has "
    "no durable change revision, so A -> B -> A through apply_load_plan never "
    "applies B or the restored A. Remove when a revision-aware id lands."
)


@pytest.mark.xfail(strict=True, raises=BrandInvariantViolation, reason=_F1E)
def test_rt3e_intended_aba_restores_a_through_the_real_loader(db: Session) -> None:
    """Intended: after B the brand is B, after the second A it is A again
    with record_version progressing, and the identical final retry is a
    no-op. Only `_assert_aba_restored` may fail; loads and the T2 control
    are plain asserts outside it, so any other error is a real failure.
    """
    row_a, row_b = _rt3e_rows()
    control = _rt3e_control(db)
    plan_a = transform_brand_rows([row_a], tenant_id=T_A)
    plan_b = transform_brand_rows([row_b], tenant_id=T_A)
    expect_a, expect_b = (
        dict(plan_a.loadable[0].fields),
        dict(plan_b.loadable[0].fields),
    )

    apply_load_plan(db, plan_a)
    _assert_t2_unchanged(db, control)
    _assert_aba_restored(db, expect_a, 2)
    apply_load_plan(db, plan_b)
    _assert_t2_unchanged(db, control)
    _assert_aba_restored(db, expect_b, 4)
    apply_load_plan(db, plan_a)
    _assert_t2_unchanged(db, control)
    _assert_aba_restored(db, expect_a, 6)
    before = _rows(db, T_A)
    apply_load_plan(db, plan_a)  # identical final retry
    assert _rows(db, T_A) == before
    _assert_t2_unchanged(db, control)


# --- RT-4: tagline today ----------------------------------------------------


@pytest.mark.parametrize(("tagline", "length"), [("Fast!", "5"), ("", "0")])
def test_rt4_tagline_named_and_absent_from_a1(tagline: str, length: str) -> None:
    """Falsifies: a silent tagline drop, or a repin that forgets to map it.

    Pin guard: `tagline` has no a1 home, so the transform names it. The
    last two asserts flip on purpose in the a2 repin PR.
    """
    report = transform_brand_rows([{**ROW, "tagline": tagline}], tenant_id=T_A)
    named = [r.to_dict() for r in report.rejects if r.field == "tagline"]
    assert len(named) == 1
    assert named[0]["disposition"] == "no_tenant_plane_home"
    assert named[0]["value_length"] == length
    assert "tagline" not in {f.name for f in dataclasses.fields(ProfileFields)}
    assert "tagline" not in DISPLAY_FIELDS


# --- RT-5: file references --------------------------------------------------


def test_rt5_module_never_checks_file_refs(db: Session) -> None:
    """Falsifies: any reliance on the module for file existence or tenancy.

    A reference to a file that does not exist, and tenant A's file stored
    on tenant B, are both stored and resolved verbatim. The module cannot
    help, so PD-F is mandatory.
    """
    _load_tenant(db, T_A, {"display_name": "A", "logo_file_ref": F_MISSING})
    _load_tenant(db, T_B, {"display_name": "B", "logo_file_ref": F_A1})
    assert (
        resolve_for_tenant(db, tenant_id=T_A, chain=CHAIN).get("logo_file_ref")
        == F_MISSING
    )
    assert (
        resolve_for_tenant(db, tenant_id=T_B, chain=CHAIN).get("logo_file_ref") == F_A1
    )


# --- RT-6: host plane (module services only) --------------------------------


def _bind(db: Session, host: str, profile_id: uuid.UUID) -> None:
    bind_host(db, command_id=_cmd(), host=host, profile_id=profile_id)


def _css_for(db: Session, host: str) -> str:
    resolved = resolve_by_host(db, host)
    assert resolved is not None
    return render_brand_css(
        BrandOverride(
            primary=resolved.get("primary_hex"), accent=resolved.get("accent_hex")
        )
    ).css


def test_rt6_host_isolation_unknown_and_unnormalised_hosts(db: Session) -> None:
    """Falsifies: cross-host bleed; a fail-open resolver; normalisation drift.

    Sub Thin does not select the PLATFORM plane; this exercises the module
    services only. Each host sees only its own values, and any host that
    is unbound or spelled differently returns None rather than a default.
    """
    pa = _load_platform(db, "alpha", {"display_name": "Alpha", **A})
    pb = _load_platform(db, "beta", {"display_name": "Beta", **B})
    _bind(db, HOST_A, pa)
    _bind(db, HOST_B, pb)

    resolved_a = resolve_by_host(db, HOST_A)
    resolved_b = resolve_by_host(db, HOST_B)
    assert resolved_a is not None and resolved_b is not None
    assert resolved_a.get("primary_hex") == A["primary_hex"]
    assert resolved_b.get("primary_hex") == B["primary_hex"]

    css_a, css_b = _css_for(db, HOST_A).lower(), _css_for(db, HOST_B).lower()
    assert css_a != css_b
    for seed in B.values():
        assert seed not in css_a
    for seed in A.values():
        assert seed not in css_b

    for host in (
        "unknown.example",
        "PORTAL-A.EXAMPLE",
        f"{HOST_A}.",
        f"{HOST_A}:443",
    ):
        assert resolve_by_host(db, host) is None, host

    with pytest.raises(HostBindingRefusedError):
        _bind(db, "Portal-A.example", pa)


def test_rt6_rebind_is_unaudited_at_a1(db: Session) -> None:
    """Falsifies: the assumption that a host re-point leaves an audit trail.

    a1 characterisation (finding F-5): re-pointing an existing host to
    another profile resolves the new brand and writes 0 platform audit
    events. Must flip when an audited re-point command exists.
    """
    pa = _load_platform(db, "alpha", {"display_name": "Alpha", **A})
    pb = _load_platform(db, "beta", {"display_name": "Beta", **B})
    _bind(db, HOST_A, pa)
    before = _audit_count(db)
    assert before > 0  # the first bind and the upserts are audited

    _bind(db, HOST_A, pb)
    resolved = resolve_by_host(db, HOST_A)
    assert resolved is not None
    assert resolved.get("primary_hex") == B["primary_hex"]
    assert _audit_count(db) == before


# --- RT-7: tenant isolation (service filter only) ---------------------------


def test_rt7_tenant_filter_isolation(db: Session) -> None:
    """Falsifies: a leak through the query filter between tenants.

    Does NOT test RLS; that is PD-D5 on Postgres. A tenant with no profile
    must resolve to an empty brand so the UI default tokens apply.
    """
    _load_tenant(db, T_A, {"display_name": "Alpha", **A})
    _load_tenant(db, T_B, {"display_name": "Beta", **B})

    a = resolve_for_tenant(db, tenant_id=T_A, chain=CHAIN)
    b = resolve_for_tenant(db, tenant_id=T_B, chain=CHAIN)
    none = resolve_for_tenant(db, tenant_id=T_NONE, chain=CHAIN)
    assert a.get("display_name") == "Alpha" and a.get("primary_hex") == A["primary_hex"]
    assert b.get("display_name") == "Beta" and b.get("primary_hex") == B["primary_hex"]
    assert dict(none.values) == {}


# --- RT-8: semantic colours stay with the UI tokens -------------------------


def test_rt8_semantic_tones_stay_with_ui_tokens() -> None:
    """Falsifies: per-tenant semantic tones creeping into the brand path.

    All 15 legacy spellings are owned by published tokens, the override
    inputs are exactly primary/accent, no rendered brand CSS declares a
    semantic token, and the published tokens still cover every intent.
    """
    keys = [
        key
        for intent in SEMANTIC_INTENTS
        for key in (
            intent,
            f"semantic_{intent}_color",
            f"brand_semantic_{intent}_color",
        )
    ]
    translation = translate_legacy_brand_values(dict.fromkeys(keys, "#00aa00"))
    assert not translation.accepted
    assert len(translation.unsupported) == 15
    assert {u.disposition for u in translation.unsupported} == {
        Disposition.OWNED_BY_PUBLISHED_TOKEN
    }

    assert set(BRAND_OVERRIDE_INPUTS.values()) == {"primary", "accent"}
    assert brand_override_fields() == {"primary", "accent"}

    css = render_brand_css(
        BrandOverride(primary=A["primary_hex"], accent=A["accent_hex"])
    ).css
    declared = re.findall(r"^\s*(--[\w-]+)\s*:", css, flags=re.MULTILINE)
    assert declared
    semantic_prefix = f"{TOKEN_PREFIX}color-semantic-"
    assert not [d for d in declared if d.startswith(semantic_prefix)]
    for intent in SEMANTIC_INTENTS:
        assert any(t.name.startswith(f"color-semantic-{intent}-") for t in TOKENS)


# --- RT-9 / RT-10: boundaries ----------------------------------------------


def test_rt9_no_brand_http_surface_and_no_legacy_imports() -> None:
    """Falsifies: a runtime dependency on legacy Sub, or a portal brand
    surface, arriving unreviewed.

    The portal PR must flip the two assembly flags and this test on
    purpose.
    """
    from sub_thin.main import app

    paths = set(app.openapi()["paths"])
    assert not [p for p in paths if "brand" in p or "settings" in p]
    assert assembly.web_enabled is False
    assert assembly.platform_surface_enabled is False

    import_app = re.compile(
        r"^\s*(?:from\s+app(?:\.\w+)*\s+import|import\s+app\b)", re.MULTILINE
    )
    banned = ("dotmac_sub_app", "sub-prod", "read_only_snapshot_session")
    for path in _src_files():
        text = path.read_text(encoding="utf-8")
        assert not import_app.search(text), path
        for needle in banned:
            assert needle not in text, (path, needle)


def test_rt10_single_brand_writer_and_no_kernel_brand_editor() -> None:
    """Falsifies: a second brand writer or kernel brand editor arriving
    quietly.

    Profile writers and `bind_host` appear only in the cutover loader, and
    nothing in `src` composes the kernel branding editor or `ui_branding`.
    """
    writer = re.compile(
        r"\b(?:upsert|activate)_(?:tenant|platform)_profile\b|\bbind_host\b"
    )
    editor = re.compile(
        r"dotmac_kernel\.branding|from\s+dotmac_kernel\s+import[^\n]*\bbranding\b"
        r"|ui_branding|features\.settings"
    )
    allowed = SRC / "cutover" / "brand_profiles.py"
    writers: set[Path] = set()
    for path in _src_files():
        text = path.read_text(encoding="utf-8")
        if writer.search(text):
            writers.add(path)
        assert not editor.search(text), path
    assert writers == {allowed}
    assert assembly.branding is None
