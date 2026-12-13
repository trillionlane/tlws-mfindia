# Exact FL03 reader secret metadata diagnosis

Source-only draft following the accepted transport and authentication boundary
decisions of 13 December 2026. A separate concrete decision is required to run
the workflow. The closed preflight `49063835588/1` remains closed.

The workflow accepts no dispatch inputs. It uses the protected `mf-data-dev`
environment on a GitHub-hosted Ubuntu runner. The launcher binds repository ID,
main ref, workflow SHA, checkout, attempt 1, exact project and reviewed WIF
principal/provider. The setup actions are pinned. The source guard checks
Python 3.12.13, then the collector checks Cloud SDK 580.0.0 before the SDK
token step.

## Manual dispatch guard

The serialized workflow requires its own manual-dispatch history to contain
exactly the current run. It uses a fixed GitHub REST workflow filename and event
filter, with a two-row page and no status, branch or SHA filter. All other
dispatches count, including queued, failed and cancelled runs. The job adds
only `actions: read` for this endpoint. It checks the current run's identity,
workflow, repository, source SHA, main branch, event and attempt. The run
number must be 1 in both the runner and API. GitHub increments that number
for each new run of the workflow, so a later run fails even if the history
page omits the earlier run. [Workflow runs API](https://docs.github.com/en/rest/actions/workflow-runs#list-workflow-runs-for-a-workflow) · [Run number reference](https://docs.github.com/en/actions/reference/workflows-and-actions/variables#default-environment-variables)

Before WIF, and again before any SDK token work, the launcher makes one fixed
GitHub read of the main ref and one fixed GitHub read of the dispatch history.
Each read has a 64 KiB body cap and a 12-second watchdog. A pagination header,
partial, malformed or unavailable result, or a mismatch stops the sequence.
The second check must agree with the first check's workflow ID, run ID and
source SHA. These four bounded GitHub API reads and the checkout fetch are
separate from authentication and the three Google metadata reads.

The history checks are snapshots. A dispatch visible by the second check
stops the current run before SDK token acquisition. A dispatch arriving
after that check has its own later run number and cannot become eligible.
The guard relies on GitHub's workflow identity, run numbering and runner
trust. Any new owner-authorized run requires an explicit reviewed revision.

## Metadata read budget

The exact transport vectors are defined in the launcher. Each uses one fresh,
certificate-verified HTTPS connection and one request, in this order.

| Resource read | HTTP method | Response body cap |
|---|---|---:|
| Exact secret IAM policy with requested policy version 3 | GET | 1 MiB |
| Exact project IAM policy with a fixed policy-version-3 body | POST | 1 MiB |
| Exact secret version 1 metadata | GET | 64 KiB |

The project-policy POST is a read. No resource redirect, proxy, retry, token
refresh or fallback is configured. Each child has a 12-second wall watchdog
and a five-second socket timeout. A transport or schema failure, relevant
conditional/custom direct effect, or uncertain cleanup prevents subsequent reads.
The watchdog bounds DNS, TLS and parsing and attempts kill and reap on timeout.

The create-only receipt holds allowlisted observations, hashes and status codes.
Observed direct bindings do not establish effective authorization. The overall
diagnostic stays unresolved even when all three observations complete. The
receipt makes no claim about inherited grants, deny or perimeter effects,
payload/DSN validity, authority to repair IAM, or permission to publish.

## Authentication boundaries

The standard pinned WIF action obtains GitHub's OIDC token and exchanges it
with Google STS to validate federation. It writes the external-account
credential file and sets a masked intermediate `auth_token` step output.
The output is written by the toolkit to runner-owned `GITHUB_OUTPUT` and is
never consumed in this workflow. The action logs the credential-file path
and runs its standard post cleanup. The collector does not copy those paths
into evidence or delete the runner's command files. Those surfaces rely on
the action and ephemeral-runner lifecycle.

There is one bounded `gcloud auth print-access-token --quiet` subprocess. It
uses the validated credential-file override, fetching the GitHub OIDC subject
token and exchanging it via STS and the fixed service-account impersonation
endpoint through the installed SDK. It captures stdout and stderr together
with a 16 KiB cap and 30-second watchdog. Standard action, SDK and auth
libraries can implement retries internally. The action and the token
acquisition are covered by the workflow and process deadlines, separately
from the three one-attempt resource requests. The setup job may fetch the
pinned SDK distribution before authentication. Local `gcloud version` checks
use a task configuration without the credential override.

The SDK can create an access-token cache under the dedicated mode-0700 task
directory, with a restrictive umask and SDK HTTP/file logging disabled.
Verified removal of that directory precedes the first resource read. Launcher
failure paths also try to remove it. The workflow's always-cleanup step is a
backup for interruptions. Cleanup failure keeps the terminal result unresolved.
The separate action post step owns cleanup of the action's credential file.
No component claims secure erasure. Only the exact redacted receipt path is
uploaded. The collector passes the access token to its resource children in
memory and never writes it to a file, process argument, environment or log.

Provider-free tests count real TLS requests using a Unix socket pair. They
exercise credential binding, the fixed SDK subprocess and its synthetic cache,
early stops, bounded capture and cleanup. They do not authenticate to DEV.
