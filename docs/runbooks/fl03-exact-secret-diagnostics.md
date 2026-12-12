# Exact-reader preflight: terminal secret diagnosis

This source-only correction adds one `diagnosis` field to the existing redacted
permission-preflight and entry stop receipts. It neither authorizes nor retries a
preflight. The public result remains `INCONCLUSIVE`, no retry, and
`image_publication_permitted=false`.

| Diagnosis | Failed boundary |
| --- | --- |
| `SECRET_TRANSPORT` | Session/request/stream exception or timeout |
| `SECRET_HTTP_403` | Completed response with status 403; not proof of an IAM cause |
| `SECRET_HTTP_404` | Completed response with status 404 |
| `SECRET_HTTP_OTHER` | Completed non-200 response with another valid HTTP status |
| `SECRET_RESPONSE_BOUND` | Existing 16 KiB response or 15-second per-stream-check bound |
| `SECRET_ENVELOPE` | Unique-key JSON, exact secret resource/payload, strict base64, decoded 1–8 KiB size or UTF-8 |
| `READER_DSN_SHAPE` | libpq DSN parse or existing fixed instance/database/reader/password/port/SSL/key predicates |
| `UNCLASSIFIED` | Unknown, overlapping or multiple failures, cleanup, or any other phase |

Only one terminal enum is recorded. The three coarse HTTP labels reveal no
other numeric status, status body or headers. No raw errors, provider
bodies, secret/token/DSN, URL/path, SQL results or phase history is retained. The
existing terminal `phase` field and receipt keys are unchanged. Malformed status
or stream metadata is `UNCLASSIFIED`; no guessing from errors, headers or URLs.
For example, an isolated malformed
JSON response gives `phase=EXACT_SECRET`, `diagnosis=SECRET_ENVELOPE`; any subsequent
response/session cleanup failure makes the diagnosis `UNCLASSIFIED`.

The fixed GitHub WIF identity, reader secret version 1, one GET, redirect denial,
5/10-second connect/read timeout, 16 KiB response/15-second bound, decoded 8 KiB
limit, create-only receipt convention and all reader/proxy/SQL limits remain
unchanged. Response and session closes are explicit, in their original order, so
cleanup failure cannot be reported as a successful diagnostic boundary. There is
no new request, callback, identity, retry, fallback or collection path. Successful
identity-only preflight receipts are unchanged.

Closed runs `48950148607/1`, `48967218881/1` and `49021062906/1` remain
historical INCONCLUSIVE observations. The latter's `EXACT_SECRET` phase does not establish access denial,
secret existence or malformed content and cannot be retroactively assigned a
new diagnosis. The third run's legacy `SECRET_TRANSPORT_OR_STATUS` does not
establish which new category applies; it cannot be retroactively refined.
Safe canonical fixtures preserve all retained stop hashes. The second and third
pairs were reconstructed from pinned source and checked against the retained
addendum/result, without fetching or rewriting private run artifacts.

Provider-free tests inject transport/status/bound failures, malformed envelopes
and DSNs, poisoned exception messages, overlap and cleanup faults. Source review,
terminal hosted CI and a new architect/owner decision are required before any
further live preflight. This change authorizes no IAM/secret repair, proxy/DB or
provider action, image publication, baseline, stage/traffic, tag or NSE operation.
