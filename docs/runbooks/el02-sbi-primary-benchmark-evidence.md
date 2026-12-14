# SBI primary benchmark evidence supplement

`scripts/validate_local_sbi_benchmark.py` reads independently pinned, retained
SBI factsheet text and writes a separate `local-sbi-primary-benchmark-evidence-v1`
packet. Run it from a locked MFData checkout with `--plan`, `--plan-bytes`,
`--plan-sha256` and `--output`. The plan and all its file references use absolute
local paths. Keep originals, retained text and output outside version control.

## Input plan

The plan is a closed JSON object. Every file reference has exactly `path`,
`bytes` and `sha256`.

| Key | Required data |
| --- | --- |
| `version` | `local-sbi-primary-benchmark-evidence-v1` |
| `issuer`, `profile` | `SBI Mutual Fund` and `SBI` |
| `register`, `original` | References to the register and the exact registered SBI factsheet PDF |
| `lineage` | An object with refs `receipt`, `manifest` and `evidence` for the completed frozen v1 intake |
| `index` | Reference to the retained original-bound inventory with the SBI physical page 2 index, or null when only frozen v1 details are used |
| `extractions` | One or two references to retained monthly decoder result objects |
| `details` | Up to four occurrences with `extraction` (zero-based receipt position), `page` (physical number), `text_hash`, exact raw `heading` and `support` |

`support` is null for a frozen v1 detail. For an indexed detail it contains the
adjacent changes page's `page` and `text_hash`. The supplement rechecks the v1
completion hashes and actual register, selection, report and source records.
It also verifies the original bytes and the extraction's engine, policy,
dependency, self-hash, physical order and page text hashes. For the indexed
path, it derives the printed-page offset from at least two distinct frozen
detail anchors, selects the next two unique index headings, and checks the
requested detail and adjacent same-fund changes page. Any declared support
context must agree with the detail. A receipt hash binds bytes. Use only a
plan and retained evidence admitted for the exact original.

Metadata files are capped at 2 MiB each. At most eight retained physical pages
are checked. The original 16 MiB and decoder page/text guards still apply to
input evidence. This supplement uses the pure v1 detail and context seam. It
has no PDF decoder invocation.

## Benchmark evidence

A detail can yield one new `benchmark_name` candidate where the frozen v1
field is unavailable. The page must have one standalone primary-like label
and a unique reporting context. The accepted label is the exact-case
`Benchmark Index` with a colon, following the retained `Date of Inception / :`
and `Allotment` block, optional bare `NAV :` marker, and date-shaped line.
Those preceding lines are layout witnesses. Candidate date context comes
from the existing same-detail reporting-date gate.

The accepted value is an inline literal ending in `TRI` or `(TRI)`, or an
inline name followed by one literal three-group colon-separated ratio row
ending in `TRI`. The immediate next line must start `Investment Objective:`
or be the exact `Past Performance is not an indicator or guarantee of future
results` sentence. The source span retains punctuation, raw lines and
1-based line numbers. Only horizontal padding is removed and a reviewed
wrap is joined with one space. Duplicate primary-like labels, unknown
continuations, chart-only text and cross-page field evidence stay held.

The candidate has unit `name`, fund scope, an unchanged source context date
and null field-effective date. Canonical fund and index identities and
official series are unresolved. Closing AUM, AAUM, TER and BER receive no
new candidates here. Existing v1 and Kotak outputs retain their versions.

## Output

Choose a new directory. The tool writes `manifest.json`,
`benchmark-observations.json` and `worklists.json` and then creates
`COMPLETE.json` with the exact file hashes. An incomplete directory has no
completion receipt. Repeated pages or conflicting page text keep their
occurrence-level records. Distinct pages with the same literal benchmark
remain separate. These are local provisional source observations with
publication disabled.
