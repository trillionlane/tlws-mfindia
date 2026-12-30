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
                    "quote": "quality selection",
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
    assert all(r["existing_equivalent"] for r in replay["rows"])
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
