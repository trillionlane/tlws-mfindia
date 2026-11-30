"""Synthetic provider-free tests for the pure occurrence matching seam."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from mfdataindia.nse import contract as c, route_match
from mfdataindia.nse.schema import HEADERS44


FIXTURE = Path(__file__).parent / "fixtures" / "nse_route_match" / "cases.json"


def inputs():
    fixture = json.loads(FIXTURE.read_text())
    variants = []
    for source in fixture["variants"]:
        variant = {**source, "match_scope": "IN_SCOPE"}
        variant["variant_key"] = route_match.canonical_variant_key(variant)
        variants.append(variant)
    occurrences = []
    for source in fixture["occurrences"]:
        fields = dict.fromkeys(HEADERS44, "")
        fields.update(source["fields"])
        occurrences.append({**source, "fields": fields})
    snapshot = {
        "snapshot_id": fixture["snapshot_id"],
        "source_sha256": fixture["source_sha256"],
        "headers": list(HEADERS44),
        "occurrences": occurrences,
    }
    canonical = {
        "source_sha256": fixture["canonical_source_sha256"],
        "variants": variants,
    }
    issuers = {
        "snapshot_id": fixture["snapshot_id"],
        "source_sha256": fixture["source_sha256"],
        "policy_sha256": fixture["issuer_policy_sha256"],
        "issuers": fixture["issuers"],
    }
    return snapshot, canonical, issuers


def test_multiplicity_and_literal_duplicates_remain_distinct():
    result = route_match.assess(*inputs())
    first, second = result["assessments"][:2]
    assert first["state"] == second["state"] == "CONFIRMED"
    assert first["confirmed_link"] == second["confirmed_link"]
    assert first["occurrence"]["row_ordinal"] == 1
    assert second["occurrence"]["row_ordinal"] == 2
    assert first["occurrence"]["unique_sr_no_literal"] == "7"
    assert second["occurrence"]["unique_sr_no_literal"] == "7"
    assert result["counts"]["confirmed_links"] == 2
    assert result["counts"]["confirmed_variants"] == 1


def test_optional_name_plan_option_and_suffix_signals_never_override_exact_gates():
    result = route_match.assess(*inputs())
    exact = result["assessments"][0]
    assert exact["state"] == "CONFIRMED"
    assert exact["candidate_signals"]["plan_literals"] == ["DIRECT"]
    assert exact["candidate_signals"]["option_literals"] == ["IDCW"]
    assert exact["candidate_signals"]["scheme_code_suffix_signals"]["idcw_payout"]
    cross_amc = result["assessments"][3]
    assert cross_amc["state"] == "HELD"
    assert cross_amc["reason"] == "EXACT_ISIN_ONLY_CROSS_ISSUER"
    assert len(cross_amc["candidate_witnesses"]) == 1
    assert cross_amc["confirmed_link"] is None


def test_issuer_hold_unknown_sif_and_slot_ambiguity_fail_closed():
    result = route_match.assess(*inputs())
    held, ambiguous, unknown, sif = (result["assessments"][index] for index in (2, 4, 5, 6))
    assert (held["state"], held["reason"]) == ("HELD", "ISSUER_HELD")
    assert len(held["candidate_witnesses"]) == 1
    assert (ambiguous["state"], ambiguous["reason"]) == (
        "HELD",
        "AMBIGUOUS_EXACT_VARIANT_OR_SLOT_WITNESSES",
    )
    assert [row["matched_isin_slot"] for row in ambiguous["candidate_witnesses"]] == [
        "DIV_REINVEST",
        "GROWTH_OR_DIV_PAYOUT",
    ]
    assert (unknown["state"], unknown["reason"]) == ("HELD", "ISSUER_REFERENCE_MISSING")
    assert (sif["state"], sif["reason"]) == ("HELD", "ISSUER_EXCLUDED")
    assert all(row["confirmed_link"] is None for row in (held, ambiguous, unknown, sif))


def test_all_44_fields_and_candidate_witnesses_are_preserved():
    snapshot, canonical, issuers = inputs()
    result = route_match.assess(snapshot, canonical, issuers)
    assert len(result["assessments"]) == len(snapshot["occurrences"]) == 7
    for source, assessment in zip(snapshot["occurrences"], result["assessments"]):
        assert assessment["fields"] == source["fields"]
        assert list(assessment["fields"]) == list(HEADERS44)
        assert len(assessment["fields"]) == 44
        assert assessment["transaction_eligibility"] == "NOT_ESTABLISHED"
        assert assessment["runtime_activation"] == "NOT_EVALUATED"
    assert result["counts"]["candidate_witness_links"] == 7
    assert result["counts"]["unlinked_variants"] == 3


def test_result_is_byte_deterministic_and_input_scope_is_pinned():
    args = inputs()
    assert c.canonical(route_match.assess(*args)) == c.canonical(route_match.assess(*deepcopy(args)))

    bad = deepcopy(args)
    bad[0]["occurrences"][0], bad[0]["occurrences"][1] = (
        bad[0]["occurrences"][1],
        bad[0]["occurrences"][0],
    )
    with pytest.raises(c.ImportError, match="ROUTE_OCCURRENCE_ORDER_INVALID"):
        route_match.assess(*bad)

    bad = deepcopy(args)
    bad[2]["source_sha256"] = "4" * 64
    with pytest.raises(c.ImportError, match="ISSUER_REFERENCE_SCOPE_DIFFERS"):
        route_match.assess(*bad)

    bad = deepcopy(args)
    del bad[0]["occurrences"][0]["fields"]["OPEN/CLOSE ENDED SCHEME"]
    with pytest.raises(c.ImportError, match="ROUTE_FIELDS_INVALID"):
        route_match.assess(*bad)


def test_competing_exact_variants_retain_witnesses_but_never_multiply_winners():
    snapshot, canonical, issuers = inputs()
    competing = deepcopy(canonical["variants"][0])
    competing.update(amfi_scheme_code=1009, durable_family_id="family-competing")
    competing["variant_key"] = route_match.canonical_variant_key(competing)
    canonical["variants"].append(competing)
    result = route_match.assess(snapshot, canonical, issuers)
    first = result["assessments"][0]
    assert first["state"] == "HELD"
    assert first["reason"] == "AMBIGUOUS_EXACT_VARIANT_OR_SLOT_WITNESSES"
    assert len(first["candidate_witnesses"]) == 2
    assert first["confirmed_link"] is None
    assert not any(link["occurrence"]["row_ordinal"] == 1 for link in result["confirmed_links"])


def test_in_scope_variant_without_isin_is_retained_only_as_unlinked():
    snapshot, canonical, issuers = inputs()
    no_isin = deepcopy(canonical["variants"][0])
    no_isin.update(
        amfi_scheme_code=1010,
        durable_family_id="family-no-isin",
        isin_growth_or_div_payout=None,
        isin_div_reinvest=None,
    )
    no_isin["variant_key"] = route_match.canonical_variant_key(no_isin)
    canonical["variants"].append(no_isin)
    result = route_match.assess(snapshot, canonical, issuers)
    unlinked = {row["variant_key"]: row["reason"] for row in result["unlinked_variants"]}
    assert unlinked[no_isin["variant_key"]] == "NO_EXACT_SOURCE_ISIN_WITNESS"
    assert not any(row["variant_key"] == no_isin["variant_key"] for row in result["confirmed_links"])
