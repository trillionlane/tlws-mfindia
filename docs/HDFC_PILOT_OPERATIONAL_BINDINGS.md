# HDFC October pilot operational bindings

Additive follow-up to PR200, from merged main
`a3eea8a9e9161a0b77ee580bc3d06c5adccb7295`. This is a source review packet,
not evidence of acquisition, archive upload, installation, paid execution or
staging. FL-03 and all-AMC acquisition remain outside this change.

## Source allocation and provenance

`hdfc_review_source.policy()` explicitly allocates only the owner-supplied
historical October URL with its literal VersionId. The canonical no-query URL
and exact versioned target remain separate. Earlier no-query HTTP403/browser
attempts did not use this versioned target; their outcome must be reconciled
before another delivery. The supplied version's bytes remain unverified.

`hdfc_directory_candidate.parse_hdfc_candidate()` composes the existing bounded
`amc_register.parse_directory()` without editing that frozen parser. It retains
the original HTML hash/length, observation time, receipt hash and exact observed
href/VersionId, separately from the owner candidate. A dated or December listing
can differ from October. A matching census href does not itself allocate source
authority. The explicit owner allocation is separate; fresh-current-directory
equality is not an acquisition precondition.

The generic `public_url`/query guard, historical dispatcher deny, September
register, original collector/transport/archive helpers, receipts and schedules
are byte-identical. The new exact adapter composes those official-facts helpers:
one literal host/path/version, no redirect, 20-second acquisition deadline,
8MiB original bound, no cookies/proxy/header workaround, no retry or fallback.
It does not activate the existing scheduled ingestion task or change discovery
grammar. A 403, timeout, invalid PDF or wrong edition stops the attempt.

`python -m mfdataindia.enrichment.hdfc_review_source` provides:

- `validate`: local plan validation, no identity/network/reservation;
- `capture`: either one exact official HTTPS request or recording an already
  completed normal-browser download, as selected by the reviewed plan;
- `archive`: upload only the already validated local original through the
  existing create-only archive helper and generation-specific full readback.

Normal-browser mode never opens another tab or downloads again. Its origin is
explicitly operator-reported; local recording time is not claimed as browser
retrieval time or HTTP-response observation. No active/uncertain browser delivery
may be relabelled reconciled just to run another attempt.

Before local retention or remote upload, the bounded decoder must validate PDF
bytes, size, actual page count and a printed 31 October 2026 date on the explicit
edition page. The owner's 136-page target is not assumed. Archive validates these
again, verifies the existing attached identity, uses one `ifGenerationMatch=0`
POST and reads the returned exact generation completely. A known existing
object may be verified through the helper's 412 branch; there is no overwrite.

Source plans bind the policy hash, exact URL, private history root, delivery
method, explicit edition page, UTC window and prior-effect reconciliation
evidence hash. CLI approval hashes bind exact bytes; they do not manufacture
human authority or prove the referenced prior-effect inspection occurred.
One fsynced create-only source intent precedes HTTPS submission. Separate
archive intent precedes upload. Existing/partial intents block re-entry.
Missing history is not proof of no earlier effect; do not choose a replacement
root or operation to replay an uncertain action. Reconcile read-only instead.

Source local writes are disclosed separately from the seven model-ledger
creates: one source intent, original plus receipt, source completion, then one
archive intent and archive completion. There is at most one original upload
POST. Failed or partial local artifacts are preserved. No new database write
or business publication is part of capture/archive.

## Dedicated Pro worker

`python -m mfdataindia.enrichment.hdfc_review_dev` has `preflight` and `execute`.
Preflight reads only the two local pinned prepared inputs and never authenticates,
connects to a database, reserves an identity or calls a provider.

Execute requires an exact reviewed runtime digest, new unspent
`op-hdfc-pro-review-YYYYMMDDx`, fixed job `tlws-mf-hdfc-pro-review-dev`, the existing
dedicated attached identity, immutable APP image, source commit, absolute start
window and two exact-generation/hash/length input references. The existing hard
1500-second timer is armed before metadata authentication. Wrong/short-lived
attached credentials, secret-bearing environment, unexpected task/retry,
dependency, platform or source/image bindings stop before reservation.

The worker reads its actual Cloud Run v2 job configuration before inputs/model
submission. It checks the fixed identity, image, command, exact runtime/approval
arguments, environment, task count, parallelism, zero retries and 1500-second
timeout. A digest binds the complete job template, including resources/network.
Only the two checked self-references (runtime environment text and approval hash)
are normalized when computing that digest; both must first equal the actual
approved runtime. Release review must verify image provenance; environment
strings alone do not prove source identity. The attached identity needs read
access to this exact job; any missing access is a rollout-review dependency,
not authority to broaden IAM.

It fully reads the original by its exact fixed-prefix object generation and
checks PDF magic, SHA-256 and length before reservation. It then uses the existing
shared runner, literal Pro profile and at-most-once ledger: one CountTokens,
at most one generation, one concurrent call, zero retries, at most seven ledger
creates including stop. No comparison write or eighth object is added. Raw
response and completed receipt are sufficient for offline report reconstruction.

The existing consumed C job and six-task generator remain untouched. This source
does not create/update either job, publish an image, obtain paid entitlement or
assign a live operation/window. Fresh model availability/pricing, actual image
digests/configuration and all source/archive pins still need exact review.

## Private staging and report

`python -m mfdataindia.enrichment.hdfc_review_operator` accepts a reviewed bundle
manifest naming exact private object generations, lengths and SHA-256 values for
the plan, prepared case, count response, generation response and completed receipt.
The operator first obtains these by generation-specific read-only inspection;
this local adapter does not pretend it fetched or authenticated their provenance.

It validates every member, current code/plan binding, response model/version,
token limits, finished candidate, completed strongest effect and candidate schema
before any database connection or local staging intent. No model transport exists
in this adapter. `validate` is entirely local. `stage` requires the existing
direct `mfdata_verified_generator` connection through `MFDATA_HDFC_STAGE_DSN`;
the model worker explicitly denies such environment configuration.

One fsynced local staging intent precedes connection. The existing library owns
one transaction with 5s statement / 15s transaction / 5s lock limits, full source/batch
readback and one COMMIT. No owner switch, privilege expansion, new SQL, reconnect
and write, automatic reversal or replay is added. PostgreSQL18 migration 055 and
its supported owner path remain a separate installation gate.

After known commit, private receipt/batch/report files are exclusive creates.
Disk, reporting and cleanup failures retain the strongest known commit or
UNKNOWN effect. Report mode never connects or submits SQL. If required local
evidence is incomplete, inspect the original database batch read-only and recover
the evidence before report-only continuation. Never regenerate the model or
repeat a possibly committed staging transaction merely to repair a report.

| Failure boundary | Retained outcome | Next action |
| --- | --- | --- |
| Proven local validation | no submission this invocation | correct candidate |
| Existing/corrupt operation intent | unknown prior effect | inspect original history |
| Model submission lacks response | submission possible | inspect only, no retry |
| Known response, ledger write fails | response received | inspect retained response/history |
| Before COMMIT, rollback acknowledged | rollback confirmed | stop; no model replay |
| COMMIT/rollback unconfirmed | UNKNOWN | read-only reconciliation |
| Commit acknowledged, receipt/report/cleanup fails | committed draft verified | recover evidence/report only |

Newly prepared plans explicitly hash these current operational/provenance modules.
Historical plans/receipts are not rewritten or made executable under new source.
All existing page/window/token/request/response/cost/storage/transaction limits
are retained. The milestone ends at the first private owner report, with every
unselected page still pending and no canonical facts/tags accepted or published.

## Validation and release gates

Provider-free tests exercise actual CLI/main boundaries with synthetic PDFs,
HTTP responses and real temporary create-only histories. Cases include exact
version-only admission, different dated AMFI hrefs, no-query rejection,
wrong/oversized edition,403/timeout/no replay, browser recording without another
GET, archive ambiguity/generation readback, runtime/job/image/identity drift,
hard-timer ordering, partial persistence, retained response reconstruction,
commit/rollback/report faults and secret-marker redaction.

The native test uses the supported hosted disposable PostgreSQL18 fixture and
the actual operator main/direct generator path, including attribution, sealed
readback, report, denied private-reader access and zero duplicate re-entry.
Existing native migration, maximum batch/late rollback and legacy guard tests
remain required. Local skips without `MF_TEST_DSN` are not native evidence.

Run the existing full hosted Verify on the PR head/base, including PostgreSQL,
contracts, audit, credentials, historical preservation and both images. Do not
edit the historical workflow or refresh preservation hashes to pass. After
independent source review: normal merge/main certification and exact image
publication, owner/migration/access checks, prior-effect reconciliation, source
delivery/archive validation, first-batch review and bound runtime admission all
remain operational gates. No live gate was executed by this PR.

## Prepared AMFI-directory observation (not executed)

Use the established official directory at
`https://www.amfiindia.com/online-center/download-factsheets`, one bounded original
HTML observation (at most 4MiB), zero retries, private original/receipt retention,
then the existing bounded parser plus the composing provenance view. No HDFC
follow-up request or database work is part of that observation. Prior browser
and bounded read-only curl attempts timed out; no fresh original was obtained.
This is an unresolved access/timeout observation, not proof of an issuer block,
and not a reason to require December's href to equal the historical October URL.
