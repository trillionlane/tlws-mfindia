# Existing-tag readback in DEV (source-only; rollout held)

This separate workflow does not publish tags or rerun NAV. `refresh-tags-dev.yml`
and `deploy-dev.yml` remain byte-identical. No C04, CI-policy, API, database or
runtime application change belongs to this patch. Independent exact-head review
and required hosted Verify precede merge; merge and every live action remain held.

The one manual input is an existing 64-lowercase-hex tag snapshot ID. Only the
fixed repository/main, attempt 1, protected `mf-data-dev` environment and existing
WIF provider/deployer may run. The controller rechecks current main against the
checkout before every preflight and mutation. It has no schedule and shares the
existing non-cancelling DEV mutation concurrency group. Rerunning the workflow
attempt is denied; do not make a new dispatch to retry an uncertain operation.

## Runtime image and permissions

The current serving service revision determines the smoke image. This is separate
from the workflow's current-main source. Fresh service/Ready/internal-ingress/
traffic, full Job, runtime-SA and direct invoker-IAM-policy (v3+etag) checks precede
mutation. The full immutable OCI bytes are digest/media/size/platform checked,
and passed through `image_provenance.verify_image()` with the serving config's
source revision label. Preserve both the observed revision pin and resolved amd64
child. No caller-supplied source/image is accepted, no layers are downloaded and
no image is built or executed during preflight. This proves immutable serving
config provenance; it does not claim a new build/admission certificate for it.

The existing WIF deploy identity must already have service/Job/revision/execution/
task/SA/resource-IAM/registry/log read permissions and exact Job update/run-with-
overrides permissions. Credential configuration must name that literal deployer
and the approved provider, not a local account, static key, executable credential
source or fallback identity. No grants or secret changes are requested or made.
This workflow's call allowlist is not a claim that the existing deployer's global
IAM grants are limited to these calls. Any missing access stops, without repair.

## Concrete future effects (not authorized by this source PR)

1. Read-only preflight and complete bounded exact-Job execution inventory: up to
   five 100-entry pages, 16 MiB total, no duplicate/wrong-parent names, no token
   cycles, no active/unknown execution. Unknown provider Job/template/task/container
   fields stop rather than being dropped. All configuration is preserved, including
   SA, default args, labels, VPC, environment, resources, one task, zero retries and
   120-second timeout. The existing private-smoke environment must contain only
   its two service-origin/audience values; a DB/writer/secret environment stops.
2. If alignment is needed, one full-body PATCH to the literal private-smoke Job
   with the observed etag and `allowMissing=false`. No updateMask is invented.
   The body is a deep copy with only the container image changed. Hash the exact
   canonical request, fsync a create-only intent, submit once. Read the terminal
   operation and full Job back: only the image and a closed provider-output field
   set may differ; generation must advance by one and etag must change. No-diff
   records `UNCHANGED_IMAGE_ALIGNMENT` and sends no PATCH.
3. Fresh full preflight/inventory again; one RunJob with the resulting etag and
   execution-only args `smoke_private_api.py --require-tags --expected-tag-snapshot
   <snapshot>`. No command/env/network/SA override; default Job args stay intact.
4. Bounded operation and exact-execution terminal polling (61 observations each,
   five-second spacing; global 900-second controller deadline), one task proof,
   and bounded exact-execution Cloud Logging reads (up to seven observations).
   Success requires full expected task template/image/args, exit 0, no retry and
   the exact existing script success marker `endpoints=7`. The packaged script
   verifies the authenticated tag list/detail API and exact snapshot. It does
   not print response bodies; receipts do not claim independent response capture.
5. Final service/revision/SA/IAM/full Job comparison, expected execution-counter
   increment and no extra executions. No automatic rollback or second submission.

The allowed future mutations are therefore at most one private-smoke Job image
alignment and one execution. No service/traffic/IAM/tag data/NAV/database/schedule/
secret/publication path exists. Read-only preflight and postchecks are evidence
of observed boundaries, not an atomic lock on every other cloud resource.

## Receipts, failures and review gates

Only canonical hashes/lengths of complete observations and requests, safe intent
fields, exact operations/execution IDs, provenance digests/source and terminal
proof are retained. No raw env values, credential JSON, token, response body,
stderr, logs or secret references are uploaded. The upload allowlist is only the
new receipt directory's JSON files, seven-day retention. Before auth failure may
leave no terminal controller receipt; the workflow returns nonzero and the safe
`STOP_NO_RETRY_RECONCILE_READONLY` marker. Never infer a successful mutation from
a missing receipt.

Any HTTP conflict, failed/unknown state, timeout, malformed etag, current-main,
source/image/config/IAM drift, missing log proof or uncertain PATCH/Run response
stops with no retry. Inspect the Job etag/generation/image, operations and exact
execution before a separately approved follow-up. A failed readback may leave the
Job aligned or an execution created; do not reset Job state automatically.

Before a future dispatch, separately approve the concrete current-main source,
snapshot, WIF/environment bindings, fresh serving-image/OCI provenance and exact
effects. The source merge will stale previous FL-03 main/image/admission evidence;
this patch does not reuse or reopen those deployment gates. No local SDK-state
remediation is resumed.
