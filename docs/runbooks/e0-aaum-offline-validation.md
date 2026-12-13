# E0 AAUM offline validation

This standalone stdlib-only utility reads two explicitly selected local JSON
files. It has no acquisition, URL, database, provider, scheduler, service or
accepted-dataset path. It does not import the MFData application. No source
bytes or private held reports belong in Git. Synthetic tests define its closed
local-validation schema; this is not an E1 contract.

```sh
python scripts/validate_aaum_offline.py \
  --scheme-file /private/local/schemewise.json \
  --fundwise-file /private/local/fundwise.json \
  --quarter 'April - June 2026' \
  --output /private/local/new-validation.json
```

The output is create-only with mode 0600; an existing path or either input path
is refused. Input files are bounded regular files (16 MiB each), opened read-only
and checked for identity/size/modification drift. SHA-256 covers original bytes,
not reserialized JSON. The report has no clock or output-path field; identical
inputs at identical source locators produce identical bytes. Parents must exist.

Every output states issuer provenance and canonical identity UNVERIFIED,
publication_allowed=false and OFFLINE_E0_ONLY. Structural/domain failures return
exit 2 and VALIDATION_FAILED. Exact nonzero residuals return exit 3 and
PROVISIONAL_RESIDUALS_UNRESOLVED. Exit 0/PROVISIONAL_CHECKS_PASSED means only that
the listed local checks passed: original issuer provenance, rights, canonical
identity, acceptance and publication remain unverified/prohibited. There is no
publication tolerance, accepted head or auto-correction rule. File/output errors
emit a fixed local stop marker and cannot emit a success claim.

## Closed source schema

Scheme root: data and selectedPeriod. Each detail group has strMFId, Mfname,
SchemeCat_Desc, schemes and totalAUM. Rows have SchemeNAVName, AMFI_Code and
AverageAumForTheMonth. Its two components and totalAUM components are exactly:
ExcludingFundOfFundsDomesticButIncludingFundOfFundsOverseas and
FundOfFundsDomestic. A category literally equal to Total has no strMFId and must
have an empty schemes list; it is retained separately and never added to detail.
Unexpected embedded rows remain visible but fail validation. No suffix/name
heuristic connects embedded totals to an AMC identity.

Fundwise root: fyId, periodId, selectedPeriod, data, grandTotals. Rows have Sr_No,
MutualFundName, averageAUM. The components are exactly
average_aum_excluding_domestic_including_overseas and
average_aum_fund_of_funds_domestic. fyId and periodId remain opaque source fields:
no undocumented quarter semantics are inferred. Both selectedPeriod fields must
exactly equal the caller's requested standard quarter label and four-digit year.

Grand totals require exactly excludingDomesticIncludingOverseas,
fundOfFundsDomestic, aum_excluding_fund_of_funds_domestic_but_including_fund_of_funds_overseas
and aum_fund_of_funds_domestic. The latter two are zero placeholders in this
schema; all four source fields are retained. Unknown/missing/ambiguous keys or
nonzero placeholders fail validation; similarly named totals are never selected.

## Arithmetic and evidence

JSON numeric lexemes are preserved as json_number strings, distinct from JSON
strings, booleans and null. Duplicate keys and NaN/Infinity are rejected. Amounts
use Decimal only, under a fixed 256-digit context with rounding/inexact traps.
For this observed validation profile, detail amounts must be unsigned, at most
two fraction places; category/fundwise/grand amounts may retain up to 30. Numeric
lexemes have a 96-character bound, fewer than 60 integer places and exponent
magnitude at most 60. AMFI codes must be positive JSON integer tokens (not
booleans/decimal tokens), with a separate 96-digit local resource bound. These are explicit local tooling bounds, not a universal
AMFI domain or publication policy. Unsupported type/sign/precision is reported,
never rounded or replaced by zero. Missing values and malformed/null values have
separate issue codes; unavailable totals/residuals remain null. The 100,000-row
bound keeps exact arithmetic within the trapped context.

Reports preserve exact AMC/category/scheme text, source MF ID, AMFI code,
requested/observed quarters, source hash, JSON pointer, both component values and
original numeric spelling. row_field_checks_passed concerns only a row's field
checks, never identity or acceptance; document/group/duplicate issues remain in
the report. Repeated codes and source-name groups remain visible with pointers.
Nothing is deduplicated to make totals agree. strMFId=0 is source evidence only,
never an AMC identifier. Exact AMC-name equality compares local sources only;
case/whitespace variants are not canonical aliases.

Category residuals, detail/fundwise component totals, exact source-name AMC
comparisons, missing AMC names, fundwise-only zero rows and named-grand residuals
are explicit. An absent AMC/detail population is null, not an invented zero.
No cross-quarter rows are filled, no family rollup/lifecycle inference occurs,
and no name-based canonical joins are attempted. Units are labelled as a retained
analysis claim pending issuer-original binding. Held comparison reports and
regeneration hashes stay outside this PR. No live/data operation is authorized.
