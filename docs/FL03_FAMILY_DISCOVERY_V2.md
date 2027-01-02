# FL-03: private durable-family discovery V2

Source-only delivery from main `a3eea8a9e9161a0b77ee580bc3d06c5adccb7295`.
No migration, catalogue/NAV correction, permission change, deployment, source
download, schedule change or Insights adoption is part of this PR. HDFC remains
cancelled; FL-04 and enrichment remain separate.

## Retained source and taxonomy

The original Dec-10 NAVAll and retained copy have SHA-256
`d0725f25f8653326268dcf1b559ba1c43b850505f229dfdf8c7746d635de00c4`,
1,536,030 bytes. The local capture manifest records the official
`https://portal.amfiindia.com/spages/NAVAll.txt` download at
`2026-12-10T02:00:49`; its timezone is not recorded. That manifest did not record
a content hash. The current retained-byte hash is independently measured, not
retroactively attributed to the capture. Latest observed NAV date is Dec 9.

The pinned main parser reproduced 14,502 unique AMFI-coded feed rows, zero
quarantines, 101 exact labels, 104 exact type/category pairs and 4,355 in-scope,
non-defunct feed rows. Every per-pair count matches the reviewed proposal. These
are feed variant counts, never live family totals.

The original proposed.1 mapping artifact remains historical at SHA-256
`1fd8ae0653f7711652f0f777785f5547f7275359606aa4767fa26cfb62dfd0e5`.
Its stated ebd1bb87…/1,536,018-byte input does not identify this original.
Metadata-only proposed.2 rebinds the unchanged 104 entries to the retained bytes;
its SHA-256 is `9e50a84c791ac18260ad8278e0b8158cf988f9ef02e8ee10b0d5625e86449f76`.
The compiled source contract retains this lineage rather than silently replacing
the old source claim.

`config/fund-family-taxonomy-v2.json` contains the exact reviewed lookup, version
`fund-lounge-amfi-2026-12-10-v1`. Its complete bytes are bound by the source
module. Published type headings are explicitly compiled through the existing
three stored-type correspondences: Open Ended Schemes→OPEN_ENDED, Close Ended
Schemes→CLOSE_ENDED, Interval Fund Schemes→INTERVAL. No substring/default type
fallback is used at request time. `source_scheme_type` is the published heading
in that pinned taxonomy entry, not a new per-fund raw-source observation.

The 102 mapped pairs use stable codes and separate labels: equity/Equity,
debt/Debt, hybrid/Hybrid, index/Index, etf/ETF, fund_of_funds/Fund of Funds,
solution_oriented/Solution Oriented and life_cycle/Life Cycle. No OTHER category
has been invented. The two exact bare Growth pairs, blank categories and unseen
future pairs remain `mapping_status=unmapped`, with null broad family/label.
Names, holdings, source flags and the mover keyword helper never assign taxonomy.

Only `Children’s Fund - Childrens' Fund` and
`Solution Oriented Scheme - Children’s Fund` carry `childrens_funds` collection
membership. Retirement and Life Cycle remain separate. Index and ETF have
different exact table entries, not a scheme-name heuristic.

## Private read contract

`GET /api/internal/v2/fund-families` is added to the existing private serving
composition. It inherits the current Cloud Run internal-ingress/OIDC invoker
boundary, reader configuration, database pool, repeatable-read/read-only request
transaction and bounded error handling. It must not be deployed publicly.
Local ASGI tests do not certify infrastructure authentication. No browser should
call MFData directly; Insights retains its own authenticated backend boundary.

The request is closed: `plan=regular` only; q, exact AMC, exact category, option,
live, broad_family, optional Children's collection, sort, page, per_page≤50 and
optional expected_revision. Unsupported/duplicate parameters fail before reads;
tag selectors are not enabled. Sorts are name, nav, aum, expense and return_5y.
Existing `/api/fund-families` and `/api/internal/v1/fund-roster` remain unchanged.

One server-side base selects `f.in_scope` and the established Regular predicate:
REGULAR plus narrowly inferred non-ETF UNLABELLED/NAME. Direct, Retail,
Institutional and genuinely unknown plans are excluded. Explicit REGULAR ETFs
remain eligible. Raw plan_type/plan_source are preserved, including COLUMN_BLANK
when that is the stored provenance; do not relabel it explicit column evidence.

Durable `mf_identity.variant_families.family_id` joins the canonical
`mf.fund_family.tlws_mf_id`. There is no group-key/name-derived identity fallback.
Missing links, missing canonical targets, a durable family spanning eligible
AMCs or more than one exact `(scheme_type, scheme_category)` pair, or an
over-bound census return 503; no partial totals are served. Pair uniqueness is
checked across the eligible base before request filters; category, broad-family,
option, search or page selectors cannot conceal a conflicting sibling. An
unmapped or blank pair remains a distinct pair, not a fallback category.

q/AMC/category/option/live/collection select the same variants before choosing
one representative. The broad selector then applies before family grouping.
A Growth or exact-code request cannot borrow a different sibling's eligibility.
Representative preference is Growth, then explicit REGULAR, then AMFI code.
`variant_count` counts only matching eligible variants. `total` counts distinct
matching durable families after every filter. A contradictory broad/exact pair
yields total 0 and no rows while preserving the primary counts described below.

### C04 category facets

`broad_family_counts` counts distinct `tlws_mf_id` values after
q/AMC/option/live/collection and before both the broad-family and exact-category
filters. These filters match the same eligible Regular variant. Facet counts
and page results come from the same read-only request transaction. Facets are
independent of page, page size and sort. `total` honors both selectors.

`category_facets.pairs` contains the 104 exact stored-type/category pairs from
`fund-lounge-amfi-2026-12-10-v1` in taxonomy order, even when their counts are
zero. This includes the two pinned unmapped Growth pairs. Any additional pair
observed in the filtered population appears as `observed_unmapped` with its
literal stored category (including an empty string), null broad family and null
published type heading. Unknown pairs only contribute to the `unmapped` count.

`category_facets.groups` contains zero-inclusive pinned subcategories keyed by
`(broad_family, scheme_category)`, plus groups for any observed unpinned pairs.
Labels are exact source literals. The three exact Debt/Income pairs form one
`debt` / `Income` group.
`broad_family=debt&category=Income` returns that union, and category-only requests
still match the exact category across types. Unmapped labels are grouped under
the `unmapped` status bucket, which is not a broad-family selector. For every
bucket the sum of group counts equals its `broad_family_counts` value. The base
identity guard requires each eligible family to belong to one exact pair, so
Regular siblings only contribute once. The existing mapping hash and catalogue
revision cover the inputs to these facets. A mismatching expected revision
still returns 409.

Every sort ends with C-collation scheme name, exact AMFI code and durable ID.
Metric sorts use the existing NAV/current-facts reads for the selected
representatives; there is no new financial calculation. Name sort avoids the
metric-sort joins. Null metrics sort last. No timeout or resource limit was increased.

Responses include exact category/stored type, taxonomy heading, stable ID/slug,
representative AMFI code/AMC/name, plan/option provenance, filtered variant count,
mapping status/version/hash, collections, sort value, tile counts/labels and a
catalogue revision plus observed dataset version. Each item also carries nullable
`latest_nav` and its own nullable `latest_nav_date`, read together from the latest
NAV row of that exact selected representative AMFI code. The page-bounded lookup
never borrows from another option, plan or sibling. An identity without NAV stays
in the result with both fields null. The NAV date dates only that NAV, never AUM,
expense or return. These two fields do not assert quality, freshness, source
cross-verification or transaction eligibility; those verdicts are not available
from this read. Initial cards must not use AUM/expense/return without their own
separate dated/quality contract. `unmapped` in the tile counts
is an explicit status bucket, not a guessed broad-family classification.

The revision fingerprints eligible catalogue/membership fields and the mapping
hash in the same request snapshot. A supplied mismatching revision returns 409.
It is a change detector, not a held cross-page snapshot. NAV/facts refreshes can
change metric ordering without changing catalogue revision; even equal revisions
do not promise invariant paging across such refreshes. Clients should restart
when the catalogue revision changes. Stable-fixture pagination is deterministic.

OpenAPI: `contracts/mfdataindia-family-discovery-v2.json`; regenerate/check with
`scripts/export_family_discovery_openapi.py [--check]`. The supplemental contract
is checked by the regression suite without changing the historical CI workflow.

## Readiness evidence and acceptance limits

On Dec 10, the existing reader connection observed DEV catalogue v129, 14,492
retained variants, 1,940 canonical families and 8,781 durable variant links.
The live eligible population was 4,349 variants /1,852 families. All eligible
links resolved, all exact pairs mapped, and missing/dangling links, cross-AMC
families, legacy-link disagreements and plan-predicate disagreements were zero.
Provenance: 4,341 REGULAR/COLUMN and 8 REGULAR/COLUMN_BLANK; the legacy NAME case
requires synthetic native coverage because it was not present in this live set.

Distinct-family tiles were Equity 586, Debt 403, Hybrid 193, Index 388, ETF 34,
Fund of Funds 206, Solution Oriented 41 and Life Cycle1. Counts are dated evidence,
not runtime constants. Feed and serving populations differ: 16 eligible feed
codes were absent from DEV and 10 eligible DEV codes were absent from this feed.
The net difference 6 is not a missing-code count. No pipeline correction was made.

A bounded SELECT-only query observation using the existing serving-reader
configuration verified first/middle/last/empty pages, Growth, Children's and
contradictory filters. The name-query phases took 0.343–0.931s; catalogue v129 was
unchanged before/after. This was a fresh reader connection, not an existing
pooled serving session, deployed V2 API acceptance or production SLA.

The source readiness snapshot/query artifacts and row-level differences remain
private. Deterministic analysis regenerated byte-identically. Native regressions
must additionally prove all plan cases, distinct routes/families, every sort,
combined same-variant filters, identity/revision drift, read-only API responses,
denied writes/DDL and unchanged stored business rows. Full hosted Verify,
contracts/audit/credentials/both-image checks and independent exact-head review
remain source gates. Producer rollout and real Insights adoption are separate.


## Consumer sequence and metric-version audit (C01–C03)

Initial category browsing uses `sort=name`. To obtain the Children's tile count,
make a second request to the same V2 route with `collection=childrens_funds`,
`page=1`, `per_page=1` and `expected_revision=<first.catalogue_revision>`.
Keep all other active selectors identical to the first read, including search,
AMC, exact category, option, live and any broad-family selector. Its `total` is
the distinct-family count under those selectors; do not sum category pages or
count the one returned example. Both exact published Children's categories are
included, while Retirement/Life Cycle are not. A 409 means discard/restart the
sequence from a fresh first read. This is a revision check, not a held snapshot.

`catalogue_dataset_version` reads the existing shared
`mf.dataset_summary.dataset_version`; despite the field name it is not an
immutable catalogue-only version or metric snapshot. Source audit:
`jobs/nav_continuity.py:publish_prices()` calls `refresh_dataset_summary()` after
changed verified prices, and `sql/015_dataset_summary.sql` increments the counter
on each refresh. Thus that supported NAV refresh advances the counter while the
family catalogue fingerprint may stay equal. The facts fill path in
`load/amc_factsheets_to_store.py:_fill_fund()` updates facts without automatically
calling that summary refresh. There is no general metric-write version trigger.
Native tests demonstrate NAV ordering changing with a refreshed summary, and
AUM ordering changing with the same summary version and catalogue fingerprint.
No claim is made that every metric refresh advances this counter. NAV, AUM,
expense and return sorts are dynamically paged even with equal catalogue
revision (or equal shared summary version); they are not the initial card/date
contract and do not provide stable cross-request metric pages.

The P2 exact-pair guard remains on the eligible base: `live=true` excludes a
defunct conflicting sibling before the invariant; `live=false` includes it and
returns 503 if it then creates a multi-pair durable family. Neither filtering
nor choosing a first category resolves such a conflict.
