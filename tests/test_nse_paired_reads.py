"""Provider-free query/contract proof; these doubles are not native PG evidence."""
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from mfdataindia.nse import paired_reads as reads, read_app, read_schemas, route_match
from mfdataindia.nse.schema import HEADERS44

ROOT = Path(__file__).resolve().parents[1]


def synthetic():
    fixture = json.loads((ROOT / 'tests/fixtures/nse_route_match/cases.json').read_text())
    variants = [{**v, 'match_scope': 'IN_SCOPE', 'variant_key': route_match.canonical_variant_key(v)}
                for v in fixture['variants']]
    occurrences = [{**r, 'fields': {**dict.fromkeys(HEADERS44, ''), **r['fields']}}
                   for r in fixture['occurrences']]
    snapshot = {'snapshot_id': fixture['snapshot_id'], 'source_sha256': fixture['source_sha256'],
                'headers': list(HEADERS44), 'occurrences': occurrences}
    canonical = {'source_sha256': fixture['canonical_source_sha256'], 'variants': variants}
    issuers = {'snapshot_id': snapshot['snapshot_id'], 'source_sha256': snapshot['source_sha256'],
               'policy_sha256': fixture['issuer_policy_sha256'], 'issuers': fixture['issuers']}
    return fixture, snapshot, canonical, issuers


class Result:
    def __init__(self, rows):
        self.rows = deepcopy(rows)

    def fetchall(self):
        return self.rows


class ProjectionConnection:
    """Only implements the fixed read SQL; any accidental mutation fails."""
    def __init__(self, *, transform=None):
        fixture, snapshot, canonical, issuers = synthetic()
        if transform:
            transform(snapshot, canonical, issuers)
        report = route_match.assess(snapshot, canonical, issuers)
        self.calls = []
        pair = {'snapshot_id': snapshot['snapshot_id'], 'match_run_id': 'match-run',
                'source_generation': 1, 'match_generation': 1}
        states = report['counts']['assessment_states']
        self.header = {
            'source_snapshot_id': snapshot['snapshot_id'], 'match_snapshot_id': snapshot['snapshot_id'],
            'source_generation': 1, 'paired_source_generation': 1, 'match_generation': 1,
            'match_run_id': 'match-run', 'mode': 'PAIRED_REQUIRED', 'pair_consistent': True,
            'run_hash': 'a' * 64, 'source_sha256': snapshot['source_sha256'],
            'artifact_sha256': snapshot['source_sha256'], 'matcher_profile': route_match.PROFILE,
            'canonical_source_sha256': canonical['source_sha256'],
            'issuer_policy_sha256': issuers['policy_sha256'],
            'snapshot_input_sha256': 'b' * 64, 'canonical_input_sha256': 'c' * 64,
            'issuer_input_sha256': 'd' * 64, 'source_product_review_sha256': 'e' * 64,
            'filename': 'NSE_NSEINVEST_ALL_17112026.txt', 'filename_generation_date': '2026-11-17',
            'date_basis': 'FILENAME', 'retrieved_at_utc': None, 'schema_version': 'SCH44',
            'source_rows': len(snapshot['occurrences']), 'canonical_variant_count': len(variants := canonical['variants']),
            'assessment_count': len(snapshot['occurrences']),
            'witness_count': report['counts']['candidate_witness_links'],
            'confirmed_link_count': states.get('CONFIRMED', 0),
            'confirmed_variant_count': report['counts']['confirmed_variants'],
            'unlinked_variant_count': report['counts']['unlinked_variants'],
            'assessment_state_counts': states,
        }
        self.variants = []
        self.current = []
        for variant in variants:
            confirmed = sum(a['confirmed_link'] is not None and a['confirmed_link']['variant_key'] == variant['variant_key']
                            for a in report['assessments'])
            witnesses = sum(any(w['variant_key'] == variant['variant_key'] for w in a['candidate_witnesses'])
                            for a in report['assessments'])
            self.variants.append({**pair, **variant, 'variant_state': 'LINKED' if confirmed else 'UNLINKED',
                                  'variant_reason': 'CONFIRMED_OCCURRENCE_PRESENT' if confirmed else
                                  'EXACT_WITNESS_NOT_CONFIRMED' if witnesses else 'NO_EXACT_SOURCE_ISIN_WITNESS',
                                  'confirmed_occurrence_count': confirmed, 'witness_occurrence_count': witnesses})
            self.current.append({**{'current_' + k: variant[k] for k in (
                'amfi_scheme_code', 'amc_id', 'option_type', 'periodicity',
                'isin_growth_or_div_payout', 'isin_div_reinvest')},
                'current_family_id': variant['durable_family_id'], 'current_plan_annotation': 'REGULAR',
                'current_in_scope': True, 'current_group_key': 'fixture-' + str(variant['amfi_scheme_code'])})
        by_variant = {v['variant_key']: v for v in variants}
        self.occurrences = []
        self.witnesses = []
        for assessment in report['assessments']:
            occurrence = assessment['occurrence']
            cells = [assessment['fields'][h] for h in HEADERS44]
            issuer = assessment['issuer_reference']
            link = assessment['confirmed_link']
            self.occurrences.append({
                **pair, 'row_ordinal': occurrence['row_ordinal'], 'source_line': occurrence['source_line'],
                'original_cells': cells, 'field_holds': {'14': 'SCH44_ADDITIONAL_MAX_UNVERIFIED'},
                'provider_amc_code': cells[5], 'assessment_state': assessment['state'],
                'assessment_reason': assessment['reason'], 'confirmed_variant_key': link['variant_key'] if link else None,
                'confirmed_isin_slot': link['matched_isin_slot'] if link else None,
                'confirmed_amc_id': link['amc_id'] if link else None,
                'confirmed_amfi_scheme_code': link['amfi_scheme_code'] if link else None,
                'transaction_eligibility': 'NOT_ESTABLISHED', 'runtime_activation': 'NOT_EVALUATED',
                'source_sha256': snapshot['source_sha256'], 'literal_nse_reinvestment_flag': cells[27],
                'issuer_state': None if issuer['state'] == 'MISSING' else issuer['state'],
                'issuer_amc_id': issuer['amc_id'],
                'issuer_evidence_reference_sha256': sha256(issuer['evidence_ref'].encode()).hexdigest(),
                'source_product_review_disposition': 'SIF' if issuer['state'] == 'EXCLUDED' else 'MF_EXACT',
                'source_product_review_reason_sha256': 'f' * 64,
            })
            for w in assessment['candidate_witnesses']:
                self.witnesses.append({**pair, 'row_ordinal': occurrence['row_ordinal'],
                    'source_line': occurrence['source_line'], 'variant_key': w['variant_key'],
                    'matched_isin_slot': w['matched_isin_slot'], 'matched_isin': w['matched_isin'],
                    'issuer_gate': 'ISSUER_NOT_APPROVED' if issuer['state'] != 'APPROVED' else
                    'PASS' if issuer['amc_id'] == w['amc_id'] else 'CROSS_ISSUER',
                    'confirmed': w == link,
                    **{'pinned_' + k: v for k, v in by_variant[w['variant_key']].items() if k != 'variant_key'}})

    def transaction(self):
        return nullcontext()

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if query.startswith('SET '):
            return Result([])
        if query == reads.HEADER_SQL:
            return Result([self.header])
        if query == reads.VARIANTS_SQL:
            return Result(self._scope(self.variants, params))
        if query == reads.ALIGNMENT_SQL:
            return Result([r for r in self.current if r['current_amfi_scheme_code'] in params['amfi_codes']])
        if query == reads.CONFIRMED_SQL:
            keys = {v['variant_key'] for v in self._scope(self.variants, params)}
            scope = [o for o in self.occurrences if o['assessment_state'] == 'CONFIRMED'
                     and o['confirmed_variant_key'] in keys]
            page = [o for o in scope if o['row_ordinal'] > params['after_ordinal']][:params['limit_plus_one']]
            return Result([{**o, 'scope_occurrence_count': len(scope), 'scope_evidence_valid': True} for o in page]
                          or [{'row_ordinal': None, 'scope_occurrence_count': len(scope), 'scope_evidence_valid': True}])
        if query == reads.WITNESSES_SQL:
            return Result([w for w in self.witnesses if w['row_ordinal'] in params['ordinals']])
        if query == reads.CANDIDATES_SQL:
            keys = {v['variant_key'] for v in self._scope(self.variants, params)}
            ordinals = {w['row_ordinal'] for w in self.witnesses if w['variant_key'] in keys}
            page = [o for o in self.occurrences if o['assessment_state'] != 'CONFIRMED'
                    and o['row_ordinal'] in ordinals and o['row_ordinal'] > params['after_ordinal']][:params['limit_plus_one']]
            result = []
            for o in page:
                for w in [w for w in self.witnesses if w['row_ordinal'] == o['row_ordinal']]:
                    result.append({**o, **{k: v for k, v in w.items()
                                          if k not in {'variant_key', 'confirmed'}},
                                   'witness_variant_key': w['variant_key'], 'witness_confirmed': w['confirmed']})
            return Result(result)
        raise AssertionError('unexpected SQL')

    @staticmethod
    def _scope(variants, params):
        return [v for v in variants if (v['amfi_scheme_code'] == params['code']
                if params['scope'] == 'AMFI_VARIANT' else v['durable_family_id'] == params['family'])]


@pytest.fixture
def projection(monkeypatch):
    conn = ProjectionConnection()
    monkeypatch.setattr(reads, 'verify_access', lambda c: None)
    return conn


def client(conn, *, enabled=True):
    app = read_app.create_app('offline-no-live-connection', enable_paired_reads=enabled)
    app.state.db_pool = SimpleNamespace(connection=lambda: nullcontext(conn))
    return TestClient(app)


def test_all44_duplicate_occurrences_and_complete_pages(projection):
    first = reads.page(projection, 'AMFI_VARIANT', '1001', limit=1)
    second = reads.page(projection, 'AMFI_VARIANT', '1001', limit=1, cursor=first['next_cursor'])
    assert [first['routes'][0]['row_ordinal'], second['routes'][0]['row_ordinal']] == [1, 2]
    assert first['routes'][0]['original_cells'] == second['routes'][0]['original_cells']
    assert len(first['routes'][0]['original_cells']) == 44
    assert second['next_cursor'] is None
    assert first['confirmed_scope_occurrence_count'] == 2
    assert first['population']['source_occurrences'] == 7
    assert first['routes'][0]['current_identity_alignment']['state'] == 'MATCH'
    assert first['transaction_eligibility'] == 'NOT_ESTABLISHED'
    assert first['header']['effective_business_date'] is None
    assert first['header']['retrieved_at_utc'] is None
    assert first['expires_at'] is None
    assert 'fixture:issuer-a' not in json.dumps(first)
    assert Counter(q for q, _ in projection.calls)[reads.ALIGNMENT_SQL] == 2


def test_candidate_paging_selects_occurrences_before_all_slot_witnesses(projection):
    result = reads.page(projection, 'AMFI_VARIANT', '1002', view='candidates', limit=1)
    assert result['routes'] == []
    assert [r['row_ordinal'] for r in result['candidate_assessments']] == [5]
    assert len(result['candidate_assessments'][0]['witnesses']) == 2
    assert {w['matched_isin_slot'] for w in result['candidate_assessments'][0]['witnesses']} == {
        'GROWTH_OR_DIV_PAYOUT', 'DIV_REINVEST'}
    assert result['population']['held_occurrences'] == 5
    assert all(r['row_ordinal'] != 7 for r in result['candidate_assessments'])


def test_all_competing_issuer_witnesses_are_retained(monkeypatch):
    def transform(snapshot, canonical, issuers):
        canonical['variants'][1]['isin_growth_or_div_payout'] = 'IN0000000004'
        canonical['variants'][1]['variant_key'] = route_match.canonical_variant_key(canonical['variants'][1])
    conn = ProjectionConnection(transform=transform)
    monkeypatch.setattr(reads, 'verify_access', lambda c: None)
    result = reads.page(conn, 'AMFI_VARIANT', '1002', view='candidates')
    assert len(result['candidate_assessments'][0]['witnesses']) == 3
    assert {w['pinned_amfi_scheme_code'] for w in result['candidate_assessments'][0]['witnesses']} == {1002, 2001}


@pytest.mark.parametrize('slot,flag', [('GROWTH_OR_DIV_PAYOUT', 'Y'), ('DIV_REINVEST', 'N')])
def test_literal_flag_is_separate_from_verified_slot(monkeypatch, slot, flag):
    def transform(snapshot, canonical, issuers):
        for o in snapshot['occurrences'][:2]:
            o['fields']['DIV REINVEST FLAG'] = flag
            o['fields']['RTA SCHEME CODE'] = '00017'
            o['fields']['ADDITIONAL PURCHASE MAX AMOUNT'] = '0000.100'
        if slot == 'DIV_REINVEST':
            v = canonical['variants'][0]
            v['isin_div_reinvest'], v['isin_growth_or_div_payout'] = v['isin_growth_or_div_payout'], None
            v['variant_key'] = route_match.canonical_variant_key(v)
    conn = ProjectionConnection(transform=transform)
    monkeypatch.setattr(reads, 'verify_access', lambda c: None)
    r = reads.page(conn, 'AMFI_VARIANT', '1001')['routes'][0]
    assert r['literal_nse_reinvestment_flag'] == flag and r['confirmed_isin_slot'] == slot
    assert r['original_cells'][2] == '00017' and r['original_cells'][13] == '0000.100'
    assert r['original_cells'][3] == ''


@pytest.mark.parametrize('field,value,state', [
    ('current_family_id', 'changed-family', 'MISMATCH'),
    ('current_isin_growth_or_div_payout', 'CHANGED', 'MISMATCH'),
    ('current_amc_id', 99, 'MISMATCH'), ('current_option_type', 'IDCW', 'MISMATCH'),
    ('current_periodicity', 'MONTHLY', 'MISMATCH'), ('current_in_scope', False, 'MISMATCH'),
])
def test_current_alignment_drift_never_rematches(projection, field, value, state):
    projection.current[0][field] = value
    r = reads.page(projection, 'AMFI_VARIANT', '1001')['routes'][0]
    assert r['assessment_state'] == 'CONFIRMED'
    assert r['current_identity_alignment'] == {
        'state': state, 'attachment': 'PINNED_ONLY', 'current_family_id': None,
        'current_plan_annotation': 'REGULAR'}


def test_missing_and_multirow_canonical_results_are_truthful(projection):
    projection.current.append(deepcopy(projection.current[0]))
    assert reads.page(projection, 'AMFI_VARIANT', '1001')['routes'][0]['current_identity_alignment']['state'] == 'AMBIGUOUS'
    projection.current = [r for r in projection.current if r['current_amfi_scheme_code'] != 1001]
    assert reads.page(projection, 'AMFI_VARIANT', '1001')['routes'][0]['current_identity_alignment']['state'] == 'MISSING'


def test_family_scope_groups_variants_without_expanding_code_lookup(monkeypatch):
    def transform(snapshot, canonical, issuers):
        v = canonical['variants'][3]
        v['durable_family_id'] = 'family-a'
        v['variant_key'] = route_match.canonical_variant_key(v)
    conn = ProjectionConnection(transform=transform)
    monkeypatch.setattr(reads, 'verify_access', lambda c: None)
    assert len(reads.page(conn, 'PINNED_FAMILY', 'family-a')['pinned_variants']) == 2
    assert len(reads.page(conn, 'AMFI_VARIANT', '1001')['pinned_variants']) == 1
    assert reads.page(conn, 'AMFI_VARIANT', '9999')['state'] == 'VARIANT_NOT_IN_MATCH_UNIVERSE'


def test_pair_cursor_stale_duplicate_unknown_and_malformed_members(projection):
    token = reads.page(projection, 'AMFI_VARIANT', '1001', limit=1)['next_cursor']
    with pytest.raises(reads.PairedReadError, match='HEAD_CHANGED'):
        reads.page(projection, 'AMFI_VARIANT', '1002', cursor=token)
    for value in ['!', token + '=', 'e30', 'eyJhZnRlcl9vcmRpbmFsIjoxLCJhZnRlcl9vcmRpbmFsIjoyfQ']:
        with pytest.raises(reads.PairedReadError, match='INVALID_NSE_PAIRED_CURSOR'):
            reads.page(projection, 'AMFI_VARIANT', '1001', cursor=value)
    projection.header['match_generation'] = 2
    with pytest.raises(reads.PairedReadError, match='HEAD_CHANGED'):
        reads.page(projection, 'AMFI_VARIANT', '1001', cursor=token)


def test_unpublished_is_not_fabricated_empty_population(projection):
    projection.header.update(match_run_id=None, match_snapshot_id=None, match_generation=None, mode='LEGACY_SOURCE_ONLY')
    body = reads.page(projection, 'AMFI_VARIANT', '1001')
    assert body['state'] == 'NOT_PUBLISHED' and body['population'] is None and body['header'] is None


@pytest.mark.parametrize('key,value', [('pair_consistent', False), ('paired_source_generation', 2),
                                     ('artifact_sha256', '0' * 64), ('assessment_count', 6)])
def test_torn_population_or_hash_fails_without_fallback(projection, key, value):
    projection.header[key] = value
    with pytest.raises(reads.PairedReadError):
        reads.page(projection, 'AMFI_VARIANT', '1001')


def test_missing_alignment_is_unavailable_not_missing(projection):
    original = projection.execute
    def fail(query, params=None):
        if query == reads.ALIGNMENT_SQL:
            raise ValueError('password=synthetic-secret-marker')
        return original(query, params)
    projection.execute = fail
    response = client(projection).get('/api/nse/v2/funds/1001')
    assert response.status_code == 503 and response.json() == {'detail': 'ALIGNMENT_UNAVAILABLE'}
    assert 'synthetic-secret-marker' not in response.text


@pytest.mark.parametrize('suffix', ['/0', '/bad', '/1001?owner=1', '/1001?limit=1&limit=2',
                                    '/1001?limit=101', '/1001?view=all', '/1001?cursor='])
def test_invalid_queries_never_reach_database(monkeypatch, suffix):
    conn = ProjectionConnection()
    response = client(conn).get('/api/nse/v2/funds' + suffix)
    assert response.status_code == 422 and conn.calls == []


def test_default_off_old_contract_and_no_mutation_routes(projection):
    app = client(projection, enabled=False)
    assert app.get('/api/nse/v2/funds/1001').status_code == 404
    assert projection.calls == []
    for method in ['post', 'put', 'patch', 'delete']:
        assert getattr(client(projection), method)('/api/nse/v2/funds/1001').status_code == 405


@pytest.mark.parametrize('error', [ValueError, reads.PairedReadError, KeyError])
def test_unknown_errors_are_value_free(projection, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error('password=synthetic-secret-marker')
    monkeypatch.setattr(reads, 'page', fail)
    response = client(projection).get('/api/nse/v2/funds/1001')
    assert response.status_code == 503 and response.json() == {'detail': 'NSE_PAIRED_READ_UNAVAILABLE'}
    assert 'synthetic-secret-marker' not in response.text


def test_full_response_bound_never_truncates_an_occurrence(projection, monkeypatch):
    first = reads.page(projection, 'AMFI_VARIANT', '1001', limit=1)
    budget = len(reads.canonical(first)) + 10
    monkeypatch.setattr(reads, 'MAX_RESPONSE_BYTES', budget)
    body = reads.page(projection, 'AMFI_VARIANT', '1001', limit=2)
    assert len(body['routes']) == 1 and body['next_cursor']
    monkeypatch.setattr(reads, 'MAX_RESPONSE_BYTES', 100)
    with pytest.raises(reads.PairedReadError, match='ROW_TOO_LARGE'):
        reads.page(projection, 'AMFI_VARIANT', '1001')


def test_source_shape_or_unallowlisted_reason_is_rejected(projection):
    projection.occurrences[0]['assessment_reason'] = 'password=synthetic-secret-marker'
    response = client(projection).get('/api/nse/v2/funds/1001')
    assert response.status_code == 503 and 'synthetic-secret-marker' not in response.text
    projection.occurrences[0]['assessment_reason'] = 'APPROVED_ISSUER_EXACT_VARIANT_SLOT'
    projection.occurrences[0]['original_cells'] = [''] * 43
    with pytest.raises(reads.PairedReadError):
        reads.page(projection, 'AMFI_VARIANT', '1001')


def test_models_are_closed_and_all44_cells_are_required(projection):
    body = reads.page(projection, 'AMFI_VARIANT', '1001')
    assert read_schemas.PairedPage.model_validate(body).model_dump() == body
    with pytest.raises(ValueError):
        read_schemas.PairedPage.model_validate({**body, 'private_manifest': 'hidden'})


def test_access_verifiers_and_all_canonical_capabilities_precede_any_data(monkeypatch):
    from mfdataindia.nse import paired_reads, paired_read_profile
    events = []
    monkeypatch.setattr(reads.catalogue, 'verify_reader', lambda conn: events.append('broad-reader'))
    monkeypatch.setattr(paired_read_profile, 'verify_reader',
                        lambda conn: events.append('paired-reader'))
    class Preflight:
        def execute(self, query):
            assert query == paired_reads.ALIGNMENT_PREFLIGHT_SQL
            events.append('canonical-preflight')
            return Result([{key: True for key in (
                'relation_exists', 'column_exists', 'existing_schema_usage',
                'existing_table_select', 'existing_column_select')} for _ in range(12)])
    reads.verify_access(Preflight())
    assert events == ['broad-reader', 'paired-reader', 'canonical-preflight']
    def fail(conn):
        events.append('unsafe-paired-profile')
        raise ValueError('password=synthetic-secret-marker')
    monkeypatch.setattr(paired_read_profile, 'verify_reader', fail)
    conn = ProjectionConnection()
    response = client(conn).get('/api/nse/v2/funds/1001')
    assert response.status_code == 503
    assert all(query.startswith('SET ') for query, _ in conn.calls)
    assert events[-1] == 'unsafe-paired-profile'
    assert 'synthetic-secret-marker' not in response.text


@pytest.mark.parametrize('missing', ['relation_exists', 'column_exists', 'existing_schema_usage',
                                      'existing_table_select', 'existing_column_select'])
def test_missing_canonical_permission_fails_without_data_or_grant(monkeypatch, missing):
    from mfdataindia.nse import paired_read_profile
    monkeypatch.setattr(reads.catalogue, 'verify_reader', lambda conn: None)
    monkeypatch.setattr(paired_read_profile, 'verify_reader', lambda conn: None)
    class Preflight:
        def execute(self, query):
            assert query == reads.ALIGNMENT_PREFLIGHT_SQL
            return Result([{key: key != missing for key in (
                'relation_exists', 'column_exists', 'existing_schema_usage',
                'existing_table_select', 'existing_column_select')} for _ in range(12)])
    with pytest.raises(reads.PairedReadError, match='ALIGNMENT_UNAVAILABLE'):
        reads.verify_access(Preflight())


def test_permissions_are_rechecked_on_every_page(projection, monkeypatch):
    checked = []
    def verify(conn):
        checked.append(conn)
        if len(checked) == 2:
            raise reads.PairedReadError('NSE_PAIRED_READ_UNAVAILABLE')
    monkeypatch.setattr(reads, 'verify_access', verify)
    first = reads.page(projection, 'AMFI_VARIANT', '1001', limit=1)
    before = len(projection.calls)
    with pytest.raises(reads.PairedReadError, match='READ_UNAVAILABLE'):
        reads.page(projection, 'AMFI_VARIANT', '1001', cursor=first['next_cursor'])
    assert len(checked) == 2 and len(projection.calls) == before


def test_dependency_patch_is_local_and_restores_the_already_imported_verifier(monkeypatch):
    import sys
    from mfdataindia.nse import paired_read_profile
    original = paired_read_profile.verify_reader
    assert sys.modules[paired_read_profile.__name__] is paired_read_profile
    with monkeypatch.context() as patch:
        def fail(conn):
            raise reads.PairedReadError('NSE_PAIRED_READ_UNAVAILABLE')
        patch.setattr(paired_read_profile, 'verify_reader', fail)
        patch.setattr(reads.catalogue, 'verify_reader', lambda conn: None)
        with pytest.raises(reads.PairedReadError, match='READ_UNAVAILABLE'):
            reads.verify_access(object())
        assert sys.modules[paired_read_profile.__name__] is paired_read_profile
    assert paired_read_profile.verify_reader is original


def test_cursor_generation_types_cannot_alias_boolean_and_integer(projection):
    import base64
    token = reads.page(projection, 'AMFI_VARIANT', '1001', limit=1)['next_cursor']
    doc = json.loads(base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)))
    doc['source_generation'] = True
    forged = base64.urlsafe_b64encode(reads.canonical(doc)).decode().rstrip('=')
    with pytest.raises(reads.PairedReadError, match='HEAD_CHANGED'):
        reads.page(projection, 'AMFI_VARIANT', '1001', cursor=forged)


def test_postgres_uuid_wrappers_are_normalized_without_changing_cells(projection):
    from uuid import UUID
    snapshot = UUID('00000000-0000-4000-8000-000000000001')
    run = UUID('00000000-0000-4000-8000-000000000002')
    projection.header.update(source_snapshot_id=snapshot, match_snapshot_id=snapshot, match_run_id=run)
    for row in projection.variants + projection.occurrences + projection.witnesses:
        row.update(snapshot_id=snapshot, match_run_id=run)
    result = reads.page(projection, 'AMFI_VARIANT', '1001')
    assert result['header']['snapshot_id'] == str(snapshot)
    assert result['routes'][0]['snapshot_id'] == str(snapshot)
    assert result['header']['match_run_id'] == str(run)
    assert result['routes'][0]['original_cells'][0] == '7'
