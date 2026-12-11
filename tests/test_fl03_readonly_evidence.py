"""Synthetic transport tests. No credential command, cloud, database or provider IO."""

from copy import deepcopy
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest
import requests

from test_fl03_release_package import inputs as fixture_inputs, p
import fl03_readonly_evidence as e

inputs = fixture_inputs


class Auth:
    def command(self, *args):
        assert args == ("auth", "print-access-token")
        return "SYNTHETIC_SECRET_MARKER"


def metadata_fake(b, proof):
    docs = {k: b[k] for k in ("service", "iam", "job", "predecessor_revision")}
    docs["jobs"] = {
        "jobs": deepcopy(b["other_jobs"] + [b["job"]])
    }  # Raw API order is not rewritten.
    docs["schedules"] = {"jobs": deepcopy(b["schedules"])}
    urls = e.metadata_urls(proof)
    calls = []

    def get(url):
        calls.append(url)
        key = next(k for k, v in urls.items() if v == url)
        if key == "candidate_lookup":
            return 404, b""
        return 200, json.dumps(docs[key]).encode()

    return SimpleNamespace(get=get), calls, docs


def test_exact_metadata_calls_preserve_raw_envelope_and_separate_smoke(inputs, tmp_path):
    b, proof, image = inputs
    fake, calls, docs = metadata_fake(b, proof)
    recorder = e.Recorder(tmp_path / "capture")
    got = e.cloud_snapshot(fake, proof, recorder, e.Window())
    assert calls == list(e.metadata_urls(proof).values()) and len(calls) == 7
    assert ":getIamPolicy?options.requestedPolicyVersion=3" in calls[1]
    assert got["other_jobs"] == b["other_jobs"]
    assert json.loads(got["inventory_evidence"]["jobs"]["pages"][0]["raw_json"]) == docs["jobs"]
    assert json.loads((recorder.root / "metadata/jobs-page-001.raw").read_bytes()) == docs["jobs"]
    got["database"], got["predecessor_image"] = b["database"], b["predecessor_image"]
    p.validate_snapshot(got, p.candidate_name(proof.evidence()["source_sha"]))
    plan = p.prepare(got, p.fingerprint(got), proof, image)
    assert plan["baseline_sha256"] == p.fingerprint(got)


@pytest.mark.parametrize(
    "bad",
    [
        "pagination",
        "duplicate",
        "other_region",
        "smoke_drift",
        "iam_etag",
        "iam_condition",
        "collision",
        "403",
    ],
)
def test_incomplete_or_drifted_metadata_stops_without_retry(inputs, tmp_path, bad):
    b, proof, _ = inputs
    fake, calls, docs = metadata_fake(b, proof)
    if bad == "pagination":
        docs["schedules"]["nextPageToken"] = "another-page"
    elif bad == "duplicate":
        docs["jobs"]["jobs"].append(deepcopy(docs["jobs"]["jobs"][0]))
    elif bad == "other_region":
        docs["schedules"]["jobs"][0]["name"] = "projects/other/locations/other/jobs/x"
    elif bad == "smoke_drift":
        docs["jobs"]["jobs"][-1]["etag"] = "changed"
    elif bad == "iam_etag":
        docs["iam"] = {k: v for k, v in docs["iam"].items() if k != "etag"}
    elif bad == "iam_condition":
        docs["iam"] = {"etag": "x", "version": 1, "bindings": [{"condition": {}, "role": "x"}]}
    old = fake.get

    def get(url):
        status, raw = old(url)
        if bad == "collision" and status == 404:
            return 200, b"{}"
        if bad == "403":
            return 403, b""
        return status, raw

    fake.get = get
    with pytest.raises(p.ReleaseError):
        e.cloud_snapshot(fake, proof, e.Recorder(tmp_path / "capture"), e.Window())
    assert len(calls) == len(set(calls)) <= 7


def install_registry(monkeypatch, observation, *, change=None):
    raws = {k: observation[k].encode() for k in ("index_json", "platform_json", "config_json")}
    index_digest = "sha256:" + e.hashlib.sha256(raws["index_json"]).hexdigest()
    requests_seen = []

    def send(self, request, **kwargs):
        requests_seen.append(request)
        i = len(requests_seen) - 1
        keys = ["index_json", "platform_json", "config_json"]
        raw = raws[keys[i]]
        response = requests.Response()
        response.status_code, response._content, response._content_consumed = 200, raw, True
        response.headers = {
            "Content-Type": [
                "application/vnd.oci.image.index.v1+json",
                "application/vnd.oci.image.manifest.v1+json",
                "application/octet-stream",
            ][i],
            "Set-Cookie": "SYNTHETIC_SECRET_MARKER",
        }
        assert request.url.startswith("https://asia-south1-docker.pkg.dev/v2/")
        assert request.headers["Accept-Encoding"] == "identity"
        assert kwargs["stream"] and kwargs["allow_redirects"] is False
        if change:
            change(i, response)
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    return index_digest, requests_seen


def test_existing_authenticated_resolver_records_original_bytes_and_safe_headers(
    inputs, tmp_path, monkeypatch
):
    _, proof, image = inputs
    observation = deepcopy(image["observations"][0])
    observation["index_json"] += "\n"
    digest, calls = install_registry(monkeypatch, observation)
    recorder = e.Recorder(tmp_path / "oci")
    got = e.resolve(
        p.REGISTRY + "@" + digest,
        proof.evidence()["source_sha"],
        recorder,
        "candidate/1",
        Auth(),
        e.Window(),
    )
    assert len(calls) == 3 and got["index_json"] == observation["index_json"]
    assert got["manifest_digest"] == digest
    assert (recorder.root / "candidate/1/index_json.raw").read_bytes() == observation[
        "index_json"
    ].encode()
    assert all(
        "SYNTHETIC_SECRET_MARKER" not in f.read_text()
        for f in recorder.root.rglob("*")
        if f.is_file()
    )
    assert all(f.stat().st_mode & 0o777 == 0o600 for f in recorder.root.rglob("*") if f.is_file())


@pytest.mark.parametrize(
    "bad",
    [
        "digest",
        "content_type",
        "header_digest",
        "redirect",
        "oversize",
        "source",
        "descriptor",
        "duplicate",
    ],
)
def test_raw_oci_substitutions_stop_without_retry(inputs, tmp_path, monkeypatch, bad):
    _, proof, image = inputs
    obs = deepcopy(image["observations"][0])
    if bad == "descriptor":
        doc = json.loads(obs["index_json"])
        doc["manifests"][0]["size"] += 1
        obs["index_json"] = json.dumps(doc)
    if bad == "duplicate":
        obs["index_json"] = obs["index_json"].replace(
            '"schemaVersion":2', '"schemaVersion":2,"schemaVersion":2'
        )

    def change(i, response):
        if i == 0:
            if bad == "digest":
                response._content += b" "
            if bad == "content_type":
                response.headers["Content-Type"] = "text/html"
            if bad == "header_digest":
                response.headers["Docker-Content-Digest"] = "sha256:" + "0" * 64
            if bad == "redirect":
                response.status_code = 302
            if bad == "oversize":
                response._content = b"x" * (1024 * 1024 + 1)

    digest, calls = install_registry(monkeypatch, obs, change=change)
    with pytest.raises((p.ReleaseError, ValueError)):
        e.resolve(
            p.REGISTRY + "@" + digest,
            "f" * 40 if bad == "source" else proof.evidence()["source_sha"],
            e.Recorder(tmp_path / "bad"),
            "candidate/1",
            Auth(),
            e.Window(),
        )
    assert len(calls) <= 3


def test_recording_is_create_only_and_never_resumes(tmp_path):
    root = tmp_path / "new"
    rec = e.Recorder(root)
    rec.write("x.raw", b"original")
    with pytest.raises(FileExistsError):
        rec.write("x.raw", b"changed")
    with pytest.raises(FileExistsError):
        e.Recorder(root)
    with pytest.raises(p.ReleaseError):
        rec.write("../escape.raw", b"bad")
    assert (root / "x.raw").read_bytes() == b"original"
    assert json.loads(e.raw_json(Decimal("1.2300"))) == {"type": "Decimal", "value": "1.2300"}
    with pytest.raises(p.ReleaseError):
        e.raw_json(1.23)


def test_metadata_client_rejects_unreviewed_url_before_auth(inputs, monkeypatch):
    proof = inputs[1]

    class NoAuth:
        def command(self, *_):
            pytest.fail("must not authenticate arbitrary URL")

    with pytest.raises(p.ReleaseError, match="ORIGIN"):
        e.Metadata(NoAuth(), e.Window(), proof).get("https://example.invalid/")


def test_auth_is_restricted_and_cached_without_secret_output(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="PRIVATE_FAKE_TOKEN", stderr="")

    monkeypatch.setattr(e.subprocess, "run", run)
    auth = e.OperatorAuth()
    with pytest.raises(p.ReleaseError):
        auth.command("run", "deploy")
    assert auth.command("auth", "print-access-token") == auth.command("auth", "print-access-token")
    assert len(calls) == 1 and "--configuration=codex-dev-observer" in calls[0]


def test_projection_content_is_required_and_controls_never_inferred(inputs):
    b, _, _ = inputs
    b["database"]["controls"]["mf_tagging.head"] = "UNCHANGED"
    with pytest.raises(p.ReleaseError, match="DATABASE_BASELINE"):
        p.validate_snapshot(b, p.CANDIDATE)
    assert not any(control in sql for sql, _ in e.QUERIES.values() for control in e.CONTROLS)
    assert "mf.source_snapshot_runs" not in e.ACCESS


def test_collectors_bind_real_consumer_and_reject_same_etag_db_drift(inputs, tmp_path, monkeypatch):
    b, proof, image = inputs
    metadata, _, _ = metadata_fake(b, proof)
    monkeypatch.setattr(p.release, "GitHubAPI", lambda token: proof._api)
    monkeypatch.setattr(e, "OperatorAuth", Auth)
    monkeypatch.setattr(e, "Metadata", lambda *_: metadata)
    observations = iter(deepcopy(image["observations"]))

    def resolve(ref, source, recorder, prefix, *_):
        if prefix == "oci/predecessor":
            return b["predecessor_image"]
        if prefix == "oci/candidate/final":
            return image["observations"][0]
        return next(observations)

    monkeypatch.setattr(e, "resolve", resolve)

    def read(conn, snapshot, recorder, window):
        return deepcopy(b["database"]), p.utcnow()

    monkeypatch.setattr(e, "read_database", read)
    bundle = e.collect_initial(
        tmp_path / "initial", 123, 2, 777, 1, connect_existing=lambda: object()
    )
    assert type(bundle.proof) is p.VerifiedMain
    request = e.before_submission(
        bundle,
        tmp_path / "before",
        reviewed_plan_sha256=p.fingerprint(bundle.plan),
        connect_existing=lambda: object(),
    )
    assert request["body"]["etag"] == b["service"]["etag"] and "traffic" not in request["body"]
    changed = deepcopy(b["database"])
    changed["nav"]["new_drift"] = True
    monkeypatch.setattr(e, "read_database", lambda *_: (changed, p.utcnow()))
    with pytest.raises(p.ReleaseError, match="COLLECTION_STOPPED"):
        e.before_submission(
            bundle,
            tmp_path / "drift",
            reviewed_plan_sha256=p.fingerprint(bundle.plan),
            connect_existing=lambda: object(),
        )
    fail = json.loads((tmp_path / "drift/FAILED.json").read_text())
    assert fail["cause"] == "FL03_PRESERVATION_DIFFERS"
    assert not (tmp_path / "drift/manifest.json").exists()


def test_final_receipt_expiry_stops_without_refresh(inputs, tmp_path, monkeypatch):
    # The existing submission gate rejects serialized context before any provider IO.
    with pytest.raises(p.ReleaseError, match="TRUSTED_CONSUMER"):
        e.before_submission(
            SimpleNamespace(proof=inputs[1].evidence()),
            tmp_path / "x",
            reviewed_plan_sha256="0" * 64,
            connect_existing=lambda: pytest.fail(),
        )
    window = e.Window()
    monkeypatch.setattr(e, "monotonic", lambda: window.started + 151)
    with pytest.raises(p.ReleaseError, match="DEADLINE"):
        window.remaining()


def test_invalid_existing_transport_closes_before_sql(inputs, tmp_path):
    class Bad:
        info = SimpleNamespace(host="127.0.0.1", dbname=e.DATABASE, user=e.ROLE)
        closed = False

        def close(self):
            self.closed = True

        def execute(self, *_):
            pytest.fail("no SQL on unbound transport")

    connection = Bad()
    with pytest.raises(p.ReleaseError, match="TRANSPORT_REQUIRED"):
        e.read_database(connection, inputs[0], e.Recorder(tmp_path / "db"), e.Window())
    assert connection.closed


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def __iter__(self):
        return iter(self.rows)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Connection:
    def __init__(self, fault=None):
        self.fault, self.closed, self.autocommit = fault, False, True
        self.row_factory = e.dict_row
        self.info = SimpleNamespace(
            host="/cloudsql/" + e.INSTANCE,
            dbname=e.DATABASE,
            user=e.ROLE,
            transaction_status=e.TransactionStatus.IDLE,
        )
        self.calls, self.summary_reads = [], 0

    def execute(self, statement):
        self.calls.append(statement)
        if statement.startswith("BEGIN"):
            self.info.transaction_status = e.TransactionStatus.INTRANS
            return Cursor([])
        if statement == "ROLLBACK":
            self.info.transaction_status = e.TransactionStatus.IDLE
            return Cursor([])
        if statement.startswith("SET LOCAL"):
            return Cursor([])
        if statement == e.IDENTITY:
            now = p.utcnow()
            row = dict(
                database=e.DATABASE,
                principal=e.ROLE,
                session=e.ROLE,
                read_only="on",
                isolation="repeatable read",
                statement_timeout="5s",
                lock_timeout="1s",
                transaction_timeout="15s",
                timezone="UTC",
                search_path="pg_catalog",
                snapshot="fixture",
                transaction_started_at=now,
                observed_at=now,
                session_started_at=now,
                membership_count=0,
                role_flags={
                    k: False
                    for k in ("super", "createdb", "createrole", "replication", "bypassrls")
                },
            )
            if self.fault == "role":
                row["role_flags"]["createdb"] = True
            return Cursor([row])
        if statement == e.ACCESS:
            return Cursor(
                [dict(name=n, oid=i + 1, readable=True) for i, n in enumerate(e.REQUIRED_RELATIONS)]
            )
        if statement == e.QUERIES["summary"][0]:
            self.summary_reads += 1
            return Cursor(
                [
                    dict(
                        dataset_version=2
                        if self.fault == "drift" and self.summary_reads == 3
                        else 1,
                        source_content_hash="a" * 64,
                        nav_rows=1,
                        nav_first=None,
                        nav_last=None,
                    )
                ]
            )
        if statement == e.QUERIES["nse"][0]:
            return Cursor([{"pair_consistent": True}])
        if statement == e.QUERIES["tags"][0]:
            return Cursor(
                [
                    dict(
                        assessment_rows=1,
                        snapshot_count=1,
                        invalid_snapshot_rows=0,
                        first_snapshot_id="a" * 64,
                        last_snapshot_id="a" * 64,
                    )
                ]
            )
        if statement == e.QUERIES["definitions"][0] and self.fault == "late":
            raise RuntimeError("SYNTHETIC_SECRET_MARKER")
        return Cursor([])

    def close(self):
        if self.fault == "cleanup":
            raise RuntimeError("SYNTHETIC_SECRET_MARKER")
        self.closed = True


def test_projection_receipt_only_succeeds_after_cleanup_and_preserves_unknown_controls(
    inputs, tmp_path
):
    b = deepcopy(inputs[0])
    b["service"]["template"]["volumes"].append({"cloudSqlInstance": {"instances": [e.INSTANCE]}})
    conn = Connection()
    content, _ = e.read_database(conn, b, e.Recorder(tmp_path / "receipt"), e.Window())
    assert conn.closed and conn.calls.count("ROLLBACK") == 2
    assert content["controls"] == {n: "NOT_OBSERVED" for n in e.CONTROLS}
    receipt = json.loads((tmp_path / "receipt/database/receipt.json").read_text())
    assert receipt["provenance"]["connection_closed"] is True
    assert receipt["content_sha256"] == p.fingerprint(content)
    assert all(
        type(v["elapsed_microseconds"]) is int for v in receipt["provenance"]["timings"].values()
    )
    assert not any("COMMIT" in command for command in conn.calls)


@pytest.mark.parametrize("fault", ["role", "drift", "late", "cleanup"])
def test_failed_db_capture_never_emits_success_or_reconnects(inputs, tmp_path, fault):
    b = deepcopy(inputs[0])
    b["service"]["template"]["volumes"].append({"cloudSqlInstance": {"instances": [e.INSTANCE]}})
    conn = Connection(fault)
    with pytest.raises((p.ReleaseError, RuntimeError)):
        e.read_database(conn, b, e.Recorder(tmp_path / "failed"), e.Window())
    assert not (tmp_path / "failed/database/receipt.json").exists()
    assert conn.closed or fault == "cleanup"


@pytest.mark.parametrize("key,size,accepted", [
    ("jobs", 8744393, True),
    ("jobs", 9 * 1024 * 1024, True),
    ("jobs", 9 * 1024 * 1024 + 1, False),
    ("schedules", 4 * 1024 * 1024, True),
    ("schedules", 4 * 1024 * 1024 + 1, False),
    ("service", 4 * 1024 * 1024 + 1, False),
])
def test_measured_run_inventory_cap_is_exact_endpoint_bounded(inputs, monkeypatch, key, size, accepted):
    proof = inputs[1]
    seen = []

    class Response:
        status_code = 200
        headers = {"Content-Encoding": "identity"}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def iter_content(self, chunk_size):
            remaining = size
            while remaining:
                count = min(chunk_size, remaining)
                yield b"x" * count
                remaining -= count

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def get(self, url, **kwargs):
            seen.append(url)
            assert kwargs["allow_redirects"] is False and kwargs["stream"]
            return Response()

    monkeypatch.setattr(e, "session", Client)
    metadata = e.Metadata(Auth(), e.Window(), proof)
    url = e.metadata_urls(proof)[key]
    if accepted:
        status, raw = metadata.get(url)
        assert status == 200 and len(raw) == size
    else:
        with pytest.raises(p.ReleaseError, match="RESPONSE_TOO_LARGE"):
            metadata.get(url)
    assert seen == [url]
    assert metadata.limits[e.metadata_urls(proof)["schedules"]] == 4 * 1024 * 1024


def test_large_complete_inventory_preserves_raw_envelope_and_terminal_page_checks(inputs, tmp_path):
    b, proof, image = inputs
    fake, _, docs = metadata_fake(b, proof)
    docs["jobs"]["provider_metadata"] = "x" * (8 * 1024 * 1024)
    recorder = e.Recorder(tmp_path / "complete")
    result = e.cloud_snapshot(fake, proof, recorder, e.Window())
    original = (recorder.root / "metadata/jobs-page-001.raw").read_bytes()
    assert e.METADATA_RESPONSE_LIMIT < len(original) <= e.RUN_JOBS_RESPONSE_LIMIT
    assert json.loads(original) == docs["jobs"] == json.loads(result["inventory_evidence"]["jobs"]["pages"][0]["raw_json"])
    result["database"], result["predecessor_image"] = b["database"], b["predecessor_image"]
    p.prepare(result, p.fingerprint(result), proof, image)
    docs["schedules"]["nextPageToken"] = "still-not-allowed"
    with pytest.raises(p.ReleaseError, match="INVENTORY_INCOMPLETE"):
        e.cloud_snapshot(fake, proof, e.Recorder(tmp_path / "paged"), e.Window())


@pytest.mark.parametrize("suffix", ["&pageToken=other", "&other=1", "/other", "&pageSize=100"])
def test_alternate_inventory_url_cannot_obtain_larger_allowance(inputs, suffix):
    proof = inputs[1]

    class DenyAuth:
        def command(self, *_):
            pytest.fail("alternate URL must be denied before authentication")

    with pytest.raises(p.ReleaseError, match="ORIGIN_DIFFERS"):
        e.Metadata(DenyAuth(), e.Window(), proof).get(e.metadata_urls(proof)["jobs"] + suffix)


def test_oversize_stream_never_retries_or_persists_partial_body_or_success(inputs, tmp_path, monkeypatch):
    b, proof, image = inputs
    docs = {e.metadata_urls(proof)[k]: json.dumps(b[k]).encode() for k in ("service", "iam", "job")}
    target = e.metadata_urls(proof)["jobs"]
    calls, yielded = [], []
    marker = b"PRIVATE_PROVIDER_BODY_NEVER_RETAIN"

    class Response:
        status_code, headers = 200, {"Content-Encoding": "identity"}

        def __init__(self, url):
            self.url = url

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def iter_content(self, chunk_size):
            if self.url != target:
                yield docs[self.url]
                return
            remaining = e.RUN_JOBS_RESPONSE_LIMIT + 1
            while remaining:
                size = min(chunk_size, remaining)
                yielded.append(size)
                yield (marker * (size // len(marker) + 1))[:size]
                remaining -= size

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def get(self, url, **kwargs):
            calls.append(url)
            assert kwargs["allow_redirects"] is False and kwargs["timeout"] <= 20
            return Response(url)

    monkeypatch.setattr(p.release, "GitHubAPI", lambda token: proof._api)
    monkeypatch.setattr(e, "OperatorAuth", Auth)
    monkeypatch.setattr(e, "session", Client)
    observations = iter(deepcopy(image["observations"]))
    monkeypatch.setattr(e, "resolve", lambda *_: next(observations))
    directory = tmp_path / "oversize"
    with pytest.raises(p.ReleaseError, match="COLLECTION_STOPPED"):
        e.collect_initial(directory, 123, 2, 777, 1, connect_existing=lambda: pytest.fail("no DB"))
    assert len(calls) == len(set(calls)) == 4 and calls[-1] == target
    assert sum(yielded) == e.RUN_JOBS_RESPONSE_LIMIT + 1
    assert json.loads((directory / "FAILED.json").read_bytes())["cause"] == "FL03_RESPONSE_TOO_LARGE"
    assert not (directory / "metadata/jobs-page-001.raw").exists()
    assert not any((directory / n).exists() for n in ("manifest.json", "baseline.json", "database/receipt.json"))
    assert all(marker not in file.read_bytes() for file in directory.rglob("*") if file.is_file())
