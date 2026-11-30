"""Real paired publication and dedicated-reader API on task-owned PG18 only.

The shared fixture supplies the approved runtime boundary. No product verifier,
owner/writer identity, transaction limit or installed reference is substituted.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
from time import perf_counter
from uuid import uuid4, uuid5

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from mfdataindia.nse import contract as c
from mfdataindia.nse import paired_read_install, paired_reads, read_app
from mfdataindia.nse import route_match, route_match_persistence as persistence
from mfdataindia.nse import sch44, source_native, source_roles, store
from mfdataindia.nse.schema import HEADERS44
from mfdataindia.review import reader_access_profile as broad_profile
from nse_paired_fixture import (
    paired_database_factory as paired_database_factory,
    paired_cluster as paired_cluster,
    connect, owner_connection, reader_connection, writer_connection,
)
from test_nse_paired_reads import synthetic


pytestmark = pytest.mark.postgres


def _canonical_baseline(cluster, canonical):
    """Synthetic canonical fixture only; use the real RO01 planner for grants."""
    with connect(cluster, 'mfdata_test_root') as root:
        root.execute('ALTER DATABASE mfdataindia OWNER TO mfdata_admin')
        root.execute('ALTER TABLE mf.funds ADD COLUMN periodicity text')
        root.execute('CREATE TABLE mf.fund_variants(amfi_scheme_code integer PRIMARY KEY,group_key text NOT NULL)')
        root.execute('CREATE TABLE mf.fund_family(group_key text PRIMARY KEY,tlws_mf_id text NOT NULL)')
        for variant in canonical['variants']:
            root.execute('INSERT INTO mf.amcs VALUES(%s,%s) ON CONFLICT DO NOTHING',
                         (variant['amc_id'], 'Synthetic issuer ' + str(variant['amc_id'])))
            root.execute('''INSERT INTO mf.funds(amfi_scheme_code,amc_id,plan_type,option_type,
                in_scope,isin_growth_or_div_payout,isin_div_reinvest,periodicity)
                VALUES(%s,%s,'REGULAR',%s,true,%s,%s,%s)''',
                         tuple(variant[k] for k in ('amfi_scheme_code', 'amc_id', 'option_type',
                               'isin_growth_or_div_payout', 'isin_div_reinvest', 'periodicity')))
            group = 'group-' + str(variant['amfi_scheme_code'])
            root.execute('INSERT INTO mf.fund_variants VALUES(%s,%s)', (variant['amfi_scheme_code'], group))
            root.execute('INSERT INTO mf.fund_family VALUES(%s,%s)', (group, variant['durable_family_id']))
        for name in ('amcs', 'funds', 'nav_history', 'dataset_summary', 'fund_variants', 'fund_family'):
            root.execute(sql.SQL('ALTER TABLE mf.{} OWNER TO mfdata_admin').format(sql.Identifier(name)))
        # Compute the exact real policy delta on the disposable target. This is
        # not a reduced SQL imitation of the broad verifier used by the API.
        state = broad_profile._catalogue(root)
        planned = broad_profile.prepare(state)
        for command in planned['sql']:
            root.execute(command)


def _publication(cluster, *, expected_source=None, source_generation=0,
                 expected_match=None, match_generation=0, policy_sha256='6' * 64):
    _, snapshot, canonical, issuers = synthetic()
    raw = ('|'.join(HEADERS44) + '\n' + '\n'.join(
        '|'.join(row['fields'][key] for key in HEADERS44) for row in snapshot['occurrences']) + '\n').encode()
    digest = sha256(raw).hexdigest()
    with writer_connection(cluster) as writer:
        funds = writer.execute(store.FUNDS).fetchall()
        version = writer.execute(
            'SELECT dataset_version FROM mf.dataset_summary WHERE singleton').fetchone()['dataset_version']
    plan = {'metadata': {
        'sha256': digest, 'generation_date': '2026-11-29', 'mapping_input_hash': c.digest(funds),
        'catalogue_version': version, 'catalogue_sha256': '1' * 64,
        'identity_evidence': {'source': digest, 'catalogue': '1' * 64,
                              'earlier_source': '2' * 64, 'amfi_first': '3' * 64, 'amfi_second': '4' * 64},
        'identity_rule': source_native.identity.PROFILE,
    }}
    plan['metadata'].update(sha256=digest, counts={'MF_UNMATCHED': 6, 'SIF': 1},
                            filename='NSE_NSEINVEST_ALL_29112026.txt',
                            retrieved_at_utc='2026-11-29T12:00:00Z', product_review_sha256='7' * 64)
    plan['metadata']['identity_evidence']['source'] = digest
    plan['rows'] = [
        {'source_line': index + 2, 'cells': list(cells), 'field_holds': {str(k): v for k, v in holds.items()},
         'disposition': 'SIF' if index == 6 else 'MF_UNMATCHED',
         'reason': 'SYNTHETIC_SOURCE_REVIEW', 'link': None}
        for index, (cells, holds) in enumerate(sch44.parse(raw))]
    target = str(uuid5(store.NAMESPACE, source_native.snapshot_key(plan)))
    snapshot.update(snapshot_id=target, source_sha256=digest)
    issuers.update(snapshot_id=target, source_sha256=digest, policy_sha256=policy_sha256)
    assessed = route_match.assess(snapshot, canonical, issuers)
    payload = {'result': assessed, 'canonical': canonical, 'issuer_references': issuers}
    publication = persistence.prepare(assessed, canonical, issuers, c.digest(payload),
        expected_source_snapshot_id=expected_source, expected_source_generation=source_generation,
        expected_match_run_id=expected_match, expected_match_generation=match_generation)
    return raw, plan, publication


def _preserved(cluster):
    with connect(cluster, 'mfdata_test_root') as root:
        return {
            'canonical': root.execute('''SELECT jsonb_build_object(
                'funds',(SELECT jsonb_agg(to_jsonb(f) ORDER BY amfi_scheme_code) FROM mf.funds f),
                'variants',(SELECT jsonb_agg(to_jsonb(f) ORDER BY amfi_scheme_code) FROM mf.fund_variants f),
                'family',(SELECT jsonb_agg(to_jsonb(f) ORDER BY group_key) FROM mf.fund_family f),
                'nav',(SELECT jsonb_agg(to_jsonb(f)) FROM mf.nav_history f)) AS value''').fetchone()['value'],
            'full_head': root.execute('SELECT * FROM mf_nse.family_heads ORDER BY family').fetchall(),
        }


@contextmanager
def _installed_pair(factory):
    with factory(reader_usage=False) as cluster:
        _, _, canonical, _ = synthetic()
        _canonical_baseline(cluster, canonical)
        with owner_connection(cluster) as owner:
            owner.execute('BEGIN')
            paired_read_install.install(owner)
            owner.commit()
        before = _preserved(cluster)
        raw, plan, publication = _publication(cluster)
        operation = str(uuid4())
        with writer_connection(cluster) as writer:
            result = source_native.publish(writer, raw, plan, c.digest(plan), operation,
                expected_head=None, route_publication=publication,
                writer_profile=persistence.PAIRED_READ_V2)
        assert result['snapshot_id'] == publication['result']['snapshot_id']
        assert _preserved(cluster) == before
        yield cluster, raw, plan, publication, operation, before


def _reader_dsn(cluster, role='mfdata_verified_reader'):
    descriptor = cluster['descriptor']
    return make_conninfo(host=descriptor['host'], port=descriptor['port'],
        dbname='mfdataindia', user=role, passfile=str(cluster['passfile']),
        sslmode='disable', gssencmode='disable')


def _business_rows(cluster):
    """Retain full immutable business rows, separately from attempt receipts."""
    names = ('source_artifacts', 'import_attempts', 'snapshots', 'sch_rows',
             'variant_mappings', 'route_match_runs', 'route_match_variants',
             'route_match_assessments', 'route_match_witnesses', 'route_match_links',
             'route_match_variant_results', 'source_head', 'route_match_head')
    with writer_connection(cluster) as writer:
        return {name: writer.execute(sql.SQL(
            'SELECT to_jsonb(t) AS document FROM mf_nse.{} t ORDER BY to_jsonb(t)::text'
        ).format(sql.Identifier(name))).fetchall() for name in names}


def test_native_full44_every_occurrence_real_reader_startup_and_complete_pages(paired_database_factory):
    with _installed_pair(paired_database_factory) as (cluster, raw, plan, publication, operation, before):
        calls = []
        class Measured:
            def __init__(self, conn):
                self.conn = conn
            def __getattr__(self, key):
                return getattr(self.conn, key)
            def execute(self, query, *args, **kwargs):
                start = perf_counter()
                result = self.conn.execute(query, *args, **kwargs)
                calls.append((str(query), perf_counter() - start))
                return result
        pages = []
        for limit in (1, 100):
            cursor = None
            seen = []
            while True:
                with reader_connection(cluster) as reader:
                    reader.execute("SET LOCAL statement_timeout='10s'; SET LOCAL lock_timeout='5s'")
                    body = paired_reads.page(Measured(reader), 'AMFI_VARIANT', '1001', limit=limit, cursor=cursor)
                seen.extend(body['routes'])
                pages.append(body)
                cursor = body['next_cursor']
                if cursor is None:
                    break
            assert [r['row_ordinal'] for r in seen] == [1, 2]
            assert seen[0]['original_cells'] == seen[1]['original_cells'] == plan['rows'][0]['cells']
            assert all(len(r['original_cells']) == 44 for r in seen)
            assert all(r['current_identity_alignment']['state'] == 'MATCH' for r in seen)
        with TestClient(read_app.create_enabled_app(_reader_dsn(cluster))) as api:
            response = api.get('/api/nse/v2/funds/1001')
            assert response.status_code == 200, response.text
            assert response.json()['population']['source_occurrences'] == 7
            assert response.json()['header']['source_sha256'] == sha256(raw).hexdigest()
            held = api.get('/api/nse/v2/funds/1002?view=candidates&limit=1')
            assert held.status_code == 200, held.text
            assert len(held.json()['candidate_assessments'][0]['witnesses']) == 2
            assert {w['matched_isin_slot'] for w in held.json()['candidate_assessments'][0]['witnesses']} == {
                'GROWTH_OR_DIV_PAYOUT', 'DIV_REINVEST'}
            family = api.get('/api/nse/v2/families/family-a')
            assert family.status_code == 200 and len(family.json()['pinned_variants']) == 1
            assert api.post('/api/nse/v2/funds/1001').status_code == 405
        assert _preserved(cluster) == before
        print(json.dumps({'event': 'paired_reader_native_queries', 'page_count': len(pages),
                          'statement_count': len(calls), 'slowest_statement_seconds': max(t for _, t in calls),
                          'total_statement_seconds': sum(t for _, t in calls), 'live_acceptance': False}))


def test_native_reader_mutations_private_reads_and_wrong_caller_denied(paired_database_factory):
    with _installed_pair(paired_database_factory) as (cluster, *remaining):
        for statement in (
            'UPDATE mf.funds SET option_type=option_type WHERE false',
            'DELETE FROM mf.funds WHERE false', 'INSERT INTO mf.funds SELECT * FROM mf.funds WHERE false',
            'CREATE TABLE mf_nse.unapproved_fixture(id integer)',
            'CREATE SCHEMA unapproved_fixture',
            'ALTER ROLE mfdata_verified_reader CREATEDB',
            'SELECT * FROM mf_nse.route_match_runs',
        ):
            with connect(cluster, 'mfdata_verified_reader') as reader:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    reader.execute(statement)
        with pytest.raises(Exception):
            with TestClient(read_app.create_enabled_app(_reader_dsn(cluster, source_roles.WRITER))):
                pytest.fail('writer identity served paired API')
        assert _preserved(cluster) == remaining[-1]


def test_native_match_only_cursor_change_replay_and_alignment_drift(paired_database_factory):
    with _installed_pair(paired_database_factory) as (cluster, raw, plan, publication, operation, before):
        with reader_connection(cluster) as reader:
            first = paired_reads.page(reader, 'AMFI_VARIANT', '1001', limit=1)
        business = _business_rows(cluster)
        # A consumed INITIAL_PAIR is not a replayable mutation request. Its
        # NULL/zero CAS is stale after the first known commit. Preserve that
        # guard, resolve the original receipt read-only, then submit a distinct
        # current-pair attempt for identical inputs as the supported no-op.
        with writer_connection(cluster) as writer:
            with pytest.raises(store.OutcomeError) as stopped:
                source_native.publish(writer, raw, plan, c.digest(plan), operation,
                    expected_head=None, route_publication=publication,
                    writer_profile=persistence.PAIRED_READ_V2)
            assert stopped.value.report['reason'] == 'ROUTE_MATCH_EXPECTED_PAIR_CHANGED'
            assert stopped.value.report['effect'] == 'ROLLBACK_CONFIRMED'
            original = persistence.inspect(writer, operation, writer_profile=persistence.PAIRED_READ_V2)
            assert original['effect'] == 'COMMITTED_VERIFIED'
            assert original['disposition'] == 'INSPECT_ONLY'
            assert original['receipt']['target_source_snapshot_id'] == first['header']['snapshot_id']
            assert original['receipt']['target_match_run_id'] == publication['match_run_id']
        assert _business_rows(cluster) == business
        print(json.dumps({'event': 'paired_v2_same_operation_reentry_native',
                          'original_operation_id': operation,
                          'reentry_reason': stopped.value.report['reason'],
                          'reentry_effect': stopped.value.report['effect'],
                          'original_effect': original['effect'],
                          'original_receipt': original['receipt'],
                          'business_rows_unchanged': True}))
        _, _, current_pair = _publication(cluster,
            expected_source=publication['result']['snapshot_id'], source_generation=1,
            expected_match=publication['match_run_id'], match_generation=1)
        with writer_connection(cluster) as writer:
            unchanged_operation = str(uuid4())
            replay = source_native.publish(writer, raw, plan, c.digest(plan), unchanged_operation,
                expected_head=first['header']['snapshot_id'], route_publication=current_pair,
                writer_profile=persistence.PAIRED_READ_V2)
            assert replay['effect'] == 'COMMITTED_VERIFIED' and replay['state'] == 'UNCHANGED'
            assert replay['snapshot_id'] == first['header']['snapshot_id']
            assert replay['route_match_receipt']['target_match_generation'] == 1
        assert _business_rows(cluster) == business
        print(json.dumps({'event': 'paired_v2_identical_input_current_pair_native',
                          'operation_id': unchanged_operation, 'state': replay['state'],
                          'effect': replay['effect'], 'receipt': replay['route_match_receipt'],
                          'business_rows_unchanged': True}))
        _, _, revised = _publication(cluster, expected_source=publication['result']['snapshot_id'], source_generation=1,
            expected_match=publication['match_run_id'], match_generation=1, policy_sha256='8' * 64)
        with writer_connection(cluster) as writer:
            rematch = persistence.publish_route_match(writer, revised, str(uuid4()),
                                                       writer_profile=persistence.PAIRED_READ_V2)
        after_policy = _business_rows(cluster)
        assert {k: after_policy[k] for k in business if not k.startswith('route_match_')} == {
            k: business[k] for k in business if not k.startswith('route_match_')}
        assert len(after_policy['route_match_runs']) == 2
        print(json.dumps({'event': 'paired_v2_policy_match_only_native',
                          'state': rematch['state'], 'effect': rematch['effect'],
                          'receipt': rematch['route_match_receipt'],
                          'head_before': business['route_match_head'],
                          'head_after': after_policy['route_match_head'],
                          'source_business_rows_unchanged': True}))
        with reader_connection(cluster) as reader:
            with pytest.raises(paired_reads.PairedReadError, match='HEAD_CHANGED'):
                paired_reads.page(reader, 'AMFI_VARIANT', '1001', cursor=first['next_cursor'])
        # Canonical drift is synthetic fixture state only. No source rematching.
        with connect(cluster, 'mfdata_test_root') as root:
            root.execute("UPDATE mf.fund_family SET tlws_mf_id='changed' WHERE tlws_mf_id='family-a'")
        with reader_connection(cluster) as reader:
            result = paired_reads.page(reader, 'AMFI_VARIANT', '1001')
            assert result['routes'][0]['current_identity_alignment']['attachment'] == 'PINNED_ONLY'
            assert result['routes'][0]['current_identity_alignment']['state'] == 'MISMATCH'
        with connect(cluster, 'mfdata_test_root') as root:
            root.execute("UPDATE mf.fund_family SET tlws_mf_id='family-a' WHERE tlws_mf_id='changed'")
        assert _preserved(cluster) == before
