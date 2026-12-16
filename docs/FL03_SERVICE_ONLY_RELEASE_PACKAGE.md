# FL-03 fresh-MAIN planning contract — source review only

This package has no cloud mutation transport, build/push/dispatch, promotion,
IAM/database mutation, job runner, source/provider acquisition or schedule operation. `deploy-dev.yml`
remains undispatched. It would alter configuration outside this service-only
boundary. This PR changes read-only planner/collector source, tests and this document;
it does not grant release authority or implement a new admission policy.

## Why a fresh binding is necessary

The historical PR203 plan pinned `f3beae5771d4849f89db5f8ef8255e7383011355`
and its MAIN Verify `48591503243/1`. Merging the tooling advanced main to
`c8407b1b6ea77d82bbd3d3ffb9ef390081511b1f`. The existing consumer correctly
rejects the predecessor as stale. Replacing a constant with another SHA would
recreate the same sequencing problem. These historical pins and snapshots are
fixtures/evidence only, never an authoritative current baseline or candidate.

The new planner resolves current main through the existing authenticated,
fixed-origin GitHub client, then calls the unchanged `release_admission.consume`.
It requires the exact automatic **push/main** Verify, workflow ID/path/name,
repository and run/attempt, four complete successful full-policy jobs, actual
checkout SHA, and either historical v1 `MAIN_RELEASE_CANDIDATE_FULL` or v2
`MAIN_RELEASE_CANDIDATE_STANDARD`. STANDARD explicitly records
`sql_coverage=NOT_RUN_BY_POLICY` and `full_native_acceptance=false`; it supplies
no native SQL acceptance. Only an explicit manual breaking-change Verify opt-in
runs PostgreSQL; manual evidence is not automatic-main release admission. It binds the original GitHub
artifact URL/digest, admission packet and CI-plan hash. It resolves that commit's
immutable tree and checks current main again. PR/manual/partial/previous-source
results or a caller-authored admission JSON cannot substitute.

The consumer result is an immutable in-process `VerifiedMain` context. It has no
JSON rehydration/resume API. Dependency-injected fake clients exist for offline
regressions; production use must employ the unchanged fixed-origin `GitHubAPI`
from reviewed trusted source, not a caller's fake. This Python interface is not
a sandbox against arbitrary code execution. A generated JSON plan has authority
`NONE_SOURCE_REVIEW_ONLY`; its hashes do not authenticate replacement inputs.

Both original consumption time and the authenticated full attempt's last job
completion must be no more than 24 hours old, never in the future. Re-consuming
the API cannot renew the original context's clock or old hosted evidence. Process
loss, expiry or source drift requires fresh preparation and review, not replay.

The candidate is `tlws-mf-data-dev-fl03-` plus the first **16 lowercase** characters
of the admitted current-main SHA; the complete SHA/tree remain in the plan.
No fixed predecessor source is silently substituted for current main.

## Immutable image evidence, separately from admission

Image publication is outside this PR. No candidate image digest is invented here.
The planner requires two ordered UTC observations of the original OCI index,
Linux/amd64 manifest and config bytes, with exact digest/media-type/byte-length
links, platform and source label. Retain the raw UTF-8 bytes privately; do not
canonicalize OCI JSON before hashing. Derived digest/label fields must match both
observations. The plan binds the entire original evidence and its hash, not only
mutable digest fields copied into a plan.

An existing successful image-only publication must be independently authenticated:
its exact workflow, pinned workflow-source bytes, repository/main/source,
run/attempt, trusted admission log, checkout/pre-authentication guards, two image
push digests and skipped execute-only stages. The APP index must equal that
recorded build output. Changed/missing/ambiguous provenance stops. This is a
read-only check of existing provenance, never a build or dispatch operation.

## Complete fresh baseline and future review gate

**No architect-supplied current full-baseline file or reviewed hash exists.**
Historical private observations and synthetic fixtures do not fill that gate.
This source PR must not capture a new one. Only a separately authorized future
preflight may gather a complete private baseline, independently record its
canonical SHA-256, and have it reviewed/bound with the current-main admission and
image evidence. Immediately before a future mutation, recapture and compare it.
Missing, paginated, ambiguous or changed evidence stops.

The baseline contract contains:

- Full raw service/configuration, UID, creation time, etag, generation,
  observed generation, Ready/settled state, template, every traffic row/tag,
  resolved traffic and all unknown fields.
- Full IAM policy **and its etag**; complete existing smoke-job resource, UID,
  etag, generation and configuration.
- Complete regional other-job and scheduler inventories. `inventory_evidence`
  carries each exact regional `parent`. Fresh Cloud Run jobs evidence uses the
  versioned original-page chain described below; Scheduler retains its terminal
  raw list `response` with no remaining `nextPageToken`. The
  reconstructed response rows must equal the corresponding preserved lists, including the
  smoke job in the full jobs list, without missing or duplicated names.
- Exact predecessor Ready revision and original OCI index → Linux/amd64 child
  → config chain. Service requested index and running resolved child remain
  **separate pins**; never replace one field with the other to pass a check.
- An external read-only projection receipt identifying the intended target and
  catalogue, paired NSE header, persisted NAV summary and tag read-model state. Its `identity` records database, current/session
  roles and observation method (`existing_session` or `fresh_config_connection`).
  A fresh configuration-based connection must not be reported as an observed
  existing serving session. The planner does not open or manufacture this receipt. Inaccessible control
  heads are explicitly `NOT_OBSERVED`, never inferred from projections.
- Exact candidate lookup returning 404. Any existing candidate requires
  reconciliation elsewhere; it is never overwritten or retried here.

The historical expected predecessor is `tlws-mf-data-dev-timeout300-261208a`.
Its Service template index is `77c04232ae6fcd2f870f9f06287fe46a90731b8ccd2c08007e3c25e608ec5b6a`;
Ready Linux/amd64 child is `0ea5153a034d5423e9297542aabba6f0b9be658e1d8a370fa7eac38bcf4e7686`;
config is `b3b89044cedff1b6bba4ff99a75d2eb22e5abf909f4b5adab756f205dc7d6a0d`;
source is `af00e745111d878e3f59954eb93d780dd6df70c9`.
These are fail-closed expected pins, **not claims of fresh live state**. If the
future capture differs, stop for review rather than normalizing it.

Preserve 300s timeout, 20 max/min 0 instances, 1 CPU/512Mi, concurrency 40,
pool 1/10, internal ingress, enforced IAM, exact reader connection/version,
VPC/mounts/probes, runtime identity, all labels/environment and Python paired
installed-reference bootstrap. Never adopt the image default entrypoint.
Preserve jobs, schedules, DB and traffic exactly.

## Final read-only submission interface

A future separately reviewed operator must invoke `submission_request(...)`
synchronously at its actual submission boundary, supplying reviewed live
read-only observer callbacks, not JSON file loaders. It:

1. Revalidates the original opaque admission context and reconstructed plan.
2. Requires the independently reviewed baseline hash, then a complete fresh
   recapture exactly equal to it. Service etag equality alone is insufficient:
   IAM/jobs/schedules/DB/evidence drift also stops.
3. Re-resolves original immutable OCI bytes; any image evidence drift stops.
4. Reauthenticates exact current-main admission/build provenance after provider
   observations, including SHA/tree and original age. Main advancing between
   steps, a stale attempt, candidate collision, reconciliation or expiry stops.
5. Returns a template-only review request containing the **original captured
   service etag**, never replacing it with a newer observation. `updateMask` is
   exactly `template`; `traffic` is completely omitted. Only candidate name,
   immutable APP image and `DEPLOYMENT_GIT_SHA` may differ in the cloned template.

There is no mutating callback/transport, automatic retry or resume. An external
future operator must submit that exact request immediately and stop on stale
etag or uncertain response. Cross-provider reads cannot create a distributed
transaction: etag protects the service update, not atomic changes to GitHub,
IAM or other resources. Any observation/submission ambiguity requires read-only
reconciliation and a new decision, never replay from this plan.

Before submission, all fields compare exactly, including timestamps and unknown
fields. After a separately authorized successful stage, only explicit generated
Service output fields may differ: `generation`, `observedGeneration`, `updateTime`,
`latestReadyRevision`, `latestCreatedRevision`, `terminalCondition`, `conditions`,
`reconciling`, `etag`. The new etag, next settled generation, Ready state and
candidate identities are independently checked. UID, creation time, URLs, IAM,
traffic, inventory, DB and unknown configuration/evidence are never normalized.
The original plan/image/context are required for after-stage assertions.

## Planning CLI and unresolved operational adapters

For future authorized read-only preparation from a complete reviewed baseline:

```sh
umask 077
python scripts/prepare_fl03_release.py \
  --baseline "$PRIVATE/baseline.json" --baseline-sha256 "$BASELINE_SHA256" \
  --run-id "$MAIN_VERIFY_RUN" --run-attempt "$MAIN_VERIFY_ATTEMPT" \
  --image "$PRIVATE/image-binding.json" --output "$PRIVATE/review-plan.json"
```

This invokes authenticated read-only GitHub admission checks and creates one
private output exclusively. It has no caller-admission-JSON option or mutation
subcommand. No live invocation is authorized by this source PR.

The separately versioned `capture_fl03_release_readonly.py` and
`fl03_private_smoke.py` retain their historical source/candidate bindings. They
are not fresh-main operational adapters and must not be used to claim a complete
new baseline or dynamic candidate HTTP acceptance. The additive adapter below replaces their baseline-observation role only; no
dynamic HTTP-smoke runner or candidate routing is added.

## Additive read-only collector (not executed)

`scripts/fl03_readonly_evidence.py` now supplies the minimum reviewed-source
interfaces. It contains no CLI or mutation transport. Do not invoke live collection
under this source PR. It uses the real `verify_current_main()` consumer factory,
not caller-authored admission JSON, and the established authenticated
`image_provenance.verify_image()` with a bounded raw-recording session.

`collect_initial(private_directory, verify_run, attempt, build_run, build_attempt,
connect_existing=..., allow_local_proxy=False)` acquires actual evidence into a new private directory and
returns an in-process bundle. The existing private GitHub authentication and
`codex-dev-observer` operator configuration are used; no credentials/IAM are
provisioned. There are exactly seven regional metadata GETs: exact service, IAM
(requested policy version 3 plus etag), smoke job, complete regional jobs and
schedules, predecessor and admitted dynamic candidate (404 only). Single-page
raw envelopes are retained; pagination, duplicate names or disagreement with the
direct smoke-job resource stops. Existing invoker proof remains mandatory. No
inherited IAM or other region/project inventory is claimed.

The OCI recorder performs three fixed authenticated index/amd64-child/config GETs
per observation: no layers, redirects, proxy inheritance or retries; 1MiB streamed
body bound, safe response metadata, original byte files and SHA-256. It verifies
response/descriptor media types, sizes, digest chain, source and two ordered
observations. Index and platform pins remain distinct. Raw bytes are never
reserialized to satisfy a hash. Config `application/octet-stream` is allowed as
observed historically; its descriptor must still name the exact OCI config type.
Admission/build evidence, original image binding, baseline, review plan and a
manifest of private file hashes are retained create-only (0700/0600).

The original `connect_existing` seam still requires a fresh actual reader
connection over the exact **existing Cloud SQL Unix-socket mount**. It still
rejects unmanaged loopback/TCP connections. Without that callback, the collector
uses `fl03_reader_transport.acquire()`: an existing valid mount is preferred; an
absent mount can use the single bounded local Auth Proxy only when the separately
reviewed operator explicitly selects `allow_local_proxy=True`. Supplying both
modes is ambiguous and stops. A malformed mount or failed connection never
falls back to a second path or identity.

The local path reuses the established private `audit_dev.py` source design, SHA-256
`5576469688118f6a5417e7c0a5d89cdc9058b340362c74785b681813c602250e`.
This historical script is a **design reference only**, not a current authorization
or an executable approval record. Independent review must inspect its concrete
authority and the adapter before merge; live proxy/database use still requires
separate scoped authority. The historical script itself is never invoked.

The adapter checks the exact project, existing instance, serving predecessor,
immutable predecessor chain, current template/traffic binding, reader secret and
numeric secret version 1. It reads only that existing enabled version in memory
using the existing named observer account. It rejects alternate identities,
libpq service/passfile/options/hostaddr inputs and inherited PG overrides. The
existing locally installed Auth Proxy binary is SHA-256 pinned; no binary is
downloaded or provisioned. One loopback process uses `--max-connections=1` with
that exact instance and the same existing observer configuration. Startup has a
25-second limit and a 64 KiB in-memory readiness-log bound. No raw proxy output,
DSN, password or token is written to evidence or returned in errors.

There is one connection attempt (8-second maximum connection timeout), with
startup `default_transaction_read_only=on` and the existing 5/1/15-second
statement/lock/transaction settings. The projection query inventory and row/byte
bounds are unchanged. Actual database/current/session role, fresh backend-start
timestamp, non-elevated role flags and no role memberships are checked. The
adapter closes the connection and terminates its own proxy on every exit; a
bounded 8-second termination wait can escalate to kill plus a 3-second wait.
Cleanup uncertainty withholds the success receipt and stops without retry.
These are cleanup bounds, not a new whole-process hard-kill watchdog. The
existing 150-second collection return window still applies.

Only after connection/proxy cleanup is acknowledged does a managed-path success
receipt record transport mode, source/binding hashes, numeric secret version and
cleanup proof. Fresh configuration-based identity is never labelled an existing
pooled-session observation. No new role, grant, proxy job, cloud resource,
credential, schema or SQL mutation is created. Authenticated API probes cannot
replace this receipt: they do not establish the DB session identity, shared
repeatable-read snapshot or identical bounded projection inventory.

Read-only SQL is fixed in the module: retained catalogue/family/link queries,
paired NSE header projection, persisted NAV summary and tag current/definitions.
Primary repeatable-read transaction and retained fresh-catalogue transaction each
use 5s statement, 1s lock and 15s transaction bounds, UTC and `pg_catalog` search
path, with acknowledged ROLLBACK. Catalogue/definition sentinels, bounded tag
aggregate, 32MiB/query and 64MiB cumulative response caps stop on overflow. Failed
sessions close without recovery SQL/reconnect; no success receipt is written
before successful cleanup. Query inventory, source and lossless typed response
hashes, exact target, identity, per-phase microsecond timings and read-only proof
are recorded. Control heads are exactly `NOT_OBSERVED`. NAV summary is not a full
history checksum; tag counts/token/definitions are not a checksum of every
assessment or private table. Receipt scope is `AUTHORIZED_READER_PROJECTIONS_ONLY`.

After independent review, `before_submission(bundle, new_private_directory,
reviewed_plan_sha256=<independently retained canonical plan hash>,
connect_existing=..., allow_local_proxy=False)` makes fresh provider/DB/image observations and calls the
existing synchronous submission assertion. Its explicit review hash cannot be
replaced by recomputing one from a changed bundle. Original complete baseline
content and etag, current-main age/tree, raw image and build evidence must agree.
The DB observation must be no more than 60s old. A shared 150s monotonic return
window rejects results after expiry. In-flight GitHub consumer requests retain
the established 30s network timeout; the window is checked around acquisition,
and no valid request can be returned after expiry. This is not a process-kill
watchdog or cross-provider transaction. Missing/current access, drift, timeout,
cleanup uncertainty or any partial/failed acquisition stops without retry.
The returned template-only request is never submitted by this module.

Offline transport regressions cover these adapters. Disposable native tests use
the repository's `MF_TEST_DSN` PostgreSQL18 route and a projection-shaped NSE
fixture; they test actual SQL, reader denial, drift and 5s timeout, not the live
Unix mount or the full NSE installer. Local PostgreSQL16 cannot prove the required
transaction guard; native18 results must come from hosted Verify when no eligible
local runtime exists. Every changed head requires fresh current-policy Verify and
independent exact-head review. PR204 is historical merged source; this transport
follow-up remains source-only and requires its own review before merge/live use.

A zero-traffic, untagged candidate has **no candidate HTTP route**. The unchanged
service URL still targets the predecessor. No tag/traffic option is selected in
this PR. Architecture must separately authorize any candidate routing/smoke job
execution; do not probe the old URL and claim candidate acceptance. Projected V2
OpenAPI remains pinned to
`44b6734f7c5837bc2c92aec989a003dbe74a8ed2022a57c91d10a44586d5685a`.
Code review, hosted Verify, MAIN certification, immutable artifact, stage
readiness, routed producer acceptance and Insights consumer release stay separate.

## Preserved findings, checks and exclusions

PR203 head `d6b3a3a8d8833e63c7fd7e97a671fc4441620da2` was CHANGES REQUIRED:
a substituted image passed while retaining the old binding hash. Head
`44d17f20f0e0da3bb786662ac29b36da4faca0fd` was superseded for confusing the
requested OCI index with the resolved platform child. The merged correction is
historical source evidence, not fresh-main release admission. New regressions
retain both substitution and raw index/child-chain protections.

Focused offline tests cover trusted identities/attempt/artifact/full CI evidence,
age/tree/current-main advancement, all image/plan substitutions, same-service-etag
IAM/job/schedule/DB drift, incomplete baseline, candidate collision,
reconciliation and changes between reads. They do not establish native database
or deployed acceptance. The repository's unchanged full hosted Verify policy is
required on the new exact head; no CI/admission/workflow edit is part of this PR.

No IAM, migrations/schema, traffic/tag, jobs, DB publication, source capture,
provider, NAV pipeline, cancelled HDFC, FL-04/enrichment, schedules or Insights
consumer release is included. No live baseline has been captured for this change.


### Retained first baseline-collector failure (not repaired by the transport change)

The authorized read-only initial collection on 2026-12-11 01:06:24–01:06:54 UTC
stopped with `FL03_RESPONSE_TOO_LARGE` on the regional Cloud Run jobs-list
response, before the DB seam. The failed 4 MiB/pageSize=100 attempt is retained separately. The partial evidence packet is not a complete preservation
baseline; schedules, predecessor readback, candidate absence and DB projections
were not reached. One separately authorized size/hash-only measurement completed
both exact regional list responses with HTTP 200, with no response bodies retained:

| Endpoint | Bytes | SHA-256 |
| --- | ---: | --- |
| Cloud Run jobs | 8,744,393 | `ef41699a49ec72e5453410b2779a5bac11fa919b5c5ef1a06723398d01a45aa7` |
| Cloud Scheduler jobs | 21,888 | `02938c22ba1d2a194d9fa7b1e9da8a2dabbd53bab19a780e4c31666a280ee88c` |

Safe measurement receipt SHA-256:
`07856f29efe163171a5e836ee92201caa363cf62be8cea96d012c4882c94190a`.
It binds the exact `trillionlane-dev/asia-south1` endpoints, existing observer,
HTTP 200 timestamps, identity encoding, streamed lengths/hashes and discarded-body
outcomes. Two GETs, one per endpoint, no retry and no operational mutations.

This source correction raises only the exact regional Cloud Run jobs-response
bound to 9 MiB (9,437,184 bytes), the smallest whole-MiB ceiling above the measured
8,744,393-byte response. Other metadata, including Scheduler, remains at 4 MiB.
The 16 MiB ceiling applied only to the authorized measurement; it is not the
collector limit. Single-page `pageSize=100`, no nextPageToken, exact parent,
duplicate detection, direct-smoke-job equality, raw envelope retention and the
150-second return window remain enforced. Measurement did not parse row/page
completeness; those gates still need the fresh reviewed collector. Growth above
9 MiB stops without retry, cap adjustment or automatic pagination. Regressions
cover the measured size, exact cap, overflow and the unchanged Scheduler cap.
No collection was repeated and no stage/live proxy/DB action was performed.
The new source head and complete current baseline still require independent
review before any separately approved live operation.


## Bounded regional Cloud Run jobs pagination (source-only follow-up)

The retained initial baseline failed closed after the first page: HTTP 200,
8,744,393 bytes, 100 unique regional jobs, nonempty provider `nextPageToken`.
It is incomplete historical evidence, not an accepted baseline. No second live
page or collector retry is authorized by this source change.

Only `https://run.googleapis.com/v2/projects/trillionlane-dev/locations/asia-south1/jobs?pageSize=100`
may paginate. The next URL is constructed from that literal URL plus the
percent-encoded opaque `nextPageToken` returned by the immediately preceding
provider response. Caller URLs, alternate parents/origins/keys/query parameters,
redirects, token cycles, duplicated or wrong-parent names, malformed JSON/pages
and duplicate JSON members fail closed. Empty terminal provider envelopes are
retained exactly; they do not prove the smoke job exists.

Limits are **4 pages, 100 jobs/page, 9 MiB/page, 36 MiB aggregate and 45 seconds
for the jobs phase**, within the unchanged **150-second overall window**. These
are finite safety ceilings, not claims about the still-unknown regional total.
If the terminal page cannot be obtained inside them, the attempt stops without a
baseline, review plan, success manifest or DB receipt. There is no retry/resume.
The existing Scheduler and other metadata **4 MiB/single-page** guards and all
identity, origin, admission, OCI, reader and preservation checks are unchanged.

Each original UTF-8 envelope is retained create-only as
`metadata/jobs-page-NNN.raw`, with exact URL/status/method and start/finish times
in its private `-request.json` sidecar. `fl03-regional-jobs-pages-v1` inventory
proof binds each original byte string, byte length, SHA-256 and exact request URL;
the offline planner independently rebuilds the token chain and job population.
It never treats an aggregated synthetic response as a provider original. Request
observation times remain sidecar evidence rather than preserved resource fields;
no resource or provider-envelope field is normalized. Opaque page tokens stay in
private evidence, never user-facing logs/reports. Full successful collection's
existing manifest binds the raw/sidecar file hashes.

Legacy terminal one-page offline fixtures remain valid under their existing
strict checks; fresh collection always emits the page-chain version. Unknown or
malformed page-proof versions cannot fall back to legacy validation. Both initial
and immediate-before collection use the same path. The current published source
15b479c image/admission/baseline artifacts are historical for a future release:
after this PR merges, fresh current-MAIN admission and image publication are
required before any image use. This PR authorizes no live collection or rollout.
