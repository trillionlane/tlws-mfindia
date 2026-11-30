# Paired NSE reads v2

The separate API preserves every confirmed source occurrence and candidate witness
from a single published source/match pair. It complements the existing fund API;
it does not replace the Scheme Master, rematch a fund, or establish transaction
eligibility. Source flags, suffixes, dates and slots retain their source meaning.

The default `mfdataindia.nse.read_app.create_app` composes the existing values/core
application with no new routes or NSE checks. Explicit trusted Python selection
of `create_enabled_app` enables:

- `GET /api/nse/v2/funds/{code}`: the requested AMFI code only.
- `GET /api/nse/v2/families/{tlws_mf_id}`: variants in the run-pinned family,
  grouped by opaque variant key. A family is not a variant or route count.

Both use `view=confirmed|candidates`, `limit=1..100` (default 50) and `cursor`.
Unknown or duplicate query members are rejected. There are no mutation routes.
The dedicated reader's direct identity, existing RO01 broad policy, canonical
read capabilities, and exact four-view installed boundary are checked at startup
and afresh for every request. A failed verifier is never bypassed or repaired.
The runtime principal must be `mfdata_verified_reader`, not the owner/writer.

Authentication remains the existing private ingress and Cloud Run OIDC/invoker
boundary. This module does not turn an HTTP header into identity. Deployment must
retain that boundary; local ASGI tests do not demonstrate workload authorization.
No new deployment entrypoint, principal, grant, schedule or public ingress is
activated by these source files.

## Response and pagination

`version=nse-sch44-paired-v2` binds source snapshot/hash/generation and match
run/hash/generation, input and policy hashes, filename generation date (basis
`FILENAME`) and retrieval time separately. Effective business date and full
member scope are not inferred from the filename. Missing dates stay null.
`expires_at` is null: age alone does not invalidate a still-current pair.

The `population` counts describe the full paired run, explicitly separating
source occurrences, confirmed/held/unmatched assessments, witnesses and canonical
variants. Installed but unpublished state is `NOT_PUBLISHED` with null population,
not fabricated zero coverage. A requested fund outside the pin is
`VARIANT_NOT_IN_MATCH_UNIVERSE`, not an asserted unmatched source row.

`pinned_variants` returns every exact lookup-scoped variant result. `routes`
contains confirmed occurrences only. Each occurrence retains `(snapshot_id,
row_ordinal)`, source line, all 44 exact strings in `field_headers` order, blanks,
leading zeros, field holds and all witnesses. Duplicate literal rows stay distinct.
`variant_groups` groups page ordinals without collapsing any route. `view=candidates`
returns contextual held/unmatched occurrences separately as `candidate_assessments`,
with all competing witnesses. Unattributable no-witness rows stay in global counts;
they are not assigned to a fund by its name or NSE code.

The literal NSE reinvestment flag and verified AMFI slot are independent fields.
Issuer evidence references and review prose are represented by hashes, not private
paths or notes. Only allowlisted matcher/hold reasons reach the response.
`transaction_eligibility=NOT_ESTABLISHED` and `runtime_activation=NOT_EVALUATED`
apply throughout, including when literal purchase/SIP flags are present.

Current canonical alignment is a separate set-based query under the same reader,
within the same REPEATABLE READ / READ ONLY request. It compares pinned code, AMC,
family, option, periodicity, both literal ISIN slots and current in-scope state.
Only `MATCH` permits `CURRENT_CANONICAL` attachment. Mismatch, missing and ambiguous
current identities preserve the run-confirmed route as `PINNED_ONLY`. A failed or
unauthorized canonical query yields `ALIGNMENT_UNAVAILABLE`/503, never `MISSING`.
No owner-owned projection joins canonical tables, and no alternate DSN is used.

A cursor binds scope, identifier, stream and complete paired identity. A later
head or policy change returns 409 and requires restarting pagination. Occurrence
ordinals are selected before witness expansion, so a page cannot cut a witness
set. The response bound is the existing 2 MiB dataset bound: shorter complete
pages continue with a cursor; a single oversized occurrence fails with a bounded
reason. No route or field is silently truncated. Security verdicts are not cached.

Every request uses the existing 10-second statement and 5-second lock limits.
Queries are set-based, including canonical alignment, not one scan per occurrence.
The four exact NSE view definitions, full installed-reference pin, owner/writer
composition and fixture are maintained in the separate access lane. This reader
never installs, grants, enrolls, changes roles or retries a mutation.

## Contract and evidence

`PYTHONPATH=src python scripts/export_nse_paired_openapi.py --check` executes the
real enabled factory and checks `contracts/mfdataindia-nse-paired-v2.json` without
opening a database or reading credentials. Core/v1 contracts remain unchanged.

Provider-free tests check actual HTTP/model/exporter boundaries and safe failure
semantics. Native proof must additionally use the supported disposable PG18 fixture
with real owner, writer and reader sessions, a repository-pinned installed profile,
actual paired publication/replay and full readback. It must retain write/DDL denials
and the independent SIP boundary. Neither provider-free tests nor source-declared
private ingress configuration is live consumer acceptance.
