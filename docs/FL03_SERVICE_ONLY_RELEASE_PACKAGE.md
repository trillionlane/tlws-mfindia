# FL-03 service-only release package — source review only

This package has no cloud mutation transport, deployment CLI, promotion, IAM,
migration, job runner or publication action. Do not execute live staging or the
smoke under this source-review assignment. `deploy-dev.yml` remains undispatched.
It would change migrations, IAM, jobs, the paired entrypoint, timeout and scaling.

## Exact source and missing artifact gate

Candidate source: merged main `f3beae5771d4849f89db5f8ef8255e7383011355`, tree
`e28428a89c309bc3562b4d64d70ece0c92f73ac8`, identical to reviewed PR202 head
`03e5b5703e91462a43dbc4bbfeeab73f92b66cb1`. Only its own automatic push Verify
`48591503243`, attempt 1, followed by the established real trusted admission
consumer can qualify it. PR CI `48580333200` cannot substitute for MAIN admission.
If main advances, stop and return the delta; do not silently substitute a SHA.
The tooling PR itself is separately reviewed source, not a new APP image pin.

No real candidate image digest is committed or invented here. At preparation,
`review-f3beae5771d4849f89db5f8ef8255e7383011355` was absent. Image publication is
outside this assignment. Once separately available, use the existing authenticated
registry resolver twice: record UTC observation times, manifest/index digest,
platform digest, config digest and literal OCI revision label. Both observations
must agree and identify the exact merged SHA. Retain the raw registry evidence
privately. The plan accepts only digest references, never tags.

The planner consumes private output from the trusted admission consumer and the
reviewed resolver. Its validation of JSON structure/hash is not authentication
of arbitrary caller-authored evidence. Do not fabricate these inputs or treat a
generated plan as authority. It is labelled `NONE_SOURCE_REVIEW_ONLY`; real MAIN
admission and independent evidence review remain mandatory before future action.
Use the unchanged `scripts/release_admission.py consume` from clean trusted
merged source, with existing private GitHub authentication, to produce admission
JSON. This package neither grants deployment permission nor calls that consumer.

## Retained predecessor and preservation contract

Target: existing `trillionlane-dev/asia-south1/tlws-mf-data-dev`.
Predecessor: `tlws-mf-data-dev-timeout300-261208a`, 100% explicit revision traffic,
service-template index digest `77c04232ae6fcd2f870f9f06287fe46a90731b8ccd2c08007e3c25e608ec5b6a`,
Ready-revision Linux/amd64 digest `0ea5153a034d5423e9297542aabba6f0b9be658e1d8a370fa7eac38bcf4e7686`,
deployment SHA `af00e745111d878e3f59954eb93d780dd6df70c9`.

Preserve the complete captured configuration, including unknown fields:
300s timeout; 20 maximum instances; min 0; CPU 1/512Mi; concurrency 40; pool 1/10;
internal ingress, enforced IAM, exact reader secret reference/version 1; VPC,
Cloud SQL mounts, probes, service identity, labels and all other environment.
Keep the existing Python bootstrap and accepted paired installed-reference
contract with `mfdataindia.nse.read_app:create_enabled_app`. Do not use the
Docker default CMD or the general deployment workflow's values-only factory.

The proposed candidate is `tlws-mf-data-dev-fl03-f3beae57`. The review-only body
has update mask `template` and changes only its revision name, immutable image
and `DEPLOYMENT_GIT_SHA`. It omits `traffic` entirely. All existing traffic rows,
zero-traffic tags and explicit REVISION allocation policy remain identical.
A pre-existing candidate, stale etag, unsettled service, wrong predecessor,
public invoker, missing context or preservation drift stops planning. There is
no automatic retry, resumed operation, replacement identity or rollback command.

## Read-only capture and assertion commands

Commands below are preparation/inspection commands, not authorization to run
anything live now. Keep all raw snapshots and plans in an existing private
0700 directory, use `umask 077`, and never commit them. Database receipts must
come from the existing authorized read-only observation, covering the catalogue,
NSE heads, NAV/tag state and the intended target; this metadata capture does not
open a database connection or invent missing evidence. If that evidence is
unavailable or concurrent ingestion changes it, stop and reconcile.

The capture helper uses only seven fixed authenticated GETs: service, its IAM,
existing private-smoke job, regional job inventory, regional schedule inventory,
the immutable predecessor revision, and exact candidate lookup. It has no redirect/proxy inheritance, retries or
write method. Incomplete paginated inventories fail rather than omitting rows.
Its output is create-only/private; token values and response bodies are never
printed. The database evidence is carried as an explicit external input, not
claimed as independently observed by the helper.

```sh
python scripts/capture_fl03_release_readonly.py --predecessor-image "$PRIVATE/predecessor-image.json" --database-evidence "$PRIVATE/db-before.json" --output "$PRIVATE/baseline.json"
# Retain the reported canonical SHA in the independently reviewed private package.
python scripts/prepare_fl03_release.py prepare --baseline "$PRIVATE/baseline.json" --baseline-sha256 "$BASELINE_SHA256" --admission "$PRIVATE/main-admission.json" --image "$PRIVATE/image-binding.json" --output "$PRIVATE/stage-plan.json"
python scripts/capture_fl03_release_readonly.py --predecessor-image "$PRIVATE/predecessor-image.json" --database-evidence "$PRIVATE/db-preflight.json" --output "$PRIVATE/preflight.json"
python scripts/prepare_fl03_release.py assert-before --baseline "$PRIVATE/baseline.json" --observed "$PRIVATE/preflight.json"
# Only after a separately reviewed/authorized stage performed elsewhere:
python scripts/capture_fl03_release_readonly.py --predecessor-image "$PRIVATE/predecessor-image.json" --database-evidence "$PRIVATE/db-after.json" --output "$PRIVATE/after.json"
python scripts/prepare_fl03_release.py assert-after --baseline "$PRIVATE/baseline.json" --observed "$PRIVATE/after.json" --plan "$PRIVATE/stage-plan.json" --image "$PRIVATE/image-binding.json"
```

Both `assert-after` and `assert-routed` require the original independently retained
`image-binding.json`. They recompute its canonical SHA-256 against the plan's
recorded `image_binding_sha256`, revalidate both ordered UTC observations and
exact source, and require every planned manifest/platform/config digest and label
to equal that original evidence. Do not replace the reviewed evidence or its
separately retained hash when checking a persisted plan. Hashes do not authenticate
an attacker-replaced plan plus replacement evidence; independent review of the
original inputs remains required.

`assert-after` reconstructs the only allowed template from the baseline and evidence;
it does not trust a tampered plan to redefine preservation. It checks Ready,
actual candidate revision runtime/image, complete service configuration, traffic,
IAM, jobs, schedules and the externally observed DB receipt. Output metadata
(etag/timestamps/conditions) may change; unknown configuration must remain equal.
An observed image may be the admitted manifest or its recorded platform digest.
No database changes, migrations or permission changes are part of the plan.

## Exact private V2 smoke and unresolved routing gate

Existing readback resource: `tlws-mf-data-private-smoke-dev`, one task, zero
retries, 120s, existing runtime/invoker identity. Its definition is preserved.
`fl03_private_smoke.py` is standalone stdlib so a later approved per-execution
source override can use the existing job image. No runner/override submission
is included or performed by this package.

**A zero-traffic, untagged candidate has no candidate HTTP URL.** The current
service URL still routes to the predecessor. Adding a tag or promoting traffic
would violate the exact-traffic constraint in this assignment. Do not probe the
old URL and call it candidate acceptance. The source-only stage can establish
Ready/configuration, but cannot close candidate HTTP acceptance under unchanged
traffic. Architecture must separately resolve the routing/activation scope.

For a later separately authorized, freshly observed routed candidate, run:

```sh
python scripts/prepare_fl03_release.py assert-routed --baseline "$PRIVATE/baseline.json" --plan "$PRIVATE/stage-plan.json" --image "$PRIVATE/image-binding.json" --service "$PRIVATE/routed-service.json"
```

This intentionally fails for the unchanged-traffic stage. After actual routing
is independently checked, the later job invocation takes exactly the reviewed
smoke source plus one sanitized JSON argument containing `source_sha`, `revision`
and `routing_snapshot_sha256`. Keep complete private service metadata out of job
arguments/logs. Fresh external Cloud Run before/after observations must bind the
HTTP evidence to the exact revision/image; the GET response alone does not.
No password, cookie, Member ID, DSN or human login is needed.

Smoke bounds: two fixed metadata GETs for the existing runtime email and audience
identity; at most 14 product GETs; 90s total including metadata; 10s maximum per
product GET; 2MiB per successful response; no redirects, retries, cookies, SQL,
write probes, provider calls or data bodies in receipts. It checks health and
exact projected OpenAPI SHA; V2 name-sorted first/middle/last/empty sample pages;
truthful totals/tiles, Regular provenance and nullable NAV/own date; Children's
second same-revision total; contradictory broad/exact filter; Direct and size
rejection; v1 family/roster and existing paired NSE read; anonymous denial.
409 or any discrepancy stops without retry. This is sampled name paging, not
full traversal, live proof of every identity, metric-snapshot stability or NAV
quality. Native PR202 tests supply the same-variant and denial semantics.

## Risk/effect matrix and review gates

- Source scripts and tests: offline preparation only; no live call was made.
- MAIN admission/image: pending until actual terminal consumer and private
  digest/config observations exist. Synthetic test bindings are not real pins.
- Proposed future stage: core revision only; no traffic or tag mutation.
- HTTP acceptance: blocked until separately reviewed routing decision; no false
  certification of the predecessor is possible through `assert-routed`.
- IAM, jobs, DB, schedules, provider/source, NAV pipeline, cancelled HDFC, FL-04,
  enrichment and Insights consumer release: unchanged/excluded.
- Unknown mutation outcome in any future external operator: inspect the exact
  operation and revision before further action; never resubmit from this plan.
- Code review/CI, MAIN certification, immutable artifact, stage readiness, HTTP
  acceptance and consumer adoption remain separate evidence gates.


## Superseded review evidence

Independent review marked head `d6b3a3a8d8833e63c7fd7e97a671fc4441620da2`
CHANGES REQUIRED: after-stage checks accepted a substituted manifest while
retaining the original image-binding hash. The failure was reproduced offline.
The correction requires original resolver evidence for both assertion paths and
adds deliberate manifest/platform/config/label substitutions, changed observation
and binding hash, unstable/source-invalid evidence, CLI and valid platform-readback
regressions. The old head's green CI does not approve that defect or qualify this
corrected head; fresh exact-head Verify and independent review are required.


## Exact predecessor index and resolved revision — no normalization

The current Cloud Run v2 Service `template.containers[0].image` is the index
`77c04232…`; the Ready Revision's `containers[0].image` and
`containerStatuses[0].imageDigest` are its Linux/amd64 child `0ea5153a…`.
Raw immutable registry evidence proves that exact relationship. The config digest
is `b3b89044cedff1b6bba4ff99a75d2eb22e5abf909f4b5adab756f205dc7d6a0d`,
with the predecessor OCI revision label. Preserve the Service template exactly
as requested configuration; verify the Revision separately as running identity.
Do not replace either field with the other to pass a comparison.

The private `predecessor-image.json` input contains `index_json`, `platform_json`
and `config_json`: UTF-8 strings retaining the original bytes of the authenticated
registry responses. No reserialization/canonicalization is allowed for OCI digest
checks. Each document is bounded to 1MiB and checked against its separate fixed
source pin. The index must have exactly one Linux/amd64 descriptor, referencing
the exact platform digest, media type and byte length; that platform must
reference the exact config digest/media type/length. OS/architecture and source
label are checked. The predecessor must be Ready; its reported resolved digest,
container name and runtime match. All non-image container fields and all captured
template configuration are compared independently, without image normalization.
The original evidence and immutable predecessor metadata remain equal through
before/after checks. Missing evidence or any substitution stops.

The capture helper accepts this separately retained registry evidence and reads
the exact predecessor revision as its seventh fixed GET. It does not publish an
image or authenticate caller-authored documents; independent provenance review
remains mandatory. The admitted candidate-image evidence remains a separate input.

Head `44d17f20f0e0da3bb786662ac29b36da4faca0fd` is superseded because its
Service-template predecessor check used the resolved child in the wrong field.
Verify48608251131 was asked to cancel once using the existing GitHub control;
retain its actual final status separately. The repository has no narrower hosted
gate for these scripts/tests: reduced CI applies only to prose/fixed web files.
Focused offline regressions precede ordinary full Verify; CI/admission policy and
workflow bytes are unchanged. No native database semantics are changed here.
