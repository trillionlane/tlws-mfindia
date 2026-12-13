# EL-01: registered local TER source facts

This module and CLI stage owner-accepted local source evidence only. They do not
fetch a source, execute the handed-over converter, parse a workbook, query a
catalogue, load a database or publish/update a serving head. No provider, cloud,
WIF, credential, bucket, schedule, NAV or model path exists. Legacy enrichment
intake/identity types require canonical AMFI/ISIN/PDF evidence absent here; they
are intentionally not invoked or weakened. The local contract retains their
separate BER/TER, exact decimal, dated observation and lineage conventions.

```sh
PYTHONPATH=src python scripts/stage_ter_local.py \
  --manifest /private/local/ter-input.json \
  --manifest-sha256 <reviewed-local-manifest-hash> \
  --period 12-2026 --output /private/local/new-ter-source-facts.json
```

The caller's create-only, hash-pinned manifest uses format local-ter-input-v1,
source_profile amfi-revised-ter-15-v1, explicit period/financial_year,
official_source_intake OWNER_ACCEPTED, authority_reference, converter_symbol
_convert_ter_excel and files {json,xlsx,converter,verification,register}. Every
file pin has exactly {path,bytes,sha256}; paths are explicit absolute local
regular files. The registered TER JSON and XLSX entries must match the pinned
input register; unrelated registered files are not opened. All leaves and the
manifest are bounded/hash/readback checked, with no silent new file selection.
The converter is hashed, never imported/executed. The XLSX signature/hash and
pinned independent all-row workbook/JSON check are bound as lineage; there is no
new XLSX dependency or fresh equivalence claim made by running the converter.

The known 15-column JSON/header profile is closed. Source records, JSON numeric
spellings, exact names/opaque NSDL codes/category/type/date, source JSON array
pointer and one-based ordinal are retained. The source date must be a real ISO
date in the requested month, with the corresponding April–March financial year.
Capture time is a separate literal; a missing offset stays UNKNOWN_NO_OFFSET.
It is never a report date or a fabricated UTC instant.

Each JSON occurrence creates ten fact slots keyed by (snapshot, source-row,
REGULAR|DIRECT, measure), for BER, brokerage, transaction cost, statutory levies
and Total TER. Values stay in PERCENT (1.78 stays 1.78). BER and TER have separate
expense_basis; a reported TER is never substituted for BER. Full normalized
lineage links a fact's original_field to its row/pointer and to the snapshot's
exact file/converter/profile pins and ordered workbook-header/column evidence.
The original worksheet row remains unknown. The converter's omitted blank-name
workbook-row count is explicit; JSON index+2 is never invented as a workbook row.
No claim is made to preserve original workbook XML numeric spelling.

The local rate profile accepts unsigned finite JSON numbers from 0 to 100 with
at most four decimal places; numeric text/booleans are not silently coerced.
Exact Decimal arithmetic uses a fixed trapped context. Explicit zero, absent
field, null/empty, invalid value and literal N/A (reported not-applicable) have
separate states. No state establishes plan availability. Both plans remain
represented, including zero and unavailable slots. These are explicit local
validation bounds, not a new AMFI publication/rounding or transaction policy.

Component sums and BER+costs+levies-minus-TER residuals are exact. No tolerance,
rounding or repair is performed. A nonzero residual holds the affected plan;
other independently valid fields/rows remain staged. Incomplete full-column
sums are null, with numeric-cell sums and coverage retained separately. The
reference's residual checks are not misrepresented as reference field sums.

All rows, including malformed/held occurrences, are accounted for. Duplicate
and conflicting code/date occurrences are retained and reported, never selected
by ingestion order. Dated latest projections use only actual source dates and
references to retained rows/facts. Equal-date collisions are held; unknown dates
hold ordering; missing/invalid latest cells are never filled from older rows.
Multiple observed names per source code are preserved without rename/option
inference. Latest source observation does not mean accepted/current coverage.

No reviewed pinned NSDL crosswalk was supplied/found in the inspected register
and source. Canonical targets stay UNRESOLVED with a worklist; neither a numeric
looking code, a prefix nor fuzzy names becomes an AMFI identity. Plan/option
applicability remains unresolved. This does not block source-fact staging.

Outputs are deterministic and create-only (0600), bounded to 256 MiB; existing
paths and originals are never overwritten. JSON input is bounded to 16 MiB and
50,000 rows as a local resource guard, not a universal source limit. All 15 cells
and all ten projections have explicit dispositions. Exit 0 means local source
staging finished; exit 3 means staging finished with held source rows; exit 2 is
a fixed intake/output stop with no accepted result. All outputs say publication
false, database_loaded=false and accepted_head_changed=false. Canonical mapping,
acceptance, actual data loading and any runtime/release remain separate gates.

Only synthetic inputs belong in Git. Held source/verification files and staged
comparison outputs remain private outside the repository. PR214/215/C04 and
sealed AAUM evidence are separate and unchanged by this slice.
