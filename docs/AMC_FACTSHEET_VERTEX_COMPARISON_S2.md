# AMC reader Sprint 2: zero-call comparison preparation

## 6 December HTTP 400 remediation candidate

The first generation in the one-shot DEV comparison returned HTTP 400 after
CountTokens succeeded. The deployed transport did not retain the error body;
existing audit evidence did not recover its detailed complaint. Schema complexity
is a hypothesis, not a confirmed diagnosis. `MINIMAL` is documented as supported.

This source candidate removes only four provider-side cardinality constraints:
the six-element array's `minItems`/`maxItems`, names' `maxItems=15`, and evidence's
`maxItems=8`. Types, property names, required properties, enums, nullable values,
prompt, model and token limits remain unchanged. `ModelReply`, `ModelField`,
`SourceSpan` and the independent source/identity comparison still enforce the
exact six distinct fields, names/span bounds, types, units, dates and grounding.
Provider acceptance and useful model output remain unverified.

Non-200 responses get one bounded read of at most 16,384 bytes plus a one-byte
oversize witness. The existing receipt and public outcome can carry only numeric
HTTP status, a fixed provider-status enum, exact allowlisted request-field paths
and a fixed parse-state enum. No free-form message, description, arbitrary path,
header or raw provider/request/response body is retained. Read, parse, cleanup or
stop-receipt failure cannot turn the original rejection/possible submission into
no submission. Retries and authentication refresh remain zero.

The combined successor source reuses the same wrapper with explicit C bindings:
`op-amcreader-s2-20261206c`, `tlws-mf-amc-reader-s2-dev-c`, and plan fingerprint
`43f3131d01ffa6f7528b36bb32bb08b358886fdf17c3edece550730fff5a9a11`.
The reviewed nine-case corpus and order are unchanged; only the provider schema
and dependent request/source fingerprints change. A/B runtimes and plans remain
rejected, including caller-rehashed or mixed input combinations. Their consumed
jobs and immutable ledger history must never be reset or replayed.

This source binding is not live setup or execution. Publish no intermediate
image that still pins consumed B. A later image must contain the reviewed
combined source and C constants. Exact merged source/image digests, ten actual
input generations, scoped prefix access, Ready unarmed job and an absolute UTC
window must pass their separate evidence/review gates before one arm and RUN.
No window or image digest is invented here.

The first existing `sbi-2026-09` case is first within the same nine-case corpus,
not an extra paid probe to repeat. Existing transport/token/model/usage/finish/
JSON/strict-schema failures stop before case two. A valid but withheld field
comparison is still recorded, not silently accepted or a newly invented quality
stop. Preserve the 9+9 submissions, USD43 total model reserve, 1,500-second hard
process/task cap, zero retries and existing source/identity holds. No fact,
database, traffic, source-acquisition or schedule change is part of this source
candidate. The schema simplification remains unverified against the provider.

References checked 6 December 2026:

- [Structured-output complexity and supported constraints](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/capabilities/control-generated-output)
- [Flash-Lite model and supported thinking level](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/3-5-flash-lite)

The earlier preparation and release records below retain their historical scope.

This additive comparison prepares review candidates from retained SBI, ABSL and
Abakkus PDF pages. It does not activate a reader,
change an ingestion allocation, publish a fact, or authorize a paid run. The
Sprint 1 reader, source policies and default entrypoints are unchanged.

`scripts/prepare_amc_vertex_benchmark.py` has preparation only, with no execution
flag. It validates retained source/catalogue/issuer bytes through Sprint 1,
serializes at most four explicitly selected physical pages in an isolated PDF
worker, and emits create-only private case files, a deterministic run plan and a
zero-call receipt. No credential lookup, metadata request, Vertex/CountTokens
call, remote journal or database connection occurs. Failure produces a fixed
value-free diagnostic and nonzero exit; existing outputs are never overwritten.

The private manifest binds each original SHA-256, retained catalogue version and
hash, identity original where available, physical pages, manual field references
and expected identity status/reason. Requests include selected PDF pages and
numbered source text with a derived-page-to-original-page map. Catalogue bytes,
issuer records, manual expected answers and credentials are excluded from model
input. Source instructions are treated as untrusted document content.

The proposed corpus has six source cases (SBI Flexicap in September/August, ABSL
Conglomerate in September and Large Cap in August, Abakkus Flexi Cap in September
and Small Cap in August) and three wrong-target controls (scheme, Direct plan and
month). The historical August cases were already known to legacy parsers; they are
not a claim about unseen model training data. Wrong units, BER/TER substitution,
missing evidence/data and schema corruption are additional provider-free controls.

Two reference cases measure possible added coverage. Original PDF renders and
unmodified page text independently support these real baseline misses:

| Layout / original physical pages | Parser-missed reference | Why the unmodified baseline misses it |
| --- | --- | --- |
| ABSL Conglomerate, 56–57 | Benchmark: BSE Select Business Groups Index | `Benchmark Name` ends its line without the trailing space required by the anchor regex; value wraps over three following lines |
| Abakkus Flexi Cap, 5–7 | Closing AUM: 7,843.87 INR crore; managers: Mr. Sanjay Doshi and Mr. Abhishek K S | Printed singular `Crore` fails the plural-only AUM regex; extracted experience/tenure text interrupts the manager block |

The sanitized retained fixtures bind literal source text/hash/pages, manually
checked reference values and model-shaped **offline** replies. Tests require the
unchanged baseline to miss each field and the existing comparison to return a
grounded review candidate matching that reference. Both identities stay held and
facts stay unaccepted. These demonstrate measurable opportunities in two layouts,
not actual Vertex recovery. The paid corpus still has nine generations/18 RPCs;
only two September cases and their reference bindings changed. TER remains a gap;
BER is never relabelled as TER, and AUM is not AAUM. No parser or runtime guard is
weakened to create these misses.

## Proposed provider contract and bounds

The only model resource is
`projects/trillionlane-dev/locations/global/publishers/google/models/gemini-3.5-flash-lite`,
at `https://aiplatform.googleapis.com/v1/`. Only `countTokens` and `generateContent`
are supported. The response `modelVersion` must match that exact model ID; a
different version stops the operation. This pins the vendor model identifier,
not immutable vendor weights. No model/region fallback, redirect, grounding,
tools, cached-content creation or SDK retry is enabled.

| Bound | Proposed value |
| --- | --- |
| Corpus | 9 cases; at most 4 pages per call, actual 2 or 3 |
| Vertex RPCs | 9 CountTokens + 9 generations = 18, within hard cap 24 |
| Output | 8,192 tokens including thinking and visible output; MINIMAL thinking |
| Input estimate guard | Stop before generation if CountTokens exceeds 32,768 |
| Batch admission window | 1,800 seconds, checked before each submission; stop when too little time remains |
| HTTP timeouts | 5-second connect; 30-second CountTokens / 90-second generation read timeout |
| Payload/response | 24 MiB request, 256 KiB response, 128 KiB selected page text |
| PDF | Existing 16 MiB/400-page original, 45-second parent / 30-second CPU worker limits; at most four serialized pages |
| Retries/refresh | Zero RPC/storage retries, zero redirects and zero token refresh after initial acquisition |

HTTP timeouts are connect/read limits, not a measured real-provider wall-clock
guarantee. No new submission is allowed once the batch window is exhausted. A
separate reviewed runtime must enforce its overall process deadline. A future
paid approval must also pin an absolute UTC window, immutable image, reviewed
source and exact run-plan hash. Those bindings are unverified in preparation.

## Evidence and economics

Six required fields use a constrained response schema plus strict local parsing:
closing AUM, BER, TER, primary benchmark, managers and scheme risk. Quotes, source
hashes, physical pages, line spans, explicit units and dates are checked against
the retained source through Sprint 1 validation. Model values must agree with
independent parser semantics to be corroborated. A grounded value without those
semantics is a `GROUNDED_REVIEW_CANDIDATE`, requiring independent review; a manual
reference match alone does not accept a fact. Model output never supplies an
identity verdict. ABSL and Abakkus remain held without their issuer bridges.
Report field recovery, identity and consumer acceptance separately.

The frozen price profile uses global standard USD0.30/million input and
USD2.50/million output including thinking. If estimated input stays at 32,768
and all 8,192 output tokens are used, nine generations cost **USD0.2727936**
under those assumptions. This is a conditional planning estimate, not guaranteed
billing: multimodal CountTokens estimates can differ from actual usage.

The deliberately conservative model reserve assumes the full documented
1,048,576-token context plus 8,192 output tokens for every generation, pricing
**every token at USD4.50/million** (the published global Priority output rate,
higher than the proposed standard rates). Nine calls reserve USD42.799104,
rounded to **USD43**. No credits or cached-token discounts are assumed. Taxes,
FX, runner and archive costs are separate. CountTokens is documented no-charge,
but is still a separately authorized provider request. Actual paid spend and all
Vertex requests in preparation are zero. Pricing must be refreshed before a
later paid decision; a local hash is not an approval.

Primary references, checked 5 December 2026:

- [Model ID and context](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/3-5-flash-lite)
- [Global standard and Priority pricing](https://cloud.google.com/model-garden/pricing)
- [CountTokens estimates and pricing](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/capabilities/get-token-count)
- [Output limit includes thinking](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/capabilities/content-generation-parameters)
- [Structured response schema](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/capabilities/control-generated-output)

## Future runtime and stop behavior

The `factsheet_vertex_run.execute_reviewed` seam is exercised with fake provider
transports and real temporary journals during preparation. The separate DEV
worker below requires a reviewed runtime packet and explicit invocation; no API,
scheduler or job is activated by adding its source. Live transport requires a
durable GCS ledger; ephemeral history cannot authorize Cloud Run execution.

Proposed attached identity:
`tlws-mf-amc-reader-bench-dev@trillionlane-dev.iam.gserviceaccount.com`.
It is absent in the read-only preparation inventory. The existing predictor
custom-role definition contains only `aiplatform.endpoints.predict`; it may be
reused for a separately approved binding to the new identity. Its current
TrillionAI principal has unrelated privileges and is not borrowed. IAM predict
permission itself is broader than one publisher; the transport additionally
restricts one reviewed endpoint/model. No key, user-credential or impersonation
fallback exists. No database or secret access is required.

The existing private archive would need only object get/create permissions under
the exact reviewed operation prefix `amc-reader-vertex/s2/<operation-id>/`.
No bucket-wide listing, delete or overwrite is proposed. Runtime identity,
bindings, input uploads, immutable job image and process deadline are separate
setup decisions, and remain unapplied. Setup approval would not authorize paid
inference. The private review packet records the exact proposed bindings.

One create-only `operation.json` spends the operation before any model request.
Each CountTokens/generation intent must persist before its call. For nine cases,
successful execution uses 38 journal creates (operation + 36 intents/responses +
completion); one best-effort stop receipt makes the maximum 39. These storage
requests and the two initial metadata requests are separate from the 18 Vertex
RPCs; input staging/reads require their own reviewed bounds. Only selected page
bundles are sent to the model. Raw responses remain in the private ledger.

| Observation | Outcome / permitted next action |
| --- | --- |
| Local validation fails before reservation | Correct local input; no Vertex submission in this invocation |
| Existing, partial or unconfirmed operation record | Prior effects unknown; inspect original history only |
| Intent persistence fails | No next call; preserve existing records; inspect only |
| Call response is absent/transport outcome uncertain | Submission possible; stop whole batch; no replay |
| Response received, later journal/validation fails | Retain known response/effect and counters; stop; no replay |
| All replies captured and validated | Candidates only; independent review, no fact publication |

Diagnostic journal failure never replaces the strongest in-memory submission
knowledge. Arbitrary exceptions/provider responses are not diagnostic reason
codes. A missing/corrupt journal is not permission to rerun, reset an operation,
change identity, create alternate history or assume no cost/effect. Read-only
inspection of original provider/storage evidence is required after uncertainty;
if evidence cannot resolve it, retain UNKNOWN. The preparation CLI never creates
this remote operation history or spends the proposed operation.

Provider-free tests establish mechanics only. They do not prove Vertex
entitlement, real response version, model recovery quality, native PostgreSQL
behavior, live ingestion or consumer acceptance. Required hosted CI, source/plan
review, runtime setup and paid execution remain distinct gates.

## Bounded DEV worker

`python -m mfdataindia.enrichment.factsheet_vertex_dev` is the proposed APP-image
entrypoint. `preflight --runtime runtime.private.json --local-plan-dir prepared`
checks the exact approved model-plan hash and ten local input payload hashes.
It initializes no credentials or HTTP sessions, spends no operation and reports
all missing image/generation/window bindings as unverified. It cannot certify
cloud access or authorize payment. The original preparation CLI is unchanged.

`execute --approved-runtime-sha256 <reviewed-runtime-hash>` requires a complete
runtime packet, either `--runtime` or the snapshotted environment variable
`MFDATA_VERTEX_RUNTIME_JSON`. The hash binds exact bytes; its presence is not
itself a human approval. A separately authorized operator must configure and
invoke the one reviewed job after source, release, setup and paid decisions.

The worker fixes DEV, Asia South 1, the dedicated identity, one task/parallelism,
zero task retries, the existing APP repository by immutable digest, a reviewed
source commit and its actual installed wrapper hash. It rejects DSN, credential,
password, secret, token and Cloud SDK environment overrides. Only attached-SA
metadata authentication is used. Linux/Python 3.12 and the locked PDF/HTTP/schema
dependency versions are checked before authentication. The corpus, requests,
prompt/schema, independent identity holds and economic bounds remain unchanged;
the current successor's operation/archive bindings and fingerprint are below.

Runtime v2 requires `start_window_start` and `start_window_end`: an explicit UTC
start-admission interval longer than 120 and at most 3,600 seconds. Admission is
inclusive at its start and exclusive at its end. These timestamps must be set
only after release/setup/preflight and review; no live window is supplied here.
Once admitted, a separate fixed 1,500-second POSIX process timer covers
authentication, archive reads, all provider calls, journals and
comparison persistence. At expiry it emits only the strongest observed safe
context when stderr is usable and exits 124 with `os._exit`; the library cannot
catch the deadline and continue. There is no cleanup I/O, retry or new intent
after expiry. The proposed Cloud Run task timeout is also 1,500 seconds. An
external kill can prevent reporting; inspect the original ledger and retain
UNKNOWN if its evidence cannot resolve the outcome.
The latest possible completion is the start interval's end plus 1,500 seconds.
Starting one second before the interval ends neither shortens nor extends that
fixed process lifetime. A start outside the interval rejects before credentials,
archive access or operation reservation. V1 `window_start`/`window_end` are not
silently reinterpreted, and v1 runtime packets are rejected.

Ten exact-generation archive GETs retrieve the plan and nine prepared cases.
Only their already-reviewed selected-page requests go to Vertex. Up to 39
create-only ledger POSTs cover the 38 successful engine records plus one compact
comparison summary. On an engine failure the comparison is skipped and its
single stop record stays within 39. Unknown calls or create outcomes are never
retried. Raw model responses remain private; logs contain bounded statuses,
counters and bindings, never quotes or arbitrary provider/exception text.

Environment image/source declarations are consistency checks, not independent
Cloud Run attestations. Before paid dispatch, the operator must freshly read
the actual job definition and bind its image digest, OCI source label, identity,
configuration and argument/env hash to the final runtime packet. The wrapper's
own installed source hash and the frozen model plan are checked inside the
container. A changed released image or merged SHA requires a matching reviewed
runtime packet; no unverified `latest` tag or placeholder generation can execute.

Use the existing normal review/Verify and `prepare-image` release mechanisms;
no new release workflow is introduced. Local image smokes use `--network=none`.
The local candidate image is not a published registry artifact. Source merge,
MAIN certification, image publication, dedicated job/identity/grants/input
staging and the paid execution are still separate future stages. No scheduler,
serving traffic, database or publication change is part of this comparison.

## Token-lifetime correction, 5 December 2026

The original benchmark stopped during attached authentication, before archive
reservation or any Vertex call. A separate metadata-only diagnostic observed a
valid attached identity and token shape with 1,799 seconds remaining. This
reproduces rejection by the original 1,920-second guard; the original benchmark's
token lifetime was not retained, so this is not a reconstruction of its response.

The token-only correction at `12c8d05` admitted at least 1,620 seconds of token
lifetime and limited the **entire** process, task and v1 completion window to
1,500 seconds. The current v2 successor retains the same process/task and token
limits while separating the start interval described above. The shared
constant ties token admission to the process cap plus the unchanged 120-second
safety margin. The hard timer starts before metadata authentication and covers
all archive reads, model requests, journals and comparison persistence;
authentication never extends it.
The 1,800-second library batch ceiling remains an upper bound and cannot extend
the worker's earlier hard exit. HTTP connect/read limits, identity/token shape
checks, two metadata GETs, zero refreshes/retries and create-only history remain.

This fixed shorter horizon is deliberately simpler than credential renewal. It
does not promise that every batch finishes: short/expired tokens are rejected
before archive access, and a slow batch stops under the existing inspect-only
and no-replay rules. A hard exit preserves the strongest known effect where
reporting is possible. It never resets an operation or authorizes another run.

Changing the runner changes a source-authority member of the private model plan.
Offline regeneration from the identical nine retained case payloads changes only
`source_code_sha256.factsheet_vertex_run.py` and the derived plan fingerprint.
That token-only source's historical plan fingerprint is
`d0f60fbf4869b18909b01cc75e7450b3ed7038177ccf056105194664624a8243`.
Requests, corpus, model, prompt/schema, independent identity holds and economic
bounds are unchanged. The historical plan, failed execution, diagnostic and ten
staged inputs remain immutable. The spent operation cannot be reused. This
source change provides no new runtime packet, window, cloud mutation or paid
authority; any later execution needs separately reviewed current bindings and
reconciliation of the original history.

Provider-free regressions cover the observed 1,799-second response, the exact
1,620-second boundary, expired/short/invalid credentials, wrong identity/token
shape, rejection of the old 30-minute runtime/task/window, near-window admission,
timer installation before authentication, actual CLI stage wiring and duplicate
entry with no model replay. Real subprocess tests exercise the uncatchable timer
during authentication, unknown submission and known response, including broken
stderr. Synthetic responses establish wiring, not real model quality or spend.

## One explicit successor, still source-only

The current worker fixes `op-amcreader-s2-20261205b` and job
`tlws-mf-amc-reader-s2-dev-b`, with runtime format
`amc-vertex-dev-runtime-v2`. The original operation, job and v1 packet are denied;
a caller recomputing a runtime hash cannot reopen them. A rehashed original
model plan also cannot be mixed into successor inputs. No arbitrary operation,
resource name, target, model or SQL interface is introduced, and no controller
copy is added. Prior source and private evidence remain at their original commits
and immutable files.

The identical nine retained case files produce current plan fingerprint
`cd2d92866b8d4bf17214d3e7c1f96f14e995a2f35a313c309a678ba711d389fa`.
Compared with the token-only plan, only operation ID, operation/ledger archive
prefixes and the derived fingerprint change. Requests, case hashes, model,
identity holds and costs remain identical: nine generations and nine CountTokens,
18 total RPCs, zero retries and the USD43 ceiling for the entire corpus.

Input GETs and create-only ledger writes derive only from the fixed new prefix.
The existing identity/predictor role can be reused. Future setup requires a
separately reviewed new-prefix archive binding if absent, ten create-only input
objects and an unarmed new job with the actual released source/image. Original
inputs, expired job configuration and consumed execution/history stay untouched.
There is no scheduler or runtime setup in this source change. Before any later
single arm/RUN, freshly reconcile original effects and bind the actual immutable
image, wrapper/plan/input hashes, numeric generations, exact job/identity/etag,
UTC start interval and limits under separate explicit execution authority.

Source regressions cover missing/malformed/reversed/oversized start intervals,
early and expired starts, exact lower admission, one-second-before-end admission,
fixed timer installation before authentication, old operation/plan/environment
rejection and unchanged no-replay/ambiguous-outcome behavior. Synthetic transports
prove mechanics and zero live effects, not provider quality or entitlement. This
PR changes no cloud setup, paid execution, traffic, workflow or Sprint 3 scope.
