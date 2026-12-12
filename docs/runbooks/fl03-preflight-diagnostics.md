# Permission-preflight failure phases (source-only)

This adds one `phase` field to the existing permission-preflight stop receipts.
It does not diagnose or retry closed run `48950148607/1`. That run remains
INCONCLUSIVE / WIF_EXACT_READER_PROOF_UNAVAILABLE; its failure layer is unknown.
The diagnosis packet SHA-256 is
`919676a65ebfea3819a6c35f36fa368d3ef74bf84e9b04cc03c8dd43f71180c5`.

| Fixed enum | Observed failure boundary; not an access claim |
| --- | --- |
| CREDENTIAL_BINDING_OR_MAIN | Current-main/checkout or credential-file binding/revalidation |
| TOKEN | Bounded existing WIF token acquisition or token shape |
| EXACT_SECRET | Exact version-1 reader-secret access, response/DSN shape |
| PROXY_STARTUP | Fixed proxy pin, launch, readiness or early exit |
| READER_CONNECT_TARGET | One reader connection or its exact target/role checks |
| IDENTITY_SETTINGS | Identity/settings check or rollback |
| CLEANUP | Connection/proxy cleanup or its proof |
| UNCLASSIFIED | Unobserved, unknown, overlapping or multiple failure origins |

UNCLASSIFIED is the conservative fallback, not an additional diagnosis. Only
one enum is emitted; no list/history, exception class/message, raw stderr,
status body, URL/path, token, credential, account, DSN/password, secret bytes,
SQL result or proxy output is supplied to the classifier or recorded. It keeps
only a fixed enum and bounded failure counters in invocation-local memory.
Unknown labels and unexpected nested boundaries never guess a category.
Independent cleanup or rollback faults collapse a prior label to UNCLASSIFIED.
The context is absent during collection and reset after each preflight.

The public state/reasons remain unchanged: INCONCLUSIVE, no retry and
image_publication_permitted=false. Success receipts and validation are unchanged.
The classifier does not infer a denied permission, successful access, executed
request, completed connection or cleanup from a label. Receipt-write faults are
also redacted and remain failures; unavailable storage cannot produce acceptance.
The CLI still prints only its existing fixed failure marker, without a traceback.

There is no new input, workflow, provider callback, query, credential source,
identity, IAM repair, retry or fallback. Existing exact reader secret v1, pinned
fixed-instance proxy, one connection, identity/settings-only SQL and time/row
limits are unchanged. Existing collection, SQL, OCI, Scheduler, image publication,
tag/NAV, service/Job/IAM/traffic/schedule paths are outside this correction.

The two sanitized golden stop fixtures have the exact SHA-256 values recorded
in the diagnosis packet. They reproduce the safe original canonical stop bytes
from pinned source; they are not newly fetched private run artifacts. The old
four/three fields are preserved and the sole addition is `phase`.

Independent exact-head review and required CI precede any merge. Source approval
does not authorize a new preflight, image publication, baseline or live action.
The prior run, its artifacts and prior stop remain closed and unchanged.
