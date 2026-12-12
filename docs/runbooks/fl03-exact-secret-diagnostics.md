# Exact-reader preflight: terminal secret diagnosis

This source-only correction adds one `diagnosis` field to the existing redacted
permission-preflight and entry stop receipts. It neither authorizes nor retries a
preflight. The public result remains `INCONCLUSIVE`, no retry, and
`image_publication_permitted=false`.

| Diagnosis | Failed boundary |
| --- | --- |
| `SECRET_TRANSPORT_OR_STATUS` | Session/GET, non-200, streamed response, 16 KiB body or existing 15-second bound |
| `SECRET_ENVELOPE` | Unique-key JSON, exact secret resource/payload, strict base64, decoded 1–8 KiB size or UTF-8 |
| `READER_DSN_SHAPE` | libpq DSN parse or existing fixed instance/database/reader/password/port/SSL/key predicates |
| `UNCLASSIFIED` | Unknown, overlapping or multiple failures, cleanup, or any other phase |

Only one terminal enum is recorded. No HTTP status detail, raw errors, provider
bodies, secret/token/DSN, URL/path, SQL results or phase history is retained. The
existing terminal `phase` field is unchanged. For example, an isolated malformed
JSON response gives `phase=EXACT_SECRET`, `diagnosis=SECRET_ENVELOPE`; any subsequent
response/session cleanup failure makes the diagnosis `UNCLASSIFIED`.

The fixed GitHub WIF identity, reader secret version 1, one GET, redirect denial,
5/10-second connect/read timeout, 16 KiB response/15-second bound, decoded 8 KiB
limit, create-only receipt convention and all reader/proxy/SQL limits remain
unchanged. Response and session closes are explicit, in their original order, so
cleanup failure cannot be reported as a successful diagnostic boundary. There is
no new request, callback, identity, retry, fallback or collection path. Successful
identity-only preflight receipts are unchanged.

Closed runs `48950148607/1` and `48967218881/1` remain historical INCONCLUSIVE
observations. The latter's `EXACT_SECRET` phase does not establish access denial,
secret existence or malformed content and cannot be retroactively assigned a
new diagnosis. Safe canonical fixtures preserve the retained stop hashes; the
second pair was reconstructed from pinned source and checked against the retained
addendum, without fetching or rewriting private run artifacts.

Provider-free tests inject transport/status/bound failures, malformed envelopes
and DSNs, poisoned exception messages, overlap and cleanup faults. Source review,
terminal hosted CI and a new architect/owner decision are required before any
further live preflight. This change authorizes no IAM/secret repair, proxy/DB or
provider action, image publication, baseline, stage/traffic, tag or NSE operation.
