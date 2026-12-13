"""Provider-free launcher tests and TLS wire accounting over a Unix socket pair."""

import importlib.util
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
from threading import Thread
from time import sleep
from urllib.parse import urlencode

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
S = importlib.util.spec_from_file_location(
    "reader_metadata", ROOT / "scripts/fl03_reader_secret_metadata.py"
)
m = importlib.util.module_from_spec(S)
S.loader.exec_module(m)
POISON = "SYNTHETIC_OFFLINE_POISON"
TOKEN = "SYNTHETIC_OFFLINE_TOKEN"


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner = tmp_path / "runner"
    runner.mkdir()
    monkeypatch.chdir(workspace)
    auth_file = workspace / "gha-creds-0123456789abcdef.json"
    oidc = "https://token.actions.githubusercontent.com/_apis/fixture?api-version=2.0"
    env = {
        "GITHUB_ACTIONS": "true",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "GITHUB_REPOSITORY": m.REPO,
        "GITHUB_REPOSITORY_ID": "1403671867",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_REF": m.WORKFLOW,
        "GITHUB_SHA": "a" * 40,
        "GITHUB_WORKFLOW_SHA": "a" * 40,
        "GITHUB_RUN_ID": "1",
        "EXPECTED_PROJECT": m.PROJECT,
        "EXPECTED_WIF_ACCOUNT": m.DEPLOYER,
        "EXPECTED_WIF_PROVIDER": m.PROVIDER,
        "GITHUB_WORKSPACE": str(workspace),
        "RUNNER_TEMP": str(runner),
        "PREAUTH_OUTCOME": "success",
        "WIF_OUTCOME": "success",
        "GH_TOKEN": POISON,
        "ACTIONS_ID_TOKEN_REQUEST_URL": oidc,
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": POISON,
        **dict.fromkeys(m.CREDENTIAL_KEYS, str(auth_file)),
    }
    doc = {
        "type": "external_account",
        "audience": "//iam.googleapis.com/" + m.PROVIDER,
        "token_url": "https://sts.googleapis.com/v1/token",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "service_account_impersonation_url": f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{m.DEPLOYER}:generateAccessToken",
        "credential_source": {
            "url": oidc + "&" + urlencode({"audience": "https://iam.googleapis.com/" + m.PROVIDER}),
            "headers": {"Authorization": "Bearer " + POISON},
            "format": {"type": "json", "subject_token_field_name": "value"},
        },
    }
    auth_file.write_text(json.dumps(doc))
    auth_file.chmod(0o600)
    _, attempt = m.context(env)
    attempt.mkdir(mode=0o700)
    (attempt / "preauth").write_text(env["GITHUB_SHA"] + "\n")
    exe = tmp_path / "fixture-sdk"
    exe.write_text(
        "#!/usr/bin/env python3\n"
        "import os, pathlib, sys, time\n"
        f"assert 'GH_TOKEN' not in os.environ and 'ACTIONS_ID_TOKEN_REQUEST_TOKEN' not in os.environ\n"
        "assert os.environ['CLOUDSDK_CORE_LOG_HTTP'] == 'false'\n"
        "assert os.environ['CLOUDSDK_CORE_DISABLE_FILE_LOGGING'] == 'true'\n"
        "config = pathlib.Path(os.environ['CLOUDSDK_CONFIG'])\n"
        "assert config.stat().st_mode & 0o777 == 0o700\n"
        "if sys.argv[1:] == ['version', '--format=json']:\n"
        f"    print({json.dumps({'Google Cloud SDK': m.SDK})!r}); sys.exit(0)\n"
        "assert sys.argv[1:] == ['auth', 'print-access-token', '--quiet']\n"
        f"assert pathlib.Path(os.environ['CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE']).name == {auth_file.name!r}\n"
        f"(config / 'access_tokens.db').write_text({TOKEN!r})\n"
        "assert (config / 'access_tokens.db').stat().st_mode & 0o777 == 0o600\n"
        f"if pathlib.Path({str(tmp_path / 'timeout')!r}).exists():\n"
        f"    print({POISON!r}, flush=True); time.sleep(10)\n"
        f"if pathlib.Path({str(tmp_path / 'stderr')!r}).exists(): print({POISON!r}, file=sys.stderr)\n"
        f"if pathlib.Path({str(tmp_path / 'oversize')!r}).exists(): print({POISON!r} * 2000)\n"
        f"print({TOKEN!r})\n"
    )
    exe.chmod(0o700)
    monkeypatch.setattr(m, "sdk_executable", lambda _: exe)
    calls = []

    def fake_wire(method, host, path, body, cap, token, *, github=False):
        if github:
            assert token == POISON
            return m.encoded(
                {"ref": "refs/heads/main", "object": {"type": "commit", "sha": env["GITHUB_SHA"]}}
            )
        assert token == TOKEN and not (attempt / "sdk").exists()
        calls.append((method, host, path, body, cap))
        if (tmp_path / "deny").exists():
            raise m.Stop("HTTP_DENIED")
        if path.endswith("/versions/1"):
            return m.encoded(
                {
                    "name": f"projects/{m.PROJECT_NUMBER}/secrets/{m.SECRET}/versions/1",
                    "state": "ENABLED",
                    "etag": POISON,
                }
            )
        bindings = [
            {"role": "roles/viewer", "members": ["user:" + POISON]},
            {
                "role": "roles/secretmanager.secretAccessor",
                "members": ["serviceAccount:" + m.DEPLOYER],
            },
        ]
        if (tmp_path / "conditional").exists():
            bindings[-1]["condition"] = {"expression": POISON}
        if (tmp_path / "custom").exists():
            bindings[-1]["role"] = f"projects/{m.PROJECT}/roles/{POISON}"
        if (tmp_path / "bad_policy").exists():
            return b'{"version":3,"version":1}'
        return m.encoded({"version": 3, "etag": POISON, "bindings": bindings})

    actual_command = m.run_command

    def command(argv, child, cap, seconds, *, cwd):
        if argv[0] == "/usr/bin/git":
            return (env["GITHUB_SHA"] + "\n").encode() if argv[1] == "rev-parse" else b""
        # Use the same executable through the real bounded subprocess launcher.
        return actual_command((os.sys.executable, *argv), child, cap, seconds, cwd=cwd)

    monkeypatch.setattr(m, "run_command", command)
    monkeypatch.setattr(m, "watchdog", lambda operation, seconds: operation())
    monkeypatch.setattr(m, "wire", fake_wire)
    return env, workspace, attempt, auth_file, calls, tmp_path


def receipt(attempt, auth_file):
    raw = (attempt / "receipt.json").read_bytes()
    assert all(value.encode() not in raw for value in (POISON, TOKEN, str(auth_file), str(attempt)))
    assert not (attempt / "sdk").exists()
    return json.loads(raw)


def test_actual_launcher_closed_command_scope_and_cleanup(launcher):
    env, workspace, attempt, auth_file, calls, _ = launcher
    assert m.diagnose(env, workspace, attempt)
    assert calls == [vector[1:] for vector in m.METADATA]
    saved = receipt(attempt, auth_file)
    assert saved["observation_complete"] and saved["sdk_cleanup"] == "SDK_DIRECTORY_REMOVED"
    assert saved["status"] == "UNRESOLVED"
    assert all(
        saved[field] is False
        for field in (
            "reader_proved",
            "publication_permitted",
            "iam_repair_authorized",
            "retry_allowed",
        )
    )
    assert saved["operations"][0]["observation"]["direct_unconditional_accessor"]
    assert saved["operations"][2]["observation"]["state"] == "ENABLED"
    with pytest.raises(m.Stop, match="RECEIPT_COLLISION"):
        m.diagnose(env, workspace, attempt)
    assert receipt(attempt, auth_file) == saved and len(calls) == 3


def test_pre_auth_guard_marks_exact_source_before_wif(launcher, monkeypatch):
    env, workspace, attempt, _, calls, _ = launcher
    for key in m.CREDENTIAL_KEYS:
        del env[key]
    monkeypatch.setattr(m, "PYTHON", os.sys.version_info[:3])
    root = attempt.with_name("new-preauth")
    m.create_attempt(env, workspace, root)
    assert (root / "preauth").read_bytes() == (env["GITHUB_SHA"] + "\n").encode()
    assert not calls and not (root / "sdk").exists()
    monkeypatch.setattr(
        m,
        "wire",
        lambda *_, **_kw: m.encoded(
            {
                "ref": "refs/heads/main",
                "object": {"type": "commit", "sha": "b" * 40},
            }
        ),
    )
    with pytest.raises(m.Stop, match="GITHUB_MAIN_DRIFT"):
        m.create_attempt(env, workspace, (failed := attempt.with_name("failed-preauth")))
    assert not (failed / "preauth").exists()


def test_preexisting_receipt_stops_before_token_even_without_started_marker(launcher):
    env, workspace, attempt, _, calls, _ = launcher
    (attempt / "receipt.json").write_text(POISON)
    with pytest.raises(m.Stop, match="RECEIPT_COLLISION"):
        m.diagnose(env, workspace, attempt)
    assert not calls and not (attempt / "sdk").exists() and not (attempt / "started").exists()


@pytest.mark.parametrize(
    ("fault", "reason", "n"),
    [
        ("timeout", "WATCHDOG_TIMEOUT", 0),
        ("stderr", "COMMAND_UNAVAILABLE", 0),
        ("oversize", "OUTPUT_LIMIT", 0),
        ("deny", "HTTP_DENIED", 1),
        ("conditional", "DIRECT_EFFECT_UNRESOLVED", 1),
        ("custom", "DIRECT_EFFECT_UNRESOLVED", 1),
        ("bad_policy", "POLICY_SCHEMA_UNRESOLVED", 1),
    ],
)
def test_launcher_stops_and_cleans_on_failure(launcher, monkeypatch, capsys, fault, reason, n):
    env, workspace, attempt, auth_file, calls, tmp_path = launcher
    (tmp_path / fault).touch()
    monkeypatch.setattr(m, "AUTH_SECONDS", 0.4)
    assert not m.diagnose(env, workspace, attempt)
    saved = receipt(attempt, auth_file)
    assert saved["terminal_reason"] == reason and len(calls) == n
    assert not any(capsys.readouterr())


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("GITHUB_REF", "refs/heads/another"),
        ("EXPECTED_WIF_PROVIDER", "other"),
        ("RUNNER_ENVIRONMENT", "self-hosted"),
        ("GITHUB_WORKFLOW_SHA", "b" * 40),
        ("GITHUB_REPOSITORY_ID", "9"),
    ],
)
def test_context_drift(launcher, key, value):
    env, *_ = launcher
    with pytest.raises(m.Stop):
        m.context({**env, key: value})


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("override", "ENV_OVERRIDE"),
        ("auth_failed", "WIF_ACTION_UNAVAILABLE"),
        ("credential", "WIF_CREDENTIAL_BINDING"),
        ("cleanup", "CLEANUP_UNCERTAIN"),
    ],
)
def test_launcher_guard_and_uncertain_cleanup(launcher, monkeypatch, fault, reason):
    env, workspace, attempt, auth_file, calls, _ = launcher
    if fault == "override":
        env["HTTPS_PROXY"] = POISON
    elif fault == "auth_failed":
        env["WIF_OUTCOME"] = "failure"
    elif fault == "credential":
        doc = json.loads(auth_file.read_bytes())
        doc["token_url"] = "https://wrong.invalid/"
        auth_file.write_text(json.dumps(doc))
    else:
        monkeypatch.setattr(m, "cleanup_sdk", lambda _root: (_ for _ in ()).throw(m.Stop(reason)))
    assert not m.diagnose(env, workspace, attempt)
    assert json.loads((attempt / "receipt.json").read_bytes())["terminal_reason"] == reason
    assert not calls


@pytest.mark.parametrize(
    "value",
    [
        {"version": "3"},
        {},
        {"version": 3, "error": POISON},
        {
            "version": 1,
            "bindings": [
                {
                    "role": "roles/viewer",
                    "members": ["user:fixture"],
                    "condition": {"expression": POISON},
                }
            ],
        },
    ],
)
def test_damaged_policy_never_claims_absence(value):
    with pytest.raises(m.Stop, match="POLICY_SCHEMA_UNRESOLVED"):
        m.policy_observation(m.encoded(value))


@pytest.mark.parametrize(
    "value",
    [
        {"name": "projects/UNKNOWN/secrets/wrong/versions/1", "state": "ENABLED"},
        {"name": f"projects/{m.PROJECT}/secrets/{m.SECRET}/versions/2", "state": "ENABLED"},
        {"name": f"projects/{m.PROJECT}/secrets/{m.SECRET}/versions/1", "state": POISON},
        {
            "name": f"projects/{m.PROJECT}/secrets/{m.SECRET}/versions/1",
            "state": "ENABLED",
            "payload": POISON,
        },
    ],
)
def test_unknown_version_metadata_is_not_success(value):
    with pytest.raises(m.Stop, match="VERSION_SCHEMA_UNRESOLVED"):
        m.version_observation(m.encoded(value))


@pytest.fixture(scope="module")
def tls_pair(tmp_path_factory):
    folder = tmp_path_factory.mktemp("offline-tls")
    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-out",
            str(cert),
            "-keyout",
            str(key),
        ],
        check=True,
        capture_output=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return cert, context


@pytest.mark.parametrize(
    ("reply", "failure"),
    [
        (b"200 OK\r\nContent-Length: 2\r\n", None),
        (b"302 Found\r\nLocation: https://unreachable.invalid/\r\n", "HTTP_UNEXPECTED"),
        (b"429 Too Many Requests\r\nRetry-After: 0\r\n", "HTTP_THROTTLED"),
        (b"503 Service Unavailable\r\nRetry-After: 0\r\n", "HTTP_UNEXPECTED"),
        (b"401 Unauthorized\r\n", "HTTP_UNAUTHENTICATED"),
        (b"100 Continue\r\n", "HTTP_UNEXPECTED"),
        (b"200 OK\r\nContent-Length: 20\r\n", "RESPONSE_INCOMPLETE"),
        (b"200 OK\r\nContent-Length: 200\r\n", "RESPONSE_LIMIT"),
        (None, "TRANSPORT_UNAVAILABLE"),
    ],
)
@pytest.mark.parametrize("vector", m.METADATA, ids=lambda vector: vector[0])
def test_one_actual_wire_request_on_tls_socket_pair(tls_pair, monkeypatch, reply, failure, vector):
    cert, server_context = tls_pair
    _, method, _, path, body, _ = vector

    class UnixClient(socket.socket):
        def setsockopt(self, level, option, *args):
            if (level, option) != (socket.IPPROTO_TCP, socket.TCP_NODELAY):
                return super().setsockopt(level, option, *args)
            return None

    client, server_end = socket.socketpair()
    client = UnixClient(fileno=client.detach())
    with client, server_end:
        requests = []
        connects = []

        def connect(address, timeout, *_):
            connects.append(address)
            assert connects == [("localhost", 443)]
            client.settimeout(timeout)
            return client

        monkeypatch.setattr(socket, "create_connection", connect)
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_: pytest.fail("DNS is forbidden"))

        def server():
            server_end.settimeout(2)
            with server_context.wrap_socket(server_end, server_side=True) as tls:
                raw = b""
                while b"\r\n\r\n" not in raw:
                    chunk = tls.recv(4096)
                    if not chunk:
                        break
                    raw += chunk
                if body is not None:
                    while len(raw.split(b"\r\n\r\n", 1)[1]) < len(body):
                        chunk = tls.recv(4096)
                        if not chunk:
                            break
                        raw += chunk
                requests.append(raw)
                if reply:
                    tls.sendall(b"HTTP/1.1 " + reply + b"Content-Type: application/json\r\n\r\n{}")

        thread = Thread(target=server)
        thread.start()
        monkeypatch.setattr(m, "CA_FILE", str(cert))
        host = "localhost"
        try:
            if failure:
                with pytest.raises(m.Stop, match=failure):
                    m.wire(method, host, path, body, 100, TOKEN)
            else:
                assert m.wire(method, host, path, body, 100, TOKEN) == b"{}"
        finally:
            thread.join(timeout=3)
        assert not thread.is_alive()
        assert len(requests) == 1 and requests[0].startswith(
            f"{method} {path} HTTP/1.1\r\n".encode()
        )
        assert requests[0].split(b"\r\n\r\n", 1)[1] == (body or b"")
        assert connects == [("localhost", 443)]


def test_watchdog_caps_output_kills_and_reaps():
    assert m.watchdog(lambda: {"fixed": True}, 1) == {"fixed": True}
    with pytest.raises(m.Stop, match="WATCHDOG_TIMEOUT"):
        m.watchdog(lambda: sleep(8), 0.05)


def test_complete_workflow_allowlist_and_fixed_vectors():
    path = ROOT / ".github/workflows/diagnose-fl03-reader-secret-wif-dev.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    assert workflow["on"] == {"workflow_dispatch": ""}
    assert workflow["permissions"] == {"contents": "read"}
    assert set(workflow["jobs"]) == {"diagnose"}
    job = workflow["jobs"]["diagnose"]
    assert job["if"] == (
        "github.repository_id == '1403671867' && github.repository == 'trillionlane/tlws-mfindia'"
        " && github.ref == 'refs/heads/main' && github.run_attempt == 1"
    )
    assert job["runs-on"] == "ubuntu-24.04" and job["environment"] == "mf-data-dev"
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    steps = job["steps"]
    script = "python -I -B scripts/fl03_reader_secret_metadata.py"
    assert [(step.get("uses"), step.get("run")) for step in steps] == [
        ("actions/checkout@11d5960a326750d5838078e36cf38b85af677262", None),
        ("actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065", None),
        (None, script + " --check-source"),
        ("google-github-actions/setup-gcloud@e427ad8a34f8676edf47cf7d7925499adf3eb74f", None),
        ("google-github-actions/auth@c200f3691d83b41bf9bbd8638997a462592937ed", None),
        (None, script),
        (None, script + " --cleanup"),
        ("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", None),
    ]
    assert steps[1]["with"] == {"python-version": "3.12.13"}
    assert steps[3]["with"] == {"version": m.SDK}
    assert steps[4]["with"] == {
        "project_id": "${{ vars.GCP_PROJECT_ID }}",
        "service_account": "${{ vars.GCP_TLWS_MF_DATA_DEPLOY_SERVICE_ACCOUNT }}",
        "workload_identity_provider": "${{ vars.GCP_WORKLOAD_IDENTITY_PROVIDER }}",
        "create_credentials_file": "true",
        "export_environment_variables": "true",
        "cleanup_credentials": "true",
    }
    assert (
        steps[-1]["with"]["path"]
        == "${{ runner.temp }}/fl03-reader-secret-metadata-${{ github.run_id }}-1/receipt.json"
    )
    assert all("outputs." not in line for line in path.read_text().splitlines())
    assert [(v[1], v[2], v[3], v[4]) for v in m.METADATA] == [
        (
            "GET",
            "secretmanager.googleapis.com",
            "/v1/projects/trillionlane-dev/secrets/tlws-mf-review-read-dsn-dev:getIamPolicy?options.requestedPolicyVersion=3",
            None,
        ),
        (
            "POST",
            "cloudresourcemanager.googleapis.com",
            "/v1/projects/trillionlane-dev:getIamPolicy",
            b'{"options":{"requestedPolicyVersion":3}}',
        ),
        (
            "GET",
            "secretmanager.googleapis.com",
            "/v1/projects/trillionlane-dev/secrets/tlws-mf-review-read-dsn-dev/versions/1",
            None,
        ),
    ]
