# Targeted factsheet worker preparation

The local wrapper is unarmed by default. It requires a separate operator-trusted SHA-256 for the complete runtime binding. The binding pins the reviewed plan, exact input generations, wrapper bytes, source commit, immutable image, job UID and etag, execution, UTC window, spend decision and readback evidence. Keep that pin outside the payload and under operator control. Before enrollment, independently attest the actual Job, immutable image and service account, verify the unused operation prefix and exclude overlapping executors. The process environment is a consistency check.

The wrapper starts the existing hard process timer before authentication, reads exact-generation inputs, regenerates the reviewed ten-case plan and delegates once. The existing targeted runtime owns the 20-RPC and 43-create limits and rejects duplicate reservations. Inspect the original ledger after an uncertain stop. Status output excludes raw replies and credentials.

Final plan approval, immutable image and Job binding, an enrolled entry point, exact input staging and spend authority remain separate gates.

## Entry point and inspector target

The fixed candidate Job is `projects/trillionlane-dev/locations/asia-south1/jobs/tlws-mf-amc-reader-targeted-dev-a`. Any future inspector must use that exact resource. The binding and process environment must agree with the fixed name.

The module entry point is `python -m mfdataindia.enrichment.factsheet_targeted_worker --binding /private/runtime.json --approved-binding-sha256 <operator-approved-sha256>`. Provision the approval argument separately from the reviewed private payload. A missing argument fails before reading the file. An invalid pin, unreadable file or invalid binding returns the preflight rejection status. The command prints a status record and exits nonzero unless comparison persistence is confirmed.
