# AMC factsheet candidate reader, Sprint 1

The offline reader extracts review candidates from retained originals. It has no
provider client, database connection, publication operation, API registration or
source allocation. Installing it leaves existing ingestion and serving paths
unchanged. No Vertex SDK, credentials or paid implementation is enabled.

`mfdataindia.enrichment.factsheet_reader` and `scripts/read_amc_factsheet.py`
reuse the reviewed `monthly_pdf` subprocess. Existing policies and source hashes
are untouched. Every input PDF must match the independently pinned request hash.
Physical page selection is increasing and unique, with at most 24 selected pages
and three decoder windows in total, including an optional issuer-identity PDF.
Each existing worker retains its 16 MiB / 400-page / 45-second wall / 30-second CPU
limits and Linux 512 MiB address-space limit. No limits are enlarged.

The first profiles are SBI, ABSL and Abakkus. The six fields are closing AUM,
BER, TER, primary benchmark, managers and scheme risk. SBI and ABSL reuse existing
pure field parsers; their publication/runtime entrypoints are never invoked.
Abakkus's unqualified Expense Ratio# requires its same-fund explicit BER footnote.
BER never supplies TER. Closing AUM never uses AAUM or assumes crore units.
Additional benchmarks, benchmark risk and gauge legends never replace primary
benchmark/scheme risk. Duplicate or unsupported anchors are withheld with source
observations. Direct variants are explicitly unsupported in this initial profile;
Regular values are never borrowed for them.

Every claim retains literal value/decimal tokens, units, PDF SHA-256, physical
page, text SHA-256, exact line span and quote. Reporting month, explicit cover
document date and independently printed field date are separate. Missing dates
stay null. A midmonth document date is not rewritten to month-end. The selected
pages do not establish whole-book semantic coverage or AMC freshness.

The catalogue and issuer bridge are independent identity checks. The reader
requires actual pinned, dated catalogue bytes and a unique AMFI code, exact ISIN
slot, AMC, plan and option. Its current catalogue input is the existing retained
MFData identity-export contract (`nse01-mfdata-catalogue-v1`); only its AMFI fund
rows are used, not NSE routes or Scheme Master state. Supported issuer bridge
mechanics reuse SBI's original XML and ABSL's summary PDF. Missing or unsupported
bridges remain held, including Abakkus until a reviewed identity source exists.
Exact heading selection is page evidence, never a name-only identity certificate.
An `exact_keys_match` is a private candidate link, not human acceptance or authority
to publish. Requests without pinned catalogue bytes remain held even when keys
look plausible. The source/profile mapping is trusted local configuration.

`CandidateAdapter` describes the future proposal seam. This sprint accepts only
the fixed, bounded `MockVertexAdapter`; unknown adapters are rejected before
PDF dispatch. Mock claims cannot change deterministic values, units, dates or
supporting evidence, or promote unsupported fields. They can produce review
conflicts; there is no automatic model authority.

Run only on local retained files:

```sh
python scripts/read_amc_factsheet.py --pdf retained.pdf --request request.json \
  --catalogue-original dated-catalogue.json --identity-original issuer.xml \
  --output new-candidates.json
python scripts/benchmark_amc_reader.py --manifest reviewed-benchmark.json \
  --repetitions 2 --output new-benchmark.json
```

Both outputs are local create-only files. Request JSON follows the typed `Request`
model: profile, source_sha256, reporting_month, explicit pages/detail_page, a
catalogue-bound `Variant`, and optional document_date_page/identity hash/page.
The original issuer bridge is optional for extraction, but mandatory for an exact
link. CLI invocation is neither publication nor source execution approval.

The provider-free benchmark pins manually transcribed references separately from
extractor outputs. Edition-separated historical checks are not a claim that the
legacy parsers never saw those editions. Report false values, missing fields,
expected gaps, identity holds and decoder/analysis/total timings separately.
Each case must pin `expected_identity` with both status and reason. Intentional
ABSL/Abakkus holds remain successful only when their exact expected reason matches.
The benchmark exits nonzero for unexpected field gaps, incorrect values, identity
status/reason changes or nondeterministic repeats. Repeat hashes exclude timings
and include reader/decoder/parser code identities.
Retain originals and private paths outside Git. Committed page-text fixtures are
labelled official excerpts; synthetic worker/identity controls are not native
PostgreSQL or live ingestion evidence.

Normal exact-head review and repository Verify remain necessary before release.
A later DEV release must keep the reader inactive and independently verify the
actual deployed revision/image plus unchanged existing ingestion. This module
adds no source policy, schedule, IAM, migrations, API/Insights/tagging changes,
paid Vertex call or deployment authority. SBI's date fix remains a separate change.
