# SIP27 source slice handoff

## Objective

Add a provider-free, source-only parser/schema slice for the accepted 29-Nov-2026
official production SIP artifact profile. Preserve literal source evidence only;
no matching, eligibility, persistence, publication or runtime integration.

## Exact intended repository file map

1. `handoff-sip27.md` — this pre-edit boundary and final evidence handoff.
2. `src/mfdataindia/nse/sip27_schema.py` — exact versioned 27-header/order profile,
   including observed literal `SCHEME_NAME`; no SCH44 reuse.
3. `src/mfdataindia/nse/sip27.py` — bounded UTF-8/CRLF source assessment and
   strict accepted-profile parser retaining raw bytes/hash/header, every literal
   cell, row ordinal/source line, blanks, unknowns and duplicates.
4. `tests/fixtures/nse_sip27/source.psv` — compact synthetic-only CRLF fixture;
   no production row, raw provider bytes, private path or controlled identity.
5. `tests/test_nse_sip27.py` — focused profile, round-trip, multiplicity,
   unsupported-header, literal, encoding and line-ending tests.

No other repository path may change. In particular, the accepted matcher,
optional migration 051, publisher, `source_native.py`, `store.py`, existing
`handoff.md`, API, scheduler, database and grant paths remain byte-identical.

## External evidence output (not repository source)

After focused tests, parse the already accepted private artifact once, offline,
and write one safe local conservation report under
`/Users/deviojha/projects/codex/artifacts/mfdata-nse-sip27-source-slice-20261130/`.
The report may contain only the reviewed source digest, byte/header/profile
facts, 49,829×27 conservation counts and parser outcome. It must not copy raw
rows, source paths, identities, matches, eligibility or publication claims.

## Authority and exclusions

Accepted private input pin:
`b18ab71cf23417f5c278b237d38752cc751a9bc2531c16dd4e3eb82d5d7572f8`.
It is read only for the single provider-free local conservation check. No new
capture, provider, database, cloud, scheduler, CI, commit, push, PR, deployment
or activation action is authorized.

## Final implementation evidence

Implemented exactly the five repository paths above. The accepted artifact
showed CRLF between records with no terminal record delimiter; the first strict
offline check held it as unsupported, so the parser and synthetic fixture were
corrected to that exact observed convention before any report was emitted.

Final path SHA-256 values:

- `src/mfdataindia/nse/sip27.py`:
  `e33522a50adedc215fdd7ac0290a875d8a067105572645f0e44c21b13f73e15a`
- `src/mfdataindia/nse/sip27_schema.py`:
  `865dcc0c31e6d792a5adc8baaaaa504c4017139dc4ad4ade56db224ad408bb40`
- `tests/fixtures/nse_sip27/source.psv`:
  `443032d8018119c12a10ffa3a765cd98dd5cab5fc5019ba8c0868aa3b42f891a`
- `tests/test_nse_sip27.py`:
  `d733ca24cb4ff89daee7930f3c61fb168cb31d9b33c4fb394a5b17beb3ade038`

Focused provider-free verification:

- `.venv/bin/pytest -q tests/test_nse_sip27.py` — `12 passed in 0.11s`.
- `.venv/bin/ruff check src/mfdataindia/nse/sip27.py
  src/mfdataindia/nse/sip27_schema.py tests/test_nse_sip27.py` — all checks
  passed.

The one offline accepted-artifact parse reproduced SHA-256
`b18ab71cf23417f5c278b237d38752cc751a9bc2531c16dd4e3eb82d5d7572f8`,
12,009,575 bytes, the exact 27-field header with `SCHEME_NAME`, 49,829 data
occurrences and 1,345,383 literal cells. Exact round-trip bytes reproduced the
same digest. Matching, eligibility and publication were not attempted.

Safe report:
`/Users/deviojha/projects/codex/artifacts/mfdata-nse-sip27-source-slice-20261130/CONSERVATION_REPORT.json`,
SHA-256 `630f807c8c87380cd52a2a271871c2a71381e9ac5dd3b1166da5142977ec0ce3`.
