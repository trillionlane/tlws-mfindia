"""The traffic fix has one closed exact-byte historical inverse."""

import hashlib
from pathlib import Path
import subprocess

import pytest

from tag_deploy_traffic_history import BASE, NAV_CONTINUITY, ROOT, before_issuer_binding, manifest, previous
from pypdf72_source_history import previous as before_pypdf72

PG_TEST = "tests/test_nav_family_continuity_postgres.py"
PG_PARENT = "2d747b021e434c00ea6f2f7cbc3b70612bdebac3"
PG_PARENT_BLOB = "72b3c57fa4b5f41f09067a61703845ee25ef4f6e"
PG_PARENT_SHA256 = "d41c7cb8dcb1885e3705d6ee54026960ae861cf43820ab5f88cdecafa8649eb5"
PG_CURRENT_SHA256 = "dcb7d169b2c674f4ad4a10da9a9646667f94bd368c2cb436dd94d52d8c491de1"


def restore_pr247_pg_test(name: str, data: bytes) -> bytes:
    """Remove only the reviewed whole-file PostgreSQL test successor."""
    if name != PG_TEST:
        return data
    digest = hashlib.sha256(data).hexdigest()
    if digest == PG_PARENT_SHA256:
        return data
    assert digest == PG_CURRENT_SHA256, name
    blob = subprocess.check_output(
        ["git", "rev-parse", f"{PG_PARENT}:{PG_TEST}"], cwd=ROOT, text=True
    ).strip()
    assert blob == PG_PARENT_BLOB
    restored = subprocess.check_output(["git", "show", f"{PG_PARENT}:{PG_TEST}"], cwd=ROOT)
    assert hashlib.sha256(restored).hexdigest() == PG_PARENT_SHA256
    return restored


def test_exact_modified_files_restore_to_tag04_main() -> None:
    rows = manifest()
    assert set(rows) == {
        ".github/workflows/deploy-dev.yml",
        ".github/workflows/refresh-nav-dev.yml",
        "scripts/build_fund_family.py",
        "scripts/provision_dev_infra.sh",
        "scripts/refresh_daily_v2.py",
        "scripts/smoke_private_api.py",
        "src/mfdataindia/jobs/nav_continuity.py",
        "src/mfdataindia/tagging/policy.py",
        "src/mfdataindia/tagging/store.py",
        "uv.lock",
        "tests/pypdf_patch_preservation.py",
        "tests/test_dataset_source_changes.py",
        "tests/test_dev_reader_compatibility_history.py",
        "tests/test_fund_tag_api_postgres.py",
        "tests/test_fund_tagging.py",
        "tests/test_fund_tagging_postgres.py",
        "tests/test_fund_values_postgres.py",
        "tests/test_nav_family_continuity_postgres.py",
        "tests/test_pypdf_patch_preservation.py",
        "tests/test_pypdf_security_20261030.py",
        "tests/test_private_deployment.py",
        "tests/test_private_smoke.py",
        "tests/test_release_admission.py",
        "tests/test_reader_execution_source.py",
        "tests/test_ro01_current_authority.py",
    }
    for name, row in rows.items():
        current = (ROOT / name).read_bytes()
        parent = restore_pr247_pg_test(name, before_pypdf72(ROOT / name, current))
        assert hashlib.sha256(before_issuer_binding(name, parent)).hexdigest() == row["current_sha256"]
        restored = previous(name, parent)
        assert hashlib.sha256(restored).hexdigest() == row["previous_sha256"]


def test_unlisted_external_and_tampered_bytes_fail_closed(tmp_path: Path) -> None:
    arbitrary = b"unchanged"
    assert previous("README.md", arbitrary) is arbitrary
    assert previous(tmp_path / "outside", arbitrary) is arbitrary
    with pytest.raises(AssertionError):
        previous(".github/workflows/deploy-dev.yml", arbitrary)
    with pytest.raises(AssertionError):
        previous(NAV_CONTINUITY, (ROOT / NAV_CONTINUITY).read_bytes() + b"\n")
    assert restore_pr247_pg_test("README.md", arbitrary) is arbitrary
    assert restore_pr247_pg_test(PG_TEST, (ROOT / PG_TEST).read_bytes()) == subprocess.check_output(
        ["git", "show", f"{PG_PARENT}:{PG_TEST}"], cwd=ROOT
    )
    with pytest.raises(AssertionError):
        restore_pr247_pg_test(PG_TEST, (ROOT / PG_TEST).read_bytes() + b"\n")
    with pytest.raises(AssertionError):
        previous("scripts/refresh_daily_v2.py", (ROOT / "scripts/refresh_daily_v2.py").read_bytes() + b"\n")


def test_manifest_base_is_exact_tag04_main() -> None:
    assert BASE == "3741d683c78447cc9f53890625b449f709423406"
