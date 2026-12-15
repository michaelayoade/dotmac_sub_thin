"""Operator load CLI: dry-run by default, no database touched."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from uuid import UUID

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "load_brand_cutover.py"
spec = importlib.util.spec_from_file_location("load_brand_cutover", SCRIPT)
assert spec and spec.loader
loader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loader)

TENANT = "00000000-0000-0000-0000-000000000001"


def test_build_report_without_completion(tmp_path: Path) -> None:
    extract = tmp_path / "extract.json"
    extract.write_text(json.dumps([{
        "id": "row-1", "scope_type": "platform", "scope_id": None,
        "brand_name": "Dotmac", "primary_color": "#112233",
    }]))
    report, plan = loader.build_report(extract, tenant_id=TENANT, resolved_path=None, change_revision="r1")
    assert plan is None
    assert report.reconciled and len(report.loadable) == 1


def test_build_report_with_completion(tmp_path: Path) -> None:
    extract = tmp_path / "extract.json"
    resolved = tmp_path / "resolved.json"
    extract.write_text(json.dumps([{
        "id": "row-1", "scope_type": "platform", "scope_id": None,
        "product_name": "Profile Product",
    }]))
    resolved.write_text(json.dumps(
        {"name": "Resolved", "primary_color": "#445566"}
    ))
    report, plan = loader.build_report(
        extract, tenant_id=TENANT, resolved_path=resolved, change_revision="r1"
    )
    assert plan is not None
    assert report.loadable[0].fields["primary_hex"] == "#445566"


def test_imported_code_manifest_is_tenant_bound(tmp_path: Path) -> None:
    import pytest

    extract = tmp_path / "extract.json"
    codes = tmp_path / "codes.json"
    extract.write_text(json.dumps([{"id": "row-1", "scope_type": "platform"}]))
    codes.write_text(json.dumps({"tenant_id": TENANT, "profile_codes": {"row-1": "old-name"}}))
    report, _ = loader.build_report(extract, tenant_id=TENANT, resolved_path=None,
                                   change_revision="r2", profile_codes_path=codes)
    assert report.loadable[0].profile_code == "old-name"
    codes.write_text(json.dumps({"tenant_id": str(UUID(int=2)), "profile_codes": {}}))
    with pytest.raises(ValueError, match="selected tenant"):
        loader.build_report(extract, tenant_id=TENANT, resolved_path=None,
                            change_revision="r2", profile_codes_path=codes)


def test_execute_refuses_unbound_imported_code_manifest(tmp_path: Path, monkeypatch, capsys) -> None:
    extract = tmp_path / "extract.json"
    codes = tmp_path / "codes.json"
    extract.write_text("[]")
    codes.write_text(json.dumps({"tenant_id": TENANT, "profile_codes": {}}))
    monkeypatch.setattr(loader.sys, "argv", ["load_brand_cutover", str(extract),
                        "--tenant-id", TENANT, "--profile-codes", str(codes), "--execute"])
    assert loader.main() == 2
    assert "manifest digest mismatch" in capsys.readouterr().err
