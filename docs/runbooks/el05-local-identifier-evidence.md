# Local TER / issuer identifier candidate evidence

This tool replays retained SBI issuer evidence and a dated catalogue alongside
TER source records. It has no provider, registry, API, database or publication
adapter and never creates an accepted/current identity or a global crosswalk.
It does not depend on private comparison helpers or their assessment outputs.

Use the installed package and:

```sh
python scripts/qualify_local_identifiers.py \
  --manifest /absolute/private/manifest.json \
  --manifest-sha256 REVIEWED_SHA256 --manifest-bytes REVIEWED_BYTES \
  --output /absolute/private/new-output-directory
```

The manifest is closed. Every file reference is exactly `path` (absolute regular
local file), `bytes` (positive integer) and `sha256` (lowercase hex), independently
recorded before use. Source data stays outside Git. Example structure (references
below are placeholders, not actual pins):

```json
{
  "format": "local-ter-issuer-candidates-v1",
  "profile": "sbi-retained-v1",
  "ter_manifest": {"path": "/private/ter-input.json", "bytes": 1, "sha256": "64 hex"},
  "catalogue": {"path": "/private/dated-catalogue.json", "bytes": 1, "sha256": "64 hex"},
  "research_manifests": [{"path": "/private/research.json", "bytes": 1, "sha256": "64 hex"}],
  "issuer_scope": {
    "directory_capture": {"path": "/private/directory-capture.json", "bytes": 1, "sha256": "64 hex"},
    "directory_original": {"path": "/private/directory.html", "bytes": 1, "sha256": "64 hex"},
    "scheme_capture": {"path": "/private/scheme-capture.json", "bytes": 1, "sha256": "64 hex"},
    "scheme_original": {"path": "/private/schemes.json", "bytes": 1, "sha256": "64 hex"}
  },
  "index_captures": [{"path": "/private/document-index-capture.json", "bytes": 1, "sha256": "64 hex"}],
  "originals": [{"kind": "xml", "file": {"path": "/private/original.xml", "bytes": 1, "sha256": "64 hex"}},
                {"kind": "index", "file": {"path": "/private/index.json", "bytes": 1, "sha256": "64 hex"}}]
}
```

The TER manifest is the existing `local_ter` input contract, including original
XLSX, derived JSON, converter, input register and all-row verification pins. The
CLI validates its source period/count/schema, 15 fields, dates and Decimal rate
domain, retaining missing/N/A/invalid versus literal zero. It reads no workbook
cells and never reconverts the XLSX or expands measure facts. All JSON record
ordinals/pointers remain visible, including held metadata/rate rows and duplicate
code/date groups; original worksheet rows and XML numeric spelling are not
invented. Pinned verification claims remain retained lineage, not signatures.
Both source plan columns do not prove availability or option applicability.

The catalogue uses the actual `nse01-mfdata-catalogue-v1` wrapper with `as_of`,
`dataset_version` and full `funds`. Its date/version come from pinned bytes;
inspection time, names or a newer Git ref cannot make it a current admission.
Every exact-code row and same-ISIN slot hit is retained. Duplicates, conflicting
plans/options/issuer labels and mode/slot contradictions are held. Direct claims
remain Direct; Regular-only attachment support never rewrites them.

Research files use the existing `sources` list with `sid`, official XML `url`,
`link_original_hash`, and (when captured) `sha256` plus `bytes`. Optional original
layout/error observations are claims only. Assessment booleans such as
`identity_approved` are ignored, never used or propagated as approval. A malformed
root manifest or drifting pin terminates without completion; incomplete captures
and unsupported safe XML layouts remain per-occurrence observations.

The supported provenance shape is explicit: retained official directory HTML's
escaped public `mf_id=22`/SBI name relation; the separately captured exact
`populate-scheme?MF_ID=22` original; source sid membership; captured
`api/schemes/{sid}/documents`; and exact returned `data[].schemeId` plus
`summaryXmlUrl`. Embedded capture bodies must equal the pinned originals and
certificate self hashes must match. These checks do not claim a signature or
current issuer ownership. Missing capture scope stays a component hold. Failed
historical capture attempts remain failures; they are never retried.

This initial profile uses only existing `sbi_book.identity_rows` for actual
`root`, and `amfi_summary_identity.rows` for actual `SchemeSummaryDocument`.
DTD/entities/external references are forbidden; every XML/index original stays
within 1 MiB. Direct-root summary layouts without the required summary child
remain unsupported: no root cast, namespace repair or universal parser. Raw
source fund names, labels, invalid/unpaired child claims and exact locators stay
visible. Repeated original hashes still produce separate manifest occurrences.
Original references are unique by kind/hash; every reference must be consumed.

`SEBI_Codes` and TER `nsdl_scheme_code` remain separately labelled source fields.
One direct scalar is compared as its whole literal. Multiple/nested/delimited or
whitespace-ambiguous fields are held rather than split, trimmed or inferred.
No alias, identifier-prefix decoding or fuzzy-name matching occurs. Candidate
edges retain every TER row, every child and all plan/option/slot/issuer holds.
Literal name differences, multiple source parents and multi-name TER keys are
review issues, never automatic renames. TER has no issuer/option field; those
components and temporal/domain/applicability authority remain unresolved.

Eight deterministic output files preserve source manifests/lineage, TER records,
occurrences, child claims, candidate edges, code/name/date coverage, worklists
and counts. All candidate relationships have zero accepted/current links and
publication prohibited; no CLI flag can change that. Unmatched codes describe
only absence in the supplied XML corpus, not official-market absence. Source
rows, unique tokens/originals, claim occurrences, exact-key hits and distinct
pairs are separate units. Limits are versioned in `policy()`; the held corpus's
counts are comparison expectations, never parser limits.

Outputs are create-only and fsynced; COMPLETE.json is written last and binds every
output hash. An existing output directory, drift, malformed input or exceeded
output bound cannot produce a complete receipt. Keep partial directories as
failed evidence; regenerate in a new directory. Store runtime timing separately
from deterministic outputs and compare hashes on replay. Source integration and
live attachment/publication remain separate review decisions.
