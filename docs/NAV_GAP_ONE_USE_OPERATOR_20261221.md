# DEV NAV gap one-use operator (unarmed source draft)

This operation is separate from `refresh-nav-dev.yml`. It never updates or runs
`tlws-mf-data-nav-refresh-dev`. The workflow uses the existing deploy WIF account,
then creates one fixed Job for the reviewed 5–17 December window or one different
fixed Job for 18 December. Each Job is create-only and may have zero or one
execution. An existing Job, ambiguous create, uncertain execution, failed
postcommit receipt, or drift stops the operation without retry or rollback.
The earlier `tlws-mf-nav-gap-0517-dev` Job was created by a stopped setup run
and is permanently reserved with zero executions. This successor uses only
`tlws-mf-nav-gap-0517-r2-dev` for the first window; the second-window prior
receipt must name that new Job. No update, deletion or reuse of the old Job is
part of this operation.
The first attempt to set up the 18 December Job also stopped before a provider
create call because `gcloud --args` rejects repeated identical date values.
Its fixed name `tlws-mf-nav-gap-18-dev` is reserved even though the Job was
absent on readback. The second window now uses only
`tlws-mf-nav-gap-18-r2-dev`; its `--to-date` argument uses compact ISO
`20261218`, which the existing `date.fromisoformat` parser treats as the same
calendar day. The reviewed closed date range remains 18 December only.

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
2. Use the existing `mf-data-dev` operator environment and a manager-dispatched
   exact-main workflow. That environment has no required-reviewer rule and is
   **not** an independent approval gate. Separately review and retain the exact
   ready JSON artifact and SHA before each dispatch; the caller-provided
   `ready_sha256` only detects input byte mismatch and cannot prove an
   independent approval. The workflow accepts at most 4,096 ASCII bytes of
   canonical JSON with an exact metadata-only schema, rejecting extra fields,
   duplicate keys, secrets, fund identities and NAV values.
3. Pass the independently reviewed exact JSON and SHA-256 as bounded
   `workflow_dispatch` inputs `ready_json` and `ready_sha256`. A new readiness
   record is required for each window. It pins the
   source main SHA, immutable image, installed source bytes, exact Cloud SQL
   instance, ingest secret numeric version, expected dataset version, three
   fresh official response hashes, row count, roster SHA and hold count/SHA.
   Record the independent reviewer in the separate readiness artifact. The
   earlier v148 offline observations (698 selected/263 held for 5–17;
   50 selected/0 held for 18) are **not** release pins.
   The admitted image repository is fixed to
   `asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia`
   and the Cloud SQL instance to
   `trillionlane-dev:asia-south1:tlws-mf-data-dev`. The validator compares the
   supplied script and parser digests against the checked-out exact main bytes
   before WIF, then independently checks those bytes in the selected image.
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
RunJob submission. The template guard accepts only the provider's exact
24-minute timeout forms (`1440`, `1440s` or integer `1440`) and a missing
secrets annotation only when the sole environment entry is the exact reviewed
numeric-version `MFDATAINDIA_DSN` secret reference. It also requires a fresh
generation-1 Job UID and Ready=True before RunJob. The container checks
insert-only count and summary inside
the write transaction, then opens a new read-only snapshot and verifies exact
committed key/value/source rows, three source metadata IDs/hashes and an
advanced dataset version. Only a bounded aggregate digest receipt is emitted.
The workflow accepts one terminal execution and one exact receipt, and emits
only execution name, counts, version and digests. Raw scheme rows and DSN bytes
must stay out of public Actions logs and artifacts.

No Job, WIF, IAM, image or database operation is authorized by this source
draft. It requires exact independent source/effect review and the fresh
readiness artifact above before an operator can use it.
