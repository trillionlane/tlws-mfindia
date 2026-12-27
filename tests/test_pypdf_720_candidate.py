"""Provider-free qualification of the proposed pypdf CMap security repair.

This does not admit any PDF source or retarget the existing allocation.
"""

from importlib.metadata import version
from pathlib import Path
import hashlib
import subprocess
import tomllib

import pytest
from pypdf import _cmap
from pypdf.errors import LimitReachedError

from mfdataindia.enrichment import pdf_security_v3, pdf_security_v4
from mfdataindia.review.policy import fingerprint
from pypdf72_source_history import BASE, FILES, ROOT, previous


class UnsplitLine(bytes):
    def split(self, *args, **kwargs):
        raise AssertionError("oversized CMap line was tokenized")


def test_candidate_version_is_exact():
    assert version("pypdf") == "7.2.0"


def test_bfrange_rejects_full_mapping_before_tokenization():
    with pytest.raises(LimitReachedError, match="ToUnicode size limit"):
        _cmap.parse_bfrange(UnsplitLine(b"<0000> <0001> <0000>"), {-1: 1},
                            [0] * (_cmap.MAPPING_DICTIONARY_SIZE_LIMIT + 1), None)


def test_bfchar_rejects_excess_mapping_before_tokenization():
    with pytest.raises(LimitReachedError, match="ToUnicode size limit"):
        _cmap.parse_bfchar(UnsplitLine(b"<00> <00>"), {-1: 1},
                           [0] * _cmap.MAPPING_DICTIONARY_SIZE_LIMIT)


def test_exact_new_artifacts_are_locked_and_old_contract_is_not_relabelled():
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())
    lock = tomllib.loads((root / "uv.lock").read_text())
    package = next(item for item in lock["package"] if item["name"] == "pypdf")
    assert "pypdf==7.2.0" in project["project"]["dependencies"]
    assert package["version"] == pdf_security_v4.PYPDF_VERSION
    assert package["wheels"][0]["hash"] == "sha256:" + pdf_security_v4.WHEEL_SHA256
    assert package["sdist"]["hash"] == "sha256:" + pdf_security_v4.SDIST_SHA256
    assert pdf_security_v3.dependency_contract()["version"] == "6.21.4"
    assert pdf_security_v3.dependency_contract() != pdf_security_v4.dependency_contract()
    successor = pdf_security_v4.dependency_contract()
    assert successor["advisories"] == [
        *pdf_security_v3.dependency_contract()["advisories"],
        "GHSA-vxwm-8m4v-3m2w",
    ]
    assert successor["previous_contract_sha256"] == fingerprint(pdf_security_v3.dependency_contract())


def test_new_contract_is_dormant_and_old_runtime_fails_closed(monkeypatch):
    pdf_security_v4.require_runtime()
    with pytest.raises(ValueError, match="unallocated"):
        pdf_security_v4.reject_unallocated_source_authority()
    with pytest.raises(ValueError, match="exact reviewed patched pypdf"):
        pdf_security_v3.require_runtime()
    monkeypatch.setattr(pdf_security_v4, "version", lambda _: "6.21.4")
    with pytest.raises(ValueError, match="7.2.0 runtime"):
        pdf_security_v4.require_runtime()


def test_read_service_deployment_does_not_retarget_frozen_pdf_job():
    workflow = (ROOT / ".github/workflows/deploy-dev.yml").read_text()
    assert "tlws-mf-official-facts-refresh-dev" not in workflow
    assert "official-amc-dev-workload-v1" not in workflow


def test_both_image_gates_check_current_security_and_reject_old_allocation():
    workflow = (ROOT / ".github/workflows/verify.yml").read_text()
    step = workflow.split("      - name: Verify pypdf 7.2.0 security and frozen PDF allocation in both images\n", 1)[1].split("      - name: Verify packaged read-only core plan worker binding\n", 1)[0]
    assert step.count("/app/scripts/smoke_pypdf_720_contract.py") == 2
    assert "smoke_pdf_security_compatibility_v3.py" not in step
    assert "smoke_allocated_amc_workload.py" not in step
    smoke = (ROOT / "scripts/smoke_pypdf_720_contract.py").read_text()
    assert "allocated_amc_workload.allocation" in smoke
    assert "parse_bfrange" in smoke and "parse_bfchar" in smoke


def test_new_admission_checks_every_binding_independently():
    body = {"extractor_version": "7.2.0", "engine_hash": "e" * 64,
            "policy_hash": "p" * 64, "pages": []}
    extraction = {**body, "extraction_hash": fingerprint(body)}
    assert pdf_security_v4.admit_extraction(
        extraction, dependency=pdf_security_v4.dependency_contract(),
        engine_hash="e" * 64, policy_hash="p" * 64) == extraction
    with pytest.raises(ValueError, match="contract"):
        pdf_security_v4.admit_extraction(
            extraction, dependency=pdf_security_v3.dependency_contract(),
            engine_hash="e" * 64, policy_hash="p" * 64)
    for key, value, reason in (
        ("extractor_version", "6.21.4", "extractor version"),
        ("engine_hash", "x" * 64, "engine"),
        ("policy_hash", "x" * 64, "policy"),
        ("extraction_hash", "x" * 64, "self-hash"),
    ):
        changed = {**extraction, key: value}
        if key != "extraction_hash":
            changed["extraction_hash"] = fingerprint({k: v for k, v in changed.items() if k != "extraction_hash"})
        with pytest.raises(ValueError, match=reason):
            pdf_security_v4.admit_extraction(
                changed, dependency=pdf_security_v4.dependency_contract(),
                engine_hash="e" * 64, policy_hash="p" * 64)


def test_exact_current_source_inverse_preserves_all_thirty_one_parent_bytes():
    assert BASE == "9b45d83bcb6249654b7dd9d0557db717f80daf52"
    assert set(FILES) == {
        ".github/workflows/verify.yml", "tests/ci_standard_preservation.py",
        "tests/ci_manual_full_v2_preservation.py",
        "tests/test_manual_full_v2_preservation.py",
        "tests/test_family_query_ratification_history.py",
        "tests/test_ci_build_supply.py",
        "tests/test_dev_reader_compatibility_history.py",
        "tests/test_factsheet_reader.py",
        "tests/test_factsheet_vertex_diagnostics.py",
        "tests/test_hdfc_review_pilot.py",
        "tests/test_ingestion_workload.py",
        "tests/test_kotak_current_workload.py",
        "tests/test_nav_history_header_preservation.py",
        "tests/test_uti_book_pdf.py",
        "tests/nav_history_header_preservation.py",
        "pyproject.toml", "uv.lock", "tests/test_allocated_amc_workload.py",
        "tests/test_dependency_security_20261024.py", "tests/test_factsheet_targeted.py",
        "tests/test_factsheet_targeted_runtime.py", "tests/test_factsheet_vertex.py",
        "tests/test_factsheet_vertex_dev.py", "tests/test_filelock_security_20261205.py",
        "tests/test_local_factsheets.py", "tests/test_local_factsheets_kotak.py",
        "tests/test_local_factsheets_sbi_benchmark.py", "tests/test_pdf_security_compatibility.py",
        "tests/pypdf_patch_preservation.py",
        "tests/test_pypdf_security_20261030.py", "tests/test_tag_deploy_traffic_history.py",
    }
    for name, (current_sha, parent_sha) in FILES.items():
        raw = (ROOT / name).read_bytes()
        parent = subprocess.check_output(["git", "show", f"{BASE}:{name}"], cwd=ROOT)
        assert hashlib.sha256(raw).hexdigest() == current_sha
        assert hashlib.sha256(parent).hexdigest() == parent_sha
        assert previous(ROOT / name, raw) == parent
        assert previous(ROOT / name, raw + b"\n# tamper") == raw + b"\n# tamper"
