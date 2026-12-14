# Local ABSL factsheet evidence

The ABSL validator covers one pinned monthly book and three explicitly indexed detail/changes pairs. The first pair is a control. The other two can produce source candidates. Issuer-to-variant identity remains unresolved.

The private JSON plan has the following keys.

| Key | Value |
| --- | --- |
| `version` | `local-factsheet-evidence-absl-v2` |
| `composition_sha256` | The digest returned by `local_factsheets_absl.composition()` in the exact working source |
| `original`, `index` | Absolute local path, byte count and SHA-256 for the original and the retained same-original extraction containing physical index page 2 |
| `document_pages` | Exact original page count |
| `reporting_date` | The retained detail's printed reporting day, in ISO date format |
| `pairs` | Three rows in physical order, each with `heading`, `detail_page`, `changes_page`, `detail_sha256` and `changes_sha256` |

Use the installed checkout and pinned dependency with `scripts/validate_local_factsheets_absl.py --plan <absolute-path> --plan-sha256 <digest> --plan-bytes <size> --output <new-private-directory>`. The new directory is reserved before the 14–21 decoder call. Pages 16 and 19 appear in the raw envelope as padding and are excluded from field parsing. A page digest change leaves the admitted raw envelope for review and the directory has no completion receipt.

A complete packet binds the eight raw physical pages, the retained index, six semantic pages, source candidates and gaps. Closing AUM uses its printed date and currency unit. Regular BER requires both same-fund sources and retains reporting context without an invented field-effective day. The pure parser has no AAUM or TER candidate output. The latest-field view describes dated observations inside this packet. No accepted-head comparison occurs.
