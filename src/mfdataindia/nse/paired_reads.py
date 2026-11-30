"""Read-only paired NSE projection paging and independent canonical alignment.

No installer, owner DSN, private-table query or matching mutation belongs here.
All SQL uses the dedicated reader in one fresh repeatable-read transaction.
"""
from __future__ import annotations

import base64
from collections import defaultdict
from datetime import date, datetime
import json
import re
from uuid import UUID

from pydantic import ValidationError

from mfdataindia.datasets import catalogue
from mfdataindia.datasets.policy import MAX_CURSOR_BYTES, MAX_RESPONSE_BYTES
from . import read_schemas as s
from .schema import HEADERS44

PREFIX = '/api/nse/v2'
VERSION = 'nse-sch44-paired-v2'
MAX_PAGE = 100
ERROR_CODES = frozenset({
    'INVALID_NSE_PAIRED_QUERY', 'INVALID_NSE_PAIRED_CURSOR', 'NSE_PAIRED_HEAD_CHANGED',
    'NSE_PAIRED_READ_UNAVAILABLE', 'NSE_PAIRED_EVIDENCE_DIFFERS',
    'NSE_PAIRED_SCOPE_DIFFERS', 'NSE_PAIRED_ROW_TOO_LARGE', 'ALIGNMENT_UNAVAILABLE',
})


class PairedReadError(ValueError):
    """Only allowlisted, value-free reasons reach HTTP responses."""


def require(condition, reason='NSE_PAIRED_EVIDENCE_DIFFERS'):
    if not condition:
        raise PairedReadError(reason)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()


HEADER_SQL = """
SELECT * FROM mf_nse.paired_v2_header
"""

VARIANTS_SQL = """
SELECT * FROM mf_nse.paired_v2_variants v
WHERE (v.snapshot_id,v.match_run_id,v.source_generation,v.match_generation)
    = (%(snapshot)s,%(run)s,%(source_generation)s,%(match_generation)s)
  AND ((%(scope)s='AMFI_VARIANT' AND v.amfi_scheme_code=%(code)s)
    OR (%(scope)s='PINNED_FAMILY' AND v.durable_family_id=%(family)s))
ORDER BY v.amfi_scheme_code,v.variant_key
"""

CONFIRMED_SQL = """
WITH scoped AS (
  SELECT o.*,v.durable_family_id,v.option_type,v.periodicity,
         v.isin_growth_or_div_payout,v.isin_div_reinvest,
         w.matched_isin,w.issuer_gate,w.confirmed AS witness_confirmed,
         COALESCE(v.variant_key IS NOT NULL AND w.confirmed
           AND o.confirmed_amc_id=v.amc_id
           AND o.confirmed_amfi_scheme_code=v.amfi_scheme_code
           AND w.pinned_amc_id=v.amc_id
           AND w.pinned_amfi_scheme_code=v.amfi_scheme_code
           AND w.pinned_durable_family_id=v.durable_family_id
           AND w.issuer_gate='PASS' AND o.issuer_state='APPROVED'
           AND o.issuer_amc_id=v.amc_id
           AND o.original_cells ->> 5=o.provider_amc_code
           AND o.original_cells ->> 4=w.matched_isin
           AND w.matched_isin=CASE o.confirmed_isin_slot
             WHEN 'GROWTH_OR_DIV_PAYOUT' THEN v.isin_growth_or_div_payout
             WHEN 'DIV_REINVEST' THEN v.isin_div_reinvest END
           AND o.transaction_eligibility='NOT_ESTABLISHED'
           AND o.runtime_activation='NOT_EVALUATED',false) AS evidence_valid
  FROM mf_nse.paired_v2_occurrences o
  LEFT JOIN mf_nse.paired_v2_variants v
    ON (v.snapshot_id,v.match_run_id,v.source_generation,v.match_generation,
        v.variant_key)
     = (o.snapshot_id,o.match_run_id,o.source_generation,o.match_generation,
        o.confirmed_variant_key)
  LEFT JOIN mf_nse.paired_v2_witnesses w
    ON (w.snapshot_id,w.match_run_id,w.source_generation,w.match_generation,
        w.row_ordinal,w.variant_key,w.matched_isin_slot)
     = (o.snapshot_id,o.match_run_id,o.source_generation,o.match_generation,
        o.row_ordinal,o.confirmed_variant_key,o.confirmed_isin_slot)
  WHERE (o.snapshot_id,o.match_run_id,o.source_generation,o.match_generation)
      = (%(snapshot)s,%(run)s,%(source_generation)s,%(match_generation)s)
    AND o.assessment_state='CONFIRMED'
    AND ((%(scope)s='AMFI_VARIANT'
          AND o.confirmed_amfi_scheme_code=%(code)s)
      OR (%(scope)s='PINNED_FAMILY' AND v.durable_family_id=%(family)s))
), verified_scope AS (
  SELECT scoped.*,count(*) OVER () AS scope_occurrence_count,
         bool_and(evidence_valid) OVER () AS scope_evidence_valid FROM scoped
)
SELECT * FROM verified_scope WHERE row_ordinal>%(after_ordinal)s
ORDER BY row_ordinal LIMIT %(limit_plus_one)s
"""

CANDIDATES_SQL = """
WITH scoped AS (
  SELECT o.* FROM mf_nse.paired_v2_occurrences o
  WHERE (o.snapshot_id,o.match_run_id,o.source_generation,o.match_generation)
      = (%(snapshot)s,%(run)s,%(source_generation)s,%(match_generation)s)
    AND o.assessment_state IN ('HELD','UNMATCHED')
    AND EXISTS (
      SELECT 1 FROM mf_nse.paired_v2_witnesses w
      WHERE (w.snapshot_id,w.match_run_id,w.source_generation,w.match_generation,
             w.row_ordinal)
          = (o.snapshot_id,o.match_run_id,o.source_generation,o.match_generation,
             o.row_ordinal)
        AND ((%(scope)s='AMFI_VARIANT' AND w.pinned_amfi_scheme_code=%(code)s)
          OR (%(scope)s='PINNED_FAMILY'
              AND w.pinned_durable_family_id=%(family)s))
    )
), page AS (
  SELECT * FROM scoped WHERE row_ordinal>%(after_ordinal)s
  ORDER BY row_ordinal LIMIT %(limit_plus_one)s
)
SELECT p.*,w.variant_key AS witness_variant_key,w.matched_isin_slot,
       w.matched_isin,w.issuer_gate,w.confirmed AS witness_confirmed,
       w.pinned_amc_id,w.pinned_amfi_scheme_code,w.pinned_durable_family_id,
       w.pinned_option_type,w.pinned_periodicity,
       w.pinned_isin_growth_or_div_payout,w.pinned_isin_div_reinvest,
       w.pinned_match_scope
FROM page p LEFT JOIN mf_nse.paired_v2_witnesses w
  ON (w.snapshot_id,w.match_run_id,w.source_generation,w.match_generation,
      w.row_ordinal)
   = (p.snapshot_id,p.match_run_id,p.source_generation,p.match_generation,
      p.row_ordinal)
ORDER BY p.row_ordinal,w.variant_key,w.matched_isin_slot
"""

ALIGNMENT_PREFLIGHT_SQL = """
WITH required(schema_name,relation_name,required_columns) AS (
  VALUES
    ('mf','funds',ARRAY['amfi_scheme_code','amc_id','option_type','periodicity',
      'isin_growth_or_div_payout','isin_div_reinvest','plan_type','in_scope']::text[]),
    ('mf','fund_variants',ARRAY['amfi_scheme_code','group_key']::text[]),
    ('mf','fund_family',ARRAY['group_key','tlws_mf_id']::text[])
)
SELECT r.schema_name,r.relation_name,col.column_name,
       c.oid IS NOT NULL AS relation_exists,a.attnum IS NOT NULL AS column_exists,
       COALESCE(pg_catalog.has_schema_privilege(current_user,n.oid,'USAGE'),false)
         AS existing_schema_usage,
       COALESCE(pg_catalog.has_table_privilege(current_user,c.oid,'SELECT'),false)
         AS existing_table_select,
       COALESCE(pg_catalog.has_column_privilege(current_user,c.oid,a.attnum,
         'SELECT'),false) AS existing_column_select
FROM required r
CROSS JOIN LATERAL pg_catalog.unnest(r.required_columns) AS col(column_name)
LEFT JOIN pg_catalog.pg_namespace n ON n.nspname=r.schema_name
LEFT JOIN pg_catalog.pg_class c
  ON c.relnamespace=n.oid AND c.relname=r.relation_name
LEFT JOIN pg_catalog.pg_attribute a
  ON a.attrelid=c.oid AND a.attname=col.column_name
 AND a.attnum>0 AND NOT a.attisdropped
ORDER BY r.schema_name,r.relation_name,col.column_name
"""

ALIGNMENT_SQL = """
SELECT f.amfi_scheme_code AS current_amfi_scheme_code,f.amc_id AS current_amc_id,
       f.option_type AS current_option_type,f.periodicity AS current_periodicity,
       f.isin_growth_or_div_payout AS current_isin_growth_or_div_payout,
       f.isin_div_reinvest AS current_isin_div_reinvest,
       f.plan_type AS current_plan_annotation,f.in_scope AS current_in_scope,
       fv.group_key AS current_group_key,ff.tlws_mf_id AS current_family_id
FROM mf.funds f
LEFT JOIN mf.fund_variants fv ON fv.amfi_scheme_code=f.amfi_scheme_code
LEFT JOIN mf.fund_family ff ON ff.group_key=fv.group_key
WHERE f.amfi_scheme_code=ANY(%(amfi_codes)s::integer[])
ORDER BY f.amfi_scheme_code,ff.tlws_mf_id
"""

# Compute conservation before paging, including an empty final page. The scoped
# CTE is materialized once for totals and the bounded page; no per-route query.
CONFIRMED_SQL = CONFIRMED_SQL.split('), verified_scope AS (')[0] + '''
), totals AS (
 SELECT count(*) AS scope_occurrence_count,
        COALESCE(bool_and(evidence_valid),true) AS scope_evidence_valid FROM scoped
)
SELECT p.*,t.scope_occurrence_count,t.scope_evidence_valid FROM totals t
LEFT JOIN LATERAL (
 SELECT * FROM scoped WHERE row_ordinal>%(after_ordinal)s
 ORDER BY row_ordinal LIMIT %(limit_plus_one)s
) p ON true ORDER BY p.row_ordinal
'''
WITNESSES_SQL = '''SELECT * FROM mf_nse.paired_v2_witnesses
 WHERE (snapshot_id,match_run_id,source_generation,match_generation)
 = (%(snapshot)s,%(run)s,%(source_generation)s,%(match_generation)s)
 AND row_ordinal=ANY(%(ordinals)s::integer[])
 ORDER BY row_ordinal,variant_key,matched_isin_slot'''


def verify_access(conn):
    # The generic direct-reader verifier preserves installed RO01 identity,
    # transaction and unsafe-capability checks. The new profile adds NSE only.
    from . import paired_read_profile

    catalogue.verify_reader(conn)
    paired_read_profile.verify_reader(conn)
    try:
        rows = conn.execute(ALIGNMENT_PREFLIGHT_SQL).fetchall()
        require(len(rows) == 12 and all(all(row[key] is True for key in (
            'relation_exists', 'column_exists', 'existing_schema_usage',
            'existing_table_select', 'existing_column_select')) for row in rows),
            'ALIGNMENT_UNAVAILABLE')
    except PairedReadError:
        raise
    except Exception:
        # No database error, column value, DSN or SQL reaches the HTTP surface.
        raise PairedReadError('ALIGNMENT_UNAVAILABLE') from None


def _plain(value):
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _rows(result):
    """Normalize driver UUID/date wrappers, never literal JSON source cells."""
    return [{key: _plain(value) for key, value in row.items()}
            for row in result.fetchall()]


def _header(row):
    require(row is not None)
    if row['match_run_id'] is None:
        require(row['match_snapshot_id'] is None and row['match_generation'] is None)
        require(row['mode'] in {'LEGACY_SOURCE_ONLY', 'PAIRED_REQUIRED'})
        require(row['source_snapshot_id'] is None or row['mode'] == 'LEGACY_SOURCE_ONLY')
        return None, None
    require(row['pair_consistent'] is True and row['mode'] == 'PAIRED_REQUIRED')
    require(row['source_snapshot_id'] == row['match_snapshot_id']
            and row['source_generation'] == row['paired_source_generation']
            and row['source_sha256'] == row['artifact_sha256'])
    states = row['assessment_state_counts']
    require(type(states) is dict and set(states) <= {'CONFIRMED', 'HELD', 'UNMATCHED'}
            and all(type(n) is int and n >= 0 for n in states.values()))
    counts = ('source_rows', 'canonical_variant_count', 'assessment_count', 'witness_count',
              'confirmed_link_count', 'confirmed_variant_count', 'unlinked_variant_count')
    require(all(type(row[k]) is int and row[k] >= 0 for k in counts))
    require(sum(states.values()) == row['assessment_count'] == row['source_rows']
            and states.get('CONFIRMED', 0) == row['confirmed_link_count']
            and row['confirmed_variant_count'] + row['unlinked_variant_count']
            == row['canonical_variant_count'])
    document = {key: _plain(row[key]) for key in (
        'source_generation', 'match_run_id', 'match_generation', 'run_hash', 'source_sha256',
        'matcher_profile', 'canonical_source_sha256', 'issuer_policy_sha256',
        'snapshot_input_sha256', 'canonical_input_sha256', 'issuer_input_sha256',
        'filename', 'filename_generation_date', 'date_basis', 'retrieved_at_utc', 'schema_version')}
    document.update(snapshot_id=row['source_snapshot_id'],
                    source_product_review_sha256=row['source_product_review_sha256'])
    header = s.PairedHeader.model_validate(document).model_dump()
    population = s.PairedPopulation(
        source_occurrences=row['source_rows'], assessments=row['assessment_count'],
        confirmed_occurrences=states.get('CONFIRMED', 0), held_occurrences=states.get('HELD', 0),
        unmatched_occurrences=states.get('UNMATCHED', 0), witnesses=row['witness_count'],
        canonical_variants=row['canonical_variant_count'], confirmed_variants=row['confirmed_variant_count'],
        unlinked_variants=row['unlinked_variant_count']).model_dump()
    return header, population


def _unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'INVALID_NSE_PAIRED_CURSOR')
        result[key] = value
    return result


def _cursor_binding(header, scope, identifier, view):
    return {'version': VERSION, 'scope': scope, 'identifier': identifier, 'view': view,
            **{key: header[key] for key in (
                'snapshot_id', 'source_generation', 'match_run_id', 'match_generation',
                'source_sha256', 'run_hash')}}


def _after(token, binding, max_ordinal):
    if token is None:
        return 0
    try:
        require(type(token) is str and 0 < len(token) <= MAX_CURSOR_BYTES * 2
                and re.fullmatch(r'[A-Za-z0-9_-]+', token), 'INVALID_NSE_PAIRED_CURSOR')
        raw = base64.urlsafe_b64decode(token + '=' * (-len(token) % 4))
        require(len(raw) <= MAX_CURSOR_BYTES, 'INVALID_NSE_PAIRED_CURSOR')
        require(base64.urlsafe_b64encode(raw).decode().rstrip('=') == token,
                'INVALID_NSE_PAIRED_CURSOR')
        doc = json.loads(raw, object_pairs_hook=_unique)
        require(type(doc) is dict and set(doc) == {*binding, 'after_ordinal'}
                and type(doc['after_ordinal']) is int and 0 < doc['after_ordinal'] <= max_ordinal
                and canonical(doc) == raw, 'INVALID_NSE_PAIRED_CURSOR')
        require(canonical({k: v for k, v in doc.items() if k != 'after_ordinal'}) == canonical(binding),
                'NSE_PAIRED_HEAD_CHANGED')
        return doc['after_ordinal']
    except PairedReadError:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise PairedReadError('INVALID_NSE_PAIRED_CURSOR') from None


def _token(binding, ordinal):
    raw = canonical({**binding, 'after_ordinal': ordinal})
    require(len(raw) <= MAX_CURSOR_BYTES, 'NSE_PAIRED_ROW_TOO_LARGE')
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')


def alignment(pinned, current):
    """Exact comparison to the run pin; never rematch by source flag or name."""
    matches = current.get(pinned['amfi_scheme_code'], [])
    state = 'MISSING' if not matches else 'AMBIGUOUS' if len(matches) != 1 else 'MISMATCH'
    if len(matches) == 1:
        now = matches[0]
        fields = ('amc_id', 'option_type', 'periodicity', 'isin_growth_or_div_payout',
                  'isin_div_reinvest')
        if (all(now['current_' + key] == pinned[key] for key in fields)
                and now['current_amfi_scheme_code'] == pinned['amfi_scheme_code']
                and str(now['current_family_id']) == pinned['durable_family_id']
                and now['current_in_scope'] is True and pinned['match_scope'] == 'IN_SCOPE'):
            state = 'MATCH'
    return {'state': state, 'attachment': 'CURRENT_CANONICAL' if state == 'MATCH' else 'PINNED_ONLY',
            'current_family_id': str(matches[0]['current_family_id']) if state == 'MATCH' else None,
            'current_plan_annotation': matches[0]['current_plan_annotation'] if len(matches) == 1 else None}


def _current(conn, codes):
    try:
        rows = conn.execute(ALIGNMENT_SQL, {'amfi_codes': sorted(codes)}).fetchall()
        result = defaultdict(list)
        for row in rows:
            require(type(row['current_amfi_scheme_code']) is int
                    and row['current_amfi_scheme_code'] in codes, 'ALIGNMENT_UNAVAILABLE')
            result[row['current_amfi_scheme_code']].append(row)
        return result
    except PairedReadError:
        raise
    except Exception:
        raise PairedReadError('ALIGNMENT_UNAVAILABLE') from None


def _variant(row, current):
    keys = set(s.PairedPinnedVariant.model_fields) - {'current_identity_alignment'}
    doc = {key: row[key] for key in keys}
    require((doc['variant_state'] == 'LINKED') == (doc['confirmed_occurrence_count'] > 0)
            and doc['witness_occurrence_count'] >= doc['confirmed_occurrence_count'])
    doc['current_identity_alignment'] = alignment(doc, current)
    return s.PairedPinnedVariant.model_validate(doc).model_dump()


def _witness(row, current):
    keys = set(s.PairedWitness.model_fields) - {'current_identity_alignment'}
    doc = {key: row[key] for key in keys}
    pin = {key.removeprefix('pinned_'): row[key] for key in keys if key.startswith('pinned_')}
    slot = {'GROWTH_OR_DIV_PAYOUT': 'isin_growth_or_div_payout',
            'DIV_REINVEST': 'isin_div_reinvest'}.get(row['matched_isin_slot'])
    require(slot is not None and row['matched_isin'] == pin[slot])
    doc['current_identity_alignment'] = alignment(pin, current)
    return s.PairedWitness.model_validate(doc).model_dump()


def _occurrence(row, witnesses, header, current):
    cells = row['original_cells']
    require(type(cells) is list and len(cells) == 44 and all(type(v) is str for v in cells)
            and row['source_line'] == row['row_ordinal'] + 1
            and row['snapshot_id'] == header['snapshot_id']
            and row['match_run_id'] == header['match_run_id']
            and row['source_generation'] == header['source_generation']
            and row['match_generation'] == header['match_generation']
            and row['source_sha256'] == header['source_sha256']
            and cells[5] == row['provider_amc_code']
            and cells[27] == row['literal_nse_reinvestment_flag'])
    holds = row['field_holds']
    require(type(holds) is dict and all(str(k).isdigit() and 1 <= int(k) <= 44 for k in holds))
    require(len({int(k) for k in holds}) == len(holds))
    keys = set(s.PairedOccurrence.model_fields) - {
        'witnesses', 'current_identity_alignment', 'field_holds'}
    doc = {key: row[key] for key in keys}
    doc['field_holds'] = [{'position': int(key), 'reason': value}
                          for key, value in sorted(holds.items(), key=lambda pair: int(pair[0]))]
    identities = [(w['variant_key'], w['matched_isin_slot']) for w in witnesses]
    require(len(identities) == len(set(identities)))
    require(all(w['matched_isin'] == cells[4] and row['source_line'] == w['source_line']
                and all(w[k] == row[k] for k in (
                    'snapshot_id', 'match_run_id', 'source_generation', 'match_generation'))
                and w['row_ordinal'] == row['row_ordinal'] for w in witnesses))
    doc['witnesses'] = [_witness(w, current) for w in witnesses]
    selected = [w for w in doc['witnesses'] if w['confirmed']]
    if row['assessment_state'] == 'CONFIRMED':
        require(len(selected) == 1 and selected[0]['variant_key'] == row['confirmed_variant_key']
                and selected[0]['matched_isin_slot'] == row['confirmed_isin_slot']
                and selected[0]['issuer_gate'] == 'PASS' and row['issuer_state'] == 'APPROVED'
                and row['issuer_amc_id'] == row['confirmed_amc_id'] == selected[0]['pinned_amc_id']
                and row['confirmed_amfi_scheme_code'] == selected[0]['pinned_amfi_scheme_code'])
        doc['current_identity_alignment'] = selected[0]['current_identity_alignment']
    else:
        require(not selected and row['confirmed_variant_key'] is None
                and row['confirmed_isin_slot'] is None and row['confirmed_amc_id'] is None
                and row['confirmed_amfi_scheme_code'] is None)
        doc['current_identity_alignment'] = None
    return s.PairedOccurrence.model_validate(doc).model_dump()


def page(conn, scope, identifier, *, view='confirmed', limit=50, cursor=None):
    """One complete bounded page. The caller owns the READ ONLY transaction."""
    require(scope in {'AMFI_VARIANT', 'PINNED_FAMILY'} and type(identifier) is str
            and bool(identifier) and len(identifier) <= 256
            and all(ord(ch) >= 32 for ch in identifier)
            and (scope != 'AMFI_VARIANT' or (identifier.isascii() and identifier.isdigit()
                 and 0 < int(identifier) < 2**31 and str(int(identifier)) == identifier))
            and view in {'confirmed', 'candidates'} and type(limit) is int and 1 <= limit <= MAX_PAGE,
            'INVALID_NSE_PAIRED_QUERY')
    verify_access(conn)
    try:
        header_rows = _rows(conn.execute(HEADER_SQL))
        require(len(header_rows) == 1)
        header, population = _header(header_rows[0])
        result = {'version': VERSION, 'lookup_scope': scope, 'lookup_identifier': identifier,
                  'state': 'NOT_PUBLISHED', 'identity_scope': 'MATCH_RUN_PINNED_CANONICAL',
                  'header': header, 'population': population, 'pinned_variants': [],
                  'variant_groups': [], 'routes': [], 'candidate_assessments': [],
                  'field_headers': list(HEADERS44), 'view': view, 'limit': limit,
                  'next_cursor': None, 'confirmed_scope_occurrence_count': None,
                  'expires_at': None, 'transaction_eligibility': 'NOT_ESTABLISHED',
                  'runtime_activation': 'NOT_EVALUATED'}
        if header is None:
            require(cursor is None, 'NSE_PAIRED_HEAD_CHANGED')
            return result
        binding = _cursor_binding(header, scope, identifier, view)
        after = _after(cursor, binding, population['source_occurrences'])
        params = {'snapshot': header['snapshot_id'], 'run': header['match_run_id'],
                  'source_generation': header['source_generation'],
                  'match_generation': header['match_generation'], 'scope': scope,
                  'code': int(identifier) if scope == 'AMFI_VARIANT' else None,
                  'family': identifier if scope == 'PINNED_FAMILY' else None,
                  'after_ordinal': after, 'limit_plus_one': limit + 1}
        variants = _rows(conn.execute(VARIANTS_SQL, params))
        require(len({r['variant_key'] for r in variants}) == len(variants))
        require(len(variants) <= population['canonical_variants'])
        for row in variants:
            require(all(row[k] == params[p] for k, p in (
                ('snapshot_id', 'snapshot'), ('match_run_id', 'run'),
                ('source_generation', 'source_generation'), ('match_generation', 'match_generation')))
                and (row['amfi_scheme_code'] == params['code'] if scope == 'AMFI_VARIANT'
                     else row['durable_family_id'] == identifier))
        expected = sum(row['confirmed_occurrence_count'] for row in variants)
        raw = _rows(conn.execute(CONFIRMED_SQL if view == 'confirmed' else CANDIDATES_SQL, params))
        if view == 'confirmed':
            require(raw and all(r['scope_occurrence_count'] == expected
                                and r['scope_evidence_valid'] is True for r in raw),
                    'NSE_PAIRED_SCOPE_DIFFERS')
            occurrences = [r for r in raw if r['row_ordinal'] is not None]
            require(len({r['row_ordinal'] for r in occurrences}) == len(occurrences))
            witnesses = _rows(conn.execute(WITNESSES_SQL, {**params, 'ordinals': [
                r['row_ordinal'] for r in occurrences]})) if occurrences else []
        else:
            by_ordinal = {}
            witnesses = []
            for row in raw:
                ordinal = row['row_ordinal']
                if ordinal not in by_ordinal:
                    by_ordinal[ordinal] = row
                if row['witness_variant_key'] is not None:
                    witness = {key: row[key] for key in s.PairedWitness.model_fields
                               if key not in {'variant_key', 'confirmed', 'current_identity_alignment'}}
                    witness.update(variant_key=row['witness_variant_key'], confirmed=row['witness_confirmed'],
                                   **{key: row[key] for key in (
                                       'snapshot_id', 'match_run_id', 'source_generation',
                                       'match_generation', 'row_ordinal', 'source_line')})
                    witnesses.append(witness)
            occurrences = list(by_ordinal.values())
        ordinals = [r['row_ordinal'] for r in occurrences]
        require(ordinals == sorted(set(ordinals)) and all(o > after for o in ordinals))
        grouped = defaultdict(list)
        for witness in witnesses:
            require(witness['row_ordinal'] in ordinals)
            grouped[witness['row_ordinal']].append(witness)
        codes = {r['amfi_scheme_code'] for r in variants} | {w['pinned_amfi_scheme_code'] for w in witnesses}
        if scope == 'AMFI_VARIANT':
            codes.add(int(identifier))
        current = _current(conn, codes)
        result['pinned_variants'] = [_variant(r, current) for r in variants]
        result['state'] = 'AVAILABLE' if variants else 'VARIANT_NOT_IN_MATCH_UNIVERSE'
        result['confirmed_scope_occurrence_count'] = expected
        documents = [_occurrence(r, grouped[r['row_ordinal']], header, current) for r in occurrences[:limit]]
        # A page never cuts a witness set. Fail a single oversized occurrence;
        # otherwise emit a shorter complete page with its exact continuation.
        output = result['routes' if view == 'confirmed' else 'candidate_assessments']
        for document in documents:
            output.append(document)
            result['variant_groups'] = _groups(output, view)
            more = len(occurrences) > len(output)
            result['next_cursor'] = _token(binding, document['row_ordinal']) if more else None
            if len(canonical(result)) > MAX_RESPONSE_BYTES:
                output.pop()
                require(bool(output), 'NSE_PAIRED_ROW_TOO_LARGE')
                result['variant_groups'] = _groups(output, view)
                result['next_cursor'] = _token(binding, output[-1]['row_ordinal'])
                break
        require(len(canonical(result)) <= MAX_RESPONSE_BYTES, 'NSE_PAIRED_ROW_TOO_LARGE')
        return s.PairedPage.model_validate(result).model_dump()
    except ValidationError:
        raise PairedReadError('NSE_PAIRED_EVIDENCE_DIFFERS') from None


def _groups(documents, view):
    grouped = defaultdict(list)
    for doc in documents:
        keys = ([doc['confirmed_variant_key']] if view == 'confirmed'
                else sorted({w['variant_key'] for w in doc['witnesses']}))
        for key in keys:
            grouped[key].append(doc['row_ordinal'])
    return [{'variant_key': key, 'occurrence_ordinals': ordinals}
            for key, ordinals in sorted(grouped.items())]
