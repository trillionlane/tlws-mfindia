"""Closed DEV174 model-free composition. No credentials, provider or publication."""

import hashlib
import json
from collections import Counter, defaultdict
from .source_observations import kotak_page, union_pages

ROSTER_SHA = "cf7e8afd0adb63cc1a39bebb573ec9621ee7e1d66e26558ae9ff4fb4e7c7a020"
INDEX_SHA = "716dba3cf751a7aaf2fad7d8da2dbe34b1a191bb25b27c9431a8acde735d83d1"
KOTAK_TEXT_SHA = "fd9464da885256df7b4def2406a6b70e94b1a1e5bf77dda2232b17edef355ae5"
UNION_TEXT_SHA = "24ccc88b7d18086b602612efb8ccece2832b1d5b6ee7b7c4fd31e501771822d7"
KOTAK_PDF = "f61dfb6e4fa6b5f63c3785d18b44d7b7fc50630be6f96983dedc0f694d142462"
UNION_PDF = "0904ffb21ebc305f29f1a34079df3201aa59b7c9951b037a9bbab9c4f7450d04"
FIELDS = (
    "market_cap_mix",
    "benchmark_tiers",
    "stated_investment_horizon",
    "portfolio_concentration",
    "stated_portfolio_construction",
)
ALIASES = {
    "stated_investment_horizon": "stated_horizon",
    "stated_portfolio_construction": "selection_method",
}


def _load(raw, pin, cap):
    if type(raw) is not bytes or len(raw) > cap or hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError("COMBINED_ENROLLED_INPUT_DIFFERS")
    return json.loads(raw)


def prepare(roster_raw, index_raw, kotak_raw, union_raw):
    roster = _load(roster_raw, ROSTER_SHA, 33554432)
    index = _load(index_raw, INDEX_SHA, 16777216)
    if (
        roster["dataset_version"] != 174
        or index["dataset_version"] != 174
        or len(roster["rows"]) != 14364
        or len({r["code"] for r in roster["rows"]}) != 14364
    ):
        raise ValueError("COMBINED_CENSUS_DIFFERS")
    if (
        hashlib.sha256(kotak_raw).hexdigest() != KOTAK_TEXT_SHA
        or hashlib.sha256(union_raw).hexdigest() != UNION_TEXT_SHA
    ):
        raise ValueError("COMBINED_PAGE_DIFFERS")
    observations = {
        KOTAK_PDF: kotak_page(
            kotak_raw,
            expected_text_sha256=KOTAK_TEXT_SHA,
            original_pdf_sha256=KOTAK_PDF,
            physical_page=8,
            publisher_edition="2026-10",
            exact_heading="KOTAK LARGE CAP FUND",
        ),
        UNION_PDF: union_pages(
            union_raw,
            expected_text_sha256=UNION_TEXT_SHA,
            original_pdf_sha256=UNION_PDF,
            publisher_edition="2026-11",
        ),
    }
    source_codes = {
        KOTAK_PDF: {114457, 114458, 120152, 120153},
        UNION_PDF: {153109, 153110, 153111, 153112},
    }
    code_rows = {r["code"]: r for r in roster["rows"]}
    for pdf, codes in source_codes.items():
        selected = [code_rows[c] for c in codes]
        if (
            any(r["mapping_state"] != "FAMILY_VERIFIED" for r in selected)
            or len({r["family_id"] for r in selected}) != 1
        ):
            raise ValueError("COMBINED_FAMILY_DIFFERS")
    reuse = {r["code"]: (n, len(r["tags"])) for n, r in enumerate(index["funds"])}
    rows = []
    states = Counter()
    by_plan = defaultdict(Counter)
    by_source = defaultdict(Counter)
    for code, row in sorted(code_rows.items()):
        if set(row["fields"]) != set(FIELDS):
            raise ValueError("COMBINED_FIELD_COVERAGE")
        source = next((pdf for pdf, codes in source_codes.items() if code in codes), None)
        slots = []
        for field in FIELDS:
            facts = [
                dict(v)
                for v in observations.get(source, [])
                if v["field"] == ALIASES.get(field, field)
            ]
            state = "HOLD_" + row["fields"][field]["state"]
            if facts:
                state = (
                    "CANDIDATE_SOURCE_FACTS"
                    if all(v["status"] == "candidate" for v in facts)
                    else "HOLD_FIELD_DATE"
                )
            slots.append({"field": field, "status": state, "observations": facts})
            states[state] += 1
            by_plan[row["plan_type"]][state] += 1
            by_source[source or "OTHER_OR_UNAVAILABLE"][state] += 1
        pos, count = reuse.get(code, (None, 0))
        rows.append(
            {
                "code": code,
                "plan": row["plan_type"],
                "family_id": row["family_id"],
                "mapping_state": row["mapping_state"],
                "slots": slots,
                "reuse_index_sha256": INDEX_SHA,
                "reuse_index_position": pos,
                "existing_supported_count": count,
                "accepted_tags_modified": False,
            }
        )
    # Source identity/byte-qualified page inputs only. No model contract/spend/token admission.
    pages = [
        {"pdf_sha256": KOTAK_PDF, "page": 8, "edition": "2026-10", "text_sha256": KOTAK_TEXT_SHA},
        *[
            {
                "pdf_sha256": UNION_PDF,
                "page": p,
                "edition": "2026-11",
                "text_sha256": hashlib.sha256(
                    union_raw.decode().split("\f")[p - 29].encode()
                ).hexdigest(),
            }
            for p in (29, 30)
        ],
    ]
    return {
        "format": "mfdata-t8-combined-model-free-v1",
        "rows": rows,
        "summary": {
            "codes": len(rows),
            "slots": sum(states.values()),
            "states": dict(states),
            "by_plan": {k: dict(v) for k, v in by_plan.items()},
            "by_source": {k: dict(v) for k, v in by_source.items()},
            "supported_existing_references": sum(r["existing_supported_count"] for r in rows),
            "source_qualified_page_inputs": len(pages),
            "executable_model_requests": 0,
            "model_admission_hold": "No reviewed request/token/spend contract; 1310 hints are not admitted",
        },
        "source_page_inputs": pages,
        "publication_permitted": False,
        "provider_calls": 0,
    }
