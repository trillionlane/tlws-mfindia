# NAV and fund-family continuity

The November 2026 Zerodha CASE rename exposed a mismatch between scheme identity
and name-derived family keys. AMFI kept the 25 scheme codes and ISINs. The old
loader moved the variants to new keys and the builder left 25 old family rows
with no variants, causing the full NAV and catalogue transaction to roll back.

## Recovery

Run `scripts/recover_nav_gap.py --from-date YYYY-MM-DD --to-date YYYY-MM-DD`
with the existing verified reader connection to calculate the missing in-scope
keys, exact AMFI source hashes and current dataset version. It reads each of the
three scheme-type reports once. Windows are limited to 14 days.

The DEV write uses the existing ingestion connection. Reuse the exact dates,
three ordered hashes, row count and version from the reviewed result with
`--apply`, `--expected-version`, `--expected-rows` and `--source-sha256`. Any changed input, competing
operation, conflicting source observation or non-insert outcome fails closed.
All missing NAVs and their existing calculation/summary updates commit in one
transaction. Use the existing DEV ingestion identity on a runner in the same
region as Cloud SQL. The calculation phase reads each affected series and does
several database operations per scheme, so a workstation proxy can exceed the
transaction deadline even with zero lock waits. The November 11 attempt stopped
at the 840-second bound. A fresh reader confirmed that the prices, receipts and
summary all rolled back. A successful replay plan shows zero missing keys. Check the
committed daily counts and authenticated stats and NAV routes after application.

## Stable identity and automatic rename

Install the optional schema using `scripts/refresh_daily_v2.py --install` with
the existing MFData owner connection and the certified source. From Cloud Run,
that connection is the migrate job's, `tlws-mf-data-migrate-dev`; the command
is under Governed catalogue dispositions. The additive
migration seeds each scheme-to-family binding from the current consistent
catalogue. The existing family UUID, canonical slug, tag associations, NAV
history and public table shapes remain intact.

The existing NAV job can then run `/app/scripts/refresh_daily_v2.py` from the
certified image using its current ingestion identity and FULL mode. Preserve
the scheduler, task count, retries, timeout, DSN and Cloud SQL binding. The
existing legacy deployment workflows select the v1 command. A continuity
release must retain the v2 command when replacing the job image. Verify it on
the resulting job definition. The post-success tagging wrapper can select
v2 once it is released. V2 emits the same single daily success receipt on stdout
after a committed catalogue and reports the separate price commit on stderr.

The resolver accepts a one-to-one move only when the whole family membership,
issuer, plan, option and nonempty exact ISIN slots match. It rekeys the existing
family and variants in the same catalogue transaction, keeps the stable UUID
and URL slug, and records the former name, key, slug and source receipt in
`mf_identity.family_renames`. A duplicate code, conflicting identity or
potential split or merger holds the catalogue transaction. The approved
Zerodha CASE issuer spelling resolves to the existing Zerodha AMC identity
based on issuer Addendum 21/2026–27. Other issuer changes require verified
continuity evidence before adding an alias.

The November 12 AMFI feed also fills previously empty IDCW reinvestment
slots for Sundaram Income Plus Arbitrage Active FoF codes 154124 and 154125.
[NSE circular 72131](https://nsearchives.nseindia.com/content/circulars/NMF72131.pdf)
confirms both pairs. Only those exact additions are allowed, with the existing
code, family key, issuer, plan, option and payout ISIN preserved. A conflicting
value, removed ISIN or unverified addition still holds the catalogue.

## Label completions

Not every identifier difference is a change. When AMFI later gives a scheme a
plan or an option it had published without, and the code, the issuer and both
ISIN slots are exactly what was committed, the identity continues and the code
releases on the next refresh with no disposition. The option must have been
unknown and must arrive as `GROWTH`, `IDCW`, `DIVIDEND` or `BONUS`. The plan
may have been unknown and arrive as `REGULAR` or `DIRECT`; or it was already
explicit, and then it must stay what it was, so only the option arrives. A
different issuer, a filled or moved ISIN slot, an option that was already
known, or a plan that changes or is lost is still a change and holds as
before. A release by this rule is not listed in `dispositions_applied`, because
it needed none. On 1 Jan 2027 the rule released 63 of the 69 holds the feed
raised: 30 to `REGULAR`, which entered the served universe, and 33 to `DIRECT`,
which stayed out.

One hold that day shows every ground at once. 153811, the Zerodha CASE Nifty
8-13 Yr G-Sec ETF, lost its `DIRECT` label in the feed, so its identity
changed and, unlabelled, it has no variant key (`MEMBERSHIP_UNRESOLVED`). The
approved Zerodha issuer spelling is bound to the committed issuer only while
plan, option and ISINs still match, so with the label gone the feed's newer
issuer name stands as a further difference. No release path applies while the
label is missing: a completion needs the plan to stay what it was, and no
disposition covers a plan or an issuer change, so under partial publication it
freezes per-code while the rest publishes. If AMFI restores the plan label, the
issuer binds again as for the other Zerodha codes and the identity continues;
until then it is the one hold with no release path.

## Governed catalogue dispositions

An identifier change that neither the hardcoded exceptions nor the label
completions above cover is released by data, not by another code change. With
the MFData owner connection, read the current holds against the live feed,
review them, then record the approved transitions:

    python scripts/refresh_daily_v2.py --list-holds
    python scripts/refresh_daily_v2.py --record-dispositions dispositions.json
    python scripts/refresh_daily_v2.py --record-dispositions-json "$(cat dispositions.json)"

`--record-dispositions` is for a host that has the DSN and a filesystem. From
Cloud Run, `--install` and `--record-dispositions-json` must run from the
migrate job `tlws-mf-data-migrate-dev`: it alone carries the owner DSN, and the
refresh job's ingest DSN is refused by the owner check. A job's arguments can
be overridden per execution but its filesystem cannot be populated, so from the
job record with `--record-dispositions-json`:

    gcloud run jobs execute tlws-mf-data-migrate-dev --region asia-south1 --project trillionlane-dev \
      --args='^|^/app/scripts/refresh_daily_v2.py|--record-dispositions-json|<json>' --wait

The script path comes first and replaces the job's standing argument,
`/app/scripts/migrate.py`, because an override replaces the whole argument list
and the job runs `python` with the script as its first argument. `^|^`
declares `|` as the list delimiter in place of the comma, so the JSON's own
commas pass through; the JSON must therefore contain no `|`, which a disposition
row never does. `--install` and `--list-holds` run from the job the same way,
and as their arguments contain no commas the plain form is enough:
`--args=/app/scripts/refresh_daily_v2.py,--install` and
`--args=/app/scripts/refresh_daily_v2.py,--list-holds`. `--list-holds` needs no
owner connection.

`--list-holds` is read-only and always exits 0. Each `IDENTIFIERS_CHANGED` code
shows its committed and incoming option and ISINs, `option_changed`,
`releasable` (issuer and plan unchanged, without which no disposition can
release it), the change `pattern` (`PAYOUT_SLOT_FILLED`, `REINVEST_SLOT_FILLED`,
`ISIN_REPLACED`, `LABEL_ONLY`, `OTHER`) and `disposition_exists`. `other_holds`
lists every other hold, none of which a disposition can release.

The file is a JSON list of `amfi_scheme_code`, `old_option`, `old_isins`,
`new_option`, `new_isins` (two ISINs or `null` for an empty slot), `reason`,
`evidence` and `approved_by`. Every row must equal a current
`IDENTIFIERS_CHANGED` hold exactly, or the whole file is rejected and nothing is
written. A row is also refused when issuer or plan changed alongside the option
and ISINs, because the resolver never releases that, whatever is recorded. A
recorded transition releases only that code; any other difference still holds.
Once recorded, the code's verified NAV prices flow and the next catalogue commit
lists it as `dispositions_applied` in the fetch receipt.

`evidence` states the issuer, the document, its page and its date. The feed
shows that an identifier changed, not that the change is correct, so an
`ISIN_REPLACED` pattern is never recorded on feed evidence alone; it needs the
issuer's own document.

The optional table is created by `--install`; until a row exists the refresh is
unchanged. To roll back a release, delete its rows: the next run holds that
code again. Dropping the table is not a rollback on its own. `--install` records
`058_catalogue_dispositions.sql` in the migration ledger and will not re-apply
it while that row exists, so dropping the table also requires deleting that row
from `mf.schema_migrations` before `--install` recreates the table.

## Independent freshness

The v2 job validates the official NAVAll feed once. It first commits prices
for verified existing in-scope scheme identities, preserving the published
catalogue and FULL snapshot ledger. It then validates and commits the
catalogue and any newly verified scheme prices in a separate transaction.
Recompute calculations invalidated by a catalogue-only identity revision before
committing that catalogue.
Both use the existing NAV operation lock. A hold is durably recorded, and the
daily job still exits 1 while any hold on a served scheme stands, even when
verified prices committed.

A hold that names a scheme code (`IDENTIFIERS_CHANGED`, `MEMBERSHIP_UNRESOLVED`,
`SOURCE_CODE_CONFLICT`) freezes that code alone and every other scheme
publishes. A frozen code keeps its committed rows exactly: it is left out of
the load, only its `last_seen_in_source` advances because the feed still lists
it, and its open AMFI flags are kept. A digest of its rows taken before the
first write and compared after the family rebuild rolls the whole publication
back if anything else about it changed. Its verified prices stay withheld until
a disposition releases it. A hold that names a family cannot be split this way
and holds the whole catalogue, as does a feed with nothing but frozen codes.
The receipt's `catalogue.state` is `CATALOGUE_PUBLISHED_WITH_HOLDS` for the
first case and `CATALOGUE_HELD` for the second. The daily `status` is
`DAILY_REFRESH_CATALOGUE_HELD` for the second, and for the first whenever a
frozen code is served; the receipt's `catalogue_state`, `hold_count`,
`frozen_codes`, `consumer_impacting_holds` and `out_of_scope_holds` tell them
apart. A partial publication advances the catalogue snapshot date like any other.

A hold on a scheme that is not served does not fail the refresh. A frozen code
is consumer-impacting only when it is in scope and not defunct under its
committed identity, and the publication names those in the receipt's
`consumer_impacting_holds`; the rest are its `out_of_scope_holds`. When holds
remain and none is consumer-impacting, the daily `status` is `DAILY_REFRESH_OK`
and the job exits 0: the catalogue moved on, and nothing a consumer can see is
stale. The holds are still written to `mf_identity.catalogue_holds`, still
counted in `hold_count`, still named in `frozen_codes`, and still shown by
`--list-holds`. Any consumer-impacting hold keeps `DAILY_REFRESH_CATALOGUE_HELD`
and exit 1, as do a family-level hold and a catalogue that published nothing.
Both statuses are the two tokens the alerting matches by exact equality, so
this change is invisible to it by design. The health projection keeps such a
run a hold, as today: a recovery is reported only when every hold clears, and
its `consumer_impacting_hold_count` is what says none is served. A publication
that did not classify its holds is never a success.

Two things follow from leaving frozen codes out of the load. The snapshot's
`records_ok` is the publishable count, so the completeness guard measures the
next whole feed against that count times 0.98: after a partial publication its
floor is 2% below the publishable count instead of 2% below the whole feed.
And an AMC every one of whose schemes is frozen is left out of that day's AMC
load, which only ever inserts missing rows, so nothing about its row changes
and it is counted again as soon as one of its schemes publishes.

`mf_identity.catalogue_holds` is keyed by `(source_date, source_hash)` and a
run inserts into it without overwriting, so it keeps the **first** roster
observed for a feed on a day: first observation wins. If a disposition or the
label-completion rule later releases a code and the same feed is rerun the same
day, that table still shows the earlier roster. The roster a snapshot was
actually published with is the `catalogue_holds` list in the fetch's `notes`
(`mf.source_metadata`), beside `frozen_codes`. Read the notes to know what was
published; read the table to know what was first seen.

`scripts/refresh_daily_v2.py --status` reads NAV date and dataset version
from the existing summary and the latest committed FULL catalogue date from
its receipt ledger. `/api/stats` continues to serve the NAV date. The private
hold records identify catalogue reviews. Replay of an already published
snapshot with the same date and source hash preserves the receipt and version
when the hold roster is the same; a roster that changed since, because a
disposition or a rule released a code, publishes what it now may instead of
reporting unchanged.

Before completing the DEV cutover, verify that the 25 IDs and slugs match the
baseline, the catalogue has zero orphan or missing families, older NAV rows
remain intact and a scheduled execution advances both applicable freshness
signals. If a run fails after committing prices, inspect the summary and the
catalogue receipt before deciding on any replay.
