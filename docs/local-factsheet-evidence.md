# Local factsheet evidence (EL-02)

This offline utility inventories pinned local originals and reuses the reviewed
SBI and ABSL pure field parsers on explicit selected pages. It has no network,
canonical Variant, database, accepted registry or publication adapter. It does
not depend on the unmerged TER/AAUM slices. All links remain unresolved.

Run `scripts/validate_local_factsheets.py --help`. Supply absolute register/plan
paths, their independently recorded SHA-256 and byte lengths, and an absent
output directory. No source download or replacement is performed. Existing
outputs are never overwritten, even on identical replay; regenerate in a new
directory and compare `COMPLETE.json` and every listed byte hash. A write failure
leaves an incomplete directory with no complete-output receipt. Do not retry into
that directory. Runtime timings belong in a separate private receipt.

The input register uses the existing `files` contract: FACTSHEETS PDF/CSV entries
with path, bytes and SHA-256. Other datasets are not opened. A single pinned CSV
retains all collector rows (including missing-AMC availability observations),
parts/derivative references, transport history and edition/coverage claims. Those
claims do not prove full-book or whole-AMC coverage. Duplicate/missing issuer
claims prevent extraction of that book. PDF hash/size/missing/invalid/bound/layout
failures are per-book worklists; invalid register/report/plan pins stop the run.
No external scheme population is used to infer missing schemes.

The separately pinned private plan has this closed schema:

```json
{
  "version": "local-factsheet-evidence-v1",
  "register_sha256": "64 lowercase hex characters",
  "evidence": [{"path": "/absolute/retained/assessment", "bytes": 123, "sha256": "64 hex"}],
  "books": [{
    "path": "/absolute/registered/book.pdf",
    "sha256": "same registered hash",
    "issuer": "SBI Mutual Fund",
    "profile": "SBI",
    "windows": [[15, 18]],
    "document_kind": "monthly",
    "prior_assessment": "Pinned prior observation; not a new inspection or field-date assertion"
  }]
}
```

Include every registered PDF exactly once. Profiles are only `SBI`, `ABSL` or
null, with their exact issuer labels. Null profiles have no windows. Kind is
`monthly`, `reference` or `unknown`. Prior observations are explicitly claims
bound to the supplied assessment originals; an issuer/source decision is not
inferred from a filename. Inspect and independently review this plan with its
pinned evidence. It must not contain a fabricated crosswalk or canonical code.
There are at most four selected books and 24 selected physical pages in total.
Hash intake is bounded at 64 MiB per file; **decoding remains 16 MiB/400 pages/24
pages per window**, using `monthly_pdf` without any policy change. Oversize or
unsupported books remain inventoried, not silently decoded by another engine.
No OCR, full-book semantic claim, ready-reckoner fallback or universal parser is
introduced. Original page text, physical pages, text/source/engine/policy and
parser hashes are retained. The dependency/runtime contract is unchanged.

A source heading identifies a local source candidate only. Explicit AUM date
anchors the pure parser context; context never becomes an actual field date.
The output preserves raw token spelling, exact Decimal strings, units, scope,
source anchor and complete supporting pages. BER is not TER, closing AUM is not
AAUM. TER is an explicit unsupported-field worklist in these two pure seams.
Managers/risk/benchmark without field dates remain context-only observations.
NAV passages in original selected-page text are evidence bytes only; no NAV
field, metric, candidate or count is produced. No plan-specific ratio is copied
to a canonical option. Risk must pass the existing literal scheme-risk predicate.

`latest-source-fields.json` groups exact source issuer/heading/field/scope labels,
not MFData variants. Only explicit field dates qualify; equal-date different
values/units are held. Every source occurrence and changed-byte version remains
in candidates. Edition/retrieval dates do not advance a stale field. An absent
newer field does not delete an older observation. There is no canonical current
projection or accepted-head comparison without a reviewed identity/head input;
that comparison is explicitly unavailable. No rollback against live data is
claimed.

Required held comparison keeps current ABSL historical (October edition,
September fields), the separately pinned newer ABSL evidence unavailable rather
than invented, Samco's report/cover disagreement, Nippon's edition/data dates,
NJ's historical partial book and reference-only Groww/Sundaram/Mahindra apart.
Raw CSV claims and source-bound prior assessment remain inspectable alongside
the selected-page evidence. A collector `valid/full` label is never admission.
Private originals, extracted pages and production values stay outside Git.

The complete receipt binds six deterministic output files: manifest, evidence,
candidates, worklists, source-only dated selection, and summary. It certifies
only local output completeness, never canonical accuracy, full AMC coverage,
transaction eligibility, accepted publication, or a successful acquisition.
