# Abakkus retained text: distinct local source profile

`abakkus-fund-features-text-v1` is an opt-in, local-only evidence profile. It does
not change `factsheet_reader.Request`, legacy Abakkus/SBI/ABSL parsing, the local
v1 roster, decoder policies, canonical mappings, APIs or publication state.
The earlier `Fund Details` admission hold stays closed. `FUND FEATURES` is not
renamed or accepted as an equivalent in that old path.

## Exact input and provenance boundary

Use `scripts/validate_local_abakkus.py` from a locked checkout with `--plan`,
`--plan-bytes`, `--plan-sha256`, and a fresh `--output` directory. The plan is a
closed object with `version`, `original`, `register`, `cover` and `detail`.
Version is the profile ID above. Each file reference has exactly `path` (absolute
local path), `bytes` and lowercase `sha256`. Originals and evidence remain private.

The module's reviewed byte-root roster binds the exact original/size, register,
cover/index extraction and two-detail extraction. A caller cannot enroll a new
original or arbitrary rehashed text through a plan flag or environment variable.
Future originals need separate qualification and source review. No raw private
source values or local source paths are included in the repository fixtures.

Input checks rehash the actual original (16 MiB bound), its unique register
relationship, and all metadata (2 MiB each). The two retained decoder receipts
must match their qualified byte roots and original, current unchanged decoder
engine/policy, patched dependency contract, self-hash, exact physical page order,
page text hashes and text bounds. Exactly pages 1–2 and 9–10 of the qualified
11-page slice are allowed. There is **no PDF decoder invocation** or runtime
permission to acquire new text. A reported extractor version describes retained
provenance; this pure text tool does not claim installed decoder/runtime admission.

The cover month and the two exact contents headings are derived from raw text.
Each detail requires one matching title and adjacent credible standalone folio
near the tail, the complete observed section tuple/order, literal plan labels,
and a unique final page-wide all-above-data date consistent with the cover month.
Interleaved text labels are checked explicitly. A label or caller assessment
alone cannot certify a section or canonical identity. Missing, duplicate or
conflicting page witnesses hold that page and preserve all field-slot records.

## Fields and dates

- Closing AUM uses the distinct `Month end AUM` row and explicit `Crores` unit.
  `Monthly Avg AUM` is excluded as another measure, never substituted.
- TER requires the explicit `TOTAL EXPENSE RATIO` section and separate Regular
  and Direct Plan rows with the witnessed boundary. Both source plan facts are
  retained; option remains unreported. No Growth/IDCW applicability is inferred.
- Benchmark is the one literal `Benchmark:` name, with no index-series mapping.
- Manager is narrowly one witnessed honorific/name followed by the supported
  experience continuation and load-section boundary. No tenure date is derived.
- BER and categorical scheme risk remain explicit held gaps. Neither TER nor a
  product's interest-rate/credit-risk prose supplies those fields. NAV, holdings,
  loads, AAUM and inception receive no candidate producers.

Values are exact decimal strings with original numeric spelling, explicit units
and raw line/page/text/original witnesses. Every output remains source-native;
canonical fund, full legal issuer and index-series identities are unresolved.
Source-scheme observations are not copied onto canonical variants.

The final all-above-data statement is retained in a separate source-report
context, including its exact date and raw witness. Every independent
`field_effective_date` is null, with document-context basis. NAV dates and
allotment/cover dates are not borrowed for metrics. Historical evidence does not
claim currentness, forward fill, replace fresher accepted fields or enable a
consumer API. Publication is always false and current links remain zero.

## Output and review

The create-only output consists of `manifest.json`, `source-reports.json`,
`candidates.json`, and `worklists.json`. `COMPLETE.json` is linked last only after
all file bytes/hashes are written and fsynced. Partial directories have no valid
completion receipt and are never overwritten. The two source detail occurrences
remain distinct even where names/values repeat. Fourteen potential field slots
(two pages, including separate plan TER slots and BER/risk gaps) reconcile to
candidate plus held counts. The two AAUM exclusions are counted separately.

Synthetic tests alone replace the private qualification roster in memory. There
is no production injection switch. Tests cover provenance tampering, malformed
page/section/date/plan/metric evidence, exact values, old-path denial, deterministic
outputs and incomplete writes. A private held-text comparison must block decoder,
network and subprocess execution. No new decode or source capture is needed.
Source review, merge, runtime admission and publication are separate; this tool
authorizes none of the latter operations.
