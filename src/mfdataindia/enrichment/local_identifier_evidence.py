"""Local SBI/TER historical candidate components; never identity admission."""

import base64
import hashlib
import json
import os
import re
import zlib
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, Inexact, Rounded, localcontext
from importlib.metadata import version
from pathlib import Path

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from mfdataindia.enrichment import amfi_summary_identity as summary
from mfdataindia.enrichment import local_ter, sbi_book
from mfdataindia.enrichment.evidence import valid_isin
from mfdataindia.review.policy import fingerprint

FORMAT = "local-ter-issuer-candidates-v1"
AMC = "SBI Mutual Fund"
DIRECTORY_URL = "https://www.amfiindia.com/otherdata/scheme-details"
SCHEMES_URL = "https://www.amfiindia.com/api/populate-scheme?MF_ID=22"
DIRECTORY_ISSUER = {
    "mf_id": "22",
    "mf_name": AMC,
    "amc_name": "SBI Funds Management Limited",
}
XML_LIMIT = 1048576
META_LIMIT = 4 * 1048576
CAT_LIMIT = 16 * 1048576
SLOTS = ("isin_growth_or_div_payout", "isin_div_reinvest")
OUTPUTS = {
    "manifest.json",
    "ter-records.json",
    "occurrences.json",
    "claims.json",
    "candidate-evidence.json",
    "coverage.json",
    "worklists.json",
    "summary.json",
}


def policy():
    return {
        "id": FORMAT,
        "issuer_profile": "sbi-retained-v1",
        "xml_bytes": XML_LIMIT,
        "metadata_bytes": META_LIMIT,
        "catalogue_bytes": CAT_LIMIT,
        "maximum_occurrences": 1000,
        "maximum_originals": 2000,
        "maximum_claims": 20000,
        "maximum_catalogue_rows": 50000,
        "maximum_output_bytes": 128 * 1048576,
        "XML": "DTD/entities/external references forbidden; actual root or SchemeSummaryDocument only",
        "identifier": "one direct nonblank scalar; no splitting/trimming/aliases; whitespace/delimiters held",
        "trust": "originals + returned occurrence + historical issuer scope; receipt self hash is lineage, not signature",
        "identity": "historical components only; Direct is not Regular attachment; no first-row choice",
        "measure_option_applicability": "UNRESOLVED",
        "current_links": 0,
        "publication_allowed": False,
    }


class Invalid(ValueError):
    pass


def require(value, reason):
    if not value:
        raise Invalid(reason)


def shape(value, keys):
    require(type(value) is dict and set(value) == set(keys.split()), "MANIFEST_SCHEMA")


def encoded(value):
    return (
        json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode()


def pinned(ref, limit):
    return local_ter.local_file(ref, limit)


def load_ref(ref, limit=META_LIMIT):
    return local_ter.load(pinned(ref, limit))


def _embedded(item, maximum):
    require(type(item.get("bytes")) is int and 0 < item["bytes"] <= maximum, "CAPTURE_BODY_BOUND")
    require(
        type(item.get("body_zlib_base64")) is str and len(item["body_zlib_base64"]) <= 2 * maximum,
        "CAPTURE_ENCODING_BOUND",
    )
    try:
        packed = base64.b64decode(item["body_zlib_base64"], validate=True)
        decoder = zlib.decompressobj()
        raw = decoder.decompress(packed, maximum + 1)
    except (ValueError, zlib.error):
        raise Invalid("CAPTURE_ENCODING") from None
    require(
        len(raw) <= maximum
        and decoder.eof
        and not decoder.unused_data
        and not decoder.unconsumed_tail,
        "CAPTURE_DECOMPRESSION_BOUND",
    )
    require(
        len(raw) == item["bytes"] and hashlib.sha256(raw).hexdigest() == item.get("sha256"),
        "CAPTURE_BODY_DRIFT",
    )
    return raw


def _capture(document):
    require(type(document) is dict and type(document.get("certificate")) is dict, "CAPTURE_SCHEMA")
    cert = document["certificate"]
    require(
        cert.get("sha256") == fingerprint({k: v for k, v in cert.items() if k != "sha256"}),
        "CAPTURE_SELF_HASH",
    )
    require(type(cert.get("evidence")) is dict, "CAPTURE_EVIDENCE")
    return cert["evidence"]


def _issuer_scope(scope):
    shape(scope, "directory_capture directory_original scheme_capture scheme_original")
    doc = load_ref(scope["directory_capture"])
    evidence = _capture(doc)
    raw = pinned(scope["directory_original"], XML_LIMIT)
    require(
        evidence.get("url") == DIRECTORY_URL and _embedded(evidence, XML_LIMIT) == raw,
        "ISSUER_DIRECTORY_RELATION",
    )
    # Decode the retained quote-escaped object, rather than accepting a
    # two-field substring. The original/capture equality above remains required.
    text = raw.decode("utf-8").replace('\\"', '"')
    markers = list(re.finditer(r'"mf_id"\s*:\s*(?:"22"|22)(?=\s*[,}])', text))
    require(len(markers) == 1, "ISSUER_DIRECTORY_FIELD_RELATION")

    def unique_fields(pairs):
        require(len(pairs) == len(dict(pairs)), "ISSUER_DIRECTORY_FIELD_RELATION")
        return dict(pairs)

    try:
        start = text.rfind("{", 0, markers[0].start())
        record, _ = json.JSONDecoder(object_pairs_hook=unique_fields).raw_decode(text, start)
    except (ValueError, RecursionError):
        raise Invalid("ISSUER_DIRECTORY_FIELD_RELATION") from None
    require(
        type(record) is dict and all(record.get(k) == v for k, v in DIRECTORY_ISSUER.items()),
        "ISSUER_DIRECTORY_FIELD_RELATION",
    )
    catalogue_capture = load_ref(scope["scheme_capture"])
    originals = _capture(catalogue_capture).get("originals")
    require(type(originals) is list and len(originals) <= 1000, "SCHEME_CAPTURE_SCHEMA")
    selected = [r for r in originals if type(r) is dict and r.get("url") == SCHEMES_URL]
    require(len(selected) == 1, "SCHEME_CAPTURE_SCOPE")
    body = pinned(scope["scheme_original"], XML_LIMIT)
    require(_embedded(selected[0], XML_LIMIT) == body, "SCHEME_DIRECTORY_RELATION")
    rows = sbi_book.directory(body)
    return rows, {
        "state": "RETAINED_DIRECTORY_SCOPE_WITNESS",
        "issuer": AMC,
        "public_amfi_directory_id": "22",
        "directory_source": scope["directory_original"],
        "scheme_source": scope["scheme_original"],
        "observed_at": evidence.get("observed_at"),
        "current_ownership": "NOT_ESTABLISHED",
        "attestation": "SELF_HASHED_RETAINED_LINEAGE_NOT_SIGNATURE",
    }


def _ter(manifest_ref):
    raw = pinned(manifest_ref, local_ter.LIMITS["register"])
    metadata = local_ter.load(raw)
    doc, lineage, year, month = local_ter.intake(raw, metadata.get("period"))
    rows, stats = [], Counter()
    groups = defaultdict(list)
    for ordinal, original in enumerate(doc["data"], 1):
        record = original if type(original) is dict else {}
        issues, rate_gaps = [], {}
        if type(original) is not dict or set(original) != set(local_ter.FIELDS):
            issues.append("ROW_SCHEMA")
        for field in local_ter.TEXT_FIELDS[:-1]:
            if not local_ter.text(record.get(field)):
                issues.append("TEXT:" + field)
        if record.get("scheme_type") not in {"Open Ended", "Close Ended", "Interval Fund"}:
            issues.append("SCHEME_TYPE")
        actual_date = None
        try:
            token = record.get("ter_date")
            require(
                type(token) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", token), "DATE"
            )
            parsed = date.fromisoformat(token)
            require((parsed.year, parsed.month) == (year, month), "DATE_PERIOD")
            actual_date = token
        except (ValueError, TypeError):
            issues.append("DATE_OR_PERIOD")
        amounts = {}
        for field in local_ter.RATES:
            number, state, reason, _ = local_ter.cell(record.get(field, local_ter.MISSING))
            amounts[field] = number
            stats[(field, state)] += 1
            if state not in {"NUMERIC", "ZERO"}:
                rate_gaps[field] = {"state": state, "reason": reason}
        component_checks = {}
        for prefix, plan in local_ter.PLANS:
            values = [amounts[prefix + "_" + m[0]] for m in local_ter.MEASURES]
            with localcontext() as context:
                context.prec = 128
                context.traps[Inexact] = context.traps[Rounded] = True
                residual = (
                    None
                    if any(v is None for v in values)
                    else sum(values[:4], Decimal(0)) - values[4]
                )
            component_checks[plan] = {
                "state": "UNAVAILABLE"
                if residual is None
                else "EXACT"
                if residual == 0
                else "RESIDUAL_UNRESOLVED",
                "residual": None if residual is None else str(residual),
            }
            if residual is not None and residual != 0:
                issues.append("TER_COMPONENT_RESIDUAL:" + plan)
        row = {
            "source_row": ordinal,
            "pointer": f"/data/{ordinal - 1}",
            **{k: local_ter.literal(record.get(k)) for k in local_ter.TEXT_FIELDS},
            "source_record_fingerprint": fingerprint(local_ter.literal(original)),
            "actual_date": actual_date,
            "issues": issues,
            "rate_gaps": rate_gaps,
            "component_checks": component_checks,
            "source_plan_columns": ["REGULAR", "DIRECT"],
            "plan_availability": "NOT_INFERRED_FROM_ZERO",
            "option": "NOT_REPORTED",
            "issuer": "NOT_REPORTED",
        }
        rows.append(row)
        if local_ter.text(record.get("nsdl_scheme_code")) and actual_date:
            groups[(record["nsdl_scheme_code"], actual_date)].append(row)
    collisions = []
    for (code, day), values in sorted(groups.items()):
        if len(values) > 1:
            collisions.append(
                {
                    "nsdl_scheme_code": code,
                    "date": day,
                    "source_rows": [v["source_row"] for v in values],
                    "state": "DUPLICATE"
                    if len({v["source_record_fingerprint"] for v in values}) == 1
                    else "CONFLICTING",
                }
            )
            for row in values:
                row["issues"].append("TER_CODE_DATE_COLLISION")
    return (
        rows,
        lineage,
        [{"field": k, "state": s, "cells": n} for (k, s), n in sorted(stats.items())],
        collisions,
    )


def _catalogue(ref):
    doc = load_ref(ref, CAT_LIMIT)
    shape(doc, "format as_of dataset_version funds")
    require(
        doc["format"] == "nse01-mfdata-catalogue-v1" and type(doc["as_of"]) is str,
        "CATALOGUE_FORMAT",
    )
    require(date.fromisoformat(doc["as_of"]).isoformat() == doc["as_of"], "CATALOGUE_DATE")
    require(
        type(doc["dataset_version"]) in {str, int}
        and re.fullmatch(r"[1-9][0-9]*", str(doc["dataset_version"])),
        "CATALOGUE_VERSION",
    )
    require(
        type(doc["funds"]) is list and 0 < len(doc["funds"]) <= policy()["maximum_catalogue_rows"],
        "CATALOGUE_ROW_BOUND",
    )
    bycode, byisin = defaultdict(list), defaultdict(list)
    for ordinal, row in enumerate(doc["funds"], 1):
        shape(
            row,
            "amfi_amc_name amfi_scheme_code in_scope isin_div_reinvest isin_growth_or_div_payout option_type plan_type",
        )
        require(
            type(row["amfi_scheme_code"]) is int and 10000 <= row["amfi_scheme_code"] <= 99999999,
            "CATALOGUE_CODE",
        )
        require(
            local_ter.text(row["amfi_amc_name"]) and type(row["in_scope"]) is bool,
            "CATALOGUE_ISSUER_SCOPE",
        )
        require(
            all(
                row[k] is None or type(row[k]) is str and len(row[k]) <= 64
                for k in (*SLOTS, "plan_type", "option_type")
            ),
            "CATALOGUE_SLOT_TYPE",
        )
        bycode[row["amfi_scheme_code"]].append((ordinal, row))
        for slot in SLOTS:
            if row[slot]:
                byisin[row[slot]].append({"catalogue_row": ordinal, "slot": slot, "fund": row})
    return doc, bycode, byisin


def identifier(root):
    fields = root.findall("SEBI_Codes")
    raw = [
        {"locator": f"/{root.tag}/SEBI_Codes[{i}]", "text": node.text, "nested_elements": len(node)}
        for i, node in enumerate(fields, 1)
    ]
    state, value = "HELD_DUPLICATE_OR_MISSING_DIRECT_FIELD", None
    if len(fields) == 1:
        node, value = fields[0], fields[0].text
        state = (
            "HELD_NESTED_VALUE"
            if len(node)
            else "HELD_BLANK_VALUE"
            if not isinstance(value, str) or not value.strip()
            else "HELD_AMBIGUOUS_MULTIVALUE_OR_WHITESPACE"
            if any(c.isspace() or c in ",;|" for c in value)
            else "SINGLE_WHOLE_FIELD_LITERAL"
        )
    return {
        "state": state,
        "literal": value if state == "SINGLE_WHOLE_FIELD_LITERAL" else None,
        "raw_fields": raw,
    }


def _raw_identity(root):
    # Retain exact literals even when a supported parser cannot admit a claim.
    return {
        "fund_names": [e.text for e in root.findall("Fund_Name")],
        "summary_fields": [
            {
                "fund_names": [e.text for e in s.findall("Fund_Name")],
                "codes": [e.text for e in s.findall("AMFI_Codes_To_be_phased_out")],
                "isins": [e.text for e in s.findall("ISINs")],
            }
            for s in root.findall("SchemeSummary")
        ],
        "direct_code_fields": [e.text for e in root.findall("AMFI_Codes_To_be_phased_out")],
        "direct_isin_fields": [e.text for e in root.findall("ISINs")],
        "items": [
            {
                "locator": f"/{root.tag}/Options_Names/item[{i}]",
                "code": [e.text for e in item.findall("AMFICode")],
                "isin": [e.text for e in item.findall("ISIN")],
                "label": [e.text for e in item.findall("OptionsNames")],
            }
            for i, item in enumerate(root.findall("./Options_Names/item"), 1)
        ],
    }


def _claim(claim, oid, ordinal, bycode, byisin, witnessed):
    code, isin = claim["code"], claim.get("isin")
    variant = summary.variant(claim["label"])
    distribution = summary.distribution(claim.get("isin_label") or claim["label"])
    candidates = bycode.get(code, [])
    valid = bool(isin and valid_isin(isin))
    hits = [
        {"catalogue_row": n, "slot": slot, "fund": row}
        for n, row in candidates
        for slot in SLOTS
        if valid and row[slot] == isin
    ]
    reasons = []
    if not isin:
        reasons.append("unpaired_code_claim")
    elif not valid:
        reasons.append("invalid_source_isin")
    elif not candidates:
        reasons.append("scheme_code_absent_from_historical_catalogue")
    elif not hits:
        reasons.append("exact_code_isin_pair_absent")
    if variant is None:
        reasons.append("strict_source_plan_option_unsupported")
    if hits and variant is not None:
        if any(h["fund"]["plan_type"] != variant[0] for h in hits):
            reasons.append("plan_conflict")
        if any(h["fund"]["option_type"] != variant[1] for h in hits):
            reasons.append("option_conflict")
        if any(h["fund"]["amfi_amc_name"] != AMC for h in hits):
            reasons.append("historical_catalogue_issuer_disagreement")
        expected = (
            "isin_growth_or_div_payout"
            if variant[1] == "GROWTH" or distribution and distribution[1] == "payout"
            else "isin_div_reinvest"
            if distribution and distribution[1] == "reinvestment"
            else None
        )
        if expected and any(h["slot"] != expected for h in hits):
            reasons.append("explicit_option_or_mode_slot_conflict")
    if "code_claims" in claim and (
        variant is None
        or any(
            c.get("variant") != list(variant) or c.get("distribution") is None
            for c in claim["code_claims"]
        )
    ):
        reasons.append("issuer_variant_identity_conflict")
    if len(hits) > 1:
        reasons.append("multiple_catalogue_row_or_slot_hits")
    if not witnessed:
        reasons.append("missing_issuer_witness")
    return {
        "claim_id": f"{oid}:claim[{ordinal}]",
        "occurrence_id": oid,
        "claim_ordinal": ordinal,
        "parser_claim": claim,
        "source_variant": list(variant) if variant else None,
        "source_distribution": list(distribution) if distribution else None,
        "plan_support": "REGULAR_SUPPORTED_PREDICATES"
        if variant and variant[0] == "REGULAR"
        else "DIRECT_RETAINED_NOT_REGULAR_ATTACHMENT"
        if variant
        else "UNSUPPORTED",
        "checksum_valid_isin": valid,
        "catalogue_code_rows": [{"catalogue_row": n, "fund": f} for n, f in candidates],
        "exact_code_isin_slot_hits": hits,
        "all_catalogue_isin_slot_hits": byisin.get(isin, []) if valid else [],
        "dimension_exact_key_agreement": bool(hits),
        "issuer_scope_witness": "RETAINED_DIRECTORY_SCOPE_WITNESS"
        if witnessed
        else "missing_issuer_witness",
        "historical_assessment": "unpaired_code_claim"
        if not isin
        else "held_conflicting_claim"
        if reasons
        else "historical_key_consistent",
        "reasons": reasons,
        "canonical_attachment": False,
        "accepted_current_link": False,
        "publication_allowed": False,
    }


def _parse_sources(manifest, directory, scope, catalogue):
    originals = {}
    require(
        type(manifest["originals"]) is list
        and len(manifest["originals"]) <= policy()["maximum_originals"],
        "ORIGINAL_BOUND",
    )
    for item in manifest["originals"]:
        shape(item, "kind file")
        require(item["kind"] in {"xml", "index"}, "ORIGINAL_KIND")
        raw = pinned(item["file"], XML_LIMIT)
        key = (item["kind"], item["file"]["sha256"])
        require(key not in originals, "DUPLICATE_ORIGINAL_REFERENCE")
        originals[key] = raw
    captures, capture_failures = [], []
    require(
        type(manifest["index_captures"]) is list and 1 <= len(manifest["index_captures"]) <= 16,
        "CAPTURE_BOUND",
    )
    for ref in manifest["index_captures"]:
        records = _capture(load_ref(ref)).get("originals")
        require(type(records) is list and len(records) <= 2000, "INDEX_CAPTURE_SCHEMA")
        for record in records:
            require(type(record) is dict, "INDEX_CAPTURE_RECORD")
            if "body_zlib_base64" not in record:
                capture_failures.append({k: record.get(k) for k in ("sid", "url", "error_type")})
                continue
            raw = _embedded(record, XML_LIMIT)
            key = ("index", record["sha256"])
            if key in originals:
                require(originals[key] == raw, "INDEX_CAPTURE_ORIGINAL_DRIFT")
            captures.append({k: record.get(k) for k in ("sid", "url", "sha256", "bytes")})
    directory_by_id = defaultdict(list)
    for n, row in enumerate(directory, 1):
        directory_by_id[row["scheme_id"]].append({"directory_row": n, "row": row})
    require(
        type(manifest["research_manifests"]) is list
        and 1 <= len(manifest["research_manifests"]) <= 16,
        "RESEARCH_BOUND",
    )
    occurrences, claims, raw_rejected, used, ids = [], [], [], set(), set()
    for research_ordinal, ref in enumerate(manifest["research_manifests"], 1):
        research = load_ref(ref)
        require(type(research) is dict and type(research.get("sources")) is list, "RESEARCH_SCHEMA")
        for position, source in enumerate(research["sources"], 1):
            require(
                type(source) is dict
                and type(source.get("sid")) is str
                and re.fullmatch(r"[1-9][0-9]{0,7}", source["sid"])
                and type(source.get("url")) is str,
                "RESEARCH_OCCURRENCE_SCHEMA",
            )
            require(len(occurrences) < policy()["maximum_occurrences"], "OCCURRENCE_BOUND")
            oid = f"research[{research_ordinal}]/sources[{position}]"
            require(oid not in ids, "OCCURRENCE_ID_COLLISION")
            ids.add(oid)
            ih = source.get("link_original_hash")
            require(type(ih) is str and re.fullmatch("[0-9a-f]{64}", ih), "RESEARCH_INDEX_PIN")
            indexed = originals.get(("index", ih))
            require(indexed is not None, "RESEARCH_INDEX_ORIGINAL_MISSING")
            used.add(("index", ih))
            index = local_ter.load(indexed)
            require(
                type(index) is dict
                and type(index.get("data")) is list
                and len(index["data"]) <= 1000,
                "RETURNED_INDEX_SCHEMA",
            )
            require(all(type(row) is dict for row in index["data"]), "RETURNED_INDEX_ROW_SCHEMA")
            expected_url = f"https://portal.amfiindia.com/spages/SSD_{source['sid']}.xml"
            paired = [
                {"index_ordinal": n, "row": row}
                for n, row in enumerate(index["data"], 1)
                if str(row.get("schemeId")) == source["sid"]
                and row.get("summaryXmlUrl") == source["url"]
            ]
            exact = bool(paired and source["url"] == expected_url)
            capture = [
                r
                for r in captures
                if r["sid"] == source["sid"]
                and r["sha256"] == ih
                and r["url"] == f"https://www.amfiindia.com/api/schemes/{source['sid']}/documents"
            ]
            witnessed = bool(exact and capture and directory_by_id.get(source["sid"]))
            record = {
                "occurrence_id": oid,
                "research_ordinal": research_ordinal,
                "source_ordinal": position,
                "research_manifest_sha256": ref["sha256"],
                "sid": source["sid"],
                "url": source["url"],
                "xml_sha256": source.get("sha256"),
                "index_sha256": ih,
                "index_binding": "EXACT_RETURNED_OCCURRENCES"
                if exact
                else "index_url_or_id_conflict",
                "returned_index_occurrences": [
                    {"index_ordinal": n, "row": row} for n, row in enumerate(index["data"], 1)
                ],
                "exact_returned_occurrences": paired,
                "retained_capture_occurrences": capture,
                "issuer_directory_occurrences": directory_by_id.get(source["sid"], []),
                "issuer_witness": scope["state"] if witnessed else "missing_issuer_witness",
                "claims": [],
                "raw_rejected_items": [],
                "canonical_attachment": False,
                "publication_allowed": False,
            }
            occurrences.append(record)
            if source.get("sha256") is None or source.get("bytes") is None:
                require(
                    source.get("sha256") is None and source.get("bytes") is None,
                    "INCOMPLETE_XML_PIN_PAIR",
                )
                record.update(
                    disposition="incomplete_capture",
                    parser_state="NOT_ATTEMPTED_MISSING_XML_BINDING",
                    identifier={"state": "INCOMPLETE_CAPTURE", "literal": None, "raw_fields": []},
                )
                continue
            require(
                type(source["sha256"]) is str
                and re.fullmatch("[0-9a-f]{64}", source["sha256"])
                and type(source["bytes"]) is int
                and 0 < source["bytes"] <= XML_LIMIT,
                "XML_PIN_SCHEMA_OR_BOUND",
            )
            xml = originals.get(("xml", source["sha256"]))
            require(
                xml is not None and len(xml) == source["bytes"], "XML_ORIGINAL_MISSING_OR_DRIFT"
            )
            used.add(("xml", source["sha256"]))
            if not exact:
                record.update(
                    disposition="held_conflicting_claim",
                    parser_state="NOT_PARSED_INDEX_RELATIONSHIP_FAILED",
                    identifier={
                        "state": "HELD_INDEX_RELATIONSHIP",
                        "literal": None,
                        "raw_fields": [],
                    },
                )
                continue
            try:
                root = ElementTree.fromstring(
                    xml, forbid_dtd=True, forbid_entities=True, forbid_external=True
                )
                record.update(
                    actual_layout=root.tag,
                    manifest_layout_agrees=source.get("xml_root") == root.tag,
                    raw_source_identity=_raw_identity(root),
                    identifier=identifier(root),
                )
                parsed = (
                    sbi_book.identity_rows(xml, source["url"], ih)
                    if root.tag == "root"
                    else summary.rows(xml, source["url"], ih)
                    if root.tag == "SchemeSummaryDocument"
                    else []
                )
            except (ValueError, DefusedXmlException, ElementTree.ParseError):
                record.update(
                    disposition="unsupported_layout",
                    parser_state="SAFE_XML_OR_PURE_PARSER_REJECTED",
                    identifier={"state": "HELD_XML_PARSER", "literal": None, "raw_fields": []},
                )
                continue
            require(len(claims) + len(parsed) <= policy()["maximum_claims"], "CLAIM_BOUND")
            for n, parsed_claim in enumerate(parsed, 1):
                item = _claim(parsed_claim, oid, n, catalogue[1], catalogue[2], witnessed)
                record["claims"].append(item["claim_id"])
                claims.append(item)
            if root.tag == "root":
                locators = {row["locator"] for row in parsed}
                for item in record["raw_source_identity"]["items"]:
                    if item["locator"] not in locators:
                        rejected = {
                            "occurrence_id": oid,
                            "xml_sha256": source["sha256"],
                            "raw": item,
                            "reason": "not_admitted_by_existing_pure_parser",
                            "canonical_attachment": False,
                        }
                        raw_rejected.append(rejected)
                        record["raw_rejected_items"].append(rejected)
            record.update(
                disposition="PENDING_COMPONENTS" if parsed else "unsupported_layout",
                parser_state="PARSED" if parsed else "NO_SUPPORTED_CLAIMS",
            )
    require(set(originals) == used, "UNUSED_ORIGINAL_REFERENCES")
    bycode = defaultdict(list)
    for claim in claims:
        bycode[claim["parser_claim"]["code"]].append(claim)
    conflicts = []
    for code, values in sorted(bycode.items()):
        variants = {tuple(c["source_variant"]) for c in values if c["source_variant"]}
        if len(variants) > 1:
            conflicts.append(
                {
                    "code": code,
                    "source_plan_options": [list(v) for v in sorted(variants)],
                    "claim_ids": [c["claim_id"] for c in values],
                }
            )
            for claim in values:
                claim["reasons"].append("cross_occurrence_code_plan_option_conflict")
                claim["historical_assessment"] = "held_conflicting_claim"
    lookup = {c["claim_id"]: c for c in claims}
    for record in occurrences:
        values = [lookup[k] for k in record["claims"]]
        if values:
            record["disposition"] = (
                "held_conflicting_claim"
                if any(v["reasons"] for v in values)
                else "historical_key_consistent"
            )
    return occurrences, claims, raw_rejected, conflicts, capture_failures


def _relationships(occurrences, claims, rows, catalogue):
    bycode, byocc = defaultdict(list), defaultdict(list)
    for row in rows:
        if local_ter.text(row["nsdl_scheme_code"]):
            bycode[row["nsdl_scheme_code"]].append(row)
    for claim in claims:
        byocc[claim["occurrence_id"]].append(claim)
    edges = []
    for o in occurrences:
        literal = o["identifier"]["literal"]
        matched = bycode.get(literal, []) if literal is not None else []
        o["exact_TER_row_ids"] = [r["source_row"] for r in matched]
        o["overlap_state"] = (
            "EXACT_LITERAL_OVERLAP"
            if matched
            else "NO_LITERAL_OVERLAP"
            if literal is not None
            else "NO_ELIGIBLE_IDENTIFIER"
        )
        if not matched:
            continue
        children = byocc[o["occurrence_id"]]
        identity = o.get("raw_source_identity", {})
        source_names = identity.get("fund_names", []) + [
            name
            for summary_field in identity.get("summary_fields", [])
            for name in summary_field["fund_names"]
        ]
        names = sorted({r["scheme_name"] for r in matched if type(r["scheme_name"]) is str})
        edges.append(
            {
                "edge_id": o["occurrence_id"] + ":SEBI_Codes",
                "state": "candidate_evidence",
                "occurrence_id": o["occurrence_id"],
                "xml_sha256": o["xml_sha256"],
                "index_sha256": o["index_sha256"],
                "SEBI_Codes_literal": literal,
                "nsdl_scheme_code_literal": literal,
                "xml_locator": o["identifier"]["raw_fields"][0]["locator"],
                "TER_row_ids": [r["source_row"] for r in matched],
                "TER_names": names,
                "TER_dates": sorted({r["actual_date"] for r in matched if r["actual_date"]}),
                "source_fund_names": source_names,
                "literal_name_assessment": "LITERAL_NAME_SAME"
                if len(source_names) == 1 and set(source_names) == set(names)
                else "LITERAL_NAME_DIFFERENCE_REQUIRES_REVIEW",
                "TER_row_issues": [
                    {
                        "source_row": r["source_row"],
                        "issues": r["issues"],
                        "rate_gaps": r["rate_gaps"],
                    }
                    for r in matched
                    if r["issues"] or r["rate_gaps"]
                ],
                "child_claim_ids": o["claims"],
                "historical_consistent_child_ids": [
                    c["claim_id"]
                    for c in children
                    if c["historical_assessment"] == "historical_key_consistent"
                ],
                "held_child_ids": [
                    c["claim_id"]
                    for c in children
                    if c["historical_assessment"] != "historical_key_consistent"
                ],
                "raw_rejected_child_items": o["raw_rejected_items"],
                "parent_disposition": o["disposition"],
                "issuer_scope_witness": o["issuer_witness"],
                "TER_issuer": "NOT_REPORTED",
                "issuer_agreement": "NOT_ESTABLISHED_TER_HAS_NO_ISSUER_FIELD",
                "domain_equivalence": "NOT_ESTABLISHED",
                "identity_effective_dates": "NOT_REPORTED",
                "measure_to_option_applicability": "UNRESOLVED_NO_COPY_TO_ALL_OPTIONS",
                "historical_catalogue_as_of": catalogue["as_of"],
                "historical_catalogue_version": catalogue["dataset_version"],
                "current_ownership": "NOT_ESTABLISHED",
                "canonical_attachment": False,
                "accepted_current_link": False,
                "publication_allowed": False,
            }
        )
    coverage = []
    for code, values in sorted(bycode.items()):
        related = [e for e in edges if e["nsdl_scheme_code_literal"] == code]
        names = sorted({r["scheme_name"] for r in values if type(r["scheme_name"]) is str})
        hashes = sorted({e["xml_sha256"] for e in related})
        coverage.append(
            {
                "nsdl_scheme_code": code,
                "source_names": names,
                "source_row_ids": [r["source_row"] for r in values],
                "source_row_count": len(values),
                "name_date_records": [
                    {
                        "scheme_name": name,
                        "TER_row_ids": [
                            r["source_row"] for r in values if r["scheme_name"] == name
                        ],
                        "dates": sorted(
                            {
                                r["actual_date"]
                                for r in values
                                if r["scheme_name"] == name and r["actual_date"]
                            }
                        ),
                    }
                    for name in names
                ],
                "source_dates": sorted({r["actual_date"] for r in values if r["actual_date"]}),
                "candidate_edge_ids": [e["edge_id"] for e in related],
                "XML_occurrences": len(related),
                "XML_originals": hashes,
                "multiple_XML_original_parents": len(hashes) > 1,
                "multiple_TER_names": len(names) > 1,
                "coverage_state": "candidate_evidence"
                if related
                else "NO_LITERAL_MATCH_IN_SUPPLIED_CORPUS",
                "absence_scope": "SUPPLIED_CORPUS_ONLY_NOT_MARKET_ABSENCE",
                "accepted_current_links": 0,
                "publication_allowed": False,
            }
        )
    return edges, coverage


def prepare(manifest_ref):
    manifest = load_ref(manifest_ref)
    shape(
        manifest,
        "format profile ter_manifest catalogue research_manifests issuer_scope index_captures originals",
    )
    require(
        manifest["format"] == FORMAT and manifest["profile"] == "sbi-retained-v1",
        "MANIFEST_PROFILE",
    )
    rows, lineage, rate_states, collisions = _ter(manifest["ter_manifest"])
    catalogue = _catalogue(manifest["catalogue"])
    directory, scope = _issuer_scope(manifest["issuer_scope"])
    occurrences, claims, raw_rejected, conflicts, capture_failures = _parse_sources(
        manifest, directory, scope, catalogue
    )
    edges, coverage = _relationships(occurrences, claims, rows, catalogue[0])
    referenced = {k for edge in edges for k in edge["child_claim_ids"]}
    overlap_claims = [c for c in claims if c["claim_id"] in referenced]
    summary_counts = {
        "manifest_occurrences": len(occurrences),
        "complete_XML_occurrences": sum(o.get("xml_sha256") is not None for o in occurrences),
        "distinct_XML_originals": len(
            {o["xml_sha256"] for o in occurrences if o.get("xml_sha256")}
        ),
        "occurrence_dispositions": dict(
            sorted(Counter(o["disposition"] for o in occurrences).items())
        ),
        "identifier_states": dict(
            sorted(Counter(o["identifier"]["state"] for o in occurrences).items())
        ),
        "literal_overlap_XML_occurrences": len(edges),
        "distinct_overlapping_TER_tokens": len({e["SEBI_Codes_literal"] for e in edges}),
        "single_literal_no_overlap_XML_occurrences": sum(
            o["overlap_state"] == "NO_LITERAL_OVERLAP" for o in occurrences
        ),
        "distinct_TER_tokens": len(coverage),
        "distinct_unmatched_TER_tokens": sum(not c["candidate_edge_ids"] for c in coverage),
        "TER_records": len(rows),
        "unique_overlapped_TER_source_rows": len({k for e in edges for k in e["TER_row_ids"]}),
        "edge_to_TER_record_occurrences": sum(len(e["TER_row_ids"]) for e in edges),
        "TER_name_change_tokens": sum(c["multiple_TER_names"] for c in coverage),
        "parsed_claim_occurrences": len(claims),
        "claim_assessments": dict(
            sorted(Counter(c["historical_assessment"] for c in claims).items())
        ),
        "exact_key_claim_occurrences": sum(c["dimension_exact_key_agreement"] for c in claims),
        "unique_parsed_code_isin_pairs": len(
            {(c["parser_claim"]["code"], c["parser_claim"].get("isin")) for c in claims}
        ),
        "raw_rejected_child_items": len(raw_rejected),
        "unsupported_parents": sum(o["disposition"] == "unsupported_layout" for o in occurrences),
        "overlap_child_claim_occurrences": len(overlap_claims),
        "overlap_child_assessments": dict(
            sorted(Counter(c["historical_assessment"] for c in overlap_claims).items())
        ),
        "overlap_raw_rejected_child_items": sum(len(e["raw_rejected_child_items"]) for e in edges),
        "overlap_parent_dispositions": dict(
            sorted(Counter(e["parent_disposition"] for e in edges).items())
        ),
        "catalogue_version": catalogue[0]["dataset_version"],
        "catalogue_as_of": catalogue[0]["as_of"],
        "catalogue_rows": len(catalogue[0]["funds"]),
        "expanded_measure_facts": 0,
        "accepted_current_links": 0,
        "publication_allowed": False,
        "coverage_note": "counts are supplied-corpus historical evidence, not current identity, universe coverage or eligibility",
    }
    require(
        sum(summary_counts["occurrence_dispositions"].values()) == len(occurrences),
        "OCCURRENCE_ACCOUNTING",
    )
    hashes = {
        name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
        for name, module in (
            ("local_ter", local_ter),
            ("sbi_book", sbi_book),
            ("amfi_summary_identity", summary),
        )
    }
    hashes["implementation"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    return {
        "manifest.json": {
            "format": FORMAT,
            "input_manifest": manifest_ref,
            "inputs": manifest,
            "policy": policy(),
            "policy_sha256": fingerprint(policy()),
            "parser_hashes": hashes,
            "dependency": {
                "distribution": "defusedxml",
                "version": version("defusedxml"),
                "safe_xml_module_sha256": hashlib.sha256(
                    Path(ElementTree.__file__).read_bytes()
                ).hexdigest(),
            },
            "TER_lineage": lineage,
            "issuer_scope": scope,
            "catalogue": {k: catalogue[0][k] for k in ("format", "as_of", "dataset_version")},
            "source_dates_not_inspection_time": True,
            "accepted_current_links": 0,
            "publication_allowed": False,
        },
        "ter-records.json": rows,
        "occurrences.json": occurrences,
        "claims.json": claims,
        "candidate-evidence.json": edges,
        "coverage.json": coverage,
        "worklists.json": {
            "raw_rejected_children": raw_rejected,
            "cross_occurrence_conflicts": conflicts,
            "historical_failed_index_attempts": capture_failures,
            "TER_rate_validation_counts": rate_states,
            "TER_date_collisions": collisions,
            "TER_row_issues": [
                {"source_row": r["source_row"], "issues": r["issues"], "rate_gaps": r["rate_gaps"]}
                for r in rows
                if r["issues"] or r["rate_gaps"]
            ],
            "unmatched_TER_tokens": [c for c in coverage if not c["candidate_edge_ids"]],
            "common_unresolved_components": [
                "DOMAIN_EQUIVALENCE",
                "TEMPORAL_IDENTITY_AUTHORITY",
                "TER_ISSUER_NOT_REPORTED",
                "MEASURE_TO_OPTION_APPLICABILITY",
            ],
            "unsupported_or_incomplete_occurrences": [
                {
                    "occurrence_id": o["occurrence_id"],
                    "state": o["disposition"],
                    "parser_state": o["parser_state"],
                }
                for o in occurrences
                if o["disposition"] in {"unsupported_layout", "incomplete_capture"}
            ],
        },
        "summary.json": summary_counts,
    }


def write_outputs(result, output):
    require(type(result) is dict and set(result) == OUTPUTS, "OUTPUT_SET")
    directory = Path(output)
    directory.mkdir(parents=False, exist_ok=False)
    hashes, total = {}, 0
    for name in sorted(OUTPUTS):
        raw = encoded(result[name])
        total += len(raw)
        require(total <= policy()["maximum_output_bytes"], "OUTPUT_BYTE_BOUND")
        with (directory / name).open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        hashes[name] = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    receipt = {
        "format": FORMAT,
        "complete": True,
        "outputs": hashes,
        "state": "candidate_evidence",
        "accepted_current_links": 0,
        "publication_allowed": False,
    }
    with (directory / "COMPLETE.json").open("xb") as stream:
        stream.write(encoded(receipt))
        stream.flush()
        os.fsync(stream.fileno())
    return receipt


def run_local(manifest_path, manifest_hash, manifest_bytes, output):
    ref = {"path": str(manifest_path), "bytes": manifest_bytes, "sha256": manifest_hash}
    result = prepare(ref)
    write_outputs(result, output)
    return result["summary.json"]
