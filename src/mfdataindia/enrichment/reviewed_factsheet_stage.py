"""Stage one pinned E9 review batch as evidence, without canonical writes.

This module intentionally has no fund-family or fund-facts lookup. Scheme-level
PDF values remain candidate evidence until identity and target granularity have
been reviewed separately.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from uuid import UUID

from psycopg.rows import dict_row

E9_BATCH_SHA256 = "5f3ae54eb82424a4ffe4274d190a5b966e1777c6d1601edd223c837244e3cd3c"
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_EDITION = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])\Z")
_INSERT = """
    INSERT INTO mf_e9.reviewed_factsheet_evidence
        (batch_sha256,candidate_tlws_mf_id,field,issuer,source_scheme_label,
         publisher_edition,source_pdf_sha256,source_pdf_page,source_literal,
         numeric_value,text_value,metric_as_of,date_state,identity_state)
    VALUES (%(batch_sha256)s,%(candidate_tlws_mf_id)s,%(field)s,%(issuer)s,
            %(source_scheme_label)s,%(publisher_edition)s,%(source_pdf_sha256)s,
            %(source_pdf_page)s,%(source_literal)s,%(numeric_value)s,
            %(text_value)s,%(metric_as_of)s,%(date_state)s,%(identity_state)s)
    ON CONFLICT (batch_sha256,candidate_tlws_mf_id,field) DO NOTHING
    RETURNING 1
"""
_SELECT = """
    SELECT batch_sha256,candidate_tlws_mf_id,field,issuer,source_scheme_label,
           publisher_edition,source_pdf_sha256,source_pdf_page,source_literal,
           numeric_value,text_value,metric_as_of,date_state,identity_state
      FROM mf_e9.reviewed_factsheet_evidence
     WHERE batch_sha256=%s AND candidate_tlws_mf_id=%s AND field=%s
"""


def _nonempty(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError(f"invalid {label}")
    return value


def _source_row(item: dict, field: str) -> dict:
    candidate = UUID(_nonempty(item["candidate_tlws_mf_id"], "candidate ID"))
    issuer = _nonempty(item["issuer"], "issuer")
    label = _nonempty(item["source_scheme_label"], "source scheme label")
    edition = _nonempty(item["publisher_edition"], "publisher edition")
    pdf_hash = _nonempty(item["source_pdf_sha256"], "PDF hash")
    if not _EDITION.fullmatch(edition) or not _HEX64.fullmatch(pdf_hash):
        raise ValueError("invalid edition or PDF hash")
    page = item["source_pdf_page"]
    if type(page) is not int or not 1 <= page <= 10000:
        raise ValueError("invalid PDF page")

    if field == "closing_aum_crore_inr":
        literal = _nonempty(item["closing_aum_crore_inr"], "AUM literal")
        try:
            number = Decimal(literal)
        except InvalidOperation as exc:
            raise ValueError("invalid AUM decimal") from exc
        if not number.is_finite() or not 0 < number < 10**14 or number.as_tuple().exponent < -6:
            raise ValueError("AUM outside numeric(20,6)")
        text_value = None
        raw_date = item["closing_aum_metric_asof"]
    elif field == "primary_benchmark":
        literal = _nonempty(item["primary_benchmark"], "benchmark literal")
        number = None
        text_value = literal
        raw_date = item["benchmark_effective_date"]
    else:
        raise ValueError("invalid field")

    if raw_date is None:
        metric_date = None
        date_state = "UNKNOWN_NOT_STATED"
    else:
        if not isinstance(raw_date, str) or len(raw_date) != 10:
            raise ValueError("invalid metric date")
        try:
            metric_date = date.fromisoformat(raw_date)
        except ValueError as exc:
            raise ValueError("invalid metric date") from exc
        if metric_date.isoformat() != raw_date:
            raise ValueError("noncanonical metric date")
        date_state = "KNOWN"

    return {
        "batch_sha256": E9_BATCH_SHA256,
        "candidate_tlws_mf_id": candidate,
        "field": field,
        "issuer": issuer,
        "source_scheme_label": label,
        "publisher_edition": edition,
        "source_pdf_sha256": pdf_hash,
        "source_pdf_page": page,
        "source_literal": literal,
        "numeric_value": number,
        "text_value": text_value,
        "metric_as_of": metric_date,
        "date_state": date_state,
        "identity_state": "CANDIDATE_UNVERIFIED",
    }


def parse_reviewed_batch(raw: bytes) -> list[dict]:
    """Validate the exact reviewed bytes and return all 36 typed source rows."""
    if len(raw) > 65536 or hashlib.sha256(raw).hexdigest() != E9_BATCH_SHA256:
        raise ValueError("E9 batch bytes differ from reviewed source")
    try:
        batch = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid E9 JSON") from exc
    if (type(batch) is not dict or type(batch.get("items")) is not list
            or len(batch["items"]) != 18 or batch.get("source_rows") != 18
            or batch.get("field_slots") != 36):
        raise ValueError("invalid E9 roster")
    rows = []
    seen = set()
    for item in batch["items"]:
        if type(item) is not dict:
            raise ValueError("invalid E9 item")
        for field in ("closing_aum_crore_inr", "primary_benchmark"):
            row = _source_row(item, field)
            key = row["candidate_tlws_mf_id"], row["field"]
            if key in seen:
                raise ValueError("duplicate E9 source field")
            seen.add(key)
            rows.append(row)
    if len(rows) != 36:
        raise ValueError("incomplete E9 source fields")
    return sorted(rows, key=lambda row: (str(row["candidate_tlws_mf_id"]), row["field"]))


def stage_reviewed_batch(conn, raw: bytes) -> dict[str, int]:
    """Atomically insert exact evidence; repeat is no-op, content drift aborts.

    The caller must install optional migration 045 in the fixed scratch DB.
    This function never reads or writes `mf.fund_facts` or `mf.fund_family`.
    """
    rows = parse_reviewed_batch(raw)
    if getattr(getattr(conn, "info", None), "dbname", None) != "mfdataindia_test":
        raise ValueError("E9 staging is restricted to the isolated test database")
    inserted = 0
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            for row in rows:
                if cur.execute(_INSERT, row).fetchone() is not None:
                    inserted += 1
                existing = cur.execute(
                    _SELECT,
                    (row["batch_sha256"], row["candidate_tlws_mf_id"], row["field"]),
                ).fetchone()
                if existing != row:
                    raise ValueError("same E9 evidence key has different content")
    return {"input_fields": len(rows), "inserted": inserted, "unchanged": len(rows) - inserted}
