"""Original Scheduler pages, closed parent/origin and no incomplete success."""

import hashlib
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
j = importlib.import_module("fl03_scheduler_inventory")
w = importlib.import_module("fl03_wif_baseline")
e = importlib.import_module("fl03_readonly_evidence")


def page(name, token=""):
    value = {"jobs": [{"name": j.PARENT + "/jobs/" + name}]}
    if token:
        value["nextPageToken"] = token
    return json.dumps(value).encode()


def fake(pages):
    calls = []

    def get(url):
        calls.append(url)
        return 200, pages[len(calls) - 1]

    return SimpleNamespace(scheduler_get=get), calls


def test_two_original_pages_reconstruct(tmp_path):
    raw = [page("one", "opaque/+="), page("two")]
    metadata, calls = fake(raw)
    recorder = e.Recorder(tmp_path / "new")
    inventory = w.schedules(metadata, recorder, e.Window())
    rows = j.validate(inventory)
    assert len(rows) == 2 and len(calls) == 2
    assert calls == [j.URL, j.next_url("opaque/+=")]
    for index, data in enumerate(raw):
        assert (recorder.root / f"scheduler/page-{index}.raw").read_bytes() == data
        assert inventory["pages"][index]["sha256"] == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    "bad",
    [
        "cycle",
        "duplicate",
        "wrong_parent",
        "malformed",
        "error",
        "unreachable",
        "nested",
        "token",
        "oversize",
        "pages",
        "status",
        "time",
        "total",
    ],
)
def test_incomplete_fail_closed(tmp_path, monkeypatch, bad):
    pages = [page("one", "next"), page("two")]
    if bad == "cycle":
        pages[1] = page("two", "next")
    if bad == "duplicate":
        pages[1] = page("one")
    if bad == "wrong_parent":
        pages[1] = b'{"jobs":[{"name":"projects/other/locations/asia-south1/jobs/x"}]}'
    if bad == "malformed":
        pages[1] = b"{bad"
    if bad == "error":
        pages[1] = b'{"error":{}}'
    if bad == "unreachable":
        pages[1] = b'{"unreachable":["region"]}'
    if bad == "nested":
        pages[1] = page("nested/name")
    if bad == "token":
        pages[1] = b'{"nextPageToken":true}'
    if bad == "oversize":
        pages[1] = b" " * (j.PAGE_BYTES + 1)
    if bad == "pages":
        pages = [page(str(n), "token" + str(n)) for n in range(4)]
    if bad == "total":
        monkeypatch.setattr(j, "TOTAL_BYTES", len(pages[0]))
    metadata, calls = fake(pages)
    if bad == "status":
        metadata.scheduler_get = lambda url: (403, b"")
    if bad == "time":
        ticks = iter([0, 46])
        monkeypatch.setattr(w, "monotonic", lambda: next(ticks))
    recorder = e.Recorder(tmp_path / "new")
    with pytest.raises((j.InventoryError, e.p.ReleaseError, ValueError)):
        w.schedules(metadata, recorder, e.Window())
    assert len(calls) <= 4
    assert not (recorder.root / "manifest.json").exists()


def test_exact_page_bound_and_plus_one():
    base = page("one")
    raw = base + b" " * (j.PAGE_BYTES - len(base))
    assert len(j.page(raw)[0]) == 1
    with pytest.raises(j.InventoryError):
        j.page(raw + b" ")


def test_tampered_page_hash_rejected(tmp_path):
    metadata, _ = fake([page("one")])
    inventory = w.schedules(metadata, e.Recorder(tmp_path / "new"), e.Window())
    inventory["pages"][0]["sha256"] = "0" * 64
    with pytest.raises(j.InventoryError):
        j.validate(inventory)


def test_scheduler_cannot_use_jobs_9mib_allowance():
    assert j.PAGE_BYTES == 4 * 1024 * 1024
    jobs = importlib.import_module("fl03_jobs_inventory")
    assert jobs.PAGE_BYTES == 9 * 1024 * 1024
    with pytest.raises(j.InventoryError):
        j.page(page("one") + b" " * (4 * 1024 * 1024))
