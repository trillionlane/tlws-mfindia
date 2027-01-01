import json
import pytest
from mfdataindia.tagging import batch


def inputs():
    doc = {
        "page": 2,
        "edition": "2026-11-30",
        "exact_codes": [101],
        "fields": {
            "stated_horizon": [
                {
                    "value": "5",
                    "unit": "YEARS",
                    "reporting_date": "2026-11-30",
                    "kind": "stated",
                    "quote": "5 years",
                }
            ],
            "selection_method": [
                {
                    "value": "quality",
                    "unit": "LITERAL",
                    "reporting_date": "2026-11-30",
                    "kind": "stated",
                    "quote": "quality selection 2026-11-30",
                }
            ],
        },
    }
    raw = json.dumps(doc).encode()
    claims = [
        {
            "code": 101,
            "field": f,
            "source_sha256": batch.digest(raw),
            "page": 2,
            "edition": "2026-11-30",
            "scope": "code",
        }
        for f in doc["fields"]
    ]
    return doc, raw, claims


def test_fields_independent_complete_and_deterministic():
    _, raw, claims = inputs()
    r = batch.prepare([101, 102], [raw], claims)
    assert r["slots"] == 10 and sum(x["status"] == "candidate" for x in r["rows"]) == 2
    assert not r["publication_permitted"] and r == batch.prepare([102, 101], [raw], claims)


@pytest.mark.parametrize("bad", ["date", "holdings", "family", "duplicate", "page"])
def test_single_field_rejection_retains_other(bad):
    doc, raw, claims = inputs()
    if bad == "date":
        doc["fields"]["stated_horizon"][0]["reporting_date"] = None
    if bad == "holdings":
        doc["fields"]["stated_horizon"][0]["kind"] = "holdings"
    if bad == "family":
        claims[0]["scope"] = "family"
    if bad == "page":
        claims[0]["page"] = 3
    raw = json.dumps(doc).encode()
    for a in claims:
        a["source_sha256"] = batch.digest(raw)
    if bad == "duplicate":
        claims.insert(0, dict(claims[0]))
    r = batch.prepare([101], [raw], claims)
    rows = {x["field"]: x for x in r["rows"]}
    assert rows["stated_horizon"]["status"] == "held"
    assert rows["selection_method"]["status"] == "candidate"


def test_conflicting_source_is_held():
    doc, raw, claims = inputs()
    doc["fields"]["stated_horizon"][0].update(value="7", quote="7 years")
    other = json.dumps(doc).encode()
    extra = dict(claims[0], source_sha256=batch.digest(other))
    rows = batch.prepare([101], [raw, other], claims + [extra])["rows"]
    assert next(r for r in rows if r["field"] == "stated_horizon")["status"] == "held"


def test_equivalent_evidence_key_does_not_overwrite():
    _, raw, claims = inputs()
    first = batch.prepare([101], [raw], claims)
    keys = [r["evidence_key"] for r in first["rows"]]
    replay = batch.prepare([101], [raw], claims, existing=keys)
    assert not any(r["existing_equivalent"] for r in replay["rows"])
    assert replay["accepted_tags_unchanged"] and replay["tags_published"] == 0


@pytest.mark.parametrize(
    "bad", ["bool_page", "bool_code", "wrong_unit", "substring", "same_doc_conflict"]
)
def test_reviewer_adverse_values_hold_only_one_field(bad):
    doc, _, claims = inputs()
    v = doc["fields"]["stated_horizon"][0]
    if bad == "bool_page":
        doc["page"] = True
        claims[0]["page"] = 1
        # The independent field uses a separate valid source below.
    elif bad == "bool_code":
        doc["exact_codes"] = [True, 101]
    elif bad == "wrong_unit":
        v["unit"] = "PERCENT"
    elif bad == "substring":
        v["quote"] = "50 years"
    else:
        v["quote"] = "5 years or 10 years"
        doc["fields"]["stated_horizon"].append(dict(v, value="10"))
    _, good, good_claims = inputs()
    raw = json.dumps(doc).encode()
    claims[0]["source_sha256"] = batch.digest(raw)
    result = batch.prepare(
        [101], [raw, good] if raw != good else [raw], [claims[0], good_claims[1]]
    )
    rows = {r["field"]: r for r in result["rows"]}
    assert rows["stated_horizon"]["status"] == "held"
    assert rows["selection_method"]["status"] == "candidate"


@pytest.mark.parametrize("bad", ["negative_witness", "decimal_precision"])
def test_signed_tokens_and_exact_decimal_conflicts(bad):
    from decimal import localcontext

    doc, _, claims = inputs()
    v = doc["fields"]["stated_horizon"][0]
    if bad == "negative_witness":
        v["quote"] = "-5 years"
    else:
        v.update(
            value="5.00000000000000000000000000001",
            quote="5.00000000000000000000000000001 years; 5.00000000000000000000000000002 years",
        )
        doc["fields"]["stated_horizon"].append(dict(v, value="5.00000000000000000000000000002"))
    _, good, good_claims = inputs()
    raw = json.dumps(doc).encode()
    claims[0]["source_sha256"] = batch.digest(raw)
    with localcontext() as ctx:
        ctx.prec = 3
        result = batch.prepare([101], [raw, good], [claims[0], good_claims[1]])
    rows = {r["field"]: r for r in result["rows"]}
    assert rows["stated_horizon"]["status"] == "held"
    assert rows["selection_method"]["status"] == "candidate"


@pytest.mark.parametrize("quote", ["−5 years", "1,005 years", "1,5 years", "－5 years", "–5 years"])
def test_unsupported_numeric_prefix_does_not_become_positive_suffix(quote):
    doc, _, claims = inputs()
    doc["fields"]["stated_horizon"][0]["quote"] = quote
    _, good, good_claims = inputs()
    raw = json.dumps(doc).encode()
    claims[0]["source_sha256"] = batch.digest(raw)
    result = batch.prepare([101], [raw, good], [claims[0], good_claims[1]])
    rows = {r["field"]: r for r in result["rows"]}
    assert rows["stated_horizon"]["status"] == "held"
    assert rows["selection_method"]["status"] == "candidate"


@pytest.mark.parametrize(
    "quote", ["1\u202f005 years", "− 5 years", "1 005 years", "1\u00a0005 years"]
)
def test_maximal_numeric_expression_cannot_match_suffix(quote):
    doc, _, claims = inputs()
    doc["fields"]["stated_horizon"][0]["quote"] = quote
    _, good, good_claims = inputs()
    raw = json.dumps(doc).encode()
    claims[0]["source_sha256"] = batch.digest(raw)
    rows = {
        r["field"]: r
        for r in batch.prepare([101], [raw, good], [claims[0], good_claims[1]])["rows"]
    }
    assert rows["stated_horizon"]["status"] == "held"
    assert rows["selection_method"]["status"] == "candidate"


@pytest.mark.parametrize("quote,expected", [("1，005 years", "held"), ("for 5 years", "candidate")])
def test_unicode_punctuation_and_prose_numeric_boundary(quote, expected):
    doc, _, claims = inputs()
    doc["fields"]["stated_horizon"][0]["quote"] = quote
    _, good, good_claims = inputs()
    raw = json.dumps(doc).encode()
    claims[0]["source_sha256"] = batch.digest(raw)
    rows = {
        r["field"]: r
        for r in batch.prepare([101], [raw, good], [claims[0], good_claims[1]])["rows"]
    }
    assert rows["stated_horizon"]["status"] == expected
    assert rows["selection_method"]["status"] == "candidate"


@pytest.mark.parametrize("quote", ["⅕ years", "1٫5 years", "1٬005 years"])
def test_non_ascii_numeric_witness_is_held(quote):
    doc, _, claims = inputs()
    doc["fields"]["stated_horizon"][0]["quote"] = quote
    _, good, good_claims = inputs()
    raw = json.dumps(doc).encode()
    claims[0]["source_sha256"] = batch.digest(raw)
    rows = {
        r["field"]: r
        for r in batch.prepare([101], [raw, good], [claims[0], good_claims[1]])["rows"]
    }
    assert rows["stated_horizon"]["status"] == "held"
    assert rows["selection_method"]["status"] == "candidate"


def test_semantic_reuse_preserves_bytes_and_holds_difference():
    from mfdataindia.tagging import policy, semantic_reuse

    value = "REGULAR"
    record = {
        "snapshot_id": "a" * 64,
        "code": 101,
        "dimension": "plan",
        "state": "supported",
        "reason": "SUPPORTED_IDENTITY_OBSERVATION",
        "tag_id": policy.digest({"version": policy.VERSION, "dimension": "plan", "value": value}),
        "value": value,
        "family_id": None,
        "mapping_state": "FAMILY_MISSING",
        "currency": "not_certified",
        "basis": "observed_database_identity",
        "in_scope": True,
        "as_of": "2026-11-30",
        "evidence_hash": "b" * 64,
        "policy_version": policy.VERSION,
    }
    raw = json.dumps(record, indent=2).encode()
    kw = dict(
        captured_sha256=batch.digest(raw),
        snapshot_id="a" * 64,
        code=101,
        dimension="plan",
        value=value,
        source_date="2026-11-30",
        policy_version=policy.VERSION,
    )
    reused = semantic_reuse.compare_record(raw, **kw)
    assert reused["status"] == "reused" and reused["accepted_raw"] is raw
    for key, other in [
        ("snapshot_id", "c" * 64),
        ("code", 102),
        ("dimension", "option"),
        ("value", "DIRECT"),
        ("source_date", "2026-10-31"),
        ("policy_version", "wrong"),
    ]:
        changed = dict(kw, **{key: other})
        result = semantic_reuse.compare_record(raw, **changed)
        assert result["status"] == "held-difference" and result["accepted_raw"] == raw
    with pytest.raises(ValueError):
        semantic_reuse.compare_record(raw + b" ", **kw)


def test_full_census_subset_direct_only_and_ambiguity():
    from test_fund_tagging import row
    from mfdataindia.tagging import policy

    census = [
        row(code=101, plan_type="DIRECT"),
        row(code=102, group_key=None, family_id=None, durable_family_id=None),
    ]
    prepared = policy.prepare(census)
    receipt = {k: prepared[k] for k in ("catalogue_census_hash", "family_projection_hash")}
    result = batch.prepare([101], [], [], census=census, census_receipt=receipt)
    assert result["excluded_census_codes"] == [102] and result["slots"] == 5
    assert all(r["family_id"] is None for r in result["rows"])
    assert not result["publication_receipt_verified"]
    with pytest.raises(ValueError):
        batch.prepare([101], [], [], census=census)
    ambiguous = [row(code=101), row(code=102, amc_id=2, plan_type="DIRECT")]
    prepared = policy.prepare(ambiguous)
    receipt = {k: prepared[k] for k in ("catalogue_census_hash", "family_projection_hash")}
    result = batch.prepare([101, 102], [], [], census=ambiguous, census_receipt=receipt)
    assert all(r["family_id"] is None for r in result["rows"])


def test_retained_layout_components_edition_and_field_dates():
    from mfdataindia.tagging.source_observations import kotak_page

    text = (
        "KOTAK LARGE CAP FUND\nLarge Cap 80.00%\nMid Cap 10.00%\nSmall Cap 5.00%\n"
        "Debt & Money Market 5.00%\nNifty 100 TRI (Tier 1)\nNifty 50 TRI (Tier 2)\n"
        "Ideal Investments Horizon\n5 years & above\nData as on 30th September, 2026 unless otherwise stated"
    )
    raw = text.encode()
    kw = dict(
        expected_text_sha256=batch.digest(raw),
        original_pdf_sha256="f61dfb6e4fa6b5f63c3785d18b44d7b7fc50630be6f96983dedc0f694d142462",
        physical_page=8,
        publisher_edition="2026-10",
        exact_heading="KOTAK LARGE CAP FUND",
    )
    rows = kotak_page(raw, **kw)
    assert len(rows) == 7 and sum(r["status"] == "candidate" for r in rows) == 4
    assert len({r["dimension"] for r in rows if r["field"] == "market_cap_mix"}) == 4
    assert all(r["reporting_date"] is None for r in rows if r["field"] != "market_cap_mix")
    assert all(r["publisher_edition"] == "2026-10" and not r["publication_permitted"] for r in rows)
    with pytest.raises(ValueError):
        kotak_page(raw + b"x", **kw)


def test_source_extraction_bad_pins_stop_before_process(tmp_path, monkeypatch):
    from mfdataindia.tagging.source_observations import extract_registered_page
    import subprocess

    original = tmp_path / "source.pdf"
    original.write_bytes(b"synthetic-only")
    tool = tmp_path / "tool"
    tool.write_bytes(b"synthetic-tool")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("must not start"))
    with pytest.raises(ValueError):
        extract_registered_page(
            original,
            expected_pdf_sha256="a" * 64,
            page=8,
            tool=tool,
            expected_tool_sha256="b" * 64,
            expected_text_sha256="c" * 64,
        )


@pytest.mark.parametrize(
    "bad", ["heading_suffix", "edition", "partial_cap", "oversize_cap", "duplicate_cap"]
)
def test_kotak_profile_reviewer_adversaries(bad):
    from mfdataindia.tagging.source_observations import kotak_page

    text = (
        "KOTAK LARGE CAP FUND\nLarge Cap 80.00%\nMid Cap 10.00%\nSmall Cap 5.00%\n"
        "Debt & Money Market 5.00%\nNifty 100 TRI (Tier 1)\nNifty 50 TRI (Tier 2)\n"
        "Ideal Investments Horizon\n5 years & above\nData as on 30th September, 2026 unless otherwise stated"
    )
    edition = "2026-10"
    if bad == "heading_suffix":
        text = text.replace("KOTAK LARGE CAP FUND", "KOTAK LARGE CAP FUND WRONG")
    if bad == "edition":
        edition = "2027-01"
    if bad == "partial_cap":
        text = text.replace("Mid Cap 10.00%\n", "")
    if bad == "oversize_cap":
        text = text.replace("Large Cap 80.00%", "Large Cap 333.00%")
    if bad == "duplicate_cap":
        text += "\nLarge Cap 80.00%"
    raw = text.encode()
    kw = dict(
        expected_text_sha256=batch.digest(raw),
        original_pdf_sha256="f61dfb6e4fa6b5f63c3785d18b44d7b7fc50630be6f96983dedc0f694d142462",
        physical_page=8,
        publisher_edition=edition,
        exact_heading="KOTAK LARGE CAP FUND",
    )
    if bad in ("heading_suffix", "edition"):
        with pytest.raises(ValueError):
            kotak_page(raw, **kw)
    else:
        rows = kotak_page(raw, **kw)
        assert not any(r["field"] == "market_cap_mix" for r in rows)
        assert any(r["field"] == "stated_horizon" and r["status"] == "held-date" for r in rows)


def test_caller_self_hashed_subset_is_not_family_authority():
    from test_fund_tagging import row
    from mfdataindia.tagging import semantic_reuse, policy

    census = [row(code=101)]
    p = policy.prepare(census)
    with pytest.raises(ValueError, match="FULL_CENSUS_AUTHORITY_UNAVAILABLE"):
        semantic_reuse.bind_census(
            census,
            catalogue_census_hash=p["catalogue_census_hash"],
            family_projection_hash=p["family_projection_hash"],
            captured_raw=json.dumps({"dataset_version": 174, "rows": census}).encode(),
        )


def test_kotak_extra_precision_cannot_round_to_total():
    from mfdataindia.tagging.source_observations import kotak_page

    raw = (
        "KOTAK LARGE CAP FUND\nLarge Cap 80.00000000000000000000000000001%\n"
        "Mid Cap 10.00%\nSmall Cap 5.00%\nDebt & Money Market 5.00%\n"
        "Nifty 100 TRI (Tier 1)\nIdeal Investments Horizon\n5 years & above\n"
        "Data as on 30th September, 2026 unless otherwise stated"
    ).encode()
    rows = kotak_page(
        raw,
        expected_text_sha256=batch.digest(raw),
        original_pdf_sha256="f61dfb6e4fa6b5f63c3785d18b44d7b7fc50630be6f96983dedc0f694d142462",
        physical_page=8,
        publisher_edition="2026-10",
        exact_heading="KOTAK LARGE CAP FUND",
    )
    assert not any(r["field"] == "market_cap_mix" for r in rows)
    assert {r["field"] for r in rows} == {"benchmark_tiers", "stated_horizon"}
    assert all(r["status"] == "held-date" for r in rows)


def test_unenrolled_full_capture_cannot_make_reuse_index():
    from mfdataindia.tagging.semantic_reuse import compact_reuse_index

    with pytest.raises(ValueError, match="TAG_CAPTURE_AUTHORITY_UNAVAILABLE"):
        compact_reuse_index(b'{"funds":[]}')


def test_compact_capture_semantic_match_and_duplicate_dimension(monkeypatch):
    from test_fund_tagging import row
    from mfdataindia.tagging import policy, semantic_reuse as reuse

    prepared = policy.prepare([row(code=101)])
    records = prepared["assessments"]
    for record in records:
        record["snapshot_id"] = reuse.CURRENT_TAG_SNAPSHOT
    from collections import Counter

    capture = {
        "dataset_version": 174,
        "policy_version": policy.VERSION,
        "snapshot_id": reuse.CURRENT_TAG_SNAPSHOT,
        "funds": [{"code": 101, "state": "found", "assessments": records}],
        "assessment_counts": dict(Counter(r["state"] for r in records)),
    }
    raw = json.dumps(capture).encode()
    monkeypatch.setattr(reuse, "CURRENT_TAG_CAPTURE_SHA256", batch.digest(raw))
    monkeypatch.setattr(reuse, "CAPTURE_FUNDS", 1)
    index = reuse.compact_reuse_index(raw)
    assert len(index["funds"]) == 1 and not index["publication_permitted"]
    proposal = {"code": 101, "dimension": "plan", "value": "REGULAR", "source_date": "2026-10-31"}
    assert reuse.reuse_from_capture(raw, [proposal])[0]["status"] == "reused"
    assert raw == json.dumps(capture).encode()
    records[1] = dict(records[0])
    bad = json.dumps(capture).encode()
    monkeypatch.setattr(reuse, "CURRENT_TAG_CAPTURE_SHA256", batch.digest(bad))
    with pytest.raises(ValueError, match="TAG_CAPTURE_DIMENSIONS_DIFFERS"):
        reuse.compact_reuse_index(bad)


def test_union_fund_column_and_unknown_table_date():
    from mfdataindia.tagging.source_observations import union_pages

    raw = (
        "Union Active Momentum Fund\nNAV as on 30 November 2026\n"
        "Market Cap Category  Union Active  Nifty 500  Top 5 Overweight  Top 5 Underweight\n"
        "Large Cap 10.00% 90.00%\nMid Cap 20.00% 5.00%\nSmall Cap 60.00% 5.00%\n"
        "Top 10 Holdings 25.00% 30.00%\nNo. of Stocks 40 500\nWtd Avg Market Capitalisation 1 2\f"
        "Union Active Momentum Fund\nselected, weighted and rebalanced using synthetic rules.\f"
    ).encode()
    kw = dict(
        expected_text_sha256=batch.digest(raw),
        original_pdf_sha256="0904ffb21ebc305f29f1a34079df3201aa59b7c9951b037a9bbab9c4f7450d04",
        publisher_edition="2026-11",
    )
    rows = union_pages(raw, **kw)
    assert len(rows) == 6 and all(
        r["reporting_date"] is None and r["status"] == "held-date" for r in rows
    )
    assert rows[0]["value"] == "10.00" and rows[0]["benchmark_value_not_fund"] == "90.00"
    with pytest.raises(ValueError):
        union_pages(raw + b"x", **kw)


@pytest.mark.parametrize("bad", ["outside_row", "bad_benchmark", "duplicate_header", "nifty5000"])
def test_union_table_boundary_and_benchmark_bounds(bad):
    from mfdataindia.tagging.source_observations import union_pages

    header = "Market Cap Category  Union Active  Nifty 500  Top 5 Overweight  Top 5 Underweight"
    rows = "Large Cap 10.00% 90.00%\nMid Cap 20.00% 5.00%\nSmall Cap 60.00% 5.00%\n"
    outside = ""
    if bad == "outside_row":
        rows = rows.replace("Large Cap 10.00% 90.00%\n", "")
        outside = "Large Cap 10.00% 90.00%\n"
    if bad == "bad_benchmark":
        rows = rows.replace("90.00%", "999.00%")
    if bad == "duplicate_header":
        header += "\n" + header
    if bad == "nifty5000":
        header = header.replace("Nifty 500", "Nifty 5000")
    raw = (
        "Union Active Momentum Fund\n"
        + outside
        + header
        + "\n"
        + rows
        + "Top 10 Holdings 25.00% 30.00%\nNo. of Stocks 40 500\nWtd Avg Market Capitalisation 1 2\f"
        "Union Active Momentum Fund\nselected, weighted and rebalanced using synthetic rules.\f"
    ).encode()
    kw = dict(
        expected_text_sha256=batch.digest(raw),
        original_pdf_sha256="0904ffb21ebc305f29f1a34079df3201aa59b7c9951b037a9bbab9c4f7450d04",
        publisher_edition="2026-11",
    )
    output = union_pages(raw, **kw)
    assert not any(r.get("dimension") == "Large Cap" for r in output)
    assert any(r["field"] == "selection_method" and r["status"] == "held-date" for r in output)


def test_combined_requires_enrolled_private_inputs():
    from mfdataindia.tagging.combined_batch import prepare

    with pytest.raises(ValueError, match="COMBINED_ENROLLED_INPUT_DIFFERS"):
        prepare(b'{"rows":[]}', b"{}", b"fake", b"fake")


def test_model_page_contract_tokens_spent_and_field_isolation(monkeypatch):
    from decimal import Decimal
    from mfdataindia.tagging import model_admission as model

    monkeypatch.setattr(model, "ENROLLED_SPEND_DECISION_SHA256", "d" * 64)

    page = {
        "pdf_sha256": "a" * 64,
        "page": 1,
        "edition": "2026-11",
        "text": "5 years; quality selection 2026-11-30",
        "text_sha256": batch.digest(b"5 years; quality selection 2026-11-30"),
        "codes": [101],
        "family_id": "synthetic",
        "scheme_label": "Synthetic Fund",
        "mapping_state": "FAMILY_VERIFIED",
        "operation_id": "t8-new-source-only",
        "unresolved_fields": ["stated_investment_horizon", "stated_portfolio_construction"],
        "policy_version": "synthetic",
        "taxonomy_version": "synthetic",
    }
    prepared = model._prepare_page(page, trusted_page_sha256=model.sha(model.canonical(page)))
    body = json.loads(prepared["generation_raw"])
    prompt = json.loads(body["contents"][0]["parts"][0]["text"])
    assert prompt["source"] == {"scheme_label": "Synthetic Fund", "text": page["text"]}
    assert set(prompt) == {"source", "response_contract"}
    for key in ("family_id", "codes", "operation_id", "policy_version", "taxonomy_version"):
        assert key not in body["contents"][0]["parts"][0]["text"]
    changed = dict(page, operation_id="t8-other-private-binding")
    other = model._prepare_page(changed, trusted_page_sha256=model.sha(model.canonical(changed)))
    assert other["generation_raw"] == prepared["generation_raw"]
    assert other["page_key"] != prepared["page_key"]
    config = json.loads(prepared["generation_raw"])["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "MINIMAL"}
    assert "temperature" not in config
    assert "thinkingBudget" not in config["thinkingConfig"]
    assert config["maxOutputTokens"] == 512
    assert (
        prepared["count_raw"] != prepared["generation_raw"]
        and not prepared["live_execution_authorized"]
    )
    ledger = model.AdmissionLedger()
    ledger.reserve_count(prepared)
    with pytest.raises(ValueError):
        ledger.reserve_count(prepared)
    with pytest.raises(ValueError):
        ledger.admit_generation(
            prepared, counted_tokens=8001, max_cost=Decimal("1"), spend_decision_sha256="d" * 64
        )
    with pytest.raises(ValueError):
        ledger.admit_generation(
            prepared, counted_tokens=1, max_cost=Decimal("1"), spend_decision_sha256="d" * 64
        )
    reply = {
        "stated_investment_horizon": {
            "status": "supported",
            "facts": [
                {
                    "dimension": "minimum",
                    "role": "stated",
                    "value": "5",
                    "unit": "YEARS",
                    "reporting_date": None,
                    "quote": "5 years",
                }
            ],
        },
        "stated_portfolio_construction": {
            "status": "supported",
            "facts": [
                {
                    "dimension": "selection",
                    "role": "stated",
                    "value": "quality",
                    "unit": "LITERAL",
                    "reporting_date": "2026-11-30",
                    "quote": "quality selection 2026-11-30",
                }
            ],
        },
    }
    output = model.assess_fields(page, reply)
    assert output["stated_investment_horizon"]["status"] == "held"
    assert output["stated_portfolio_construction"]["status"] == "held"


def test_model_public_route_requires_enrolled_sources_and_exact_proposed_cost():
    from mfdataindia.tagging import model_admission as model
    from decimal import Decimal

    with pytest.raises(ValueError):
        model.prepare_enrolled_pages(b"{}", b"{}", b"fake", b"fake")
    assert model.proposed_token_cost(3) == Decimal("0.011040")
    assert model.proposed_token_cost(0) == 0


def test_model_private_intents_cannot_retry_or_resume(tmp_path, monkeypatch):
    from decimal import Decimal
    from mfdataindia.tagging import model_admission as model

    monkeypatch.setattr(model, "ENROLLED_SPEND_DECISION_SHA256", "d" * 64)

    prepared = {"page_key": "a" * 64, "count_sha256": "b" * 64, "generation_sha256": "c" * 64}
    ledger = model.PrivateIntentLedger(tmp_path / "ledger")
    ledger.reserve_count(prepared)
    ledger.admit_generation(
        prepared, counted_tokens=8000, max_cost=Decimal("0.01"), spend_decision_sha256="d" * 64
    )
    ledger.finish(prepared, usage_tokens=512)
    assert len(list((tmp_path / "ledger").glob("*.json"))) == 5
    with pytest.raises(FileExistsError):
        model.PrivateIntentLedger(tmp_path / "ledger").reserve_count(prepared)
    with pytest.raises(FileExistsError):
        ledger.finish(prepared, usage_tokens=512)


@pytest.mark.parametrize("tokens", [True, 8001, -1, 0])
def test_model_token_invalid_is_spent_not_retryable(tokens, monkeypatch):
    from decimal import Decimal
    from mfdataindia.tagging import model_admission as model

    monkeypatch.setattr(model, "ENROLLED_SPEND_DECISION_SHA256", "d" * 64)

    p = {"page_key": "a" * 64}
    ledger = model.AdmissionLedger()
    ledger.reserve_count(p)
    with pytest.raises(ValueError):
        ledger.admit_generation(
            p, counted_tokens=tokens, max_cost=Decimal("1"), spend_decision_sha256="d" * 64
        )
    with pytest.raises(ValueError):
        ledger.reserve_count(p)


def test_model_operating_stop_and_output_cap(monkeypatch):
    from decimal import Decimal
    from mfdataindia.tagging import model_admission as model

    monkeypatch.setattr(model, "ENROLLED_SPEND_DECISION_SHA256", "d" * 64)

    p = {"page_key": "a" * 64}
    ledger = model.AdmissionLedger()
    ledger.reserve_count(p)
    with pytest.raises(ValueError):
        ledger.admit_generation(
            p, counted_tokens=1, max_cost=Decimal("10.01"), spend_decision_sha256="d" * 64
        )
    q = {"page_key": "b" * 64}
    ledger.reserve_count(q)
    ledger.admit_generation(
        q, counted_tokens=8000, max_cost=Decimal("0.01"), spend_decision_sha256="d" * 64
    )
    with pytest.raises(ValueError):
        ledger.finish(q, usage_tokens=513)
    with pytest.raises(ValueError):
        ledger.finish(q, usage_tokens=512)


def test_caller_spend_hash_cannot_enroll_paid_decision():
    from decimal import Decimal
    from mfdataindia.tagging import model_admission as model

    assert model.ENROLLED_SPEND_DECISION_SHA256 is None
    p = {"page_key": "a" * 64}
    ledger = model.AdmissionLedger()
    ledger.reserve_count(p)
    with pytest.raises(ValueError):
        ledger.admit_generation(
            p, counted_tokens=100, max_cost=Decimal("1"), spend_decision_sha256="d" * 64
        )


@pytest.mark.parametrize("validation", [None, "not_factsheet", "invalid"])
def test_model_register_disposition_cannot_be_replaced_by_digest(validation):
    from mfdataindia.tagging import model_admission as model

    entry = {
        "collector_validation": "valid",
        "disposition": "RETAINED_ORIGINAL_VERIFIED_BYTES",
        "source_provenance_tier": "HISTORICAL_COLLECTOR_DIRECT_PDF_URL",
        "collector_pdf_url": "https://issuer.invalid/retained.pdf",
    }
    model._require_issuer_entry(entry)
    with pytest.raises(ValueError, match="MODEL_ISSUER_PROVENANCE_HOLD"):
        model._require_issuer_entry(dict(entry, collector_validation=validation))
    with pytest.raises(ValueError, match="MODEL_ISSUER_PROVENANCE_HOLD"):
        model._require_issuer_entry(dict(entry, collector_pdf_url=None))


def test_model_role_and_field_date_require_independent_source_row(monkeypatch):
    from mfdataindia.tagging import model_admission as model

    bad_quote = "NAV as of 2026-09-30. Benchmark large cap: 80%"
    good_quote = "Fund small cap: 20%"
    page = {
        "text": bad_quote + "\n" + good_quote,
        "unresolved_fields": ["market_cap_mix", "portfolio_concentration"],
    }
    bad = dict(
        dimension="large",
        role="fund",
        value="80",
        unit="PERCENT",
        reporting_date="2026-09-30",
        quote=bad_quote,
    )
    good = dict(
        dimension="top10",
        role="fund",
        value="20",
        unit="PERCENT",
        reporting_date="2026-09-30",
        quote=good_quote,
    )
    # Test-only independent verifier fixture: no runtime caller witness interface.
    monkeypatch.setattr(
        model, "_independent_source_facts", lambda p: [dict(good, field="portfolio_concentration")]
    )
    result = model.assess_fields(
        page,
        {
            "market_cap_mix": {"status": "supported", "facts": [bad]},
            "portfolio_concentration": {"status": "supported", "facts": [good]},
        },
    )
    assert result["market_cap_mix"]["status"] == "held"
    assert result["portfolio_concentration"]["status"] == "candidate"
    changed = dict(good, reporting_date="2026-08-31")
    result = model.assess_fields(
        page,
        {
            "market_cap_mix": {"status": "held", "facts": []},
            "portfolio_concentration": {"status": "supported", "facts": [changed]},
        },
    )
    assert result["portfolio_concentration"]["status"] == "held"


def test_model_unsupported_layout_never_certifies_role_or_date_words():
    from mfdataindia.tagging import model_admission as model

    quote = "NAV as of 2026-09-30. Benchmark large cap: 80%"
    page = {"text": quote, "unresolved_fields": ["market_cap_mix"]}
    result = model.assess_fields(
        page,
        {
            "market_cap_mix": {
                "status": "supported",
                "facts": [
                    dict(
                        dimension="large",
                        role="fund",
                        value="80",
                        unit="PERCENT",
                        reporting_date="2026-09-30",
                        quote=quote,
                    )
                ],
            }
        },
    )
    assert result["market_cap_mix"]["status"] == "held"


def _synthetic_kotak_allocation():
    return (
        "SYNTHETIC FUND\nMarket Capitalisation*\n"
        "Large Cap 80.00%\nMid Cap 10.00%\nSmall Cap 5.00%\nDebt & Money Market 5.00%\n"
        "*% of Net Asset\nData as on 30th September, 2026 unless\notherwise specified.\n"
    )


def test_two_kotak_layouts_bind_role_date_and_utf8_spans():
    from mfdataindia.tagging.kotak_allocation import _layout

    text = _synthetic_kotak_allocation()
    rows = _layout(text, "SYNTHETIC FUND")
    assert len(rows) == 4
    for row in rows:
        assert row["role"] == "fund" and row["reporting_date"] == "2026-09-30"
        start, end = row["witness"]["value_row"]
        assert text.encode()[start:end].decode() == row["quote"]
        assert row["witness"]["column_range"] == [0, 68]
        assert not row["publication_permitted"]


@pytest.mark.parametrize(
    "old,new",
    [
        ("SYNTHETIC FUND\n", "SYNTHETIC FUND\nSYNTHETIC FUND\n"),
        ("Market Capitalisation*", "Benchmark Market Capitalisation*"),
        ("Large Cap 80.00%", " " * 70 + "Large Cap 80.00%"),
        ("Large Cap 80.00%", "Large Cap 80.000%"),
        ("Large Cap 80.00%", "Large Cap 180.00%"),
        ("Large Cap 80.00%", "Large Cap 79.00%"),
        ("Mid Cap 10.00%", "Large Cap 10.00%"),
        ("*% of Net Asset", "*% of Benchmark"),
        ("30th September, 2026", "31st August, 2026"),
        ("otherwise specified.", "NAV date only."),
        ("Mid Cap 10.00%\n", ""),
        ("Market Capitalisation*\n", "Market Capitalisation*\nOther table\n"),
    ],
)
def test_two_kotak_layouts_reject_column_role_date_value_drift(old, new):
    from mfdataindia.tagging.kotak_allocation import _layout

    assert not _layout(_synthetic_kotak_allocation().replace(old, new), "SYNTHETIC FUND")


def test_two_kotak_enrollment_and_field_isolation(monkeypatch):
    from mfdataindia.tagging import kotak_allocation as allocation
    from mfdataindia.tagging import model_admission as model

    text = _synthetic_kotak_allocation()
    identity = {
        "codes": [101, 102],
        "family_id": "synthetic",
        "mapping_state": "FAMILY_VERIFIED",
        "scheme_label": "SYNTHETIC FUND",
    }
    page = dict(
        identity,
        pdf_sha256=allocation.PDF_SHA,
        page=9,
        edition="2026-10",
        text=text,
        text_sha256=batch.digest(text.encode()),
        unresolved_fields=["market_cap_mix", "benchmark_tiers"],
    )
    # Synthetic enrollment exists only in this provider-free test process.
    monkeypatch.setattr(
        allocation,
        "PROFILES",
        {
            9: (
                batch.digest(text.encode()),
                batch.digest(b"SYNTHETIC FUND"),
                model.sha(model.canonical(identity)),
            )
        },
    )
    rows = allocation.verify(page)
    assert len(rows) == 4
    keys = ("dimension", "role", "value", "unit", "reporting_date", "quote")
    reply = {
        "market_cap_mix": {"status": "supported", "facts": [{k: r[k] for k in keys} for r in rows]},
        "benchmark_tiers": {"status": "held", "facts": []},
    }
    result = model.assess_fields(page, reply)
    assert result["market_cap_mix"]["status"] == "candidate"
    assert result["benchmark_tiers"]["status"] == "held"
    for key, value in [
        ("pdf_sha256", "b" * 64),
        ("page", True),
        ("page", 10),
        ("edition", None),
        ("text", text + "x"),
        ("text_sha256", "b" * 64),
        ("family_id", "other"),
        ("codes", [101]),
        ("scheme_label", "OTHER FUND"),
        ("mapping_state", "AMBIGUOUS"),
    ]:
        changed = dict(page, **{key: value})
        assert not allocation.verify(changed)
        result = model.assess_fields(changed, reply)
        assert result["market_cap_mix"]["status"] == "held"


@pytest.mark.parametrize(
    "shape", ["partial_one", "partial_three", "duplicate", "duplicate_plus_complete"]
)
def test_model_allocation_requires_complete_unique_witness_set(shape, monkeypatch):
    from mfdataindia.tagging import model_admission as model

    quotes = ["Large Cap 80.00%", "Mid Cap 10.00%", "Small Cap 5.00%", "Debt 5.00%"]
    facts = [
        dict(
            dimension=label,
            role="fund",
            value=value,
            unit="PERCENT",
            reporting_date="2026-09-30",
            quote=quote,
        )
        for label, value, quote in zip(
            ["large", "mid", "small", "debt"], ["80.00", "10.00", "5.00", "5.00"], quotes
        )
    ]
    benchmark = dict(
        dimension="tier1",
        role="benchmark",
        value="Synthetic Index",
        unit="LITERAL",
        reporting_date="2026-09-30",
        quote="Synthetic Index",
    )
    page = {
        "text": "\n".join(quotes + [benchmark["quote"]]),
        "unresolved_fields": ["market_cap_mix", "benchmark_tiers"],
    }
    monkeypatch.setattr(
        model,
        "_independent_source_facts",
        lambda p: (
            [dict(f, field="market_cap_mix") for f in facts]
            + [dict(benchmark, field="benchmark_tiers")]
        ),
    )
    selected = {
        "partial_one": facts[:1],
        "partial_three": facts[:3],
        "duplicate": [facts[0]] * 4,
        "duplicate_plus_complete": facts + [facts[0]],
    }[shape]
    reply = {
        "market_cap_mix": {"status": "supported", "facts": selected},
        "benchmark_tiers": {"status": "supported", "facts": [benchmark]},
    }
    result = model.assess_fields(page, reply)
    assert result["market_cap_mix"]["status"] == "held"
    assert result["benchmark_tiers"]["status"] == "candidate"
    reply["market_cap_mix"]["facts"] = list(reversed(facts))
    assert model.assess_fields(page, reply)["market_cap_mix"]["status"] == "candidate"


def _synthetic_page12_allocation():
    lines = _synthetic_kotak_allocation().splitlines()
    before = lines[:-2]
    return (
        "\n".join(before + [""] * (126 - len(before)) + [lines[-2]] + [""] * 12 + [lines[-1]])
        + "\n"
    )


def test_page12_exact_date_spacing_is_separate_from_legacy_layout():
    from mfdataindia.tagging.kotak_allocation import _layout

    text = _synthetic_page12_allocation()
    assert len(_layout(text, "SYNTHETIC FUND", page12_date=True)) == 4
    assert not _layout(text, "SYNTHETIC FUND")
    assert len(_layout(_synthetic_kotak_allocation(), "SYNTHETIC FUND")) == 4
    assert not _layout(_synthetic_kotak_allocation(), "SYNTHETIC FUND", page12_date=True)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda s: s.replace("unless\n\n", "unless\n"),
        lambda s: s.replace("unless\n\n", "unless\n\n\n"),
        lambda s: s.replace("unless\n\n", "unless\nOther field exception\n"),
        lambda s: s + "otherwise specified.\n",
        lambda s: s.replace("30th September", "29th September"),
        lambda s: s.replace("otherwise specified.", "otherwise specified. extra"),
        lambda s: "\n" + s,
        lambda s: s.replace("Large Cap 80.00%", " " * 70 + "Large Cap 80.00%"),
        lambda s: s.replace("80.00%", "80.000%"),
        lambda s: s.replace("Mid Cap 10.00%", "Large Cap 10.00%"),
        lambda s: s.replace("Mid Cap 10.00%\n", ""),
        lambda s: s.replace("*% of Net Asset", "*% of Benchmark"),
    ],
)
def test_page12_rejects_gap_exception_date_column_and_components(mutation):
    from mfdataindia.tagging.kotak_allocation import _layout

    assert not _layout(mutation(_synthetic_page12_allocation()), "SYNTHETIC FUND", page12_date=True)


def test_page12_enrollment_and_independent_field_hold(monkeypatch):
    from mfdataindia.tagging import kotak_allocation as allocation
    from mfdataindia.tagging import model_admission as model

    text = _synthetic_page12_allocation()
    identity = dict(
        codes=[101, 102],
        family_id="synthetic",
        mapping_state="FAMILY_VERIFIED",
        scheme_label="SYNTHETIC FUND",
    )
    page = dict(
        identity,
        page=12,
        pdf_sha256=allocation.PDF_SHA,
        edition="2026-10",
        text=text,
        text_sha256=batch.digest(text.encode()),
        unresolved_fields=["market_cap_mix", "benchmark_tiers"],
    )
    # Only test-process pins; production profile retains exact reviewed private digests.
    monkeypatch.setattr(
        allocation,
        "PROFILES",
        {
            12: (
                batch.digest(text.encode()),
                batch.digest(b"SYNTHETIC FUND"),
                model.sha(model.canonical(identity)),
            )
        },
    )
    facts = allocation.verify(page)
    assert len(facts) == 4
    keys = ("dimension", "role", "value", "unit", "reporting_date", "quote")
    reply = {
        "market_cap_mix": {
            "status": "supported",
            "facts": [{k: f[k] for k in keys} for f in facts],
        },
        "benchmark_tiers": {"status": "held", "facts": []},
    }
    outcomes = model.assess_fields(page, reply)
    assert outcomes["market_cap_mix"]["status"] == "candidate"
    assert outcomes["benchmark_tiers"]["status"] == "held"
    reply["market_cap_mix"]["facts"] = reply["market_cap_mix"]["facts"][:1]
    assert model.assess_fields(page, reply)["market_cap_mix"]["status"] == "held"
    for key, value in [
        ("page", True),
        ("page", 11),
        ("pdf_sha256", "b" * 64),
        ("text", text + "x"),
        ("edition", None),
        ("family_id", "other"),
        ("codes", [101]),
        ("codes", [True, 102]),
        ("scheme_label", "OTHER"),
        ("mapping_state", "FAMILY_MISSING"),
    ]:
        assert not allocation.verify(dict(page, **{key: value}))
