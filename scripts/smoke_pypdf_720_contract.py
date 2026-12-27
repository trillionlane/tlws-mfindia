"""Image-local pypdf 7.2.0 check; no PDF source or database operation."""

import json
from pathlib import Path

from pypdf import _cmap
from pypdf.errors import LimitReachedError

from mfdataindia.enrichment import allocated_amc_workload, pdf_security_v3, pdf_security_v4


class _UnsplitLine(bytes):
    def split(self, *args, **kwargs):
        raise AssertionError("oversized CMap mapping was tokenized")


def _expect_rejected(operation, exception, phrase):
    try:
        operation()
    except exception as error:
        if phrase not in str(error):
            raise AssertionError("unexpected rejection") from error
    else:
        raise AssertionError("guard did not reject")


def main():
    pdf_security_v4.require_runtime()
    assert pdf_security_v4.dependency_contract()["version"] == "7.2.0"
    _expect_rejected(pdf_security_v3.require_runtime, ValueError, "exact reviewed patched pypdf")
    _expect_rejected(pdf_security_v4.reject_unallocated_source_authority, ValueError, "unallocated")
    _expect_rejected(
        lambda: allocated_amc_workload.allocation(Path(__file__).resolve().parents[1]),
        allocated_amc_workload.AllocationError,
        "ALLOCATION_DEPENDENCY_MISMATCH",
    )
    _expect_rejected(
        lambda: _cmap.parse_bfrange(
            _UnsplitLine(b"<0000> <0001> <0000>"), {-1: 1},
            [0] * (_cmap.MAPPING_DICTIONARY_SIZE_LIMIT + 1), None,
        ),
        LimitReachedError,
        "ToUnicode size limit",
    )
    _expect_rejected(
        lambda: _cmap.parse_bfchar(
            _UnsplitLine(b"<00> <00>"), {-1: 1},
            [0] * _cmap.MAPPING_DICTIONARY_SIZE_LIMIT,
        ),
        LimitReachedError,
        "ToUnicode size limit",
    )
    print(json.dumps({"pypdf_720_image_contract": "PASS", "pdf_source_enabled": False,
                      "old_allocation_retargeted": False, "provider_requests": 0,
                      "database_queries": 0, "database_writes": 0}, sort_keys=True))


if __name__ == "__main__":
    main()
