# Fixed DEV E9 evidence-stage source candidate

This source adds a separate, dormant DEV entry for the exact 18-family,
36-field reviewed batch. The existing scratch-only `stage_reviewed_batch` and
optional migration `056_reviewed_factsheet_evidence.sql` are unchanged. The new
entry cannot create the schema, select arbitrary SQL, or write `mf.fund_facts`.
It stages scheme-level PDF AUM and benchmark literals as **candidate evidence**
only; it does not copy AUM into any AMFI plan row.

The installed script is `scripts/stage_e9_evidence_dev.py`. It accepts no
arguments. The immutable public batch is `scripts/e9_reviewed_batch.json`,
SHA-256 `5f3ae54eb82424a4ffe4274d190a5b966e1777c6d1601edd223c837244e3cd3c`.
The exact private identity manifest must be mounted at
`/run/mfdata/e9/MANIFEST.private.json`, SHA-256
`8176799bec3c5d63a919223e36ca0e04483a7c32c80f8ae9bcfe2a54d51b4205`.
It is **not** included in the repository or public Job logs. The script checks
both inputs before reading the existing `MFDATAINDIA_DSN` secret, and checks
the Cloud SQL host, `mfdataindia` database and `mfdata_ingest` user before
connecting. The manifest is tied to the independently reviewed dataset
version 152 snapshot as a historical identity witness. A later dataset version
may reflect price-only NAV publication; this source never treats the v152
target values as current. A fresh private target-value/identity read and
separate effect review remain required at action time if the version advances.

Inside one repeatable-read transaction the entry requires an integer dataset
version at least 152 and checks all 18 current families and their unique
active in-scope, column-provenance
Regular Growth representatives before any insert. It then uses the existing
insert-and-exact-content-compare SQL for all 36 rows. Unknown metric dates stay
`NULL` with `UNKNOWN_NOT_STATED`; exact repeats insert zero rows; any content
or identity drift aborts the transaction. The database row keeps
`CANDIDATE_UNVERIFIED`; the verified identity witness stays in the separate
reviewed private manifest. The only stdout success receipt is counts, the
actual observed dataset version and a content digest. Errors emit one fixed
stop marker without DSN, SQL or row data.

## Proposed one-time runtime and database effect — not released

- An admin applies the already reviewed optional migration 056 to DEV under a
  separately reviewed schema operation. No automatic deploy path applies it.
  The current exact schema/privilege effect is
  `artifacts/mfdata-e9-schema-privilege-effect-20261221-v4/EFFECT.json`,
  SHA-256 `1907d20659ff2ed9d299ab58f122be85d0640641e1ca03285b7fb7fde3a94f60`
  (SQL SHA-256 `e697306b4582be0a972699832450a0f46c5775733a355eef6f4c770994c03033`).
  Its independent verdict SHA-256 is
  `b480209c9e5cf1e79bad1915bc6ba15e369bc8ea29d2db1eb5f197ad012b1dd7`:
  **APPROVED_OFFLINE_EFFECT_ONLY**, not authority to apply SQL or run the Job.
- The existing `mfdata_ingest` database role needs schema `mf_e9` `USAGE` and
  **only** table `INSERT, SELECT` on `mf_e9.reviewed_factsheet_evidence`.
  Its existing read reachability to `mf.dataset_summary`, `mf.fund_family`,
  `mf.fund_variants`, and `mf.funds` must be checked. The existing
  `mfdata_verified_reader` needs exact table `SELECT` only if used for the
  independent private postcommit readback. No `UPDATE`, `DELETE`, or
  `mf.fund_facts` grant follows.
- A distinct, reviewed, one-use DEV Job candidate
  `tlws-mf-e9-evidence-v152-dev` would use the existing ingest service account,
  the exact `trillionlane-dev:asia-south1:tlws-mf-data-dev` Cloud SQL instance,
  a separately pinned immutable image, the existing ingest DSN secret at a
  reviewed numeric version, the fixed private manifest mount, one task and
  zero retries. The image digest, secret version, manifest delivery mechanism,
  Job template and protected operator entry are **not yet pinned**. No Job is
  created by this source change.
- The retained route observation (SHA-256
  `543ced8a28e23366eb75dde676902c2e74dc591adfa52815f82af909ac6cff72`)
  identifies existing migration and ingest service accounts and Jobs, but does
  not prove the new table privileges, protected optional-schema operation, or
  this proposed Job is runnable.
- Before any run, privately read and review current target values and identities
  if the dataset version has advanced beyond 152; then verify the exact optional
  table and least-privilege rights, the private manifest mount, image bytes and
  one-use Job absence. After a successful commit, independently read back the
  exact 36 evidence rows and digest in a private channel, verify a repeat
  inserts zero, and confirm canonical family and `fund_facts` target fields are
  unchanged. An uncertain outcome is inspect-only, not a retry.

The existing isolated PostgreSQL test has already proved 36 first inserts,
zero repeat inserts, atomic content-drift abort and unchanged `fund_facts` for
the scratch-only path. The new DEV guard has provider-free tests. Its native
PostgreSQL operation and all live effects remain separate review gates.
