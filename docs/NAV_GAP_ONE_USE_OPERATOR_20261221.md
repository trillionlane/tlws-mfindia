# DEV NAV gap one-use operator (unarmed source draft)

This operation is separate from `refresh-nav-dev.yml`. It never updates or runs
`tlws-mf-data-nav-refresh-dev`. The workflow uses the existing deploy WIF account,
then creates one fixed Job for the reviewed 5–17 December window or one different
fixed Job for 18 December. Each Job is create-only and may have zero or one
execution. An existing Job, ambiguous create, uncertain execution, failed
postcommit receipt, or drift stops the operation without retry or rollback.

The two disjoint windows require **separate** protected dispatches. The first
committed summary changes the dataset version. The 18 December readiness record
must be prepared and reviewed *after* the first postcommit receipt, and binds
that exact execution, receipt digest and resulting version. The prior 5–18
combined projection is diagnostic only. The 19–20 December source coverage is
partial and excluded.

## Release prerequisites

1. Merge/admit the reviewed `recover_nav_gap.py` source, then publish an immutable
   app image using the existing exact-main `prepare-image` flow. The operator
   separately pulls that digest and hashes the installed recovery script and
   parser in a network-disabled container before Job creation.
2. Configure **new** `mf-data-nav-gap-backfill-dev` GitHub environment with one
   named human reviewer who differs from the actual dispatch actor, prevent
   self-review, exact `main` branch only and disabled administrator bypass.
   This environment does not exist or have verified settings in this packet.
   The workflow checks the authoritative environment and branch-policy API
   responses before WIF. A dispatch by `deviojha09` cannot rely on that same
   account as the sole required reviewer.
3. Independently review and set the exact repo readiness JSON and its SHA-256
   in `NAV_GAP_BACKFILL_READY_JSON` and
   `APPROVED_NAV_GAP_BACKFILL_READY_SHA256`; confirm no environment-level
   shadowing. A new readiness record is required for each window. It pins the
   source main SHA, immutable image, installed source bytes, exact Cloud SQL
   instance, ingest secret numeric version, expected dataset version, three
   fresh official response hashes, row count, roster SHA, hold count/SHA and
   the named reviewer. The earlier v148 offline observations (698 selected/263
   held for 5–17; 50 selected/0 held for 18) are **not** release pins.
4. Verify current effective deploy-WIF permissions for Artifact Registry image
   download, Cloud Run Job create/get/run/execution read, Logging read and
   `iam.serviceAccounts.actAs` on the ingest service account. Verify ingest
   runtime access to its fixed Cloud SQL instance and exact DSN secret version.
   No current permission denial or effective privilege proof is claimed here.
5. Confirm the existing source-window fetch returns the exact reviewed hashes.
   The apply script checks all three source hashes and the exact database
   version/roster/held digest under its NAV advisory lock before inserting.

The operator creates a fixed Job with the ingest service account, Cloud SQL
attachment, exact numeric DSN secret version, immutable image, one task and
zero retries. It reads back the complete critical template before the only
RunJob submission. The container checks insert-only count and summary inside
the write transaction, then opens a new read-only snapshot and verifies exact
committed key/value/source rows, three source metadata IDs/hashes and an
advanced dataset version. Only a bounded aggregate digest receipt is emitted.
The workflow accepts one terminal execution and one exact receipt, and emits
only execution name, counts, version and digests. Raw scheme rows and DSN bytes
must stay out of public Actions logs and artifacts.

No Job, environment, WIF, IAM, image or database operation is authorized by
this source draft. It requires exact independent source/effect review and the
fresh release prerequisites above before an operator can use it.
