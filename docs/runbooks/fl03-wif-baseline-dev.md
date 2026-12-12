# Isolated WIF baseline and exact-instance preflight (source-only)

Merge and every live step remain held. This workflow is manual, main-only,
attempt-1-only and protected by the existing `mf-data-dev` environment. It uses
only the existing deploy WIF identity and official auth-action credential file.
It does not change `refresh-tags-dev.yml`, `deploy-dev.yml`,
`rollout-verified-review-dev.yml`, CI policy or the separate tag-readback/C04 lanes.

## Permission-preflight operation

This operation is independent of image publication and takes no admission/build
arguments. A project `testIamPermissions` result or a conditional/unknown IAM
claim is never accepted as exact-instance proof. Instead, it reads only version
1 of the designated reader secret, validates the exact instance/database/user
DSN in memory, verifies the existing Linux-amd64 proxy v2.18.2 SHA-256, binds its
explicit credential-file route to the reviewed WIF file, starts one loopback
proxy and opens one connection as `mfdata_verified_reader`.

Its complete SQL inventory is `BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY`,
one SELECT of current_database/current_user/session_user and transaction settings,
then ROLLBACK. Startup limits remain 5-second statement, 1-second lock and
15-second transaction. It reads no catalogue, NSE, NAV or tag rows, does not call
the image resolver, collector, Cloud Run, Scheduler, service IAM or publication.
The identity/settings and mandatory connection/proxy cleanup constitute the
exact-instance proof. There is no privilege/role switch, fallback identity,
other secret/version, alternate DSN, retry or automatic grant.

The pinned proxy's existing WIF/OAuth/Cloud SQL connector may perform its normal
bounded internal API exchanges; the one-shot guarantee is one proxy launch and
one application connection attempt, not an invented count of internal packets.
No proxy/credential stdout, stderr, sensitive URL, token or DSN is retained.
Readiness consumes bounded transient startup output; it never opens a probe
database connection. Cleanup closes the connection and terminates/reaps the
proxy, including failure paths. Missing access, unknown result, timeout or
cleanup uncertainty emits INCONCLUSIVE. This is not permission to publish an
image, collect data or perform any follow-on action.

## Collection operation

Collection requires fresh trusted automatic current-main FULL admission and a
fresh successful matching-source APP/TOOLS publication via the unchanged release
consumer/build validator. Both immutable raw OCI chains are observed twice; no
old image or caller admission JSON is accepted. A source change, including this
PR's eventual merge, invalidates the historical e878 image for collection.

The existing exact regional Run jobs paginator and its exclusive 9 MiB per-page
allowance are unchanged. The separate Scheduler paginator allows four pages,
4 MiB/page, 16 MiB total and 45 seconds. It retains original page bytes, URLs,
hashes/status metadata, follows only the provider token on the exact regional
parent and rejects cycles, duplicates, wrong parents, malformed/error pages,
deadline/byte limits and incomplete terminal pages. Failure retains evidence
but never a partial accepted baseline. Legacy single-page collector behavior
remains the default for existing callers.

The collector validates the existing serving config and obtains the same exact
WIF reader lease. It proves identity/settings first, then calls the unchanged
existing `_read_database` function with its unchanged SQL, one actual reader
connection, repeated read-only repeatable-read transactions and two rollbacks.
The extra identity-only preflight transaction also rolls back. The original
projection transaction limits and row/byte bounds are not widened. Inaccessible
control heads remain exactly NOT_OBSERVED; projections are not promoted to
control-head observations. Cleanup and receipt freshness are required before
the final baseline/plan/manifest is accepted.

No workflow builds/pushes/executes an image, stages/routes a revision, mutates a
Job/service/IAM/schedule/secret/database, publishes data or contacts Insights.
Private raw baseline provider/OCI envelopes and authorized projection receipts
are retained under the existing evidence convention. Credential files live in
the workspace and the proxy outside the evidence directory; neither is in the
artifact upload. Secret response/DSN/password/token/proxy output is never written
or hashed as evidence. Final manifests reference only create-only evidence files.
Permission-preflight artifacts contain only redacted identity/settings/transport
proof and terminal success/INCONCLUSIVE receipts.

## Review/release sequence

Independent exact-head source review and required CI precede any merge. After
separate authorization, permission-preflight can run on final main before an
image publication. INCONCLUSIVE stops the sequence for a narrowly reviewed
owner decision; no IAM adjustment or local SDK workaround is built into this
workflow. Only a separate approved fresh-main image publication and artifact
review can precede collection. The resulting baseline needs independent review
before zero-traffic staging; no later action is implied by a successful receipt.
