# MFData route-match publisher integration handoff

## Consolidated correction sibling

Independent review receipt `3de5d0260fdbc72c9f1e08053686188fc654173387414ea6e788cfaa6444ace5` returned `CHANGES_REQUIRED` for four publisher defects. This sibling corrects those findings without expanding the existing six-file source map:

1. `handoff.md` — correction scope, evidence and remaining gate.
2. `src/mfdataindia/nse/route_match_persistence.py` — legacy/current-source preflight, exact relation readback, standalone match-only publisher and installed-051 fingerprint.
3. `src/mfdataindia/nse/source_native.py` — retains only the already-bounded opt-in composition seam.
4. `src/mfdataindia/nse/store.py` — retains the shared transaction/readback callback seam.
5. `tests/test_nse_route_match_persistence_unit.py` — focused preflight, exact-readback and outcome tests.
6. `tests/test_nse_route_match_publisher_postgres.py` — task-owned PG18 publisher/fingerprint/corruption acceptance.

No fingerprint fixture is added: the independent expected catalogue contract is a versioned source constant in `route_match_persistence.py`, derived from the frozen 051 definition rather than from candidate observation. Frozen/excluded bytes remain 051, its schema test, matcher/fixture/tests, `source_storage.py`, `source_roles.py`, and every API/read/dataset/scheduler/CLI/cloud/provider path.

## Objective and gate

Implement the approved Rev3 route-match publisher as a bounded, uncommitted local source slice. Base is canonical `25b22da659afadf419ef8c3987f4eae70ba54b7d`. The approved matcher and approved 051 package are frozen. Independent 051 approval receipt: `/Users/deviojha/projects/codex/artifacts/mfdata-route-match-persistence-source-corrected-review-20261129/INDEPENDENT_REVIEW.json`, SHA-256 `244590cbe55b82dbbec789b3767daa4702fc7427c3231844aa07da35e6c39783`.

## Exact intended file map

Only these files may change in this slice:

1. `handoff.md` — this scope, evidence and pending-gate record.
2. `src/mfdataindia/nse/route_match_persistence.py` — new narrow 051 installer/verifier, publication-plan validation, exact-pair staging, immutable persistence, receipt readback and inspection.
3. `src/mfdataindia/nse/source_native.py` — minimal opt-in-aware staging seam; legacy behavior stays unchanged until the database control is explicitly paired.
4. `src/mfdataindia/nse/store.py` — minimal optional post-commit readback callback while preserving current transaction and outcome semantics for all existing callers.
5. `tests/test_nse_route_match_persistence_unit.py` — provider-free protocol, conservation, exact-pair/no-op ordering and outcome-boundary tests.
6. `tests/test_nse_route_match_publisher_postgres.py` — explicit-opt-in, PostgreSQL-18-only, task-owned Unix-socket/TCP-off real publisher/role acceptance; unavailable runtime is a visible pending skip, never a pass.

Frozen and excluded: `sql/optional/051_nse_route_match_persistence.sql`, `tests/test_nse_route_match_persistence_postgres.py`, approved matcher files, `source_storage.py`, `source_roles.py`, API/read paths, dataset/enrollment, scheduler and CLI code, all old migrations and every other worktree.

## Design decisions

- Reuse `store._publish_transaction`; add no retry and preserve the existing pre-commit rollback, commit-unknown and committed-unverified boundaries.
- Validate and lock the complete source/match expected pair before source prior-work or route no-op handling.
- Stage and read back immutable match rows before advancing paired heads; write paired head, authoritative receipt and first control enablement in the same transaction.
- A missing 051 or `LEGACY_SOURCE_ONLY` control preserves old source-only publication when no route publication is supplied. `PAIRED_REQUIRED` rejects a legacy caller early with `PAIRED_MATCH_REQUIRED`.
- 051 installation is separate and owner-only, pins the approved SQL hash, reuses exact source-role identity checks and does not change `source_storage.definition()` or grant blanket authority.
- Route inspection is repeatable-read/read-only. A present receipt returns full expected and target pairs; absence is `UNKNOWN`.

## Runtime compatibility

Current local discovery resolves PostgreSQL `16.15`; `source_roles.identity()` intentionally requires PostgreSQL 18 `MAINTAIN` privilege syntax and must not be weakened, spoofed or bypassed. The existing 15 synthetic schema cases remain schema evidence only. Real publisher-role acceptance requires a newly created task-owned PostgreSQL 18 cluster named `mfdataindia`, private Unix socket, TCP disabled, no inherited DSN and exact separate owner/writer identities. If no compatible runtime is locally available, the PostgreSQL publisher module is collected and explicitly skipped and the gate remains pending.

## Non-goals and boundaries

No API/read-path switch, dataset or scheduler enrollment, CLI, network/provider/cloud call, shared database, existing DSN, private input, migration deployment, activation, commit, push, PR or hosted CI. No modification of `GITHUB_ACTIONS` or hosted fixtures. Any tool rejection or source-review defect stops this slice without expanding the map.

## Evidence, risks and next action

Implementation is complete as an uncommitted local diff within the six-file map.

- Provider-free matcher, persistence protocol and legacy source tests: `46 passed` (`tests/test_nse_route_match_persistence_unit.py`, `tests/test_nse_route_match.py`, `tests/test_nse_source_native.py`). These cover complete expected-pair rejection before operation/no-op lookup, run-hash recomputation, durable artifact/occurrence equality, full occurrence/witness/link/unlinked conservation helpers, initial opt-in direction, unchanged rematch direction, legacy early guard, rollback, commit-unknown and committed-unverified outcomes.
- Adjacent source/producer compatibility tests: `76 passed` (`tests/test_dataset_source_changes.py`, `tests/test_producer_contract_compatibility.py`, `tests/test_nse_route_examples.py`).
- Frozen 051 schema suite: `15 passed` on a task-owned PostgreSQL 16.15 Unix-socket/TCP-off cluster. The first sandboxed `initdb` was denied local shared memory, removed its temporary cluster, and the identical suite then passed outside that sandbox. This is schema evidence only.
- Real publisher suite: collected with explicit opt-in and reported `2 skipped`, because the only discovered runtime is PostgreSQL 16.15 and PostgreSQL 18 is required for the unchanged `MAINTAIN` safeguard. No cluster was created and this is not publisher acceptance.
- Static checks: Ruff passed on all six implementation/test Python files; `git diff --check` passed; focused modules parse and collect.
- Frozen hashes remain: 051 `91d92bbacdca138210e3b0e85a4663948856f28f5e57e426e05efb06fce8bcc0`; frozen schema test `56083289113cfa5b1eb5f526bc458314b0dfca2fc94cd26c26d6a46a6224e120`; matcher `ca25e9ea4d2ad5f2546885e1ec694d38754af6fb7aa4dca4092d4046eb362eb9`; matcher fixture `52bb96c4ede8fabb9692b90de3e5c316424e5bf45958f38330d371608f17c2bc`; matcher test `a6a90cccae27a3604567f381646d5adebada7e2a94a8bc4428ae19884add04c9`.

Remaining gate: genuine task-owned PostgreSQL 18 publisher/role acceptance, followed by architect review and fresh independent source review of the sealed six-file diff. There is no API/read-path switch, provider or cloud call, deployment, activation, commit, push or PR. Any implementation-byte change after sealing restarts review.

## Consolidated correction evidence

- Reviewer receipt: `3de5d0260fdbc72c9f1e08053686188fc654173387414ea6e788cfaa6444ace5`; all four `PUB-01` through `PUB-04` findings are addressed in this sibling.
- Focused and adjacent provider-free checks: `125 passed` total. The focused matcher/persistence/source group is `49 passed`; adjacent source/producer compatibility remains `76 passed`.
- PostgreSQL 18 publisher module: `10 collected`, all explicitly skipped because discovery found only PostgreSQL 16.15. The cases now cover current-source `INITIAL_PAIR`, `MATCH_ONLY/PUBLISHED`, `MATCH_ONLY/UNCHANGED`, source-population preservation, four real count-preserving child-row corruptions, corrupted-existing-run unchanged rejection, exact catalogue fingerprint acceptance after later head movement, and definition/denial drift rejection.
- Correction1 review receipt `93dfd7bc86b92537336ff236c62c94029ce3cae479e337d75d4a9a91a7ae9050` confirmed PUB-01 through PUB-03 resolved and required one final PUB-04A correction for column ACLs.
- Installed definition fingerprint is now `nse-route-match-installed-051-pg18-v2`, expected canonical digest `979e5f44d1dc37ec238e5b88ee690c4c7d959bf590d8122cf4ac9ab8f08ce3c1`. It includes exact per-column ACLs, preserves any non-owner `MAINTAIN` atom, and excludes only the PG-version-specific owner `MAINTAIN` atom; effective capability verification separately requires exact table-level `MAINTAIN` and PUBLIC/verified-reader any-column denials. A disposable PG16 socket-only catalogue derivation reproduced the normalized digest and was removed; this is not publisher or PG18 acceptance.
- Static checks: Ruff passed for the implementation/test surface and `git diff --check` passed.
- Frozen hashes remain unchanged, including 051 `91d92bbacdca138210e3b0e85a4663948856f28f5e57e426e05efb06fce8bcc0`, matcher `ca25e9ea4d2ad5f2546885e1ec694d38754af6fb7aa4dca4092d4046eb362eb9`, `source_storage.py` `aced2dd57e5de43e7d7a910bd7e8680b73c3f142b38e7a09a5ba595e8844d3f1`, and `source_roles.py` `4be17bf5c6f39dfba3bf1a458dc732a0ea1c2e5cea234f8db3afd6f78c8ff7f2`.

The remaining gates are unchanged: genuine task-owned PostgreSQL 18 publisher/role execution, architect review, then fresh exact-byte independent source review. No commit, push, PR, CI, shared database, cloud/provider action, migration deployment, enrollment or activation occurred.

## Cached PG18.6 adapter correction

The task-owned runtime handoff at `/Users/deviojha/projects/codex/artifacts/mfdata-pg18-publisher-runtime-20261130-9a0baaff03/` proved cached image `sha256:bc06ed2188a33388c6952bc58b9ce06dac389bbded2d70101c7c138218900f2f`, actual PostgreSQL `18.6`, non-root zero-capability execution, no external default route, and loopback-only host binding. Its pre-consumption runtime manifest hash is `7fede8bf4bcb1f279bc5ae098a0b5205967923d8dc75edbe9e517fc1f8fce900`.

The existing native fixture could not cross the Podman VM Unix-socket boundary. The already-scoped `tests/test_nse_route_match_publisher_postgres.py` now has an explicit manifest opt-in adapter which:

- requires the ordinary publisher opt-in plus `MFDATA_ROUTE_MATCH_PUBLISHER_RUNTIME_MANIFEST`;
- pins the cached image ID and actual `18.6` server/system identity;
- accepts only `127.0.0.1`, the task-owned empty `0600` passfile, disabled SSL/GSS, and explicit connection fields with no inherited DSN;
- requires an unconsumed isolated runtime with none of the fixture roles present;
- creates the same exact non-elevated roles and leaves all publisher, `MAINTAIN`, transaction and teardown assertions unchanged;
- does not own or replay container lifecycle; the separate runtime owner retains exact-ID teardown authority.

No external-runtime publisher test has been executed against these changed bytes. The adapter and PUB-04A column-ACL correction must be resealed and receive fresh exact-byte source review first; only then may the cached PG18.6 acceptance run be claimed.

## Correction4 reusable runtime binding

Correction4 removes the ephemeral task manifest digest from source. A trusted local runner must provide both `MFDATA_ROUTE_MATCH_PUBLISHER_RUNTIME_MANIFEST` and the separately named mandatory `MFDATA_ROUTE_MATCH_PUBLISHER_RUNTIME_MANIFEST_SHA256`; either input alone is rejected. The adapter validates the supplied expected digest before parsing or connecting and never derives/selects the expected value from manifest content. The cached image ID and actual PostgreSQL 18.6/server/system checks remain pinned.

Each external-runtime test event records both the exact runtime manifest digest and the exact `tests/test_nse_route_match_publisher_postgres.py` source digest. This makes the reviewed fixture reusable across newly authorized task-owned runtimes without another source edit while retaining exact source/runtime evidence binding. For the currently prepared runtime, the trusted inputs are the manifest path above and expected digest `7fede8bf4bcb1f279bc5ae098a0b5205967923d8dc75edbe9e517fc1f8fce900`; do not execute until Correction4 receives fresh approval.

## Correction5 manifest byte binding

Correction4 review receipt `cc27e4ff51aa4bf8fd19fe37de9c2b9e30f2079c03f0b2ec6071b4ef86a35484` identified `RUNTIME-01`: separate hash and parse reads permitted owner-writable replacement between operations. Correction5 performs exactly one `read_bytes()`, validates that buffer against the separately supplied expected SHA-256, and passes the same authenticated buffer to `json.loads()`. A provider-free regression instruments the read, supplies mismatched bytes, and proves exactly one read and no connection attempt. The prepared PG18 runtime remains unconsumed pending fresh review.
