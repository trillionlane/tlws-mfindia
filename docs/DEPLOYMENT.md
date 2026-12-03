# MFDataIndia deployment contract

Status: DEV implementation and deployment approved on 2026-10-08. Execution
remains sequential and evidence-gated: repository verification and merge,
infrastructure provisioning, snapshot restore, service deployment, supervised
refresh, and scheduler activation are separate checkpoints. Production remains
out of scope.

## Approved DEV target

| Item | Contract |
|---|---|
| GitHub repository | `trillionlane/tlws-mfindia` (repository ID `1403671867`) |
| Branch admitted by WIF | `refs/heads/main` only |
| GCP project | `trillionlane-dev` |
| GCP region | `asia-south1` |
| Database engine | Dedicated Cloud SQL for PostgreSQL 18 |
| Application | Private read-only API plus a separate default-off association writer; internal ingress only |
| API consumers | Trillion Insights and TDW backends through VPC egress and Google-signed OIDC |
| Browser access | No direct MFDataIndia access; the Insights UI uses its own backend |
| Production | Out of scope until the production gate is approved |

Provisional resource names are `tlws-mf-data-dev` for the read Cloud Run service,
`tlws-mf-data-association-writer-dev` for the private writer,
`tlws-mf-data-nav-refresh-dev` for the scheduled job, and
`tlws-mf-data-nav-audit-dev` for the separately gated derived-quality job, and
`tlws-mf-data-restore-dev` for the one-shot restore job. Provisioning must first
confirm that none of the names already exists.

The writer Cloud Run service uses the distinct, length-safe service account
`tlws-mf-assoc-writer-dev@trillionlane-dev.iam.gserviceaccount.com`; the service
and service-account names are intentionally not identical.

## Snapshot baseline

The approved base snapshot is immutable by object generation, not just by name:

| Property | Value |
|---|---|
| Object | `gs://tlws_mf_data_source/mfdataindia_full_20261008_045418_snapshot.dump` |
| Generation | `1791431731173325` |
| Size | `47,801,979` bytes |
| MD5 | `HYE6KQY48HZYqwtA8+w7Cw==` |
| CRC32C | `GFcdHg==` |
| Format | PostgreSQL custom archive `1.16-0`, gzip |
| Source server and tool | PostgreSQL `18.6` |
| Archive database | `mfdataindia` |

The existing `tl-dev-postgres` instance is PostgreSQL 16 and is not an approved
restore target for this PostgreSQL 18 archive. The restore must use a PostgreSQL
18 client and target, verify the exact object generation and checksums before
opening the archive, omit source ownership and ACLs, and refuse a non-empty
target database.

The archive includes schema and data through migrations `001`–`013`, including
`mf.fund_family`. It is the deployment baseline. A restore workflow must verify
that schema before recording the baseline; it must never replay migrations
`001`–`013` against the restored database. Future forward migrations start at
`014` and run through a version ledger.

## Delivery workflows

The repository keeps these operations separate:

1. `verify.yml` runs lint, the complete unit and PostgreSQL 18 integration suite,
   dependency audit, credential-pattern scan, and production-image build. It has
   no cloud credentials.
2. `deploy-dev.yml` authenticates with GitHub OIDC, validates the exact project,
   region, deployer, repository and branch, publishes one SHA-tagged image, runs
   only pending forward migrations with `maxRetries=0`, deploys Cloud Run with
   internal ingress and authentication required, reconciles its exact invoker
   policy, and verifies the deployed digest and source SHA. It also reconciles
   the existing NAV refresh job to the same immutable image with explicit
   `FULL` snapshot scope, but does not execute the job or change its scheduler.
   Functional smoke requests run from a zero-retry Cloud Run job attached to
   the approved VPC; the public GitHub runner must not reach the service.
   Automatic deployment remains disabled unless
   `MFDATAINDIA_DEV_AUTO_DEPLOY=true`; supervised manual dispatch is the
   first-deployment path. The optional association writer is included only
   after its separate infrastructure gate sets
   `MFDATAINDIA_ASSOCIATION_WRITER_PROVISIONED=true`; a read deployment does
   not require writer infrastructure.
3. `restore-dev-snapshot.yml` is manual-only and requires typed project,
   database, object and generation confirmation. It verifies remote and local
   object checksums, refuses a non-empty database, uses PostgreSQL 18 tooling and
   a dedicated restore identity, validates the restored data manifest, records
   the verified migration baseline, and runs with `maxRetries=0`.
4. `refresh-nav-dev.yml` deploys the exact live image as a zero-retry ingestion
   job and performs one supervised refresh. The refresh process validates and
   compares its database manifests transactionally; after it commits, the
   workflow executes the internal authenticated smoke job rather than trying
   to call the private service from the public GitHub runner.
   `enable-nav-schedule-dev.yml` refuses activation until that execution
   succeeded, then creates the temporary six-hour `Asia/Kolkata` schedule with
   a dedicated invoker identity.
5. `enable-association-writes-dev.yml` is manual-only, exact-SHA-bound and
   changes only the already-deployed private writer's default-off runtime flag.
6. `deploy-nav-audit-dev.yml` reconciles the dedicated audit database grants,
   deploys the exact already-live image as a dormant zero-retry job, and proves
   the runtime's effective privileges. It does not run the assessment or enable
   a schedule. `operate-nav-audit-dev.yml` then keeps dry-run, approved apply,
   and read-only certification as explicit evidence-linked operations.
   `enable-nav-audit-schedule-dev.yml` admits only the exact certified SHA,
   image digest, dataset version, and certification-result hash; the companion
   disable workflow only pauses the schedule.

## Identity boundaries

- The GitHub deploy identity may publish images and update the declared DEV
  service/jobs, but cannot read the database password.
- The runtime identity may connect to only the MFDataIndia database and read only
  its runtime DSN secret. It may invoke the MFDataIndia service only to run the
  bounded private deployment smoke.
- The Trillion Insights runtime, Insights Admin and TDW runtime identities may
  invoke the MFDataIndia read service. They receive no database, migration,
  ingestion or secret access from this project. The separate association writer
  accepts the Trillion Insights runtime identity.
- The association-writer runtime has a separate DSN and may only read family
  identity plus select/insert/update the normalized association state. It has
  no generated-family, NAV, ingest, migration or DELETE privilege.
- Provisioning explicitly removes Cloud SQL's automatic `cloudsqlsuperuser`
  membership from the writer principal. Migration 018 clears `CREATEROLE` and
  `CREATEDB` before granting only the object privileges listed above.
- Migration 019 reconciles the optional late-provisioning sequence. If
  migration 018 predates the writer role, the next deployment strips elevated
  attributes and applies the same bounded grants before the service is used.
- The NAV-audit runtime has its own DSN. It can select only the six declared
  audit inputs and can insert, update, or delete only
  `mf.nav_quality_assessments`; it has no source-table mutation, schema-create,
  role-create, database-create, truncate, or `cloudsqlsuperuser` capability.
  Migration 020 also removes the assessment-table write path from the ingestion
  principal. Effective privileges are verified through the deployed audit DSN
  before any assessment operation is admitted.
- No `allUsers` Cloud Run invoker binding is permitted. MFDataIndia uses internal
  ingress, and callers authenticate with short-lived Google-signed OIDC tokens.
- The migration identity owns schema changes but is not used by the API.
- The restore identity may read only the approved snapshot bucket/object and the
  restore DSN secret.
- The scheduler identity may invoke the NAV refresh and, only after DATA-01
  activation, NAV-audit jobs; neither runtime receives scheduler credentials.
- No user-managed service-account keys are permitted.
- The writer admits only the TrillionInsights runtime as invoker and uses the
  same short-lived Google-signed OIDC boundary; no API key or shared secret is
  introduced.

## Deployment gates

Repository preparation is not deployment. Image publication, database creation,
snapshot restore, Cloud Run revision creation, scheduler activation, production
promotion and certification are independently reviewable gates.

Before the first DEV deployment, evidence must include:

- all CI checks passing against PostgreSQL 18;
- exact snapshot generation and checksum verification;
- restored table/partition counts and NAV-date range manifest;
- non-empty, orphan-free `mf.fund_family` coverage;
- zero active MFAPI or Scripbox configuration;
- internal Cloud Run health, stats, search, fund detail and NAV smoke tests;
- external access rejected, exact private invoker policy, and no API key or
  long-lived client/service-account secret;
- deployed image digest and `DEPLOYMENT_GIT_SHA` reconciliation;
- a documented database backup and revision rollback path.

The DEV read-service invokers are exactly the MFData smoke/runtime identity,
Trillion Insights runtime, Insights Admin (`trillion-insights-admin-dev`), and
TDW runtime (`tl-dwf-dev-runtime`). The shared
`scripts/private_read_invokers_dev.sh` guard runs before publication/migration,
reconciles only those four grants, and verifies the full set after deployment.
Unexpected/public/conditional grants and unavailable lookups stop deployment;
they are not silently revoked. The deploy preflight verifies the configured
Insights and TDW service identities without changing either consumer.
The association-writer allowlist remains Insights-only; neither TDW nor the
read runtime receives write-service access. This PR does not certify TDW's
runtime requests: that requires a separately bounded, authenticated read using
the actual TDW identity/network after reviewed deployment.

Scheduling is a later gate. During the initial DEV observation period, the job
runs every six hours in `Asia/Kolkata` with `maxRetries=0`; valid unchanged-feed
executions are safe zero-row outcomes. The intended steady-state cadence remains
19:30 `Asia/Kolkata`, Monday–Friday, and requires a separately reviewed schedule
change.

The derived NAV-quality job has an independent activation gate. Its approved
initial cadence is ten minutes after each six-hour refresh (`10 */6 * * *`,
`Asia/Kolkata`) with `maxRetries=0`. Refresh and audit serialize on the same
database advisory lock. A lock conflict, dataset-version mismatch, timeout, or
certification difference fails closed and is not automatically retried.
