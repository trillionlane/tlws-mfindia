# HDFC first-batch private review pilot

Source implementation from main `a1d31f3a70a4a0d8d43b921451010a7f92fd6da3`.
This is the provider-free implementation of the owner-approved 9 December plan.
No source acquisition, migration installation, model call, live staging,
business reconciliation, consumer dataset, or publication is performed by this PR.

## Source gate and preparation

The checked stores establish the September original only. The October original's
hash, bytes, archive generation, physical page count, selected pages and fund codes
remain unbound. The owner's 136-page target is not a verified source page count.
The private preparation package remains outside Git. A missing original stops
before PDF decoding, local prepared outputs, identity reservation or dispatch.
Do not substitute September, a scheme-summary PDF, or chat extraction text.

`scripts/prepare_hdfc_review_pilot.py prepare` accepts five local inputs: a strict
manifest, original PDF, dated HDFC catalogue export, independent reference, and
proposed runtime binding. It validates their hashes, edition, decoded page count,
exact selection/windows and independently evidenced Regular identities. It emits
a private prepared case, a review plan and a zero-call receipt. Unknown/duplicate
JSON members fail. The CLI has no execute, acquisition, database or reconcile mode.
Its actual `main()` snapshots `dict(os.environ)`; environment credentials are not
read or copied into outputs.

Example input paths below are synthetic and are not executable authority:

```text
prepare_hdfc_review_pilot.py prepare
  --manifest /private/review/SYNTHETIC-manifest.json
  --pdf /private/review/SYNTHETIC-original.pdf
  --catalogue /private/review/SYNTHETIC-catalogue.json
  --reference /private/review/SYNTHETIC-independent-reference.json
  --runtime /private/review/SYNTHETIC-runtime.json
  --operation-id op-hdfc-pro-review-20990101a
  --output-dir /private/review/SYNTHETIC-prepared
```

Offline decoding and derived-page preparation reuse the bounded original-page
workers. The model sees selected source pages/context only; independent references
and catalogue records are withheld from its prompt. Identity codes come from the
independent manifest and exact catalogue/issuer bridge, never model output.
Other scopes retain candidates/reasons without assigning a canonical code.

## Reviewed profile and bounds

`hdfc-pro-review-v1` is an explicit literal profile for
`gemini-3.1-pro-preview` on the existing fixed global project endpoint. It shares
the existing `VertexHTTP`, create-only ledger and `execute_reviewed` loop.
The default legacy Flash-Lite profile stays at 8,192 output/thinking tokens.
No spent A/B/C identity or its fixed wrapper/plan is reset. Source hashes in newly
prepared plans advance; historical plans are immutable and may fail current-source
regeneration. A matching plan hash is integrity, not paid authority.

| Bound | First batch |
| --- | --- |
| Physical pages / disjoint decoder windows | at most 4 / 3 |
| CountTokens / generation | 1 / 1, concurrency 1, retries 0 |
| Output including thinking / count estimate | 16,384 / 32,768 |
| Request / provider response | 24 MiB / 256 KiB |
| Count / generation request timeout | 30 s / 90 s |
| Process / job | 1,500 s / 1,500 s |
| Create-only ledger objects including stop | at most 7 |
| Private batch / observations / tags | 1 MiB / 256 / 128 |
| Staging statement / transaction / lock | 5 s / 15 s / 5 s |

The USD9 model reserve uses the full 1,048,576-token context at USD7.20 per million
input tokens plus 16,384 output/thinking tokens at USD32.40 per million:
USD8.0805888. CountTokens is an estimate, not a billing cap. Before any future
dispatch, reverify current price, project model entitlement/version, immutable
source/image/runtime, fresh operation/history and window. No fallback is allowed.
Cloud/storage/tax/FX costs are separate. Documentation checked during implementation:
[model](https://docs.cloud.google.com/gemini/platform/models/gemini/3-1-pro),
[pricing](https://cloud.google.com/model-garden/pricing). A documented model does
not prove access by the runtime identity.

The shared runtime remains a library seam. This PR does not introduce a live
HDFC job/execute CLI. The concrete reviewed live worker binding must also reuse
the existing hard process timer, attached-identity admission and archive readback
before paid activation; offline source/profile validation cannot certify those.
Acquisition's existing 8 MiB limit is distinct from the 16 MiB decoder/archive
limit and is not changed here. A source access/size/grammar failure must be
reported, not bypassed.

## Private storage and Option A seal boundary

Optional forward migration `055_hdfc_private_review_pilot.sql` requires the direct
non-elevated owner of the historical HDFC tables. It locks and verifies every
historical seal before replacing precisely the two 054 helper-dependent hash
checks with a fixed-table `SECURITY DEFINER` BEFORE INSERT trigger. Other
constraints and append-only triggers remain. Files 023/054 and their checksums,
and all `mf_review` ACLs, stay unchanged. No general helper EXECUTE is granted.

Before either drop, the migration fixes its transaction-local search path and
uses the helper's actual dependency OID to inspect both tables' CHECK constraints.
It requires exactly one local, validated constraint per table with the complete
054 seal definition. Stronger/replaced expressions, extra validated or `NOT VALID`
helper checks, missing seals and two helper checks on one table all stop before
DDL. A textual mention of the helper is not a function dependency. Native drift
regressions require rollback to preserve every predecessor constraint and prevent
creation of the pilot tables/function; successful installation preserves all
non-seal CHECK objects as well as historical rows and ACLs.

Two new append-only tables reference the existing archive and store one sealed
source-native review batch. The direct existing generator gets schema USAGE,
SELECT, and exact INSERT columns excluding `recorded_by`/`recorded_at` defaults.
Consumer reader/admin roles get no private-table grants. The trigger has a fixed
table/operation context, safe search path, no dynamic SQL or callable generic
hash surface; nonowner/PUBLIC direct EXECUTE is revoked, including default ACLs.
Historical HDFC table ACLs are unchanged; this does not authorize or enable the
legacy business-reconciliation command.

`hdfc_review_store.stage` checks the direct generator and inherited elevation,
owns one explicit bounded transaction, appends/reuses immutable IDs, fully reads
both JSON documents back and issues one COMMIT. It acknowledges a known commit
before connection cleanup. A precommit error permits one ROLLBACK; an error during
COMMIT remains UNKNOWN and never triggers rollback, reconnect-and-write or replay.
The migration runner's DDL-file commit and subsequent ledger insert remain separate:
an uncertain installation requires read-only inspection, never a fabricated baseline.

## Review data, coverage and reporting

Claims preserve literal label/value/unit/date and separate normalized strings.
Fact/category/tag kinds and printed/calculated/AI-inferred/unknown origins remain
distinct. Calculations carry input claim keys and a literal formula; no formula
is evaluated. Source-span agreement is not a semantic acceptance. Missing, invalid,
conflicting, visual-only, wrong-plan and held evidence stays visible and unaccepted.
No claim can publish a canonical fact or tag.

Every verified original page appears once in the coverage ledger. Unselected
pages remain `NOT_IN_FIRST_BATCH`; selected-page response does not imply complete
facts. The manifest's section/subject roster is explicitly first-batch scope,
not an invented whole-book roster. The independent reference reports raw matches
pending review, differences, omissions, unsupported claims and wrong scope.
There is no automatic pass percentage or next-batch transition.

The owner report includes source/batch/runtime/request/model bindings, claims and
their evidence/origins, subjects, sections, all-page coverage, reference/quality
counts, usage/timings and the billing caveat. The report CLI requires a known
committed staging receipt and matching batch hash. A reporting failure cannot
change the prior model or commit effect and is not permission to generate again.
The milestone stops after a verified private draft and delivered owner report.

## Verification record

Provider-free tests exercise real local PDF decoding/bundling, actual CLI `main`
with `os.environ`, pin/edition/identity/window rejection, duplicate input rejection,
omission/origin/coverage reporting, one count/one generation, spent re-entry,
submission/ledger ambiguity and commit/rollback/cleanup failure semantics.

Hosted-only PostgreSQL18 tests use the existing RO-01 disposable fixture, direct
non-elevated owner and generator connections, historical row/ACL preservation,
migration-ledger re-entry, append/seal/replay/readback, native late mismatch rollback,
maximum bounded batch timing, broad-reader coexistence, and private/mutation/DDL/
elevation/attribution denials. No local PostgreSQL substitute is used.

Local Docker is unavailable. Native results and full hosted checks are pending
until the exact PR head runs; no live least-privilege or October extraction proof
is claimed from local tests. Existing full CI retains legacy startup, generator
publication/replay, contracts, credential scanning, dependency audit and both images.

### Retained failed-head evidence and correction

Verify `48237071984` at `61db262c81e8ddb46995ed141930b0394dda7ec3` failed:
66 failures, 7,664 passes, 51 skips, 33 deselections and two fixture errors in the
remainder phase; release admission correctly failed. The fixture called
`profiles.reconcile` on an idle connection: `autocommit=False` and a connection
context alone do not start a transaction. The correction explicitly enters
`owner.transaction()`; the production INTRANS/owner guard is unchanged.

All 66 preservation failures came from adding the HDFC smoke command to the
byte-bound historical workflow. The correction restores `verify.yml` exactly to
the pinned main bytes, with no preservation-fixture/baseline edits or CI policy
change. The standalone HDFC smoke remains available for exact-image rollout
preflight and local checks. The prior-head image job `148095926389` succeeded,
including two HDFC packaged smoke passes; those are prior-head evidence only.
The new head still requires ordinary full hosted verification and independent
review. No live pilot action or extra retry is authorized by this correction.
Locally, the 66 preservation failures were reproduced before correction. With the
workflow restored, those cases plus the focused HDFC/legacy selection passed:
265 passed and ten PostgreSQL cases skipped without a test DSN. This local result
does not establish the corrected fixture's native database behavior.
