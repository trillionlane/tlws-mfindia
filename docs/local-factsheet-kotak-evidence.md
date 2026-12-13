# Kotak local factsheet evidence

`scripts/validate_local_factsheets_kotak.py` adds one Kotak monthly book to the
frozen [v1 local factsheet selection](local-factsheet-evidence.md). Both entry
points take an absolute register path, plan path and their independent SHA-256
and byte pins. The Kotak entry point takes the composition plan below. It runs
the pinned v1 plan and adds evidence for the single matching previously
unselected register entry. It preserves the v1 report claims, prior disposition,
existing candidates and their IDs. The other books keep their v1 evaluation.

| Composition plan key | Required value |
|---|---|
| `version` | `local-factsheet-evidence-kotak-v2` |
| `register_sha256` | SHA-256 of the same pinned register supplied to the CLI |
| `base_plan` | Existing v1 plan reference with absolute `path`, integer `bytes` and `sha256` |
| `profile` | `KOTAK_V4` |
| `issuer` | `Kotak Mahindra Mutual Fund` |
| `source` | Absolute `path`, integer `bytes` and `sha256` matching the exact register entry |
| `observed_on` | Pinned local inspection date in `YYYY-MM-DD` form |

The Kotak source must be monthly and have one matching issuer claim in the
registered report. The SHA-256 and size are rechecked on the actual decoder
input. The only Kotak decoder is the existing physical-layout worker with its
32 MiB, 400-page and runtime bounds. The manifest records separate decoder
engine, worker, dependency, historical pure-parser policy and new composition
fingerprints. The historical source registry and security policies still apply
to their existing entry points.

An actual month-end reporting date must be unique on the first page and
supported by the same detail page before its fields are used. The selection
takes the first three structurally supported pages in physical page order and
records how many pages were skipped. The field parser provides the raw source
value, Decimal or literal value, unit, scope, anchor and date basis. A separate
literal witness ties each candidate to its page text and hash. Regular BER
requires the explicit same-page BER footnote. Only accepted AUM with explicit
date evidence can have a field-effective date. Other fields retain document
context. Field attempts with missing, conflicting or unavailable evidence are
retained as gaps.

The selected-page records preserve the raw source heading and normalized
aliases separately. Canonical identity and accepted-head comparison remain
unresolved. Whole-book layout extraction provides text evidence. Field coverage
is limited to the selected pages, and publication is disabled.

The named output directory is create-only. It holds private evidence and
must stay outside version control. `COMPLETE.json` appears after the six
versioned outputs have been written and hashed. The book-level worklist keeps
the v1 records as history and adds the Kotak outcome and field gaps. A missing
completion receipt marks an incomplete output directory.
