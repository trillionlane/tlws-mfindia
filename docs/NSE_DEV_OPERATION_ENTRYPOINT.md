# NSE DEV operations through the existing execute workflow

This source change is a local review candidate. It has not been committed,
released or executed against DEV. It adds an explicit NSE manifest route to
`scripts/rollout_verified_review_dev.py`; the legacy review route is preserved.
It does not change workflow YAML, release admission, CI classification, SQL,
application contracts, credentials, schedules or infrastructure permissions.

## Source and release identity

The existing `rollout-verified-review-dev.yml` executes `validate` before cloud
authentication and `execute` after WIF authentication. Admission still requires
the exact current MAIN automatic full Verify run and attempt. It checks out
trusted workflow source for admission, then the admitted candidate for execution.
No historical application certification substitutes for controller-source CI.

The operation's `controller_git_sha` is the future reviewed, merged controller
commit, equal to `GITHUB_SHA` and `RELEASE_CANDIDATE_SHA`. The installed application
is separately pinned in `scripts/nse_ops/profile.json` to the already certified
74dc5110 source and immutable image/index/platform/config bindings. This separates
new operational code from unchanged installed application code; it neither
admits an old controller nor rebuilds an image. Execution requires tracked,
clean controller source before the credential descriptor is read.

## Manifest and command flow

An independently reviewed JSON manifest has format
`mfdata-nse-dev-operation-v1`, one action (`bootstrap`, `publish`, or
`private-activation`), a bounded `op-nseYYMMDDsuffix` identity, controller Git SHA,
runtime-tar SHA-256 and UTC `expires_at`. Unknown/duplicate members are rejected.
`hash` and `validate` are provider-free and label live prerequisites UNVERIFIED.
Use the existing script's `--manifest`, `--git-sha`, `--approved-hash` and
`--evidence-directory` flags. No new workflow or credential mechanism is needed.

For `publish`, bind precisely three private, positive-generation input objects
in the existing production-source bucket: raw production SCH bytes and reviewed
candidate/matcher JSON. Each reference includes its own file SHA and byte length.
The candidate's canonical approval digest is a different value from the JSON
file's byte SHA; both are required. The expected source head is bound explicitly.
The SQL operation UUID is derived deterministically from the control identity.
This route does not capture from NSE or modify any source archive object.

`bootstrap` creates a new, deterministic, zero-retry one-task job using the
existing migration service account; it never updates the existing migration job.
`publish` uses a separate dedicated publisher identity. Runtime delivery is a
bounded deterministic inline tar of `database_core.py`, `worker.py`, and
`profile.json`, verified before import into a new private Linux temporary
directory. It uses the existing immutable APP, not a local Mac file or uploaded
code object. The loader forbids bytecode and optimization, caps decompression,
and rejects any other archive member.

## Prerequisites and authority

The controller accepts only the external-account descriptor installed by the
existing GitHub auth action for its fixed provider/deploy service account.
Personal/key credentials, ADC fallback, alternate token/login files and
impersonation overrides are rejected. There is no human-token fallback.

Before mutation, inspect only the target project and exact secret resources.
The reviewed two-secret/version exclusion must already be present. Unknown
conditional payload access or external custom-role definitions stop execution;
this is not an organization inheritance audit. No IAM grants are applied here.
The exact reviewed exclusion is required exactly once in the target-project
policy before any durable mutation intent; absence and duplication both stop.
The controller checks the immutable image, SQL target, runtime account, explicit
runtime Cloud SQL/secret capabilities, exact mount-access evidence and its own
actAs permission. Missing or conditional capability evidence stays unverified;
do not grant broader authority to satisfy this implementation.

Bootstrap needs migration-runtime admin/reader version-1 mounts and one-time
secret-create/version-add permissions. It does not need the later publisher
identity. After bootstrap, separately reviewed exact-secret bindings are needed
for future owner/publisher mounts; code never installs those bindings itself.
Publisher input-object reads and controller create-only intent-object writes
must be approved separately at their exact resource scope. See the accompanying
target-specific prerequisite matrix; retained evidence is not current access
certification.

The existing workflow still starts its source proxy and local PostgreSQL service.
NSE runtime SQL uses its own Cloud Run Cloud SQL volume, not that proxy, clone,
legacy backup or NAV-value scan. The job timeout is the existing migration job's
600 seconds. Preserved database limits remain connect 5 / statement 10 / lock 5 /
transaction watchdog 60 seconds. The private probe retains its reviewed HTTP
bounds and existing job timeout. No limit or security verdict cache was added.

## Effects, failure and reconciliation

Each job-create/run and service/probe mutation has an immutable create-only
intent object before submission. A spent identity is never reopened; no create,
run, COMMIT or secret-add retry is performed. New distinct attempts require
authoritative reconciliation of prior job/database/secret effects first.
The code supplies no history reset, automatic reconciliation write or alternate
operation fallback. Runtime task retries are zero; workflow concurrency remains
the existing single DEV mutation group.

The database core retains its reviewed transaction, preservation, role/creator
edge, direct-owner and complete readback safeguards. Tests compare its normalized
AST and all SQL with the reviewed original. Known commit effects are captured in
memory before later cleanup or evidence writes; unknown remains inspect-only.
Bounded typed reports omit exception text, tokens, DSNs, SQL and source bytes.
Durable intent failure prevents submission; memory is never recovery authority.

Private activation preserves the fixed internal core service configuration and
IAM, stages the pinned image with the NSE factory and numeric reader version,
checks the actual Ready revision's configuration, and uses the existing private
smoke job before and after promotion. Probe template and service prestate hashes
and etags are bound. Capture, stage, promotion and recovery verify complete
requested and actual fixed-revision allocations, including every existing tag
and zero-percent target. Staging adds only the new candidate tag; promotion
changes percentages while retaining old targets and tag destinations. Recovery
restores the complete captured allocation list. Floating LATEST allocations,
implicit/unknown allocation types and candidate tag/revision collisions fail
closed before the first intent; this operation never silently pins or retargets
an existing floating/tagged route.

A failure after promotion may recover only when a fresh full service read still
matches the verified promotion response and etag. Recovery uses that fresh etag
and checks complete actual restored allocations. An unexpected tag, allocation,
setting or etag prevents any recovery write. A missing promotion acknowledgement
provides no ownership witness: inspect the observed state and stop, even if the
candidate appears to be serving; never replay or infer recovery authority. Read
failure and a recovery etag race also remain inspect-only. No successful
database/IAM effects are reversed. HTTP success is not consumer acceptance.

## Historical tests and current checks

The existing 884-file historical preservation test rejects any router change.
`tests/dataset_source_history.py` therefore restores the complete predecessor
router only when both the new authority JSON's literal hash and complete current
router hash match. It then verifies the complete predecessor hash. Unknown
router bytes do not restore. This helper is test-only; runtime/admission imports
neither it nor the authority document. The other new implementation files are
never replaced by historical bytes.

Current tests import the actual router with `spec_from_file_location`, exercise
its real `main()` validation/hash and execute dispatch, and run a real subprocess
validation with no credentials. Fake provider boundaries verify at-most-once
calls and commit-report preservation. Additional tests inspect literal current
workflow bytes and prove the current classifier selects full coverage. Existing
admission, revision-guard, workflow sequence and whole-file preservation tests
remain required. These local provider-free results are not hosted, native
PostgreSQL, real WIF, deployment or consumer evidence.

Direct-import test modules explicitly adopt the CLI's bytecode-free policy before
importing operational modules. The final focused run uses ordinary Python,
without `-B` or a `PYTHONDONTWRITEBYTECODE` environment override. A separate
credential-free CLI subprocess also exercises that ordinary invocation. This
keeps the production rejection of pre-existing operational bytecode intact
without making the new tests depend on an undocumented hosted runner flag.
