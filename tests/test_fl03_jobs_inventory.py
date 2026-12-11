"""Exact regional pagination, with provider-free transports and immutable envelopes."""

from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from test_fl03_release_package import inputs as fixture_inputs, p
from test_fl03_readonly_evidence import Auth, metadata_fake
import fl03_readonly_evidence as e
import fl03_jobs_inventory as j

inputs = fixture_inputs


def pages_fake(b, proof, pages):
    original, calls, docs = metadata_fake(b, proof)
    original_get = original.get
    urls = [j.URL] + [j.next_url(page["nextPageToken"]) for page in pages[:-1]]
    page_calls = []

    def get(url):
        if url in urls:
            calls.append(url)
            page_calls.append(url)
            page = pages[urls.index(url)]
            return 200, page if type(page) is bytes else json.dumps(page).encode()
        return original_get(url)

    original.get = get
    return original, calls, docs, page_calls


def two_pages(b):
    return [{"jobs": deepcopy(b["other_jobs"]), "nextPageToken": "opaque/+=token"},
            {"jobs": [deepcopy(b["job"])]}]


def test_original_pages_reconstruct_complete_inventory_and_bind_planner(inputs, tmp_path):
    b, proof, image = inputs
    pages = two_pages(b)
    pages[0]["provider_metadata"] = "unchanged original whitespace and tokens"
    fake, calls, _, page_calls = pages_fake(b, proof, pages)
    recorder = e.Recorder(tmp_path / "complete")
    got = e.cloud_snapshot(fake, proof, recorder, e.Window())
    inventory = got["inventory_evidence"]["jobs"]
    assert len(calls) == 8 and len(page_calls) == 2
    assert page_calls == [j.URL, j.URL + "&pageToken=opaque%2F%2B%3Dtoken"]
    assert j.validate(inventory) == b["other_jobs"] + [b["job"]]
    for number, (page, evidence) in enumerate(zip(pages, inventory["pages"]), 1):
        raw = (recorder.root / f"metadata/jobs-page-{number:03d}.raw").read_bytes()
        assert raw == json.dumps(page).encode() == evidence["raw_json"].encode()
        assert evidence["sha256"] == hashlib.sha256(raw).hexdigest()
        assert evidence["bytes"] == len(raw)
    got["database"], got["predecessor_image"] = b["database"], b["predecessor_image"]
    plan = p.prepare(got, p.fingerprint(got), proof, image)
    assert plan["baseline_sha256"] == p.fingerprint(got)


@pytest.mark.parametrize("bad", ["cycle", "duplicate", "wrong_parent", "nested_name", "non_list",
    "malformed", "duplicate_json", "token_type", "token_control", "token_oversize", "too_many_rows",
    "too_many_pages", "failed_page", "deadline", "byte_budget", "provider_error", "unreachable"])
def test_incomplete_pages_stop_without_partial_baseline_or_retry(inputs, tmp_path, monkeypatch, bad):
    b, proof, _ = inputs
    pages = two_pages(b)
    if bad == "cycle":
        pages[1]["nextPageToken"] = pages[0]["nextPageToken"]
    elif bad == "duplicate":
        pages[1]["jobs"].append(deepcopy(pages[0]["jobs"][0]))
    elif bad == "wrong_parent":
        pages[1]["jobs"][0]["name"] = "projects/other/locations/asia-south1/jobs/x"
    elif bad == "nested_name":
        pages[1]["jobs"][0]["name"] += "/child"
    elif bad == "non_list":
        pages[1]["jobs"] = {}
    elif bad == "malformed":
        pages[1] = b"not json"
    elif bad == "duplicate_json":
        pages[1] = b'{"jobs":[],"jobs":[]}'
    elif bad == "token_type":
        pages[1]["nextPageToken"] = None
    elif bad == "token_control":
        pages[1]["nextPageToken"] = "bad\ntoken"
    elif bad == "token_oversize":
        pages[1]["nextPageToken"] = "x" * 4097
    elif bad == "too_many_rows":
        pages[1]["jobs"] = [{"name": j.PARENT + f"/jobs/x{i}"} for i in range(101)]
    elif bad == "too_many_pages":
        pages = [{"jobs": [], "nextPageToken": str(i)} for i in range(j.MAX_PAGES + 1)]
    elif bad == "byte_budget":
        monkeypatch.setattr(j, "TOTAL_BYTES", 1)
    elif bad == "provider_error":
        pages[1] = {"error": {"code": 500}}
    elif bad == "unreachable":
        pages[1] = {"unreachable": [j.PARENT]}
    fake, calls, _, page_calls = pages_fake(b, proof, pages)
    original = fake.get

    def get(url):
        if bad == "deadline" and url == j.next_url(pages[0]["nextPageToken"]):
            clock[0] = 46
        status, raw = original(url)
        return (403, b"") if bad == "failed_page" and len(page_calls) == 2 else (status, raw)

    clock = [0]
    if bad == "deadline":
        monkeypatch.setattr(e, "monotonic", lambda: clock[0])
    fake.get = get
    recorder = e.Recorder(tmp_path / "stopped")
    with pytest.raises(p.ReleaseError):
        e.cloud_snapshot(fake, proof, recorder, e.Window())
    assert len(page_calls) <= j.MAX_PAGES and len(calls) == len(set(calls))
    assert not any((recorder.root / f).exists() for f in (
        "baseline.json", "manifest.json", "database/receipt.json"))


def test_transport_only_accepts_provider_issued_next_url_and_never_retries(inputs, monkeypatch, tmp_path):
    b, proof, _ = inputs
    pages = two_pages(b)
    requested = []
    raws = [json.dumps(page).encode() for page in pages]

    class Response:
        status_code, headers = 200, {"Content-Encoding": "identity"}
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def iter_content(self, _):
            yield raws[len(requested) - 1]

    class Client:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def get(self, url, **kwargs):
            requested.append(url)
            assert kwargs["allow_redirects"] is False and kwargs["timeout"] <= 20
            assert kwargs["headers"]["Accept-Encoding"] == "identity"
            return Response()

    monkeypatch.setattr(e, "session", Client)
    transport = e.Metadata(Auth(), e.Window(), proof)
    with pytest.raises(p.ReleaseError, match="ORIGIN_DIFFERS"):
        transport.get(j.next_url("invented"))
    assert requested == []
    inventory = e.jobs_snapshot(transport, e.Recorder(tmp_path / "raw"), e.Window())
    assert len(j.validate(inventory)) == len(b["other_jobs"]) + 1
    assert requested == [j.URL, j.next_url(pages[0]["nextPageToken"])]
    for url in requested:
        with pytest.raises(p.ReleaseError):
            transport.get(url)
    assert len(requested) == 2


@pytest.mark.parametrize("bad", ["hash", "bytes", "raw", "url", "status", "missing_page",
                                 "format", "unknown_field", "reordered", "parent"])
def test_offline_planner_rejects_tampered_page_provenance(inputs, tmp_path, bad):
    b, proof, image = inputs
    fake, _, _, _ = pages_fake(b, proof, two_pages(b))
    got = e.cloud_snapshot(fake, proof, e.Recorder(tmp_path / "raw"), e.Window())
    got["database"], got["predecessor_image"] = b["database"], b["predecessor_image"]
    inv = got["inventory_evidence"]["jobs"]
    page = inv["pages"][0]
    if bad == "hash":
        page["sha256"] = "0" * 64
    elif bad == "bytes":
        page["bytes"] += 1
    elif bad == "raw":
        page["raw_json"] += " "
    elif bad == "url":
        inv["pages"][1]["url"] = j.next_url("other")
    elif bad == "status":
        page["status"] = 302
    elif bad == "missing_page":
        inv["pages"].pop()
    elif bad == "format":
        inv["format"] = "unknown"
    elif bad == "unknown_field":
        inv["response"] = {"jobs": b["other_jobs"] + [b["job"]]}
    elif bad == "reordered":
        inv["pages"].reverse()
    elif bad == "parent":
        inv["parent"] = "projects/other/locations/asia-south1"
    with pytest.raises(p.ReleaseError, match="INVENTORY_INCOMPLETE"):
        p.prepare(got, p.fingerprint(got), proof, image)


def test_four_terminal_pages_allowed_and_empty_provider_envelope_preserved(tmp_path):
    pages = [{"nextPageToken": str(i)} for i in range(3)] + [{}]
    calls = []
    def get(url):
        calls.append(url)
        return 200, json.dumps(pages[len(calls) - 1]).encode()
    inventory = e.jobs_snapshot(SimpleNamespace(get=get), e.Recorder(tmp_path / "four"), e.Window())
    assert len(inventory["pages"]) == j.MAX_PAGES and j.validate(inventory) == []


@pytest.mark.parametrize("bad", ["duplicate", "failed_second_page"])
def test_collection_failure_does_not_issue_partial_baseline_or_open_db(
    inputs, tmp_path, monkeypatch, bad
):
    b, proof, image = inputs
    pages = two_pages(b)
    if bad == "duplicate":
        pages[1]["jobs"].append(deepcopy(pages[0]["jobs"][0]))
    fake, calls, _, page_calls = pages_fake(b, proof, pages)
    original = fake.get
    def get(url):
        status, raw = original(url)
        return (503, b"") if bad == "failed_second_page" and len(page_calls) == 2 else (status, raw)
    fake.get = get
    monkeypatch.setattr(e, "Metadata", lambda *_: fake)
    monkeypatch.setattr(e, "OperatorAuth", Auth)
    monkeypatch.setattr(p.release, "GitHubAPI", lambda _: proof._api)
    observations = iter(deepcopy(image["observations"]))
    monkeypatch.setattr(e, "resolve", lambda *_: next(observations))
    monkeypatch.setattr(e, "read_database", lambda *_: pytest.fail("must not reach DB"))
    root = tmp_path / "failed"
    with pytest.raises(p.ReleaseError, match="COLLECTION_STOPPED"):
        e.collect_initial(root, 123, 2, 777, 1, connect_existing=lambda: pytest.fail("no DB"))
    assert len(page_calls) == 2 and len(calls) == len(set(calls))
    failure = json.loads((root / "FAILED.json").read_bytes())
    assert failure["phase"] == "initial"
    assert failure["cause"] in ("FL03_INVENTORY_INCOMPLETE", "FL03_METADATA_UNAVAILABLE")
    assert not any((root / name).exists() for name in (
        "baseline.json", "review-plan.json", "manifest.json", "database/receipt.json"))
    assert (root / "metadata/jobs-page-001.raw").read_bytes() == json.dumps(pages[0]).encode()
    if bad == "duplicate":
        assert (root / "metadata/jobs-page-002.raw").read_bytes() == json.dumps(pages[1]).encode()


def test_forty_five_second_stream_bound_prevents_second_page(inputs, tmp_path, monkeypatch):
    b, proof, _ = inputs
    clock, calls = [0], []
    page = two_pages(b)[0]
    class Response:
        status_code, headers = 200, {"Content-Encoding": "identity"}
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def iter_content(self, _):
            yield json.dumps(page).encode()
            clock[0] = 45
            yield b" "
    class Client:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def get(self, url, **kwargs):
            calls.append(url)
            return Response()
    monkeypatch.setattr(e, "monotonic", lambda: clock[0])
    monkeypatch.setattr(e, "session", Client)
    transport = e.Metadata(Auth(), e.Window(), proof)
    recorder = e.Recorder(tmp_path / "deadline")
    with pytest.raises(p.ReleaseError, match="INVENTORY_DEADLINE"):
        e.jobs_snapshot(transport, recorder, e.Window())
    assert calls == [j.URL] and not list(recorder.root.glob("metadata/*.raw"))


def test_aggregate_byte_budget_at_boundary_and_one_byte_above(inputs, tmp_path, monkeypatch):
    b, proof, _ = inputs
    pages = two_pages(b)
    size = sum(len(json.dumps(page).encode()) for page in pages)
    for cap, okay in ((size, True), (size - 1, False)):
        monkeypatch.setattr(j, "TOTAL_BYTES", cap)
        fake, _, _, _ = pages_fake(b, proof, pages)
        recorder = e.Recorder(tmp_path / str(cap))
        if okay:
            assert len(e.jobs_snapshot(fake, recorder, e.Window())["pages"]) == 2
        else:
            with pytest.raises(p.ReleaseError, match="INVENTORY_INCOMPLETE"):
                e.jobs_snapshot(fake, recorder, e.Window())
