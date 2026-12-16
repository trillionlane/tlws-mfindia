# Public base supply for Verify

Only the ephemeral GitHub-hosted Verify build job configures its daemon with one
public official https://mirror.gcr.io. Native fallback to original public DockerHub
is permitted at the exact immutable digest pins. No cache-hit/origin/raw-manifest
claim follows from config or RepoDigest. If neither source resolves, build and
admission FAIL; no application retry, credentials/PAT/WIF, proxy/firewall, new driver
or direct mirror FROM. No user's local/global/production daemon is an execution target.

Build production image retains original_3 label/id. The helper first validates job,
repo/event/checkout/plan context, merge-preserves unrelated daemon config and metadata,
rejects other mirrors/insecure settings, creates a private owned runner-temp Docker
client config with auths={} and no helpers, restarts only that ephemeral job daemon,
verifies mirror/defaultdockerdriver, and pulls the two fixed linux/amd64 canonical
Python/Postgres digest refs exactly once with180s timeout each. It records only safe
RepoDigest/configID/OS/arch/rootfs metadata, not configenv, credentials or arbitrary
stderr. Current-step export and GITHUB_ENV scope that client to remaining build checks.
No HOMEcredential read/edit; no registrylogin or arbitrary image/command inputs.

Pins: Python5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 and
Postgres9ba53c7d41ea093baf5c1ba635ba5434c4f979880527d49bb7d9237d3193085b from successful
B image run49894441140/1. All four canonical DockerHub FROM lines are pinned; every
non-FROM instruction and all subsequent build/content/user/security checks unchanged.
No automaticPG service/DSN/partitions or admission-policy change: STANDARD reports
SQL NOT_RUN_BY_POLICY; manual fullSQL still requires explicit bool+breaking reason.

Exact test-only full-hash inverse maps only four reviewed successor files back to
complete aca9 parentbytes before existing STANDARD/FULL/historical inverses. Old
literalplans/pins unchanged; unknown bytes/modes/symlinks fail. New files are additive.

Local qualification uses fake daemon/process/filesystem I/O only; no local pull or
daemon restart. Actual mirror availability and cache origin remain unobserved until
new hosted build; no third oldaca9 rerun. After local independent review, only a new
exact-head STANDARD attempt can establish admission. Failure stops, no blind rerun.
Existing B runtimeimage/worker/plan and private OCI/READY gates remain separate.

Official reference: https://docs.cloud.google.com/artifact-registry/docs/pull-cached-dockerhub-images

Driver inspection uses supported `docker buildx inspect` with NO --format or
--bootstrap. The header before the single Nodes section must have one Name:default
and one Driver:docker; nested node Name fields are not mistaken for builder names.
Malformed/duplicate/missing headers or other drivers stop. No local buildx execution
is proof: fake official-shape output tests here, actual hosted evidence later.
Official CLI: https://docs.docker.com/reference/cli/docker/buildx/inspect/
