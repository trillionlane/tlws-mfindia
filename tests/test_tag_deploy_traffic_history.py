"""The traffic fix has one closed exact-byte historical inverse."""

import hashlib
from pathlib import Path

import pytest

from tag_deploy_traffic_history import BASE, NAV_CONTINUITY, ROOT, before_issuer_binding, manifest, previous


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
        assert hashlib.sha256(before_issuer_binding(name, current)).hexdigest() == row["current_sha256"]
        restored = previous(name, current)
        assert hashlib.sha256(restored).hexdigest() == row["previous_sha256"]


def test_unlisted_external_and_tampered_bytes_fail_closed(tmp_path: Path) -> None:
    arbitrary = b"unchanged"
    assert previous("README.md", arbitrary) is arbitrary
    assert previous(tmp_path / "outside", arbitrary) is arbitrary
    with pytest.raises(AssertionError):
        previous(".github/workflows/deploy-dev.yml", arbitrary)
    with pytest.raises(AssertionError):
        previous(NAV_CONTINUITY, (ROOT / NAV_CONTINUITY).read_bytes() + b"\n")
    with pytest.raises(AssertionError):
        previous("scripts/refresh_daily_v2.py", (ROOT / "scripts/refresh_daily_v2.py").read_bytes() + b"\n")


def test_manifest_base_is_exact_tag04_main() -> None:
    assert BASE == "3741d683c78447cc9f53890625b449f709423406"
