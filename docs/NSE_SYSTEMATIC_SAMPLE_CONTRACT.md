# NSE systematic sample contract

NSE-00a assesses a local byte prefix containing the header and first three data records for Step-up SIP, STP or SWP. The exact ordered headers come from the retained 13 December 2026 four-record prefix inventory and field register. Independent prefix SHA-256 checks and the evidence tying all five families to the frozen inventory are recorded in the private source handoff. Repository tests use synthetic rows.

| Sample family argument | Width | Source spelling and one-based position |
| --- | ---: | --- |
| `STEPUP SIP` | 28 | 23 `STEPUP_FLAG` |
| `STP` | 26 | 19 `ASTP REG IN`, 20 `ASTP REG OUT` |
| `SWP` | 21 | 20 `ASWP_INSTALLMENT GAP` |

Call `assess_sample_prefix(family, raw)` from `mfdataindia.nse.systematic_sample_contract` with an already bounded byte slice. The input limit is 4 KiB. This interface takes exact UTF-8 bytes with a pipe delimiter and CRLF after each of the four sampled records. It rejects a BOM, mixed line endings, wrong record count, shifted headers, wrong row width and control characters in cells. A malformed sample raises a fixed local contract reason, leaving the input bytes with the caller. The final CRLF marks the sampled cut. Complete-export framing, encoding, terminal delimiter and census require separate evidence.

A successful assessment retains the exact prefix bytes and SHA-256, ordered literal cells, one-based row ordinals and physical source lines. The header occupies line 1. `rebuild(assessment)` reconstructs and checks the raw bytes. Empty cells, zeros, leading zeros, spaces and sentinel spellings such as `9999` and `9999999999` stay literal. Identical and conflicting occurrences each retain their own row ordinal, including SIF source rows. SCH44 and SIP27 retain their existing entry points. The existing complete-file SIP27 profile rejects a terminal CRLF.

Every matching prefix carries `SAMPLE_ONLY` and `SEMANTICS_UNKNOWN` with explicit holds for full-export framing, field authority, canonical identity and order eligibility. The Step-up family label selects the sample header. Its provider API token, flag and increment semantics remain unknown. Status, plan, mode, direction, effective dates, frequency, threshold, amount and unit meanings, as well as blank and sentinel interpretations, require field-specific authority. This local contract performs no provider access, persistence, canonical matching, SIF promotion, eligibility evaluation or publication.
