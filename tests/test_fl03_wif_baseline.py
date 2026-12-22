"""Provider-free WIF binding, single reader lease and closed preflight inventory."""

import ast
import base64
from contextlib import contextmanager
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
w = importlib.import_module("fl03_wif_baseline")
r = importlib.import_module("fl03_wif_reader")
e = importlib.import_module("fl03_readonly_evidence")
p = importlib.import_module("prepare_fl03_release")


@pytest.fixture(autouse=True)
def no_live(monkeypatch):
    import socket
    import subprocess

    def forbidden(*args, **kwargs):
        raise AssertionError("LIVE_OPERATION_FORBIDDEN")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(r.psycopg, "connect", forbidden)


def env():
    return dict(
        GITHUB_ACTIONS="true",
        GITHUB_REPOSITORY=w.REPO,
        GITHUB_REPOSITORY_ID="1403671867",
        GITHUB_REF="refs/heads/main",
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_WORKFLOW_REF=w.WORKFLOW,
        GITHUB_SHA="a" * 40,
        EXPECTED_WIF_ACCOUNT=w.DEPLOYER,
        EXPECTED_PROJECT="trillionlane-dev",
        EXPECTED_WIF_PROVIDER="projects/123/locations/global/workloadIdentityPools/existing/providers/github",
        ACTIONS_ID_TOKEN_REQUEST_URL="https://pipeline.example.invalid/id?value=1",
        ACTIONS_ID_TOKEN_REQUEST_TOKEN="SYNTHETIC_SECRET",
    )


def credential():
    value = env()
    return {
        "type": "external_account",
        "audience": "//iam.googleapis.com/" + value["EXPECTED_WIF_PROVIDER"],
        "token_url": "https://sts.googleapis.com/v1/token",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        + w.DEPLOYER
        + ":generateAccessToken",
        "credential_source": {
            "url": value["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=existing",
            "headers": {
                "Authorization": "Bearer " + value["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
            },
            "format": {"type": "json", "subject_token_field_name": "value"},
        },
    }


@pytest.mark.parametrize(
    "key,value",
    [
        ("GITHUB_ACTIONS", "false"),
        ("GITHUB_REPOSITORY", "other/repo"),
        ("GITHUB_REF", "refs/heads/other"),
        ("GITHUB_EVENT_NAME", "pull_request"),
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("GITHUB_WORKFLOW_REF", "other"),
        ("EXPECTED_WIF_ACCOUNT", r.ROLE),
        ("EXPECTED_PROJECT", "prod"),
        ("EXPECTED_WIF_PROVIDER", "bad"),
    ],
)
def test_fixed_workflow_wif(key, value):
    actual = env()
    actual[key] = value
    with pytest.raises(p.ReleaseError):
        w.contract(actual, credential())


@pytest.mark.parametrize(
    "key",
    [
        "type",
        "audience",
        "token_url",
        "service_account_impersonation_url",
        "subject_token_type",
    ],
)
def test_alternate_credential_rejected(key):
    doc = credential()
    doc[key] = "forbidden"
    with pytest.raises(p.ReleaseError):
        w.contract(env(), doc)


def test_external_file_binding_contract():
    w.contract(env(), credential())
    doc = credential()
    doc["credential_source"] = {"executable": {"command": "forbidden"}}
    with pytest.raises(p.ReleaseError):
        w.contract(env(), doc)


def secret(dsn=None):
    dsn = (
        dsn
        or "host=/cloudsql/"
        + r.INSTANCE
        + " port=5432 dbname=mfdataindia user=mfdata_verified_reader password=SYNTHETIC_SECRET sslmode=disable"
    )
    return {
        "name": r.SECRET,
        "payload": {"data": base64.b64encode(dsn.encode()).decode()},
    }


def test_secret_response_accepts_only_fixed_project_id_or_numeric_name():
    doc = secret()
    assert r.parameters(doc)["user"] == r.ROLE
    doc["name"] = r.CANONICAL_SECRET
    assert r.parameters(doc)["user"] == r.ROLE
    for name in (
        r.CANONICAL_SECRET.replace("135678656281", "999999999999"),
        r.CANONICAL_SECRET.replace("/versions/1", "/versions/2"),
        r.CANONICAL_SECRET.replace("tlws-mf-review-read-dsn-dev", "other"),
    ):
        doc["name"] = name
        with pytest.raises(p.ReleaseError, match="WIF_READER_SECRET_TARGET"):
            r.parameters(doc)


@pytest.mark.parametrize(
    "change",
    ["instance", "role", "database", "options", "passfile", "secret", "version"],
)
def test_exact_secret_role_instance(change):
    doc = secret()
    raw = base64.b64decode(doc["payload"]["data"]).decode()
    if change == "instance":
        raw = raw.replace(r.INSTANCE, "other:asia-south1:other")
    if change == "role":
        raw = raw.replace(r.ROLE, "mfdata_admin")
    if change == "database":
        raw = raw.replace("dbname=mfdataindia", "dbname=other")
    if change == "options":
        raw += " options=-crole=other"
    if change == "passfile":
        raw += " passfile=/fake/secret"
    if change == "secret":
        doc["name"] = doc["name"].replace("tlws-mf-review-read-dsn-dev", "other")
    if change == "version":
        doc["name"] = doc["name"][:-1] + "2"
    doc["payload"]["data"] = base64.b64encode(raw.encode()).decode()
    with pytest.raises(p.ReleaseError):
        r.parameters(doc)


class Connection:
    def __init__(self):
        self.autocommit = True
        self.row_factory = dict_row
        self.closed = False
        self.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)
        self.calls = []
        self.row = dict(r.EXPECTED)

    def execute(self, sql):
        self.calls.append(sql)
        assert sql in {"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY", r.IDENTITY}
        self.info.transaction_status = TransactionStatus.INTRANS
        return SimpleNamespace(fetchmany=lambda count: [self.row])

    def rollback(self):
        self.calls.append("ROLLBACK")
        self.info.transaction_status = TransactionStatus.IDLE

    def close(self):
        self.closed = True


def fake_acquire(conn):
    @contextmanager
    def acquire(auth, window, env):
        lease = SimpleNamespace(
            connection=conn, proof={"connection_attempts": 1, "proxy_attempts": 1}
        )
        try:
            yield lease
        finally:
            conn.close()
            lease.proof.update(connection_closed=True, proxy_stopped=True)

    return acquire


def test_permission_preflight_exact_connection_no_data(tmp_path):
    conn = Connection()
    recorder = e.Recorder(tmp_path / "new")
    result = r.permission_preflight(
        None, recorder, e.Window(), {}, acquire_reader=fake_acquire(conn)
    )
    assert result["state"] == "EXACT_INSTANCE_READER_PREFLIGHT_PASSED"
    assert conn.closed and conn.calls == [
        "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY",
        r.IDENTITY,
        "ROLLBACK",
    ]
    assert result["catalogue_NSE_NAV_tag_rows_read"] == 0
    assert result["transport"]["connection_attempts"] == 1


@pytest.mark.parametrize(
    "key,value",
    [
        ("database", "other"),
        ("principal", "mfdata_admin"),
        ("session", "other"),
        ("read_only", "off"),
        ("isolation", "read committed"),
        ("statement_timeout", "0"),
        ("transaction_timeout", "0"),
    ],
)
def test_preflight_bad_identity_settings_rolls_back_closes(tmp_path, key, value):
    conn = Connection()
    conn.row[key] = value
    recorder = e.Recorder(tmp_path / "new")
    with pytest.raises(p.ReleaseError):
        r.permission_preflight(
            None, recorder, e.Window(), {}, acquire_reader=fake_acquire(conn)
        )
    assert conn.closed and conn.calls[-1] == "ROLLBACK"
    assert (
        json.loads((recorder.root / "permission-preflight-stop.json").read_bytes())[
            "state"
        ]
        == "INCONCLUSIVE"
    )


def test_project_permission_or_conditional_claim_is_not_connection_proof(tmp_path):
    @contextmanager
    def fake(*args):
        yield SimpleNamespace(
            connection={
                "permissions": ["cloudsql.instances.connect"],
                "conditional": "UNKNOWN",
            },
            proof={},
        )

    recorder = e.Recorder(tmp_path / "new")
    with pytest.raises(p.ReleaseError):
        r.permission_preflight(None, recorder, e.Window(), {}, acquire_reader=fake)
    assert not (recorder.root / "permission-preflight-result.json").exists()


def test_denied_secret_has_no_proxy_or_retry(tmp_path, monkeypatch):
    seen = []
    auth = SimpleNamespace(revalidate=lambda: None)

    def denied():
        seen.append("secret")
        raise RuntimeError("SYNTHETIC_SECRET")

    auth.secret = denied
    monkeypatch.setattr(r, "proxy_path", lambda env: Path("/synthetic/pinned"))
    with pytest.raises(p.ReleaseError):
        with r.acquire(auth, e.Window(), {}):
            raise AssertionError("unreachable")
    assert seen == ["secret"]


def test_cleanup_failure_is_inconclusive(tmp_path):
    @contextmanager
    def fake(*args):
        conn = Connection()
        try:
            yield SimpleNamespace(connection=conn, proof={})
        finally:
            raise RuntimeError("SYNTHETIC_SECRET /fake/path")

    rec = e.Recorder(tmp_path / "new")
    with pytest.raises(p.ReleaseError):
        r.permission_preflight(None, rec, e.Window(), {}, acquire_reader=fake)
    assert "SYNTHETIC_SECRET" not in "".join(f.read_text() for f in rec.root.iterdir())


def test_proxy_pin_mismatch_before_secret(tmp_path, monkeypatch):
    path = tmp_path / "fl03-cloud-sql-proxy"
    path.write_bytes(b"not the pinned binary")
    path.chmod(0o700)
    with pytest.raises(p.ReleaseError):
        r.proxy_path({"RUNNER_TEMP": str(tmp_path)})


def test_preflight_has_no_collection_or_image_calls():
    source = Path(r.__file__).read_text()
    tree = ast.parse(source)
    node = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "permission_preflight"
    )
    text = ast.unparse(node)
    assert all(
        word not in text
        for word in (
            "cloud_snapshot",
            "verify_image",
            "_read_database",
            "catalogue.",
            "mf_nse.",
            "mf_tagging.",
        )
    )
    identity = ast.parse(source)
    assert " FROM " not in r.IDENTITY.upper()
    assert r.IDENTITY.count("SELECT") == 1
    assert identity is not None


def test_sql_inventory_and_legacy_workflows_preserved():
    # Hashes are pinned from the approved base; no database/content read required.
    import hashlib
    from family_query_ratification_history import FILES as RATIFIED_FILES

    repo = Path(__file__).resolve().parents[1]
    expected = {
        ".github/workflows/refresh-tags-dev.yml": "952a0bde57d9a98ee3df8eaa466d169b652c74f2f99f5023c3a2286cb7554236",
        ".github/workflows/deploy-dev.yml": "d3b707ecd9256bf95d2308cabc40167563f1e4ebb21dab5aa12fc502d6fc4d8f",
        ".github/workflows/rollout-verified-review-dev.yml": "8a383e4239a9b9dfd99d5b0836d7accc4594d229e90aa70cff6ba0ebf572624d",
    }
    for file, wanted in expected.items():
        path = repo / file
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if file in RATIFIED_FILES:
            successor, parent = RATIFIED_FILES[file]
            assert actual == successor and wanted == parent
        else:
            assert actual == wanted
    workflow = (
        repo / ".github/workflows/capture-fl03-baseline-wif-dev.yml"
    ).read_text()
    assert "schedule:" not in workflow and "environment: mf-data-dev" in workflow
    assert "--gcloud-auth" not in Path(r.__file__).read_text()


@pytest.mark.parametrize("fail_connect", [False, True])
def test_one_proxy_one_connection_no_fallback(tmp_path, monkeypatch, fail_connect):
    calls = []

    class Process:
        code = None
        stdout = SimpleNamespace(close=lambda: None)

        def poll(self):
            return self.code

        def terminate(self):
            self.code = 0
            calls.append("terminate")

        def wait(self, timeout):
            return self.code

    process = Process()

    def popen(argv, **kwargs):
        assert argv[-1] == r.INSTANCE
        assert "--credentials-file=" + str(tmp_path / "gha-creds.json") in argv
        assert "--max-connections=1" in argv and "--gcloud-auth" not in argv
        assert kwargs["env"]["GOOGLE_APPLICATION_CREDENTIALS"] == str(
            tmp_path / "gha-creds.json"
        )
        calls.append("proxy")
        return process

    def connect(**kwargs):
        calls.append("connection")
        if fail_connect:
            raise RuntimeError("SYNTHETIC_SECRET /fake/private")
        assert kwargs["user"] == r.ROLE and kwargs["dbname"] == r.DATABASE
        conn = Connection()
        conn.info.host = "127.0.0.1"
        conn.info.port = 5434
        conn.info.dbname = r.DATABASE
        conn.info.user = r.ROLE
        return conn

    monkeypatch.setattr(r.subprocess, "Popen", popen)
    monkeypatch.setattr(r.psycopg, "connect", connect)
    monkeypatch.setattr(r, "proxy_path", lambda env: tmp_path / "pinned-proxy")
    monkeypatch.setattr(r, "port", lambda: 5434)
    monkeypatch.setattr(r, "ready", lambda *args: None)
    auth = SimpleNamespace(
        revalidate=lambda: None,
        secret=secret,
        binding_hash="b" * 64,
        credential_file=tmp_path / "gha-creds.json",
    )
    if fail_connect:
        with pytest.raises(p.ReleaseError, match="WIF_READER_INCONCLUSIVE"):
            with r.acquire(auth, e.Window(), {"HOME": str(tmp_path)}):
                raise AssertionError("unreachable")
    else:
        with r.acquire(auth, e.Window(), {"HOME": str(tmp_path)}) as lease:
            assert lease.proof["connection_attempts"] == 1
        assert lease.connection.closed and lease.proof["proxy_stopped"]
    assert calls.count("proxy") == calls.count("connection") == 1
    assert calls.count("terminate") == 1


def test_credential_drift_stops_before_proxy(tmp_path, monkeypatch):
    calls = []

    def validate():
        calls.append("binding")
        if len(calls) > 1:
            raise p.ReleaseError("WIF_BINDING_DRIFT")

    monkeypatch.setattr(r, "proxy_path", lambda env: Path("/synthetic/pinned"))
    auth = SimpleNamespace(revalidate=validate, secret=secret)
    with pytest.raises(p.ReleaseError):
        with r.acquire(auth, e.Window(), {}):
            raise AssertionError("unreachable")
    assert calls == ["binding", "binding"]


def test_stale_source_stops_before_image_or_db(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "Auth", lambda env: None)
    proof = SimpleNamespace(evidence=lambda: {"source_sha": "b" * 40})
    monkeypatch.setattr(p, "verify_current_main", lambda *args: proof)
    with pytest.raises(p.ReleaseError, match="WIF_BASELINE_STOP_NO_RETRY"):
        w.collect(tmp_path / "new", env(), 1, 1, 1, 1)
    assert not (tmp_path / "new" / "manifest.json").exists()
    assert (
        json.loads((tmp_path / "new" / "STOP.json").read_text())[
            "partial_baseline_accepted"
        ]
        is False
    )


def test_preflight_dispatch_cannot_reach_collection(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "Auth", lambda env: object())

    def forbidden(*args, **kwargs):
        raise AssertionError("COLLECTION_FORBIDDEN")

    monkeypatch.setattr(w, "collect", forbidden)
    monkeypatch.setattr(p, "verify_current_main", forbidden)
    monkeypatch.setattr(e, "resolve", forbidden)
    monkeypatch.setattr(e, "cloud_snapshot", forbidden)
    seen = []
    monkeypatch.setattr(
        r, "permission_preflight", lambda *args: seen.append("identity-only")
    )
    assert (
        w.main(
            ["--operation", "permission-preflight", "--output", str(tmp_path / "new")]
        )
        == 0
    )
    assert seen == ["identity-only"]


def test_preflight_rejects_build_or_admission_arguments(tmp_path):
    assert (
        w.main(
            [
                "--operation",
                "permission-preflight",
                "--output",
                str(tmp_path / "new"),
                "--build-run",
                "1",
            ]
        )
        == 1
    )
    assert not (tmp_path / "new").exists()


def test_evidence_create_only(tmp_path):
    recorder = e.Recorder(tmp_path / "new")
    recorder.json("receipt.json", {"state": "INCONCLUSIVE"})
    with pytest.raises(FileExistsError):
        recorder.json("receipt.json", {})
    with pytest.raises(FileExistsError):
        e.Recorder(tmp_path / "new")


def test_original_projection_sql_and_transactions_byte_semantics_preserved():
    import hashlib

    source = Path(e.__file__).read_text()
    tree = ast.parse(source)
    names = {"_read_database", "read_database", "read_managed_database"}
    items = {
        node.name: ast.get_source_segment(source, node)
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    }
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name)
            and target.id in {"QUERIES", "IDENTITY", "ACCESS", "SETTINGS", "QUERY_HASH"}
            for target in node.targets
        ):
            items[node.targets[0].id] = ast.get_source_segment(source, node)
    assert (
        hashlib.sha256(
            json.dumps(items, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        == "dda6b7670173ba73cf30f5565d010b3543d5a75bb6e7b369858a7c13b69567de"
    )


@pytest.mark.parametrize("bad", ["drift", "wrong_parent", "symlink", "missing"])
def test_auth_file_binding_drift_and_missing_stop(tmp_path, bad):
    root = tmp_path / "workspace"
    root.mkdir()
    path = root / "gha-creds-test.json"
    path.write_text(json.dumps(credential()))
    path.chmod(0o600)
    actual = env()
    actual["GITHUB_WORKSPACE"] = str(root)
    auth = object.__new__(w.Auth)
    auth.env = actual
    auth.credential_file = path
    auth.binding_hash = auth.binding()
    if bad == "drift":
        doc = credential()
        doc["audience"] = "forbidden"
        path.write_text(json.dumps(doc))
    if bad == "wrong_parent":
        actual["GITHUB_WORKSPACE"] = str(tmp_path / "other")
    if bad == "symlink":
        path.unlink()
        path.symlink_to(tmp_path / "other")
    if bad == "missing":
        path.unlink()
    with pytest.raises((p.ReleaseError, FileNotFoundError)):
        auth.revalidate()


def test_reader_cleanup_even_on_context_exception(tmp_path, monkeypatch):
    # Cleanup itself is tested without any subprocess/credential invocation.
    lease = r.Lease()
    lease.connection = Connection()

    class Process:
        code = None
        stdout = SimpleNamespace(close=lambda: None)

        def poll(self):
            return self.code

        def terminate(self):
            self.code = 0

        def wait(self, timeout):
            return 0

    lease.process = Process()
    lease.cleanup()
    assert lease.proof["connection_closed"] and lease.proof["proxy_stopped"]
