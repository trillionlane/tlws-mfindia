> Historical A protocol sections are retained below for evidence. For candidate B, the final “Closed source candidate B” section is authoritative; old mount/file CLI is rejected. No live setup authority is granted here.

# Closed targeted setup operator (LOCAL SOURCE ONLY)

This change supplies executable setup capabilities, not permission to dispatch them.
The existing `mf-data-dev` protected workflow has an explicitly labelled
`vertex-targeted-setup-mutating` choice. No credentials or Cloud operations were
used to construct or test it. Existing FL03 and inspector operations remain
separate. Setup rejects all legacy/inspection inputs before WIF; old modes reject
setup inputs. Proxy, secret, DB and collector paths are excluded from setup.

## Independent approval and bounded command

Each exact raw UTF-8 recipe is independently reviewed. A separately authorized
existing GitHub environment administrator uses repository Settings → Environments
→ `mf-data-dev` → Variables to set `VERTEX_SETUP_APPROVED_RECIPE_SHA256` to its
SHA-256. Record environment-scoped origin, exact value, before/after evidence and
review; a repository-level shadow is insufficient. No adapter endpoint sets this
variable. No PAT, new secret, permission grant or alternate administrator route is
introduced. The existing inspector approval variable remains separate. Current
approval configuration and ability to administer it are NOT observed here.

Dispatch inputs are operation plus recipe JSON and its integrity SHA. Recipe
includes exact inspector-shaped fixed-resource manifest; action; object_name or
null; payload_zlib_b64 or null; help-only job_template or null; not_before/not_after
UTC (at most one hour). Raw recipe is limited to 49,152 bytes. Oversized compressed
payloads cannot use another transport; stop and obtain a new source decision.

Executable interface (do not run as part of this source review):

```sh
python scripts/setup_vertex_targeted_dev.py --mode prepare \
  --recipe "$REVIEWED_RECIPE" --approved-recipe-sha256 "$APPROVED_SHA" \
  --output "$NEW_PRIVATE_OUTPUT"
# Workflow persists INTENT artifact before WIF. Execute only once in same run.
python scripts/setup_vertex_targeted_dev.py --mode execute \
  --recipe "$REVIEWED_RECIPE" --approved-recipe-sha256 "$APPROVED_SHA" \
  --output "$NEW_PRIVATE_OUTPUT"
```

The existing WIF credential-file Auth verifies exact project, main workflow,
source/provider and deploy SA. There is no named local SDK/config route.

## Finite DAG / effects

| Action | Exact effect | Result/stop |
|---|---|---|
| read-bucket | GET source bucket feature subset | Versioning/HNS/retention/default hold incompatible or unknown stops |
| create-input (11 separate recipes) | Multipart JSON create, ifGenerationMatch=0, one exact approved roster member | Approved bytes/hash/size; returned generation + exact-generation readback |
| create-job | One fixed regional Job create, bounded LRO polling, GET readback | Exact reviewed help-only template; authoritative UID/etag after create |
| create-binding | Fresh bucket mode + exact Job UID/etag/template read; multipart create with temporaryHold=true and generation precondition0 | One exact operation binding/runtime.json; held metadata and exact generation readback |
| read-binding | GET exact binding metadata, then exact generation when initially unknown | Hold/metageneration/size/checksum observed; SHA is source pin, not content-read proof |
| reconcile-input / reconcile-job | GET only after separately approved recipe | Absence is recorded; no automatic create/repost/resume |

Server-generated values are inputs to the NEXT reviewed recipe, not impossible
preconditions before their creation. Job creation is unarmed (`--help`), one task,
parallelism1, retries0, timeout1500s, fixed SA/source/image, CPU1/memory1Gi, exact
readonly GCS volume mounted at `/private`. Extra template fields stop. Provider
normalization/defaults not matching this closed template require explicit review;
no generic normalization. No RunJob endpoint, update, delete, rollback, IAM,
secret, DB, model API or operation ledger exists in this adapter.

Exactly 11 approved source inputs (CALL_PLAN plus ten q- IDs) and separate binding
are permitted. No oracle object. Payload bytes are inside the approved recipe,
compressed only for dispatch size. Input SHA is checked before any reservation;
CRC32C is supplied when approved and always observed. Multipart boundary and
request SHA are deterministic. Binding bytes and template must separately be
reviewed against final worker/source/plan and actual Job receipt; the operator
cannot manufacture approval. Image index/platform/config values are evidence
pins; this operator does not independently resolve OCI or prove source labels.

## One attempt / uncertainty

Prepare validates before WIF, checks existing artifact history by exact recipe
name, creates/fsyncs INTENT, then workflow uploads it create-only. Execute confirms
artifact ID/digest/name/run, creates/fsyncs EXECUTION_STARTED, and only then creates
Auth. Each mutation additionally fsyncs its deterministic request hash before
POST. Ambiguity/conflict/error stops with submission_possible, no retry. A stopped
marker failing to persist is failure/uncertain, never success. No rollback occurs;
a created resource or held object may remain. Retain the original intent through
its authorized one-hour window (workflow retention90 days); do not delete it.
Administrative artifact deletion is outside this guarantee.

The source proposal adds only job-scoped `actions: read` to the existing
contents:read/id-token:write declaration, using existing github.token. Top-level
permissions are unchanged. GitHub grants this read permission for the job, not
conditionally per operation; no actions write/dispatch permission is added. The
adapter itself allows only GET of the exact existing-repository artifact list
filtered by recipe hash, or numeric artifact metadata ID. It cannot download an
archive, cross repositories, write/delete artifacts or dispatch a workflow.
List completeness requires total_count == retained length <=100, exact name and
no next Link. Any prior result stops. Exact artifact ID/name/digest/current run
and unexpired state are required before auth. Denied/incomplete access stops;
no PAT/new credential/fallback. This is a source/policy proposal for independent
review, not a live grant or observed access claim. The earlier v1 source packet
records the absent permission and remains historical unchanged.
An expired/prior artifact still spends the recipe. A new approved
read-only reconcile recipe is distinct, never a retry of the original action.

Cloud bounds: 24 requests, 180s total, 1MiB per response, 4MiB aggregate; LRO at
most20 observations, no retries/redirects. Auth uses existing reviewed WIF
credential binding. Evidence retains only fixed outcomes, metadata, deterministic
hashes and redacted LRO done/error flags. Raw payload/recipe, token, credential
file, arbitrary errors/bodies and proxy/DSN are never uploaded.

Temporary hold protects binding only under reviewed compatible bucket mode; no
bucket policy is changed. Named administrators must not release hold through the
execution window; final exact live-name generation/hold reconciliation is a later
operation. No global IAM completeness claim. A source change requires fresh FULL
admission, images and independent source/image proof before any setup decision.
PRE and POST inspector manifests/pins remain independent; POST requires actual
all11 input metadata, exact binding/mount, unarmed Job and OCI/source evidence.

## Network-disabled installed-worker hash effect

After separate image publication/review, this proposed verification command reads
only the installed file; it does not import/run the worker or use credentials.
Do not execute it during this local source task. Bind EXACT_IMAGE_DIGEST to the
reviewed immutable APP image and compare SHA/length with admitted worker bytes.

```sh
docker run --rm --network=none --read-only --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --entrypoint /app/.venv/bin/python "$EXACT_IMAGE_DIGEST" \
  -I -c 'from pathlib import Path; import hashlib,json; p=Path("/app/.venv/lib/python3.12/site-packages/mfdataindia/enrichment/factsheet_targeted_worker.py"); assert p.is_file() and not p.is_symlink(); b=p.read_bytes(); print(json.dumps({"path":str(p),"sha256":hashlib.sha256(b).hexdigest(),"bytes":len(b)},sort_keys=True))'
```

No model call/spend, setup mutation or workflow dispatch is authorized by this
runbook. Source publication and all live operations remain separately held.


## Closed source candidate B — exact-generation bootstrap

This successor supports only proposed `tlws-mf-amc-reader-targeted-dev-b` and
`op-amcreader-targeted-20261216b`. It allocates no resources or execution authority.
The spent A Job/execution/reservation, held binding and source receipts remain immutable.
No A restart, reservation reset, alternate identity or FUSE fallback is supported.

The future help-only template has NO volumes or volumeMounts. The worker CLI is
`python -m mfdataindia.enrichment.factsheet_targeted_worker --binding-generation <positive-decimal> --binding-size <1..32768> --approved-binding-sha256 <64hex>`.
Bucket and B binding object name are fixed in source, not caller URL/path options.
Independent pins and Job/task selectors precede attached auth. One attached identity
and Storage session perform exact-generation held metadata then bounded media GET,
checking generation/size/hold/hash before binding parse/input/ledger/provider.
One 1500-second wall includes auth and all work; no retry or nested timer reset.

Protected SETUP recipe digest approves the entire CREATE body. Manifest
`job_template_sha256` approves ONLY the complete observed GEN2 no-mount template;
it is not the CREATE request hash. Exact readback shape/values AND that independent
hash are required. Provider defaults outside that shape produce observation+STOP.
No old B0/967 pin bridge, self-hash approval or generic default normalization.

New runtime/dev source hashes require provider-free plan regeneration preserving
all ten question/count/generate byte payloads; wrapper, source/image/installed-worker,
Job template and PRE/POST/ready approval pins must be reviewed afresh. No oldc2f
image relabel, future generation/etag/UID invention or automatic launch.

Ready must include `runtime_source_commit` plus protected `image_chain` with base64
original raw OCI index/platform/config bytes. Digests, media types, descriptor sizes,
unique linux/amd64 child and config source label bind the execution child to the
pinned index. Unrelated digests/tags or missing/substituted chains stop. This source
contract does not prove the old UNKNOWN incident cause without exact rawv2 evidence.

Launcher retains create-only bounded redacted `targeted-observations/OBSERVATION_??.json`
before guard failures; workflow always uploads only that fixed allowlist for2days.
Known name/UID/job/image values are format/length checked; no error bodies, token,
environment values or arbitrary provider JSON. Worker emits fixed stage/HTTP-class/
key-presence diagnostics to platform logs, not additional GCS ledger writes (43cap).
Execution observation and worker stdout are NOT validated extraction results.
