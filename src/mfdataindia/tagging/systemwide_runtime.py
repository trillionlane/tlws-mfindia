"""One-use systemwide runtime contract; no credentials, transport or publication."""

import base64
from collections import Counter
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import re

from . import model_admission as model

HEX = re.compile(r"[0-9a-f]{64}")
FIELDS = tuple(model.FIELDS)
MAX_PACK = 67108864
MAX_RESPONSE = 32768
MAX_PAGES = 401  # Full finite manifest only; runtime qualification must bind its exact queue.
WALL = 1500
OPERATING_NANO_USD = 10_000_000_000
PAGE_RESERVATION_NANO_USD = 3_680_000
MODEL = "gemini-3.5-flash-lite"
RESOURCE = "projects/trillionlane-dev/locations/global/publishers/google/models/" + MODEL
ENDPOINT = "https://aiplatform.googleapis.com/v1/" + RESOURCE
PAGE_KEYS = {
    "pdf_sha256",
    "page",
    "edition",
    "text_sha256",
    "codes",
    "family_id",
    "mapping_state",
    "unresolved_fields",
    "operation_id",
    "policy_version",
    "taxonomy_version",
    "scheme_label",
}
CAPTURE_KEYS = {
    "dataset_version",
    "full_census_sha256",
    "family_projection_sha256",
    "tag_capture_sha256",
    "roster_sha256",
    "reuse_index_sha256",
    "snapshot_id",
    "policy_version",
    "taxonomy_version",
    "canonical_codes",
    "roster_codes",
    "field_slots",
    "authority_receipt_sha256",
}
READY_KEYS = {
    "format",
    "operation_id",
    "job",
    "job_uid",
    "job_etag",
    "runtime_source_commit",
    "image",
    "capture",
    "input_pack",
    "eligible_page_count",
    "eligible_manifest_sha256",
    "source_page_count",
    "source_manifest_sha256",
    "window_start",
    "window_end",
    "price",
    "spend_decision_sha256",
    "resources",
    "source_witness_manifest_sha256",
    "runtime_blobs",
    "qualification",
}

RUNTIME_BLOBS = (
    "enrichment/factsheet_tagging_batch_worker.py",
    "enrichment/factsheet_vertex_dev.py",
    "enrichment/factsheet_vertex_run.py",
    "tagging/systemwide_runtime.py",
    "tagging/model_admission.py",
    "tagging/batch.py",
    "tagging/kotak_allocation.py",
    "tagging/combined_batch.py",
    "tagging/source_observations.py",
)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def unique(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, "DUPLICATE_JSON_KEY")
        out[key] = value
    return out


def decode(raw):
    return json.loads(
        raw, object_pairs_hook=unique, parse_constant=lambda _: require(False, "NONFINITE_JSON")
    )


def utc(value):
    require(
        type(value) is str and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value),
        "UTC_INVALID",
    )
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def validate_ready(raw, trusted, now):
    """trusted is supplied ONLY by the independently enrolled worker profile, not payload."""
    require(
        type(trusted) is dict and HEX.fullmatch(trusted.get("ready_sha256", "")),
        "READY_APPROVAL_MISSING",
    )
    require(
        type(raw) is bytes and 0 < len(raw) <= 32768 and sha(raw) == trusted["ready_sha256"],
        "READY_BYTES",
    )
    r = decode(raw)
    require(type(r) is dict and set(r) == READY_KEYS, "READY_SHAPE")
    require(r["format"] == "mfdata-systemwide-one-use-ready-v1", "READY_FORMAT")
    require(
        all(r[k] == trusted[k] for k in ("operation_id", "job", "runtime_source_commit", "image")),
        "READY_CONTEXT",
    )
    require(
        r["job"] not in {"tlws-mf-tags-pilot-dev-a", "tlws-mf-tags-pilot-dev-b"}
        and r["operation_id"].startswith("t8-"),
        "SPENT_PILOT",
    )
    require(all(type(r[k]) is str and r[k] for k in ("job_uid", "job_etag")), "JOB_IDENTITY")
    require(utc(r["window_start"]) <= now < utc(r["window_end"]), "WINDOW_CLOSED")
    require(
        0 < (utc(r["window_end"]) - utc(r["window_start"])).total_seconds() <= 3600, "WINDOW_BOUND"
    )
    require(
        r["resources"]
        == {
            "memory_bytes": 2147483648,
            "cpu": 1,
            "timeout_seconds": WALL,
            "task_count": 1,
            "parallelism": 1,
            "retries": 0,
        },
        "RESOURCES",
    )
    require(
        type(r["eligible_page_count"]) is int
        and type(r["source_page_count"]) is int
        and 0 <= r["eligible_page_count"] <= r["source_page_count"] <= MAX_PAGES,
        "FINITE_PAGE_COUNTS",
    )
    require(
        all(
            type(r[k]) is str and HEX.fullmatch(r[k])
            for k in (
                "eligible_manifest_sha256",
                "source_manifest_sha256",
                "source_witness_manifest_sha256",
            )
        ),
        "PAGE_PLAN_PINS",
    )
    require(all(type(r["resources"][k]) is int for k in r["resources"]), "RESOURCE_TYPES")
    blobs = r["runtime_blobs"]
    require(
        type(blobs) is dict
        and set(blobs) == set(RUNTIME_BLOBS)
        and all(type(v) is str and HEX.fullmatch(v) for v in blobs.values()),
        "RUNTIME_BLOB_PINS",
    )
    q = r["qualification"]
    require(
        type(q) is dict
        and set(q)
        == {
            "queue_sha256",
            "linux_memory_receipt_sha256",
            "throughput_receipt_sha256",
            "pack_sha256",
            "runtime_blobs_sha256",
        }
        and all(type(v) is str and HEX.fullmatch(v) for v in q.values()),
        "RUNTIME_QUALIFICATION_MISSING",
    )
    require(
        q["queue_sha256"] == r["eligible_manifest_sha256"]
        and q["pack_sha256"] == r["input_pack"]["sha256"]
        and q["runtime_blobs_sha256"] == sha(canonical(blobs)),
        "QUALIFICATION_CONTEXT",
    )
    capture = r["capture"]
    require(type(capture) is dict and set(capture) == CAPTURE_KEYS, "CAPTURE_SHAPE")
    require(
        all(
            type(capture[k]) is str and HEX.fullmatch(capture[k])
            for k in CAPTURE_KEYS
            if k.endswith("sha256") or k == "snapshot_id"
        ),
        "CAPTURE_PINS",
    )
    require(
        all(
            type(capture[k]) is int and capture[k] > 0
            for k in ("dataset_version", "canonical_codes", "roster_codes", "field_slots")
        )
        and capture["field_slots"] == capture["roster_codes"] * 5,
        "CAPTURE_COUNTS",
    )
    require(
        type(r["spend_decision_sha256"]) is str and HEX.fullmatch(r["spend_decision_sha256"]),
        "SPEND_APPROVAL",
    )
    pin = r["input_pack"]
    require(
        type(pin) is dict
        and set(pin) == {"generation", "size", "sha256"}
        and type(pin["generation"]) is str
        and re.fullmatch(r"[1-9][0-9]*", pin["generation"])
        and type(pin["size"]) is int
        and 0 < pin["size"] <= MAX_PACK
        and HEX.fullmatch(pin["sha256"]),
        "PACK_PIN",
    )
    validate_price(r, now)
    return r


def validate_price(ready, now):
    price = ready["price"]
    require(
        type(price) is dict
        and set(price)
        == {
            "resource",
            "mode",
            "input_nano_usd_per_token",
            "output_reasoning_nano_usd_per_token",
            "receipt_sha256",
            "valid_until",
        },
        "PRICE_SHAPE",
    )
    require(
        price["resource"] == RESOURCE
        and price["mode"] == "STANDARD_GLOBAL"
        and type(price["input_nano_usd_per_token"]) is int
        and price["input_nano_usd_per_token"] == 300
        and type(price["output_reasoning_nano_usd_per_token"]) is int
        and price["output_reasoning_nano_usd_per_token"] == 2500
        and HEX.fullmatch(price["receipt_sha256"]),
        "PRICE_UNREVIEWED",
    )
    require(now < utc(price["valid_until"]), "PRICE_EXPIRED")


def unbase(value, cap):
    require(type(value) is str and len(value) <= 4 * ((cap + 2) // 3), "BASE64_BOUND")
    raw = base64.b64decode(value, validate=True)
    require(0 < len(raw) <= cap, "RAW_BOUND")
    return raw


def validate_pack(pack, ready):
    require(
        type(pack) is dict
        and set(pack)
        == {
            "capture",
            "roster_raw_b64",
            "reuse_index_raw_b64",
            "pages",
            "eligible_page_keys",
            "source_witness_receipts",
        }
        and pack["capture"] == ready["capture"],
        "PACK_CAPTURE",
    )
    eligible = pack["eligible_page_keys"]
    receipts = pack["source_witness_receipts"]
    require(
        type(eligible) is list
        and len(eligible) == ready["eligible_page_count"]
        and len(set(eligible)) == len(eligible)
        and all(type(k) is str and HEX.fullmatch(k) for k in eligible)
        and sha(canonical(eligible)) == ready["eligible_manifest_sha256"],
        "COMPLETE_ELIGIBLE_MANIFEST",
    )
    require(
        type(receipts) is dict
        and all(
            type(k) is str and HEX.fullmatch(k) and type(v) is str and HEX.fullmatch(v)
            for k, v in receipts.items()
        )
        and sha(canonical(receipts)) == ready["source_witness_manifest_sha256"],
        "SOURCE_WITNESS_AUTHORITY",
    )
    capture = ready["capture"]
    roster_raw = unbase(pack["roster_raw_b64"], 33554432)
    index_raw = unbase(pack["reuse_index_raw_b64"], 16777216)
    require(
        sha(roster_raw) == capture["roster_sha256"]
        and sha(index_raw) == capture["reuse_index_sha256"],
        "PROJECTION_HASH",
    )
    roster, index = decode(roster_raw), decode(index_raw)
    require(
        roster["dataset_version"] == index["dataset_version"] == capture["dataset_version"],
        "REVISION_DRIFT",
    )
    rows = roster["rows"]
    require(
        type(rows) is list
        and len(rows) == capture["roster_codes"]
        and len({r["code"] for r in rows}) == len(rows),
        "ROSTER_COVERAGE",
    )
    require(
        all(
            type(r["code"]) is int
            and r["code"] > 0
            and set(r["fields"]) == set(FIELDS)
            and r["plan_type"] in {"REGULAR", "DIRECT", "UNLABELLED"}
            for r in rows
        ),
        "ROSTER_ROW",
    )
    excluded = roster["excluded_canonical_codes"]
    require(
        type(excluded) is list
        and all(type(c) is int and c > 0 for c in excluded)
        and len(set(excluded)) == len(excluded)
        and not set(excluded) & {r["code"] for r in rows}
        and len(excluded) + len(rows) == capture["canonical_codes"],
        "CENSUS_SUBSET",
    )
    require(
        index["capture_sha256"] == capture["tag_capture_sha256"]
        and index["snapshot_id"] == capture["snapshot_id"]
        and index["policy_version"] == capture["policy_version"],
        "REUSE_ENVELOPE",
    )
    funds = index["funds"]
    require(
        type(funds) is list and len({r["code"] for r in funds}) == len(funds), "REUSE_DUPLICATE"
    )
    by_code = {r["code"]: r for r in rows}
    pages = {}
    physical_sources = set()
    require(
        type(pack["pages"]) is list and len(pack["pages"]) == ready["source_page_count"],
        "PACK_PAGE_COVERAGE",
    )
    for entry in pack["pages"]:
        require(
            type(entry) is dict
            and set(entry)
            == {
                "binding",
                "page_key",
                "count_raw_b64",
                "generation_raw_b64",
                "witness_receipt_sha256",
            },
            "PAGE_SHAPE",
        )
        require(
            entry["witness_receipt_sha256"] == receipts.get(entry["page_key"]),
            "PAGE_WITNESS_UNREVIEWED",
        )
        binding = entry["binding"]
        require(type(binding) is dict and set(binding) == PAGE_KEYS, "PAGE_BINDING")
        count_raw, generation_raw = (
            unbase(entry["count_raw_b64"], 65536),
            unbase(entry["generation_raw_b64"], 65536),
        )
        body = decode(generation_raw)
        source = decode(body["contents"][0]["parts"][0]["text"])["source"]
        require(
            set(source) == {"scheme_label", "text"}
            and source["scheme_label"] == binding["scheme_label"],
            "PROMPT_MINIMIZATION",
        )
        page = dict(binding, text=source["text"])
        require(
            type(page["pdf_sha256"]) is str and HEX.fullmatch(page["pdf_sha256"]), "ORIGINAL_DIGEST"
        )
        require(
            page["edition"] is None
            or (
                type(page["edition"]) is str
                and re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", page["edition"])
            ),
            "PUBLISHER_EDITION",
        )
        require(
            type(page["scheme_label"]) is str and 0 < len(page["scheme_label"]) <= 256,
            "SCHEME_LABEL",
        )
        heading = " ".join(page["scheme_label"].upper().split())
        hits = sum(
            " ".join(col.upper().split()) == heading
            for line in page["text"].splitlines()[:35]
            for col in re.split(r"\s{2,}", line.strip())
        )
        require(hits == 1, "EXACT_SCHEME_HEADING")
        physical = (page["pdf_sha256"], page["page"])
        require(physical not in physical_sources, "DUPLICATE_PHYSICAL_SOURCE_PAGE")
        physical_sources.add(physical)
        require(
            page["operation_id"] == ready["operation_id"]
            and page["policy_version"] == capture["policy_version"]
            and page["taxonomy_version"] == capture["taxonomy_version"],
            "PAGE_RUN_CONTEXT",
        )
        require(known_context(page), "FROZEN_SOURCE_FAMILY_DRIFT")
        selected = [by_code[c] for c in page["codes"]]
        require(
            all(
                r["mapping_state"] == "FAMILY_VERIFIED" and r["family_id"] == page["family_id"]
                for r in selected
            ),
            "PAGE_FAMILY",
        )
        require(
            set(page["codes"])
            == {
                r["code"]
                for r in rows
                if r["mapping_state"] == "FAMILY_VERIFIED" and r["family_id"] == page["family_id"]
            },
            "FAMILY_INCOMPLETE",
        )
        prepared = model._prepare_page(page, trusted_page_sha256=model.sha(model.canonical(page)))
        require(
            prepared["count_raw"] == count_raw
            and prepared["generation_raw"] == generation_raw
            and prepared["page_key"] == entry["page_key"]
            and entry["page_key"] not in pages,
            "METHOD_BODY_BINDING",
        )
        pages[entry["page_key"]] = dict(
            prepared, page=page, witness_receipt_sha256=entry["witness_receipt_sha256"]
        )
    require(
        sha(canonical(list(pages))) == ready["source_manifest_sha256"]
        and set(receipts) == set(pages)
        and set(eligible) <= set(pages),
        "PAGE_MANIFEST_DIFFERS",
    )
    for key in eligible:
        witnessed = {r["field"] for r in source_facts(pages[key]["page"])}
        require(
            not witnessed & set(pages[key]["page"]["unresolved_fields"]),
            "DETERMINISTIC_FIELD_NOT_PAID",
        )
    return {
        "rows": rows,
        "pages": pages,
        "eligible_keys": eligible,
        "reuse": {r["code"]: (i, len(r["tags"])) for i, r in enumerate(funds)},
        "reuse_sha256": sha(index_raw),
    }


# Independent private source review approved these two exact frozen profiles.
# Only digests enter source; no private family/code/value rows are embedded.
EXTRA_KOTAK = {
    14: (
        "44edf24beeaaa16871dbeb79cb6c04bae138baec851b53804b7bb7e20703ebe2",
        "1103c65a10a75fcefeb38792a5976895fbbd6b9e4b093dca172c465aa05344cf",
        "037fdd2ea1328b157a0aa240281dde84f973826fffe20c6d2eb361cf8dcf417c",
    ),
    16: (
        "e32576efeaecec6f61612be03e1ad7aae6cc3013cc2e05cb457550d33ebb05cb",
        "2ed5a4f99d5b0ab77f84fb17de01ffed55f0c928ab717dfbd7e1dc1146d64162",
        "9611bbc812881bf80b7bf14387e541a8110e4de6d46515416af779b2970ae9ee",
    ),
}


def source_facts(page):
    from .kotak_allocation import PDF_SHA, _layout

    facts = model._independent_source_facts(page)
    if facts:
        return facts
    if (
        type(page.get("page")) is not int
        or page["page"] not in EXTRA_KOTAK
        or page.get("pdf_sha256") != PDF_SHA
        or page.get("edition") != "2026-10"
    ):
        return []
    text_pin, heading_pin, identity_pin = EXTRA_KOTAK[page["page"]]
    identity = {k: page[k] for k in ("codes", "family_id", "mapping_state", "scheme_label")}
    if (
        sha(page["text"].encode()) != text_pin
        or page["text_sha256"] != text_pin
        or sha(page["scheme_label"].encode()) != heading_pin
        or sha(canonical(identity)) != identity_pin
    ):
        return []
    return _layout(page["text"], page["scheme_label"])


def known_context(page):
    from .combined_batch import KOTAK_PDF, UNION_PDF

    pins = {
        (KOTAK_PDF, 8): "d6c3b091503bd8259a0ef9a02d0069337703e6d77b0a584b13edbc54226bec83",
        (KOTAK_PDF, 9): "0d47be3fc76ad6af15500a937d503b921757275d9ab6f87e44f14f89471b264d",
        (KOTAK_PDF, 10): "c2998d29b09ecd51e0cd40483e3f79b752bb2802fb61e39220419a509f98e928",
        (KOTAK_PDF, 14): "fd79e00c1969b829d4ce1eb51817cb1d0c58d3abae096551320dacc054411923",
        (KOTAK_PDF, 16): "37f55fff9a13246bb2f415429eecb9f441dd6da8eb821ae4dfd608711d533211",
        (UNION_PDF, 29): "eb4ec2dd0d625c1e04cb69b25c3f4979d6190a689e0b5845f6dc046c77ea6a25",
        (UNION_PDF, 30): "eb4ec2dd0d625c1e04cb69b25c3f4979d6190a689e0b5845f6dc046c77ea6a25",
    }
    expected = pins.get((page["pdf_sha256"], page["page"]))
    return (
        expected is None
        or sha(canonical({k: page[k] for k in ("codes", "family_id", "mapping_state")})) == expected
    )


def held_source_observations(validated):
    """Keep typed undated observations from already closed, exact original layouts."""
    from .combined_batch import KOTAK_PDF, UNION_PDF, UNION_TEXT_SHA
    from .source_observations import union_pages

    found = []
    union = {}
    for key, entry in validated["pages"].items():
        p = entry["page"]
        if p["pdf_sha256"] == UNION_PDF and p["page"] in (29, 30):
            union[p["page"]] = (key, p)
        if p["pdf_sha256"] != KOTAK_PDF or not source_facts(p):
            continue
        for tier in (1, 2):
            hits = list(re.finditer(r"(Nifty [0-9]+ TRI) \(Tier " + str(tier) + r"\)", p["text"]))
            if len(hits) == 1:
                found.append(
                    (
                        key,
                        p,
                        {
                            "field": "benchmark_tiers",
                            "dimension": "tier_" + str(tier),
                            "role": "benchmark",
                            "value": hits[0].group(1),
                            "unit": "LITERAL",
                            "quote": hits[0].group(0),
                            "reporting_date": None,
                        },
                    )
                )
        hit = re.search(
            r"Ideal Investments Horizon[\s\S]{0,1000}?\n\s*([0-9]+) years & above", p["text"]
        )
        if hit:
            found.append(
                (
                    key,
                    p,
                    {
                        "field": "stated_investment_horizon",
                        "dimension": "minimum",
                        "role": "stated",
                        "value": hit.group(1),
                        "unit": "YEARS",
                        "comparator": "at_least",
                        "quote": hit.group(1) + " years & above",
                        "reporting_date": None,
                    },
                )
            )
    if set(union) == {29, 30}:
        combined = (union[29][1]["text"] + "\f" + union[30][1]["text"] + "\f").encode()
        if sha(combined) == UNION_TEXT_SHA and union[29][1]["codes"] == union[30][1]["codes"]:
            for observation in union_pages(
                combined,
                expected_text_sha256=UNION_TEXT_SHA,
                original_pdf_sha256=UNION_PDF,
                publisher_edition="2026-11",
            ):
                field = {
                    "selection_method": "stated_portfolio_construction",
                    "stated_horizon": "stated_investment_horizon",
                }.get(observation["field"], observation["field"])
                key, page = union[observation["physical_page"]]
                item = dict(observation, field=field, publisher_edition=page["edition"])
                found.append((key, page, item))
    return found


def ledger_names(keys):
    require(len(keys) == len(set(keys)), "DUPLICATE_PAGE")
    return {
        "operation.json",
        "disposition-initial.private.json",
        "disposition-final.private.json",
        "summary.private.json",
        "terminal.json",
    } | {
        f"pages/p-{key}-{suffix}"
        for key in keys
        for suffix in (
            "counttokens-intent.json",
            "counttokens-response.private.json",
            "generatecontent-intent.json",
            "generatecontent-response.private.json",
            "result.private.json",
        )
    }


def matrix(validated):
    result = {}
    for row in validated["rows"]:
        position, count = validated["reuse"].get(row["code"], (None, 0))
        result[row["code"]] = {
            "code": row["code"],
            "plan": row["plan_type"],
            "family_id": row["family_id"],
            "reuse": {
                "index_sha256": validated["reuse_sha256"],
                "position": position,
                "supported_records": count,
            },
            "fields": {
                f: {
                    "status": "HOLD_" + row["fields"][f]["state"],
                    "facts": [],
                    "held_observations": [],
                    "proposal_pages": [],
                }
                for f in FIELDS
            },
        }
    return result


def merge_fields(disposition, page, outcomes, key, witness_receipt_sha256=None):
    for code in page["codes"]:
        for field, assessment in outcomes.items():
            slot = disposition[code]["fields"][field]
            if key not in slot["proposal_pages"]:
                slot["proposal_pages"].append(key)
            slot.setdefault("model_outcomes", {})[key] = assessment.get(
                "reason", assessment["status"]
            )
            if assessment["status"] != "candidate":
                continue
            for fact in assessment["facts"]:
                identity = {
                    k: fact[k]
                    for k in ("dimension", "role", "value", "unit", "reporting_date", "quote")
                }
                identity.update(
                    field=field,
                    pdf_sha256=page["pdf_sha256"],
                    page=page["page"],
                    text_sha256=page["text_sha256"],
                    policy=page["policy_version"],
                    taxonomy=page["taxonomy_version"],
                )
                eid = sha(canonical(identity))
                if any(x["evidence_key"] == eid for x in slot["facts"]):
                    continue
                slot["facts"].append(
                    dict(
                        identity,
                        evidence_key=eid,
                        publisher_edition=page.get("edition"),
                        witness_receipt_sha256=witness_receipt_sha256,
                        source_witness_spans=fact.get("source_witness_spans"),
                        publication_permitted=False,
                    )
                )
            values = {}
            conflict = False
            for fact in slot["facts"]:
                k = fact["dimension"], fact["role"], fact["reporting_date"]
                value = Decimal(fact["value"]) if fact["unit"] != "LITERAL" else fact["value"]
                if k in values and values[k] != value:
                    conflict = True
                values[k] = value
            slot["status"] = "HOLD_SAME_DATE_CONFLICT" if conflict else "CANDIDATE_SOURCE_FACTS"


def generation(raw):
    value = decode(raw)
    require(type(value) is dict and value.get("modelVersion") == MODEL, "MODEL_VERSION")
    usage = value.get("usageMetadata")
    require(type(usage) is dict, "USAGE_MISSING")
    inp, output, thoughts = (
        usage.get("promptTokenCount"),
        usage.get("candidatesTokenCount"),
        usage.get("thoughtsTokenCount", 0),
    )
    require(
        all(type(x) is int for x in (inp, output, thoughts))
        and 0 < inp <= 8000
        and output >= 0
        and thoughts >= 0
        and output + thoughts <= 512,
        "USAGE_BOUND",
    )
    usage_out = {
        "input_tokens": inp,
        "output_tokens": output,
        "thinking_tokens": thoughts,
        "nano_usd": inp * 300 + (output + thoughts) * 2500,
    }
    try:
        candidates = value.get("candidates")
        require(
            type(candidates) is list
            and len(candidates) == 1
            and type(candidates[0]) is dict
            and candidates[0].get("finishReason") == "STOP",
            "FINISH",
        )
        parts = candidates[0].get("content", {}).get("parts")
        require(
            type(parts) is list
            and len(parts) == 1
            and type(parts[0]) is dict
            and not set(parts[0]) - {"text", "thoughtSignature"}
            and type(parts[0].get("text")) is str,
            "CONTENT_SHAPE",
        )
        reply = decode(parts[0]["text"])
    except (ValueError, TypeError, AttributeError):
        reply = None
    return reply, usage_out


def execute(
    ready, validated, ledger, provider, monotonic, utc_now, *, process_started, context=None
):
    """Only injected adapters create effects; all unknowns stay incomplete/no replay."""
    started = process_started
    keys = validated["eligible_keys"]
    completed = []
    reserved = 0
    disposition = matrix(validated)
    for key, entry in validated["pages"].items():
        witnesses = source_facts(entry["page"])
        by_field = {}
        for w in witnesses:
            fact = {
                k: w[k] for k in ("dimension", "role", "value", "unit", "reporting_date", "quote")
            }
            fact["source_witness_spans"] = w.get("witness")
            by_field.setdefault(w["field"], {"status": "candidate", "facts": []})["facts"].append(
                fact
            )
        merge_fields(disposition, entry["page"], by_field, key, entry["witness_receipt_sha256"])
    for key, page, observation in held_source_observations(validated):
        for code in page["codes"]:
            slot = disposition[code]["fields"][observation["field"]]
            slot.setdefault("held_observations", []).append(
                dict(
                    observation,
                    pdf_sha256=page["pdf_sha256"],
                    page=page["page"],
                    text_sha256=page["text_sha256"],
                )
            )
            if key not in slot["proposal_pages"]:
                slot["proposal_pages"].append(key)
            if slot["status"] != "CANDIDATE_SOURCE_FACTS":
                slot["status"] = "HOLD_FIELD_DATE"
    context = {} if context is None else context
    context.update(
        state="INCOMPLETE",
        stage="operation",
        terminal_retained=False,
        publication_permitted=False,
        eligible_pages=len(keys),
        terminal_pages=0,
    )

    def call_budget():
        require(0 <= monotonic() - started < WALL - 120, "TIME_NOT_RUN")
        require(utc(ready["window_start"]) <= utc_now() < utc(ready["window_end"]), "WINDOW_CLOSED")
        validate_price(ready, utc_now())

    acknowledged = {}
    required_records = {"operation.json", "disposition-initial.private.json"}
    terminal_outcomes = {}

    def retain(name, raw):
        require(name not in acknowledged, "DUPLICATE_RECORD")
        ack = ledger.create(name, raw)
        require(
            type(ack) is dict
            and ack.get("name") == name
            and ack.get("sha256") == sha(raw)
            and type(ack.get("generation")) is str
            and re.fullmatch(r"[1-9][0-9]*", ack["generation"]),
            "RECORD_ACK_MISSING",
        )
        acknowledged[name] = ack

    try:
        call_budget()
        retain(
            "operation.json",
            canonical(
                {
                    "operation_id": ready["operation_id"],
                    "job_uid": ready["job_uid"],
                    "page_keys": keys,
                    "capture": ready["capture"],
                }
            ),
        )
        retain("disposition-initial.private.json", canonical(list(disposition.values())))
        for key in keys:
            require(monotonic() - started < WALL - 120, "TIME_NOT_RUN")
            require(
                utc(ready["window_start"]) <= utc_now() < utc(ready["window_end"]), "WINDOW_CLOSED"
            )
            page = validated["pages"][key]
            context["stage"] = "count-intent"
            retain(
                f"pages/p-{key}-counttokens-intent.json",
                canonical(
                    {
                        "method": "countTokens",
                        "request_sha256": page["count_sha256"],
                        "page_key": key,
                    }
                ),
            )
            context["stage"] = "count-call"
            call_budget()
            status, count_raw = provider.call("countTokens", page["count_raw"])
            require(type(count_raw) is bytes and len(count_raw) <= MAX_RESPONSE, "COUNT_RAW_BOUND")
            retain(f"pages/p-{key}-counttokens-response.private.json", count_raw)
            require(type(status) is int and status == 200, "COUNT_HTTP")
            count = decode(count_raw).get("totalTokens")
            require(type(count) is int and count > 0, "COUNT_BOUND")
            required_records.update(
                {
                    f"pages/p-{key}-counttokens-intent.json",
                    f"pages/p-{key}-counttokens-response.private.json",
                    f"pages/p-{key}-result.private.json",
                }
            )
            if count > 8000:
                assessment = {
                    f: {
                        "status": "held",
                        "facts": [],
                        "reason": "COUNT_OVER_CAP",
                        "publication_permitted": False,
                    }
                    for f in page["page"]["unresolved_fields"]
                }
                context["stage"] = "count-limit-result"
                retain(
                    f"pages/p-{key}-result.private.json",
                    canonical(
                        {
                            "page_key": key,
                            "count_response_sha256": sha(count_raw),
                            "generation_submitted": False,
                            "usage": None,
                            "assessment": assessment,
                            "publication_permitted": False,
                        }
                    ),
                )
                merge_fields(
                    disposition, page["page"], assessment, key, page["witness_receipt_sha256"]
                )
                completed.append(key)
                terminal_outcomes[key] = "HELD_INPUT_TOKEN_LIMIT"
                continue
            required_records.update(
                {
                    f"pages/p-{key}-generatecontent-intent.json",
                    f"pages/p-{key}-generatecontent-response.private.json",
                }
            )
            validate_price(ready, utc_now())
            require(monotonic() - started < WALL - 120, "TIME_NOT_RUN")
            require(reserved + PAGE_RESERVATION_NANO_USD <= OPERATING_NANO_USD, "OPERATING_STOP")
            reserved += PAGE_RESERVATION_NANO_USD
            context["stage"] = "generation-intent"
            retain(
                f"pages/p-{key}-generatecontent-intent.json",
                canonical(
                    {
                        "method": "generateContent",
                        "request_sha256": page["generation_sha256"],
                        "page_key": key,
                        "count_response_sha256": sha(count_raw),
                        "price_receipt_sha256": ready["price"]["receipt_sha256"],
                        "spend_decision_sha256": ready["spend_decision_sha256"],
                        "reserved_nano_usd": PAGE_RESERVATION_NANO_USD,
                        "aggregate_reserved_nano_usd": reserved,
                    }
                ),
            )
            context["stage"] = "generation-call"
            call_budget()
            status, response_raw = provider.call("generateContent", page["generation_raw"])
            require(
                type(response_raw) is bytes and len(response_raw) <= MAX_RESPONSE,
                "GENERATION_RAW_BOUND",
            )
            retain(f"pages/p-{key}-generatecontent-response.private.json", response_raw)
            require(type(status) is int and status == 200, "GENERATION_HTTP")
            reply, usage = generation(response_raw)
            requested = page["page"]["unresolved_fields"]
            if type(reply) is not dict or set(reply) - set(requested):
                reply = {}
            normalized = {f: reply.get(f, {"status": "held", "facts": []}) for f in requested}
            assessment = model.assess_fields(page["page"], normalized)
            context["stage"] = "page-result"
            retain(
                f"pages/p-{key}-result.private.json",
                canonical(
                    {
                        "page_key": key,
                        "response_sha256": sha(response_raw),
                        "usage": usage,
                        "assessment": assessment,
                        "unmodified_proposal_retained_in_response": True,
                        "publication_permitted": False,
                    }
                ),
            )
            merge_fields(disposition, page["page"], assessment, key, page["witness_receipt_sha256"])
            completed.append(key)
            terminal_outcomes[key] = "ASSESSED_WITH_KNOWN_USAGE"
        require(completed == keys, "ELIGIBLE_PAGE_MISSING")
        require(
            len(disposition) == ready["capture"]["roster_codes"]
            and sum(len(r["fields"]) for r in disposition.values())
            == ready["capture"]["field_slots"],
            "FINAL_COVERAGE",
        )
        require(set(acknowledged) == required_records, "PAGE_RECORD_MISSING")
        context["stage"] = "final-retention"
        retain("disposition-final.private.json", canonical(list(disposition.values())))
        retain(
            "summary.private.json",
            canonical(
                {
                    "operation_id": ready["operation_id"],
                    "capture": ready["capture"],
                    "states": dict(
                        Counter(
                            s["status"] for r in disposition.values() for s in r["fields"].values()
                        )
                    ),
                    "terminal_pages": len(completed),
                    "eligible_pages": len(keys),
                    "eligible_manifest_sha256": ready["eligible_manifest_sha256"],
                    "terminal_manifest_sha256": sha(canonical(completed)),
                    "page_terminal_outcomes_sha256": sha(canonical(terminal_outcomes)),
                    "reserved_nano_usd": reserved,
                    "publication_permitted": False,
                }
            ),
        )
        retain(
            "terminal.json",
            canonical(
                {
                    "state": "COMPLETE_PRIVATE_DISPOSITIONS",
                    "terminal_pages": len(completed),
                    "terminal_manifest_sha256": sha(canonical(completed)),
                    "page_terminal_outcomes_sha256": sha(canonical(terminal_outcomes)),
                    "pre_terminal_ack_manifest_sha256": sha(canonical(acknowledged)),
                    "publication_permitted": False,
                }
            ),
        )
        require(
            set(acknowledged)
            == required_records
            | {"disposition-final.private.json", "summary.private.json", "terminal.json"},
            "FINAL_RECORD_MISSING",
        )
        context.update(state="COMPLETE_PRIVATE_DISPOSITIONS", terminal_retained=True)
    except BaseException:
        # No further effect after an unknown Storage/provider result. A missing
        # terminal is evidence of incompleteness, never permission to resume.
        pass
    context["terminal_pages"] = len(completed)
    return context
