# SIP27 master persistence handoff

## Corrected dependency-complete package boundary

Independent review receipt
`dce00dfd9c0166bf49d584a318b5ede9a3258b0b4bdef2771af639346f6f587b`
returned `CHANGES REQUIRED`: the first six-file persistence patch applied to
base `25b22da659afadf419ef8c3987f4eae70ba54b7d` but omitted both the prior
SIP27 parser slice and the transaction helper callback used by
`sip27_store.py`. Its validation therefore described a dirty integrated
worktree, not the declared package boundary.

The correction is a dependency-bound integration package, not a persistence
refactor. It includes exactly these 12 repository paths:

1. `handoff-sip27.md`
2. `src/mfdataindia/nse/sip27_schema.py`
3. `src/mfdataindia/nse/sip27.py`
4. `tests/fixtures/nse_sip27/source.psv`
5. `tests/test_nse_sip27.py`
6. `src/mfdataindia/nse/store.py`
7. `handoff-sip27-storage.md`
8. `sql/optional/053_nse_sip27_persistence.sql`
9. `src/mfdataindia/nse/sip27_storage.py`
10. `src/mfdataindia/nse/sip27_store.py`
11. `tests/test_nse_sip27_storage_unit.py`
12. `tests/test_nse_sip27_storage_postgres.py`

At the declared base, paths 1-5 and 7-12 are absent. Base
`src/mfdataindia/nse/store.py` is SHA-256
`59257561a58382fd138733f3979812c4b0e2ddc32167e77d1f973277c39d0fba`.
The included helper child is SHA-256
`1937a6d30e2f785ed149413fc627db0f7021d55a986f465ebf805efa203f3746`.
Its complete delta adds the optional `readback` argument to
`_publish_transaction` and dispatches it after COMMIT; when omitted, the
original observation query and `READBACK_DIFFERS` behavior remain unchanged.

All validation for the corrected package is performed in a clean archive of
the declared base after applying only the combined patch. Provider-free tests,
Ruff, PG18 execution, exact source hashes, complete test log, final runtime
state, and teardown certificate are bound to those reconstructed bytes.

## Pre-edit boundary

Base commit: `25b22da659afadf419ef8c3987f4eae70ba54b7d`.

This is a local, reversible, additive SIP-only persistence slice. It does not
create an API, scheduler, capture path, framework integration, reader grant,
canonical mapping, SCH/SIP join, eligibility interpretation, or activation.
The existing SIP27 parser, SCH44 source, matcher, migration 051, publisher,
`source_storage.py`, and `source_roles.py` are frozen.

The proposed paired-read API lane has reserved draft name
`052_nse_paired_read_v2.sql`. This slice therefore uses the currently
unoccupied name `053_nse_sip27_persistence.sql`; it neither depends on nor
overwrites 052.

## Exact intended repository file map

Only these six paths are in scope:

1. `handoff-sip27-storage.md` — pre-edit contract and final evidence.
2. `sql/optional/053_nse_sip27_persistence.sql` — additive SIP-only tables,
   constraints, and exact non-elevated writer grants.
3. `src/mfdataindia/nse/sip27_storage.py` — pinned migration/catalogue
   definition, install verification, role and table/column ACL verification.
4. `src/mfdataindia/nse/sip27_store.py` — deterministic preparation,
   conservation readback, CAS publication/no-op/hold receipts, inspection, and
   truthful transaction outcomes.
5. `tests/test_nse_sip27_storage_unit.py` — provider-free preparation and
   transaction-protocol unit cases.
6. `tests/test_nse_sip27_storage_postgres.py` — new task-owned cached
   PostgreSQL 18 container validation using only authenticated descriptor-bound
   loopback/internal networking; never an external or shared DSN.

No repository fixture will contain the private accepted SIP artifact.

## Exact DDL, keys, and ownership behavior

All relations are separate `mf_nse.sip_*` objects owned by the already
provisioned non-elevated `mfdata_nse_owner`.

- `sip_configuration`: singleton primary key; exact profile, pinned migration
  definition hash, and exact OID-free installed-catalogue attestation hash.
  Only the pinned migration may create an empty SIP surface; every later verify
  recomputes the catalogue hash. Writer receives SELECT only.
- `sip_artifacts`: `artifact_id` primary key; immutable
  `artifact_hash` unique identity over content hash plus exact retrieval
  provenance; SHA-256 `content_hash`; original `bytea`; byte length;
  explicit encoding; distinct `retrieved_at`; literal provenance JSON.
- `sip_snapshots`: `snapshot_id` primary key; immutable unique
  `snapshot_hash`; accepted source artifact foreign key; literal
  `source_date`; exact parser profile; ordered 27-element header; source row
  count. Unsupported layouts never receive a snapshot.
- `sip_occurrences`: composite primary key
  `(snapshot_id,row_ordinal)`; explicit one-based `source_line` constrained
  to `row_ordinal + 1`; exact ordered 27-element `text[]`. Blank, unknown,
  duplicate, numeric-looking, and date-looking strings remain literal.
- `sip_head`: singleton primary key; nullable accepted snapshot foreign key
  plus non-negative generation, initially `(NULL,0)`.
- `sip_operations`: immutable `operation_id` primary key; observation
  artifact foreign key; exact expected and target snapshot/generation pairs;
  disposition `PUBLISHED`, `UNCHANGED`, or `HELD`; explicit reason and
  immutable report. Pair constraints enforce CAS advance, no-op stability, or
  held stability.

The writer receives SELECT+INSERT only on immutable SIP artifact, snapshot,
occurrence, and operation relations; SELECT+UPDATE only on `sip_head); and
SELECT only on configuration. It receives no DELETE, TRUNCATE, REFERENCES,
TRIGGER, MAINTAIN, schema CREATE, configuration mutation, or non-head UPDATE.
PUBLIC and any existing API/verified reader receive no SIP table or column
privilege. The migration changes no canonical, legacy, public, API-reader, or
default ACL.

## Exact publication behavior

1. Preparation preserves caller-supplied `sourceDate` and timezone-aware
   `retrievedAt` independently. It derives neither from the other, performs
   no age expiry, and never rewrites either value.
2. Every attempt stores and reads back the complete raw artifact and literal
   provenance first. An unsupported layout creates only the artifact and an
   explicit `HELD` receipt; it creates no snapshot and cannot advance head.
3. An accepted layout writes its immutable snapshot and every occurrence, then
   reads back the full raw bytes, exact header, and every ordered literal cell
   before any head update or receipt insert.
4. A new accepted snapshot advances the SIP head by one generation using the
   caller's exact expected pair. Exact active input is `UNCHANGED`; a retired
   snapshot replay or source date older than the active SIP head is `HELD`.
   None of these paths changes SCH or match heads.
5. Each operation identity is single-use. Missing inspection evidence is
   `UNKNOWN`, never replay authority. There is no automatic retry.
6. A known pre-COMMIT error reports confirmed or unconfirmed rollback. Once
   COMMIT begins, uncertainty remains `COMMIT_UNKNOWN`; a returned commit
   followed by failed readback is `COMMITTED_UNVERIFIED`. Only exact receipt
   readback becomes `COMMITTED_VERIFIED`.

## Prohibited interpretations and effects

SIP27 is never inserted into SCH44 tables, matched to SCH/MF identities, used
to advance SCH or route-match heads, collapsed into rules, or interpreted as
numeric, date, transaction, or eligibility truth. Matching and eligibility
remain `NOT_ATTEMPTED` / `NOT_ESTABLISHED`.

## PG18 validation binding for the CI runtime owner

The implementing lane does not create or manage the runtime. The CI runtime
owner supplies a task-owned cached `postgres:18.6-alpine` manifest through
`MFDATA_SIP27_PG_DESCRIPTOR`, and the implementing lane runs only:

```text
.venv/bin/pytest -q -s tests/test_nse_sip27_storage_postgres.py
```

The descriptor is a JSON file with exactly: `format` =
`mfdata-task-pg18-descriptor-v1`, `task_id` =
`mfdata-sip27-persistence-20261130`, nonempty `container_id` and
`image_id`, exact cached `image` = `postgres:18.6-alpine`, `host` =
`127.0.0.1`, integer loopback host `port`, `database` = `postgres`,
`user` = `postgres`, a generated password of at least 24 characters,
`postgres_major` = 18, and `external` = false. Ordinary DSN environment
variables are not consumed.

The bound validation sources are exactly migration
`053_nse_sip27_persistence.sql`, modules `sip27_storage.py` and
`sip27_store.py`, the existing synthetic `tests/fixtures/nse_sip27/source.psv`,
and `tests/test_nse_sip27_storage_postgres.py`. The installer requires an
explicit active transaction before both the source-native and SIP installers.
It executes only the pinned migration into an empty SIP surface, records its
exact OID-free installed-catalogue attestation, and verifies the same digest
before commit and on every later use. There is no pending fingerprint or
guard relaxation. No unknown transaction is replayed.

An implementing-lane container was started under the superseded boundary but
was stopped before any database test or schema action. Container
`b96a8a076f685897e62e74f85a070eccc3218ce921b1e0584ab11d7dfa5b6f44`
used cached image
`bc06ed2188a33388c6952bc58b9ce06dac389bbded2d70101c7c138218900f2f`.
The exact name `mfdata-sip27-pg18-20261130` was stopped and auto-removed;
read-only inventory confirmed no matching container remained.

## Current validation state

- Provider-free parser plus persistence protocol:
  `.venv/bin/pytest -q tests/test_nse_sip27.py
  tests/test_nse_sip27_storage_unit.py` — `30 passed in 0.70s`.
- Focused Ruff check over both new modules and both new test modules — all
  checks passed.
- Descriptor gate without a CI-owner manifest — seven PG cases skipped, as
  required; no database test, schema write, or runtime validation was claimed.
- CI supplied runtime-state SHA-256
  `94b74f235d90d2e9b3489e502ec9ede2099b8e0593c690cbf0092147bfcc3115`,
  prepared-manifest SHA-256
  `7a897c5e71fec20ed0b188a3e08fcd3721a83a2b0d63c7cccf9a301765dcd9c5`,
  and private-descriptor SHA-256
  `c99152898d9c986494714d5423bde4816ce67d0822a234de5d51071bb4e2b203`.
  They bound cached PG18.6 image
  `bc06ed2188a33388c6952bc58b9ce06dac389bbded2d70101c7c138218900f2f`
  to `127.0.0.1:55132`.
- The descriptor was consumed exactly once. All seven cases errored in common
  fixture setup before any case body: PostgreSQL rejected the bound parameter
  in `CREATE ROLE ... PASSWORD $1` with `SyntaxError`. No role, database,
  schema, or SIP write occurred. There was no retry and the implementing lane
  did not inspect, alter, stop, or remove the CI-owned runtime afterward.
- The harness was corrected offline to compose the password with
  `sql.Literal`; corrected PG test SHA-256 is
  `9b531b5d68c20213aafc4aee5c1f75ca75d4cc79d2b65420f77a0786b2148d0a`.
  A provider-free regression test rejects any return to `PASSWORD %s` and
  requires `sql.Literal(role_password)`; unit-test SHA-256 is
  `773cd710d4ea1b534096b8b25abc06a20f4b8faf3c8feac3f2535ae8f91fe711`.
  Provider-free checks were `29 passed` and Ruff-clean.
- A fresh CI runtime bound runtime-state SHA-256
  `6e8815509eac7808b3ea3b0fd824108e508e37c22329768e8465086324c448e6`,
  prepared-manifest SHA-256
  `a3d8f8656dfcce45ce76d0d40ba3d992693fe27ca8a4e447f1535a2b5df23ea2`,
  and private-descriptor SHA-256
  `67195754d68f618a6c66b8d950dd59197a0e93bab6740561edb0e5e64e7d06b3`
  to cached PG18.6 image
  `bc06ed2188a33388c6952bc58b9ce06dac389bbded2d70101c7c138218900f2f`
  at `127.0.0.1:55863`, with zero prior test executions.
- That descriptor was consumed exactly once: six cases passed and the ACL
  denial case failed only because the denied role correctly lacked schema
  `USAGE`, causing text relation-name resolution to raise
  `InsufficientPrivilege` before `has_table_privilege` could return false.
  The implementing lane did not retry or manage the consumed runtime.
- The denial probe now resolves each target relation OID through `pg_catalog`
  and calls both privilege functions by OID. Product schema/table/column ACLs
  remain unchanged and the stricter schema denial is preserved. A
  provider-free regression prevents text-name resolution from returning.
  Corrected PG-test SHA-256 is
  `eef534e448bd345bb36781f7491eff344af1195613560a2239d2622bf4abb5fc`;
  unit-test SHA-256 is
  `188c2192777ab2d2b0d551311c35c046149d6221b403d6224989188b8cf63fe1`.
  Provider-free checks are now `30 passed` and Ruff-clean. PG18
  catalogue/ACL/publication/readback/CAS/no-op/hold/rollback/drift acceptance
  was not yet established at that point.
- Final CI runtime-state SHA-256
  `d749d641ae6399649f49dabb8bf7413c84b5dc9eb52627eb1b431e289712aaf6`,
  prepared-manifest SHA-256
  `ac387406c7e11bd63aa999a561075d29ef03d2fd1ef52d2acc42cd976e6b9bd0`,
  and private-descriptor SHA-256
  `26aa9b9863ad35814dc7dbb30360c11e4af4b6c76df42a1a3c208b2f31e34b5a`
  bound container
  `704805272db9cffb1e92663c9f8dab420deaee9ae2f14417c438001d52836825`
  and cached PG18.6 image
  `bc06ed2188a33388c6952bc58b9ce06dac389bbded2d70101c7c138218900f2f`
  to authenticated loopback `127.0.0.1:56320`, with zero prior executions.
- The final descriptor was consumed exactly once:
  `.venv/bin/pytest -q -s tests/test_nse_sip27_storage_postgres.py` —
  `7 passed in 1.85s`. This establishes the focused installation,
  definition/catalogue attestation, owner/writer and denied-role ACLs, literal
  publication/readback, independent SIP head, same-input no-op, unsupported
  hold, no-backdating hold, CAS rollback, single-use receipt/inspect, and
  definition/ACL drift cases. CI owns final logs and teardown.
- Only the synthetic repository fixture was used by persistence validation.
  The private accepted production artifact was not read or copied into the
  repository or validation package.
