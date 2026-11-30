"""Pure occurrence-level NSE route matching; no transport, SQL or activation.

Authoritative confirmation requires a snapshot-scoped approved issuer and one
exact canonical variant/ISIN-slot witness.  Names, plan/option words, ABSL
expansion and scheme-code suffixes are retained only as candidate signals.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import re

from . import contract as c
from .schema import HEADERS44

PROFILE = "nse-route-match-v1"
TRANSACTION_ELIGIBILITY = "NOT_ESTABLISHED"
RUNTIME_ACTIVATION = "NOT_EVALUATED"

ISSUER_STATES = frozenset({"APPROVED", "HELD", "EXCLUDED"})
SLOT_FIELDS = (
    ("GROWTH_OR_DIV_PAYOUT", "isin_growth_or_div_payout"),
    ("DIV_REINVEST", "isin_div_reinvest"),
)
SNAPSHOT_KEYS = frozenset({"snapshot_id", "source_sha256", "headers", "occurrences"})
CANONICAL_KEYS = frozenset({"source_sha256", "variants"})
ISSUER_DOCUMENT_KEYS = frozenset(
    {"snapshot_id", "source_sha256", "policy_sha256", "issuers"}
)
OCCURRENCE_KEYS = frozenset({"row_ordinal", "source_line", "fields"})
VARIANT_KEYS = frozenset(
    {
        "variant_key",
        "amc_id",
        "amfi_scheme_code",
        "durable_family_id",
        "option_type",
        "periodicity",
        "isin_growth_or_div_payout",
        "isin_div_reinvest",
        "match_scope",
    }
)
ISSUER_KEYS = frozenset(
    {"provider_amc_code", "state", "amc_id", "reason", "evidence_ref"}
)
ISIN = re.compile(r"[A-Z0-9]{12}\Z")


def canonical_variant_key(variant):
    """Return the accepted canonical MF variant identity key."""
    return "|".join(
        str(value) if value is not None else ""
        for value in (
            variant["amc_id"],
            variant["amfi_scheme_code"],
            variant["durable_family_id"],
            variant["option_type"],
            variant["periodicity"],
            variant["isin_growth_or_div_payout"],
            variant["isin_div_reinvest"],
        )
    )


def _strict_dict(value, keys, reason):
    c.require(type(value) is dict and set(value) == keys, reason)
    return value


def _nonempty(value):
    return type(value) is str and bool(value.strip())


def _hash(value):
    return type(value) is str and c.HASH.fullmatch(value)


def _validate_snapshot(snapshot):
    _strict_dict(snapshot, SNAPSHOT_KEYS, "ROUTE_SNAPSHOT_INVALID")
    c.require(_nonempty(snapshot["snapshot_id"]), "ROUTE_SNAPSHOT_INVALID")
    c.require(_hash(snapshot["source_sha256"]), "ROUTE_SNAPSHOT_INVALID")
    c.require(snapshot["headers"] == list(HEADERS44), "ROUTE_HEADERS_DIFFER")
    occurrences = snapshot["occurrences"]
    c.require(type(occurrences) is list, "ROUTE_OCCURRENCES_INVALID")
    prior_ordinal = 0
    prior_line = 1
    for occurrence in occurrences:
        _strict_dict(occurrence, OCCURRENCE_KEYS, "ROUTE_OCCURRENCE_INVALID")
        ordinal = occurrence["row_ordinal"]
        source_line = occurrence["source_line"]
        fields = occurrence["fields"]
        c.require(
            type(ordinal) is int
            and ordinal > prior_ordinal
            and type(source_line) is int
            and source_line > prior_line
            and source_line == ordinal + 1,
            "ROUTE_OCCURRENCE_ORDER_INVALID",
        )
        c.require(
            type(fields) is dict
            and list(fields) == list(HEADERS44)
            and all(type(value) is str for value in fields.values()),
            "ROUTE_FIELDS_INVALID",
        )
        prior_ordinal = ordinal
        prior_line = source_line
    return occurrences


def _validate_variants(canonical):
    _strict_dict(canonical, CANONICAL_KEYS, "CANONICAL_VARIANTS_INVALID")
    c.require(_hash(canonical["source_sha256"]), "CANONICAL_VARIANTS_INVALID")
    variants = canonical["variants"]
    c.require(type(variants) is list, "CANONICAL_VARIANTS_INVALID")
    by_key = {}
    for variant in variants:
        _strict_dict(variant, VARIANT_KEYS, "CANONICAL_VARIANT_INVALID")
        c.require(
            type(variant["amc_id"]) is int
            and variant["amc_id"] > 0
            and type(variant["amfi_scheme_code"]) is int
            and variant["amfi_scheme_code"] > 0
            and _nonempty(variant["durable_family_id"])
            and _nonempty(variant["option_type"])
            and (variant["periodicity"] is None or _nonempty(variant["periodicity"]))
            and variant["match_scope"] == "IN_SCOPE",
            "CANONICAL_VARIANT_INVALID",
        )
        for _, field in SLOT_FIELDS:
            value = variant[field]
            c.require(value is None or (type(value) is str and ISIN.fullmatch(value)),
                      "CANONICAL_VARIANT_ISIN_INVALID")
        key = canonical_variant_key(variant)
        c.require(variant["variant_key"] == key and key not in by_key,
                  "CANONICAL_VARIANT_KEY_INVALID")
        by_key[key] = variant
    return by_key


def _validate_issuers(issuer_references, snapshot):
    _strict_dict(issuer_references, ISSUER_DOCUMENT_KEYS, "ISSUER_REFERENCES_INVALID")
    c.require(
        issuer_references["snapshot_id"] == snapshot["snapshot_id"]
        and issuer_references["source_sha256"] == snapshot["source_sha256"],
        "ISSUER_REFERENCE_SCOPE_DIFFERS",
    )
    c.require(_hash(issuer_references["policy_sha256"]), "ISSUER_REFERENCES_INVALID")
    issuers = issuer_references["issuers"]
    c.require(type(issuers) is list, "ISSUER_REFERENCES_INVALID")
    by_code = {}
    for issuer in issuers:
        _strict_dict(issuer, ISSUER_KEYS, "ISSUER_REFERENCE_INVALID")
        code = issuer["provider_amc_code"]
        state = issuer["state"]
        amc_id = issuer["amc_id"]
        c.require(
            _nonempty(code)
            and state in ISSUER_STATES
            and (amc_id is None or (type(amc_id) is int and amc_id > 0))
            and _nonempty(issuer["reason"])
            and _nonempty(issuer["evidence_ref"])
            and code not in by_code,
            "ISSUER_REFERENCE_INVALID",
        )
        c.require(state != "APPROVED" or amc_id is not None, "APPROVED_ISSUER_AMC_REQUIRED")
        by_code[code] = issuer
    return by_code


def _candidate_signals(fields):
    """Literal signals for review only; never consulted by confirmation gates."""
    name = fields["SCHEME NAME"].upper()
    scheme_code = fields["SCHEME CODE"].upper()
    tokens = tuple(token for token in scheme_code.split("-") if token)
    return {
        "authority": "CANDIDATE_ONLY_NOT_CONFIRMATION_AUTHORITY",
        "family_joined": re.sub(r"[^A-Z0-9]", "", name),
        "plan_literals": [literal for literal in ("DIRECT", "REGULAR") if literal in name],
        "option_literals": [
            literal for literal in ("GROWTH", "IDCW", "DIVIDEND", "PAYOUT", "REINVEST")
            if literal in name
        ],
        "absl_expansion_signal": bool(re.search(r"\bABSL\b", name)),
        "scheme_code_suffix_signals": {
            "growth": any(token in {"GR", "G"} for token in tokens),
            "idcw_payout": any(token in {"DP", "P"} for token in tokens),
            "idcw_reinvest": any(token in {"DR", "R"} for token in tokens),
        },
    }


def _witness_index(variants):
    index = defaultdict(list)
    for key, variant in variants.items():
        for slot, field in SLOT_FIELDS:
            isin = variant[field]
            if isin is None:
                continue
            index[isin].append(
                {
                    "variant_key": key,
                    "amc_id": variant["amc_id"],
                    "amfi_scheme_code": variant["amfi_scheme_code"],
                    "matched_isin": isin,
                    "matched_isin_slot": slot,
                }
            )
    for witnesses in index.values():
        witnesses.sort(key=lambda item: (item["variant_key"], item["matched_isin_slot"]))
    return index


def _occurrence_key(snapshot_id, occurrence):
    return {
        "snapshot_id": snapshot_id,
        "row_ordinal": occurrence["row_ordinal"],
        "source_line": occurrence["source_line"],
        # Retained as a literal only; it is never used as an identity or uniqueness key.
        "unique_sr_no_literal": occurrence["fields"]["UNIQUE SR NO"],
    }


def assess(snapshot, canonical, issuer_references):
    """Assess every ordered occurrence without mutation or runtime eligibility claims."""
    occurrences = _validate_snapshot(snapshot)
    variants = _validate_variants(canonical)
    issuers = _validate_issuers(issuer_references, snapshot)
    by_isin = _witness_index(variants)

    assessments = []
    candidate_witness_links = []
    confirmed_links = []
    witnessed_variants = set()
    confirmed_variants = set()

    for occurrence in occurrences:
        fields = occurrence["fields"]
        key = _occurrence_key(snapshot["snapshot_id"], occurrence)
        provider_code = fields["AMC CODE"]
        isin = fields["ISIN"]
        issuer = issuers.get(provider_code)
        witnesses = [dict(witness) for witness in by_isin.get(isin, ())]
        for witness in witnesses:
            witnessed_variants.add(witness["variant_key"])
            candidate_witness_links.append({"occurrence": key, **witness})

        approved_amc = issuer["amc_id"] if issuer and issuer["state"] == "APPROVED" else None
        surviving = [witness for witness in witnesses if witness["amc_id"] == approved_amc]
        state = "HELD"
        reason = "ISSUER_REFERENCE_MISSING"
        confirmed = None
        if issuer is not None and issuer["state"] == "HELD":
            reason = "ISSUER_HELD"
        elif issuer is not None and issuer["state"] == "EXCLUDED":
            reason = "ISSUER_EXCLUDED"
        elif issuer is not None and issuer["state"] == "APPROVED":
            if not isin:
                state, reason = "UNMATCHED", "SOURCE_ISIN_MISSING"
            elif len(surviving) == 1:
                state, reason = "CONFIRMED", "APPROVED_ISSUER_EXACT_VARIANT_SLOT"
                confirmed = dict(surviving[0])
                confirmed_variants.add(confirmed["variant_key"])
                confirmed_links.append({"occurrence": key, **confirmed})
            elif len(surviving) > 1:
                reason = "AMBIGUOUS_EXACT_VARIANT_OR_SLOT_WITNESSES"
            elif witnesses:
                reason = "EXACT_ISIN_ONLY_CROSS_ISSUER"
            else:
                state, reason = "UNMATCHED", "NO_EXACT_VARIANT_WITNESS"

        assessments.append(
            {
                "occurrence": key,
                "fields": dict(fields),
                "issuer_reference": (
                    dict(issuer)
                    if issuer is not None
                    else {
                        "provider_amc_code": provider_code,
                        "state": "MISSING",
                        "amc_id": None,
                        "reason": "NO_SNAPSHOT_SCOPED_ISSUER_REFERENCE",
                        "evidence_ref": "NONE",
                    }
                ),
                "state": state,
                "reason": reason,
                "candidate_signals": _candidate_signals(fields),
                "candidate_witnesses": witnesses,
                "confirmed_link": confirmed,
                "transaction_eligibility": TRANSACTION_ELIGIBILITY,
                "runtime_activation": RUNTIME_ACTIVATION,
            }
        )

    unlinked_variants = [
        {
            "variant_key": key,
            "reason": (
                "EXACT_WITNESS_NOT_CONFIRMED"
                if key in witnessed_variants
                else "NO_EXACT_SOURCE_ISIN_WITNESS"
            ),
        }
        for key in sorted(set(variants) - confirmed_variants)
    ]
    states = Counter(item["state"] for item in assessments)
    reasons = Counter(item["reason"] for item in assessments)
    gap_reasons = Counter(item["reason"] for item in unlinked_variants)
    return {
        "format": PROFILE,
        "snapshot_id": snapshot["snapshot_id"],
        "source_sha256": snapshot["source_sha256"],
        "canonical_source_sha256": canonical["source_sha256"],
        "issuer_policy_sha256": issuer_references["policy_sha256"],
        "input_sha256": {
            "snapshot": c.digest(snapshot),
            "canonical": c.digest(canonical),
            "issuer_references": c.digest(issuer_references),
        },
        "transaction_eligibility": TRANSACTION_ELIGIBILITY,
        "runtime_activation": RUNTIME_ACTIVATION,
        "assessments": assessments,
        "candidate_witness_links": candidate_witness_links,
        "confirmed_links": confirmed_links,
        "unlinked_variants": unlinked_variants,
        "counts": {
            "canonical_variants": len(variants),
            "assessments": len(assessments),
            "candidate_witness_links": len(candidate_witness_links),
            "confirmed_links": len(confirmed_links),
            "confirmed_variants": len(confirmed_variants),
            "unlinked_variants": len(unlinked_variants),
            "assessment_states": dict(sorted(states.items())),
            "assessment_reasons": dict(sorted(reasons.items())),
            "unlinked_variant_reasons": dict(sorted(gap_reasons.items())),
        },
    }
