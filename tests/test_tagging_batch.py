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
