# E9 reviewed factsheet evidence stage

This source slice stages the pinned 18-scheme, 36-field review batch as
immutable **candidate evidence**. It does not import AUM or benchmark into
`mf.fund_facts`, resolve an AMFI plan, update NAV, or publish a fund fact.
Scheme-level PDF AUM must not be treated as per-plan AUM.

The fixed source fixture is `tests/fixtures/e9_reviewed_batch.json` (SHA-256
`5f3ae54eb82424a4ffe4274d190a5b966e1777c6d1601edd223c837244e3cd3c`).
`reviewed_factsheet_stage.parse_reviewed_batch` rejects changed bytes and
preserves issuer, PDF scheme label/hash/page, publisher edition, numeric/text
source literals, candidate family ID, and explicit known/unknown metric date.
Optional migration `045_reviewed_factsheet_evidence.sql` creates only the
private `mf_e9.reviewed_factsheet_evidence` table in the fixed
`mfdataindia_test` scratch database. The stager rejects any other database
and inserts the 36
rows in one transaction, treats exact repeats as no-ops, and aborts on a
same-key content difference. No canonical identity foreign key or promotion
trigger exists.

Automatic STANDARD runs the provider-free parse tests and deliberately
excludes marked PostgreSQL tests. A green STANDARD is **not** SQL replay proof.
The repository's existing `Verify` workflow has the scratch PostgreSQL 18
service only for an explicitly dispatched manual FULL run on admitted `main`
(`full_postgres=true`, nonempty breaking-change reason). Its focused and
remainder partitions both run with `MF_TEST_DSN`; the new marked E9 replay is
in the remainder. The FULL admission receipt must identify that exact test as
selected/passed. This source slice does not change the CI mode, workflow,
database service, policy or admission code.

No local PostgreSQL connection is currently available. An isolated `initdb`
attempt failed at `shmget(... size=56 ...)` even outside the default sandbox;
no server was started. Do not equate local unit success or an automatic
STANDARD packet with the required PostgreSQL replay. Do not point
`MF_TEST_DSN` at a populated or production database; the E9 integration test
accepts only database `mfdataindia_test`.

Current canonical `mf.fund_family` readback is a separate later identity
handoff. It is not required for this source implementation or scratch test.
No DB staging or live schema application is authorized by this source packet.
