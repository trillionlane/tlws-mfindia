# filelock audit prerequisite for the AMC token correction

Verify [47559823158/1](https://github.com/trillionlane/tlws-mfindia/actions/runs/47559823158)
at `504139d9466976ea34f82c86c45626dc3a1d5a38` passed the test phases and
both-image checks, but failed the dependency audit and release admission. The
audit reported 30 advisories for the unchanged `filelock==4.2.1`. That failed
attempt remains evidence; passing tests do not make its release admissible.

Use the current compatible `filelock==4.3.3`, released 4 December 2026. A fresh
PyPI metadata check on 5 December reports the 30 old-version advisories and no
known advisories for 4.3.3. The older findings list fixes in 4.3.0 or 4.2.12;
4.3.3 also includes subsequent upstream bug/security fixes. This is a current
feed observation, not a promise that future advisories cannot appear.

[PyPI](https://pypi.org/project/filelock/4.3.3/) records Python >=3.11, no
mandatory dependencies, and Trusted Publishing provenance for both artifacts
from `tox-dev/filelock`, commit
`a646a48add68f316d52e87c80dd3ab1c91581c3f`. Downloaded wheel/source bytes were
independently checked against PyPI's SHA-256 values. This uses PyPI's published
attestation; it does not claim separate local Sigstore verification.
[Upstream release notes](https://github.com/tox-dev/filelock/releases/tag/4.3.3)
describe the final patch, including lock cleanup and Unix symlink handling.

| Artifact | SHA-256 |
| --- | --- |
| `filelock-4.3.3-py3-none-any.whl` | `a03c1dac54ffe24bd0e8478b37aa19d8f89186a9ccc90e2acac88ad809deb3b3` |
| `filelock-4.3.3.tar.gz` | `91d2427a74e2a5e78a1c94fc348dc8803b5f3f64dc5d6e6bab10bad29278650f` |

Only the existing filelock lock entry changes. Its consumer is the development
chain `pip-audit -> CacheControl[filecache] -> filelock`; production image sync
uses `--no-dev`. No direct dependency, other pin, PDF/source allocation policy,
workflow, release control or AMC token-correction source changes.

The current security tests pin both new artifact hashes. The existing finite
test-history helper admits only the exact new lockfile and updated installed-pin
test hashes, restores their verified predecessor bytes from stable MAIN ancestor
`dd6e71c606089b94a4d0ebb95464c760bbf8cc98`, then applies the
unchanged historical recipes. The historical PDF-only test and its assertions are
unchanged. The producer-dependency history test applies this same explicit inverse
before its old assertions. Tampered and unlisted bytes are never restored.
A separate raw current-lock comparison against that same MAIN ancestor proves all packages and
metadata except filelock remain identical, including the project declaration.
No historical hash is refreshed or general byte normalizer added.
Offline CacheControl round trips and cross-process lock exclusion/reacquisition
exercise the actual development consumer; retained PDF and AMC worker tests stay
in the focused validation set.

Full audit, lint, credential scanning and focused tests must pass locally before
the replacement PR192 head is pushed once for ordinary full Verify. Updated-head
PostgreSQL, contracts, audit, credentials, images and admission remain required
before any normal merge/release. No audit ignores, skips, limit increases, paid
call, benchmark replay, deployment or Sprint 3 activation is part of this repair.

## MAIN squash-history correction, 6 December

MAIN Verify [47606483446/1](https://github.com/trillionlane/tlws-mfindia/actions/runs/47606483446)
failed 26 historical preservation checks after PR192 was squash-merged. The
helper referenced intermediate PR commit `504139d`, which was present in the PR
history but absent from the MAIN-only checkout. Full-history checkout does not
make an unmerged PR parent part of MAIN ancestry.

Both historical files at `dd6e71c` are byte-identical to their `504139d` versions
and match the existing pinned hashes. Only the helper's reference and the
matching security-test baseline change; current and historical dependency pins,
byte hashes, restoration conditions and tamper rejection stay intact. The new
local Git regression preserves the candidate tree in a synthetic squash commit
on the stable MAIN parent, excludes PR-only objects, and exercises the real
restoration helper. Existing tests still exercise normal repository history.
No workflow, runtime, lockfile, release gate or cloud configuration changes.
