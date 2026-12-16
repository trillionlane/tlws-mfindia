> Historical A protocol sections are retained below for evidence. For candidate B, the final “Closed source candidate B” section is authoritative; old mount/file CLI is rejected. No live setup authority is granted here.

# Targeted factsheet worker preparation

The local wrapper is unarmed by default. It requires a separate operator-trusted SHA-256 for the complete runtime binding. The binding pins the reviewed plan, exact input generations, wrapper bytes, source commit, immutable image, job UID and etag, UTC window, spend decision and readback evidence. Keep that pin outside the payload and under operator control. Before enrollment, independently attest the actual Job, immutable image and service account, verify the unused operation prefix and exclude overlapping executors. The process environment is a consistency check.

The wrapper starts the existing hard process timer before authentication, reads exact-generation inputs, regenerates the reviewed ten-case plan and delegates once. The existing targeted runtime owns the 20-RPC and 43-create limits and rejects duplicate reservations. Inspect the original ledger after an uncertain stop. Status output excludes raw replies and credentials.

Final plan approval, immutable image and Job binding, an enrolled entry point, exact input staging and spend authority remain separate gates.

## Entry point and inspector target

The fixed candidate Job is `projects/trillionlane-dev/locations/asia-south1/jobs/tlws-mf-amc-reader-targeted-dev-a`. Any future inspector must use that exact resource. The binding and process environment must agree with the fixed name. Cloud Run assigns the execution name at launch. The worker validates the injected name and records it in the create-only operation reservation before the first Vertex call and in the comparison receipt. A collision or ambiguous reservation stops execution before dispatch. Treat an unknown RunJob response as spent pending reconciliation without retry.

The module entry point is `python -m mfdataindia.enrichment.factsheet_targeted_worker --binding /private/runtime.json --approved-binding-sha256 <operator-approved-sha256>`. Provision the approval argument separately from the reviewed private payload. A missing argument fails before reading the file. An invalid pin, unreadable file or invalid binding returns the preflight rejection status. The command prints a status record and exits nonzero unless comparison persistence is confirmed.


## Binding file delivery

Configure a read-only Cloud Storage volume on the fixed Job, scoped to a dedicated private binding prefix in the existing source bucket. Mount it at `/private` with the bucket and prefix fixed in the reviewed Job configuration. Keep the Job's default arguments at `--help`. After the mount configuration is finalized and the Job UID and etag have been read back, build the private binding with those values and write `runtime.json` under that prefix using a create-only upload. This ordering avoids changing the approved Job etag while delivering the binding. Enforce scoped reader access and immutability for the object through the entire reviewed window, including a prohibition on replacement and deletion.

The separately reviewed dispatch preflight must check the bucket, prefix, object path, generation, checksum, complete SHA-256, read-only volume and mount, exact Job UID and etag, and no existing or overlapping execution. Cloud Storage FUSE reads by path. The volume does not pin the generation, so enforcing object immutability is required in addition to the worker's byte-level check against the separately approved SHA-256. If the storage controls or their readback cannot establish those conditions, hold dispatch. These controls and the volume are pending and require separate setup and POST verification.

Submit a single RunJob v2 request using the approved Job etag and a container args override of `["--binding", "/private/runtime.json", "--approved-binding-sha256", "<approved SHA-256>"]`. Preserve the reviewed entrypoint, image, service identity, task settings and environment. The override supplies the separately approved digest without changing the persistent unarmed Job.

[Cloud Run Job volume configuration](https://docs.cloud.google.com/run/docs/configuring/jobs/cloud-storage-volume-mounts) · [RunJob v2 request](https://docs.cloud.google.com/run/docs/reference/rest/v2/projects.locations.jobs/run)


## Closed source candidate B — exact-generation bootstrap

This successor supports only proposed `tlws-mf-amc-reader-targeted-dev-b` and
`op-amcreader-targeted-20261216b`. It allocates no resources or execution authority.
The spent A Job/execution/reservation, held binding and source receipts remain immutable.
No A restart, reservation reset, alternate identity or FUSE fallback is supported.

The future help-only template has NO volumes or volumeMounts. The worker CLI is
`python -m mfdataindia.enrichment.factsheet_targeted_worker --binding-generation <positive-decimal> --binding-size <1..32768> --approved-binding-sha256 <64hex>`.
Bucket and B binding object name are fixed in source, not caller URL/path options.
Independent pins and Job/task selectors precede attached auth. One attached identity
and Storage session perform exact-generation held metadata then bounded media GET,
checking generation/size/hold/hash before binding parse/input/ledger/provider.
One 1500-second wall includes auth and all work; no retry or nested timer reset.

Protected SETUP recipe digest approves the entire CREATE body. Manifest
`job_template_sha256` approves ONLY the complete observed GEN2 no-mount template;
it is not the CREATE request hash. Exact readback shape/values AND that independent
hash are required. Provider defaults outside that shape produce observation+STOP.
No old B0/967 pin bridge, self-hash approval or generic default normalization.

New runtime/dev source hashes require provider-free plan regeneration preserving
all ten question/count/generate byte payloads; wrapper, source/image/installed-worker,
Job template and PRE/POST/ready approval pins must be reviewed afresh. No oldc2f
image relabel, future generation/etag/UID invention or automatic launch.

Ready must include `runtime_source_commit` plus protected `image_chain` with base64
original raw OCI index/platform/config bytes. Digests, media types, descriptor sizes,
unique linux/amd64 child and config source label bind the execution child to the
pinned index. Unrelated digests/tags or missing/substituted chains stop. This source
contract does not prove the old UNKNOWN incident cause without exact rawv2 evidence.

Launcher retains create-only bounded redacted `targeted-observations/OBSERVATION_??.json`
before guard failures; workflow always uploads only that fixed allowlist for2days.
Known name/UID/job/image values are format/length checked; no error bodies, token,
environment values or arbitrary provider JSON. Worker emits fixed stage/HTTP-class/
key-presence diagnostics to platform logs, not additional GCS ledger writes (43cap).
Execution observation and worker stdout are NOT validated extraction results.
