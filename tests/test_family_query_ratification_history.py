"""The current performance and DEV config delta has one finite parent inverse."""

import hashlib
from pathlib import Path

import pytest

from family_query_ratification_history import FILES, ROOT, previous
from pypdf_patch_preservation import restore_pypdf_parent
from pypdf72_source_history import previous as pypdf72_previous


def test_exact_successor_bytes_restore_to_admitted_parent():
    assert set(FILES) == {
        ".github/workflows/deploy-dev.yml",
        "scripts/private_read_invokers_dev.sh",
        "src/mfdataindia/api/queries.py",
        "src/mfdataindia/review/reader_policy_source_version.py",
        "src/mfdataindia/review/core_permission_spec.py",
        "src/mfdataindia/review/core_access_metadata_spec.py",
        "src/mfdataindia/review/core_access_metadata_spec_v2.py",
        "src/mfdataindia/review/core_permission_controller.py",
        "src/mfdataindia/review/core_access_metadata_controller.py",
        "src/mfdataindia/review/core_access_metadata_controller_v2.py",
        "tests/ci_manual_full_v2_preservation.py",
        "tests/nav_history_header_preservation.py",
        "tests/test_nav_history_header_preservation.py",
        "tests/test_fl03_wif_baseline.py",
        "tests/pypdf_patch_preservation.py",
        "tests/tag_deploy_traffic_history.py",
        "tests/test_manual_full_v2_preservation.py",
        "tests/test_paged_facts_scope.py",
        "tests/test_private_deployment.py",
        "tests/test_private_read_invokers.py",
    }
    for name, (successor_sha, parent_sha) in FILES.items():
        raw = pypdf72_previous(ROOT / name, (ROOT / name).read_bytes())
        assert hashlib.sha256(raw).hexdigest() == successor_sha
        assert hashlib.sha256(previous(ROOT / name, raw)).hexdigest() == parent_sha


@pytest.mark.parametrize("name", [
    ".github/workflows/deploy-dev.yml",
    "scripts/private_read_invokers_dev.sh",
])
def test_tampered_successor_cannot_enter_historical_chain(name):
    path = ROOT / name
    with pytest.raises(AssertionError):
        restore_pypdf_parent(path, path.read_bytes() + b"\n# unreviewed")
    assert previous(Path("/private/tmp/outside"), b"unrelated") == b"unrelated"


def test_tampered_query_bytes_are_never_restored_to_the_reviewed_parent():
    name = "src/mfdataindia/api/queries.py"
    path = ROOT / name
    tampered = path.read_bytes() + b"\n# unreviewed"
    assert previous(path, tampered) == tampered
