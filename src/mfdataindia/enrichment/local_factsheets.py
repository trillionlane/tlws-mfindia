"""Bounded local source evidence only; never canonical attachment or publication."""

import csv
import hashlib
import io
import json
import os
import re
import stat
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from mfdataindia.enrichment import (
    absl_expansion,
    monthly_facts,
    monthly_pdf,
    pdf_security_v3,
    sbi_book,
)
from mfdataindia.review.policy import fingerprint

VERSION = "local-factsheet-evidence-v1"
FIELDS = (*absl_expansion.FIELDS, "total_expense_ratio")
PROFILES = {
    "SBI": (sbi_book, "SBI Mutual Fund"),
    "ABSL": (absl_expansion, "Aditya Birla Sun Life Mutual Fund"),
}
INTAKE_BYTES = 64 * 1024 * 1024  # Hash intake only, NOT permission to decode.
METADATA_BYTES = 2 * 1024 * 1024


class Invalid(ValueError):
    pass


def encoded(value):
    return (
        json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    ).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise Invalid("duplicate JSON key")
        result[key] = value
    return result


def _json(content):
    def forbidden(_):
        raise Invalid("non-integer JSON number")

    return json.loads(
        content, object_pairs_hook=_pairs, parse_float=forbidden, parse_constant=forbidden
    )


def original(path, maximum):
    """Regular original, no final symlink, bounded read with concurrent-change check."""
    path = Path(path)
    if not path.is_absolute():
        raise Invalid("absolute local input required")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= maximum:
            raise Invalid("input type or byte bound")
        content = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
        current = path.lstat()

        def keys(s):
            return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)

        if (
            keys(before) != keys(after)
            or keys(after) != keys(current)
            or len(content) != before.st_size
        ):
            raise Invalid("input changed while reading")
    return content


def pinned(ref, maximum=METADATA_BYTES):
    if not isinstance(ref, dict) or set(ref) != {"path", "bytes", "sha256"}:
        raise Invalid("exact input reference required")
    if type(ref["bytes"]) is not int or not re.fullmatch("[0-9a-f]{64}", ref["sha256"]):
        raise Invalid("input pin shape")
    content = original(ref["path"], maximum)
    if len(content) != ref["bytes"] or digest(content) != ref["sha256"]:
        raise Invalid("input pin drift")
    return content


def _shape(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise Invalid("unexpected schema")


def _plan(plan, books):
    _shape(plan, "version register_sha256 evidence books")
    if (
        plan["version"] != VERSION
        or not isinstance(plan["evidence"], list)
        or not 1 <= len(plan["evidence"]) <= 8
    ):
        raise Invalid("plan version/evidence")
    for ref in plan["evidence"]:
        pinned(ref)
    if not isinstance(plan["books"], list) or len(plan["books"]) != len(books):
        raise Invalid("complete book plan required")
    indexed = {}
    attempts = pages = 0
    for item in plan["books"]:
        _shape(item, "path sha256 issuer profile windows document_kind prior_assessment")
        if item["path"] in indexed or item["document_kind"] not in {
            "monthly",
            "reference",
            "unknown",
        }:
            raise Invalid("duplicate book or kind")
        if not isinstance(item["issuer"], str) or not 1 <= len(item["issuer"]) <= 200:
            raise Invalid("issuer label required")
        if not isinstance(item["prior_assessment"], str) or len(item["prior_assessment"]) > 3000:
            raise Invalid("bounded prior assessment claim required")
        windows = item["windows"]
        if not isinstance(windows, list) or len(windows) > 4:
            raise Invalid("window bound")
        selected = set()
        for window in windows:
            if (
                not isinstance(window, list)
                or len(window) != 2
                or any(type(n) is not int for n in window)
                or not 1 <= window[0] <= window[1] <= 400
                or window[1] - window[0] >= 24
            ):
                raise Invalid("frozen page bound")
            numbers = set(range(window[0], window[1] + 1))
            if selected & numbers:
                raise Invalid("overlapping windows")
            selected |= numbers
        if item["profile"] is not None:
            if (
                item["profile"] not in PROFILES
                or PROFILES[item["profile"]][1] != item["issuer"]
                or item["document_kind"] != "monthly"
                or not windows
            ):
                raise Invalid("exact profile issuer/monthly binding required")
        elif windows:
            raise Invalid("no generic decoder profile")
        attempts += bool(windows)
        pages += len(selected)
        indexed[item["path"]] = item
    if attempts > 4 or pages > 24:
        raise Invalid("selected comparison bound")
    if set(indexed) != {b["path"] for b in books} or any(
        indexed[b["path"]]["sha256"] != b["sha256"] for b in books
    ):
        raise Invalid("plan/register mismatch")
    return indexed


def _context(profile, text):
    if profile == "SBI":
        dates = re.findall(r"(?m)^AUM as on\s+([0-9]{2}/[0-9]{2}/[0-9]{4})[:\s]", text)
        return sorted({datetime.strptime(d, "%d/%m/%Y").date().isoformat() for d in dates})
    dates = re.findall(r"(?m)^AUM as on ([A-Za-z]+ [0-9]{1,2},\s*[0-9]{4}) ", text)
    return sorted({monthly_facts.english_date(d) for d in dates})


def source_fields(profile, extraction):
    """Use only pure reviewed seams, no Request/Variant/bridge or inferred code."""
    module = PROFILES[profile][0]
    result = []
    for detail in module.detail_pages(extraction):
        if detail.get("layout"):
            continue  # Ready-reckoner fallback needs a separate reviewed source selection.
        page = detail["page"] if profile == "SBI" else detail["detail"]
        dates = _context(profile, page["text"])
        if profile == "SBI":
            headings = re.findall(
                r"(?m)^SBI [A-Z][A-Z0-9 &()/+-]{4,150}(?:\n(?:[A-Z][A-Z &()/+-]{3,80}))?\s*$",
                page["text"],
            )
            if len(headings) != 1:
                continue
            name = headings[0].strip()  # Original spelling/line wrapping, never canonical identity.
            support = [page]
        else:
            name = detail["name"]
            support = [page] + ([detail["changes"]] if detail["changes"] else [])
        if len(dates) != 1:
            result.append((name, support, {}, "source_context_missing_or_ambiguous"))
            continue
        if profile == "SBI":
            values = module.fields(page["text"], dates[0])
        else:
            values = module.fields(
                {"scheme_name": name},
                page["text"],
                detail["changes"]["text"] if detail["changes"] else "",
                as_of=dates[0],
                regular_ber_allowed=bool(re.search(r"(?m)^Regular Plan: BER ", page["text"])),
            )
        result.append((name, support, values, None))
    return result


def dated_latest(candidates):
    """Source-label grouping only; not a name join or canonical current head."""
    groups = defaultdict(list)
    for item in candidates:
        groups[(item["issuer"], item["source_scheme"], item["field"], item["scope"])].append(item)
    result = []
    for key, items in sorted(groups.items()):
        dated = [i for i in items if i["field_effective_date"] is not None]
        day = max((i["field_effective_date"] for i in dated), default=None)
        selected = [i for i in dated if i["field_effective_date"] == day]
        signatures = {encoded([i["value"], i["unit"]]) for i in selected}
        result.append(
            {
                "issuer": key[0],
                "source_scheme": key[1],
                "field": key[2],
                "scope": key[3],
                "group_basis": "exact_source_label_only_not_canonical_identity",
                "latest_eligible_field_date": day,
                "status": "equal_date_conflict"
                if len(signatures) > 1
                else "dated_source_only"
                if selected
                else "no_explicit_field_date",
                "candidate_ids": [i["id"] for i in selected],
                "canonical_selection": "UNAVAILABLE_IDENTITY_UNRESOLVED",
            }
        )
    return result


def prepare(register_ref, plan_ref):
    register_bytes, plan_bytes = pinned(register_ref), pinned(plan_ref)
    register, plan = _json(register_bytes), _json(plan_bytes)
    if plan.get("register_sha256") != digest(register_bytes):
        raise Invalid("plan register pin")
    entries = [r for r in register["files"] if r["dataset"] == "FACTSHEETS"]
    books = [r for r in entries if r["path"].endswith(".pdf")]
    reports = [r for r in entries if r["path"].endswith(".csv")]
    if (
        not 1 <= len(books) <= 100
        or len(reports) != 1
        or len(entries) != len(books) + 1
        or len({b["path"] for b in books}) != len(books)
    ):
        raise Invalid("factsheet inventory shape")
    report = reports[0]
    report_bytes = pinned({k: report[k] for k in ("path", "bytes", "sha256")})
    report_rows = list(csv.DictReader(io.StringIO(report_bytes.decode("utf-8-sig"))))
    if not 1 <= len(report_rows) <= 100 or any(
        not {"amc", "file", "edition_month", "as_on_date", "coverage", "validation", "parts"}
        <= r.keys()
        for r in report_rows
    ):
        raise Invalid("report schema/bound")
    decisions = _plan(plan, books)
    manifest, evidence, candidates, worklists = [], [], [], []
    for book in sorted(books, key=lambda b: b["path"]):
        decision = decisions[book["path"]]
        ref = {k: book[k] for k in ("path", "bytes", "sha256")}
        claims = [r for r in report_rows if r["file"] == book["path"]]
        record = {
            **ref,
            "issuer": decision["issuer"],
            "report_claims": claims,
            "prior_assessment_claim": decision["prior_assessment"],
            "document_kind": decision["document_kind"],
            "edition_basis": "prior_pinned_assessment_not_field_date",
            "profile": decision["profile"],
            "whole_book_coverage": False,
            "canonical_identity": "UNRESOLVED",
        }
        manifest.append(record)
        try:
            content = original(book["path"], INTAKE_BYTES)
        except FileNotFoundError:
            record["state"] = "MISSING"
            continue
        except (OSError, Invalid):
            record["state"] = "INVALID_OR_BOUND"
            continue
        record["observed_sha256"], record["observed_bytes"] = digest(content), len(content)
        if record["observed_sha256"] != ref["sha256"] or len(content) != ref["bytes"]:
            record["state"] = "DRIFT"
            continue
        if not content.startswith(b"%PDF-"):
            record["state"] = "INVALID_PDF"
            continue
        if decision["document_kind"] != "monthly":
            record["state"] = "NOT_MONTHLY_OR_UNCLASSIFIED"
            continue
        if len(content) > 16 * 1024 * 1024:
            record["state"] = "MONTHLY_DECODER_BYTE_BOUND"
            continue
        if not decision["profile"]:
            record["state"] = "UNSUPPORTED_PROFILE_NOT_DECODED"
            continue
        if len(claims) != 1 or claims[0]["amc"] != decision["issuer"]:
            record["state"] = "REPORT_ISSUER_MISSING_OR_AMBIGUOUS"
            continue
        try:
            pdf_security_v3.require_runtime()
            extracts = [
                monthly_pdf.extract(content, start=a, end=b) for a, b in decision["windows"]
            ]
            for extraction in extracts:
                pdf_security_v3.admit_extraction(
                    extraction,
                    dependency=pdf_security_v3.dependency_contract(),
                    engine_hash=digest(
                        Path(monthly_pdf.__file__).read_bytes()
                        + Path(monthly_pdf.__file__)
                        .with_name("_monthly_pdf_worker.py")
                        .read_bytes()
                    ),
                    policy_hash=fingerprint(monthly_pdf.policy()),
                )
                if extraction["source_hash"] != ref["sha256"]:
                    raise Invalid("decoder source mismatch")
                for page in extraction["pages"]:
                    if digest(page["text"].encode()) != page["text_hash"]:
                        raise Invalid("decoder text mismatch")
            field_sets = [
                (e, row) for e in extracts for row in source_fields(decision["profile"], e)
            ]
        except (ValueError, RuntimeError, KeyError, TypeError):
            record["state"] = "BOUNDED_DECODER_OR_LAYOUT_FAILURE"
            continue
        record["state"] = "SELECTED_PAGES_ONLY" if field_sets else "NO_SUPPORTED_DETAIL"
        record["windows"] = decision["windows"]
        evidence.extend({"book_sha256": ref["sha256"], "extraction": e} for e in extracts)
        for extraction, (name, support, values, reason) in field_sets:
            for field in FIELDS:
                value = values.get(field)
                base = {
                    "book_sha256": ref["sha256"],
                    "issuer": decision["issuer"],
                    "source_scheme": name,
                    "field": field,
                    "pages": [{"page": p["page"], "text_hash": p["text_hash"]} for p in support],
                }
                if not value or value["status"] != "accepted":
                    worklists.append(
                        {
                            **base,
                            "reason": reason
                            or (value or {}).get("reason")
                            or "pure_profile_field_not_supported",
                        }
                    )
                    continue
                if not value["raw_value"] or not any(
                    value["raw_value"] in p["text"] for p in support
                ):
                    worklists.append({**base, "reason": "literal_field_evidence_unavailable"})
                    continue
                if field in {"aum", "base_expense_ratio", "total_expense_ratio"}:
                    expected = "INR_crore" if field == "aum" else "percent"
                    if (
                        value["unit"] != expected
                        or not isinstance(value["value"], str)
                        or not Decimal(value["value"]).is_finite()
                    ):
                        raise Invalid("exact numeric value/unit required")
                candidate = {
                    **base,
                    **{k: v for k, v in value.items() if k != "status"},
                    "status": "source_candidate",
                    "canonical_identity": "UNRESOLVED",
                    "canonical_fund": None,
                    "publication_allowed": False,
                    "profile": decision["profile"],
                    "extractor_hash": extraction["engine_hash"],
                    "policy_hash": extraction["policy_hash"],
                }
                candidate["id"] = digest(encoded(candidate))
                candidates.append(candidate)
    for book in manifest:
        worklists.append(
            {
                "book_sha256": book["sha256"],
                "issuer": book["issuer"],
                "reason": "canonical_identity_unresolved"
                if book["state"] == "SELECTED_PAGES_ONLY"
                else book["state"],
                "next_action": "review pinned issuer/variant evidence or bounded compatible profile; no implicit attachment",
            }
        )
    if len({c["id"] for c in candidates}) != len(candidates):
        raise Invalid("duplicate source candidate")
    profiles = {
        key: digest(Path(module.__file__).read_bytes()) for key, (module, _) in PROFILES.items()
    }
    summary = {
        "version": VERSION,
        "books": len(books),
        "states": dict(sorted(Counter(b["state"] for b in manifest).items())),
        "source_candidates": len(candidates),
        "candidate_fields": dict(sorted(Counter(c["field"] for c in candidates).items())),
        "worklist_items": len(worklists),
        "canonical_links": 0,
        "publication_allowed": False,
        "accepted_head_comparison": "UNAVAILABLE_NO_PINNED_CANONICAL_OR_ACCEPTED_HEAD",
        "report_rows": len(report_rows),
        "report_without_registered_pdf": [r for r in report_rows if r["file"] not in decisions],
        "coverage": "selected pages only; collector full/valid labels are claims, not whole-AMC coverage",
    }
    return {
        "manifest.json": {
            "version": VERSION,
            "register": register_ref,
            "plan": plan_ref,
            "report": report,
            "evidence": plan["evidence"],
            "parser_hashes": profiles,
            "implementation_sha256": digest(Path(__file__).read_bytes()),
            "dependency_contract": pdf_security_v3.dependency_contract(),
            "books": manifest,
        },
        "evidence.json": evidence,
        "candidates.json": candidates,
        "worklists.json": worklists,
        "latest-source-fields.json": dated_latest(candidates),
        "summary.json": summary,
    }


def write_outputs(result, output):
    """No overwrite/replay. Incomplete directories never carry a complete receipt."""
    output = Path(output)
    output.mkdir(parents=False, exist_ok=False)
    hashes = {}
    for name, value in sorted(result.items()):
        if name not in {
            "manifest.json",
            "evidence.json",
            "candidates.json",
            "worklists.json",
            "latest-source-fields.json",
            "summary.json",
        }:
            raise Invalid("output name")
        content = encoded(value)
        with (output / name).open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        hashes[name] = {"sha256": digest(content), "bytes": len(content)}
    if set(hashes) != {
        "manifest.json",
        "evidence.json",
        "candidates.json",
        "worklists.json",
        "latest-source-fields.json",
        "summary.json",
    }:
        raise Invalid("incomplete output set")
    receipt = {
        "version": VERSION,
        "complete": True,
        "outputs": hashes,
        "publication_allowed": False,
    }
    with (output / "COMPLETE.json").open("xb") as stream:
        stream.write(encoded(receipt))
        stream.flush()
        os.fsync(stream.fileno())
    return receipt
