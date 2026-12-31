"""Fresh capture envelope → compact exact pack, without the historical174 pin."""

import base64
import pytest
import prepare_tagging_systemwide_run as prep
from mfdataindia.tagging import policy, model_admission as model
from mfdataindia.tagging import systemwide_runtime as r
from test_tagging_systemwide_runtime import fixture
from test_tagging_run_authority import DB, API, enroll
from mfdataindia.tagging import run_authority as a


def case(monkeypatch, tmp_path):
    capture_dir = tmp_path / "capture"
    capture_dir.mkdir()
    db, api = DB(), API()
    enroll(monkeypatch, db, api)
    receipt = a.capture(db, api, capture_dir)
    census_raw = (capture_dir / "CENSUS.private.json").read_bytes()
    tags_raw = (capture_dir / "TAGS.private.json").read_bytes()
    receipt_raw = (capture_dir / "AUTHORITY.private.json").read_bytes()
    ready, _, _, pack, _ = fixture()
    roster = r.decode(base64.b64decode(pack["roster_raw_b64"]))
    family = "11111111-1111-4111-8111-111111111111"
    for row in roster["rows"]:
        row["family_id"] = family
    roster_raw = r.canonical(roster)
    page = dict(
        pack["pages"][0]["binding"],
        family_id=family,
        policy_version=policy.VERSION,
        text="Synthetic Fund\nQuality selection page 1.",
    )
    request = model._prepare_page(page, trusted_page_sha256=model.sha(model.canonical(page)))
    entry = dict(
        binding={k: v for k, v in page.items() if k != "text"},
        page_key=request["page_key"],
        count_raw_b64=base64.b64encode(request["count_raw"]).decode(),
        generation_raw_b64=base64.b64encode(request["generation_raw"]).decode(),
        witness_receipt_sha256="f" * 64,
    )
    eligible, witnesses = [entry["page_key"]], {entry["page_key"]: "f" * 64}
    capture = dict(
        ready["capture"],
        **{
            k: receipt[k]
            for k in (
                "dataset_version",
                "full_census_sha256",
                "family_projection_sha256",
                "tag_capture_sha256",
                "snapshot_id",
                "policy_version",
                "canonical_codes",
            )
        },
    )
    capture.update(
        authority_receipt_sha256=r.sha(receipt_raw),
        roster_sha256=r.sha(roster_raw),
        reuse_index_sha256=r.sha(prep.compact(tags_raw)),
    )
    ready.update(
        capture=capture,
        eligible_manifest_sha256=r.sha(r.canonical(eligible)),
        source_manifest_sha256=r.sha(r.canonical(eligible)),
        source_witness_manifest_sha256=r.sha(r.canonical(witnesses)),
    )
    new_pack = dict(
        capture=capture,
        roster_raw_b64=base64.b64encode(roster_raw).decode(),
        reuse_index_raw_b64=base64.b64encode(prep.compact(tags_raw)).decode(),
        pages=[entry],
        eligible_page_keys=eligible,
        source_witness_receipts=witnesses,
    )
    raw = r.canonical(new_pack)
    ready["input_pack"].update(size=len(raw), sha256=r.sha(raw))
    monkeypatch.setattr(
        prep,
        "ENROLLED_PREPARATION",
        dict(
            authority_receipt_sha256=r.sha(receipt_raw),
            eligible_manifest_sha256=ready["eligible_manifest_sha256"],
            witness_manifest_sha256=ready["source_witness_manifest_sha256"],
            excluded_canonical_codes=[],
        ),
    )
    out = tmp_path / "pack"
    out.mkdir()
    return [census_raw, tags_raw, receipt_raw, roster_raw, [entry], eligible, witnesses, ready, out]


def test_fresh_compact_pack_preserves_complete_all_plan_roster(monkeypatch, tmp_path):
    args = case(monkeypatch, tmp_path)
    raw = prep.prepare(*args)
    result = r.decode(raw)
    roster = r.decode(base64.b64decode(result["roster_raw_b64"]))
    assert {x["plan_type"] for x in roster["rows"]} == {"REGULAR", "DIRECT"}
    assert len(roster["rows"]) * 5 == result["capture"]["field_slots"]
    assert (args[-1] / "PACK_RECEIPT.json").exists()


@pytest.mark.parametrize("fault", ["receipt", "census", "queue", "family", "subset", "tag"])
def test_untrusted_or_incomplete_pack_never_written(monkeypatch, tmp_path, fault):
    args = case(monkeypatch, tmp_path)
    if fault == "receipt":
        args[2] += b" "
    elif fault == "census":
        args[0] += b" "
    elif fault == "queue":
        args[5] = []
    elif fault in ("family", "subset"):
        roster = r.decode(args[3])
        if fault == "family":
            roster["rows"][0]["family_id"] = "forged"
        else:
            roster["rows"].pop()
        args[3] = r.canonical(roster)
    else:
        args[1] += b" "
    with pytest.raises(ValueError):
        prep.prepare(*args)
    assert not list(args[-1].iterdir())


def test_unarmed_cli_no_localhost_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "ENROLLED_CAPTURE_ADAPTERS", None)
    assert prep.main(["capture", "--output", str(tmp_path)]) == 1
    assert not list(tmp_path.iterdir())


def test_pack_cli_accepts_unknown_future_generation_only_as_unarmed_draft(monkeypatch, tmp_path):
    args = case(monkeypatch, tmp_path)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    for name, raw in zip(
        [
            "CENSUS.private.json",
            "TAGS.private.json",
            "AUTHORITY.private.json",
            "ROSTER.private.json",
        ],
        args[:4],
    ):
        (inputs / name).write_bytes(raw)
    (inputs / "QUEUE.private.json").write_bytes(
        r.canonical(
            dict(pages=args[4], eligible_page_keys=args[5], source_witness_receipts=args[6])
        )
    )
    args[7]["input_pack"] = dict(generation=None, size=None, sha256=None)
    (inputs / "READY_DRAFT.private.json").write_bytes(r.canonical(args[7]))
    assert prep.main(["pack", "--inputs", str(inputs), "--output", str(args[-1])]) == 0
    assert (args[-1] / "RUN_INPUTS.private.json").exists()
    # A draft can never pass the worker READY validator.
    from test_tagging_systemwide_runtime import NOW

    with pytest.raises(ValueError):
        r.validate_ready(r.canonical(args[7]), {}, NOW)


def test_actual_capture_pack_stage_approval_worker_roundtrip(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from pathlib import Path
    from types import SimpleNamespace
    from mfdataindia.enrichment import factsheet_tagging_batch_worker as worker
    from test_stage_tagging_systemwide_private_dev import Access
    from test_tagging_batch_worker import HTTP, environment
    from test_tagging_systemwide_runtime import NOW
    import stage_tagging_systemwide_private_dev as stager

    args = case(monkeypatch, tmp_path)
    pack_raw = prep.prepare(*args)
    ready = args[7]
    p = dict(
        operation_id=ready["operation_id"],
        bucket="synthetic-bucket",
        prefix="private/" + ready["operation_id"] + "/",
        name="private/" + ready["operation_id"] + "/inputs/RUN_INPUTS.private.json",
        size=len(pack_raw),
        sha256=r.sha(pack_raw),
        identity="operator",
        transport={"source": "pinned-auth"},
    )
    access = Access(p, pack_raw, None)

    @contextmanager
    def auth():
        yield access

    monkeypatch.setattr(stager, "ENROLLED_STAGE", p)
    monkeypatch.setattr(stager, "ENROLLED_AUTHENTICATE", auth)
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir()
    staged = stager.stage(args[-1] / "RUN_INPUTS.private.json", stage_dir, auth)
    ready["input_pack"]["generation"] = staged["generation"]
    ready["qualification"].update(
        pack_sha256=r.sha(pack_raw), queue_sha256=ready["eligible_manifest_sha256"]
    )
    raw = r.canonical(ready)
    record = r.canonical(
        dict(
            format="mfdata-independent-ready-approval-v1",
            writer="admin@trillionlane.in",
            ready_sha256=r.sha(raw),
            operation_id=ready["operation_id"],
            job=ready["job"],
            window_start=ready["window_start"],
            window_end=ready["window_end"],
        )
    )
    profile = {k: ready[k] for k in ("operation_id", "job", "runtime_source_commit", "image")}
    profile.update(
        bucket="synthetic-bucket",
        prefix=p["prefix"],
        identity=worker.runner.IDENTITY,
        authority_source_sha256=r.sha(Path(a.__file__).read_bytes()),
        approval_authority={"source": "independent"},
        approval_locator={"bucket": "synthetic-authority", "name": "approval"},
        approval_selectors={"generation": "42", "size": len(record), "sha256": r.sha(record)},
        authority_policy_receipt_sha256="8" * 64,
        policy_valid_until="2026-12-30T12:30:00Z",
        pack_operator_identity="private-pack-writer",
        approval_storage_source_sha256=r.sha(Path(worker.approval_storage.__file__).read_bytes()),
        approval_writer="admin@trillionlane.in",
        operator_identity="operator",
    )

    class Authority:
        def attest(self):
            return profile["approval_authority"]

        def read_immutable(self, *args, **kw):
            return record, dict(
                profile["approval_selectors"],
                **profile["approval_locator"],
                temporaryHold=True,
                policy_receipt_sha256="8" * 64,
                policy_valid_until="2026-12-30T12:30:00Z",
            )

    monkeypatch.setattr(a, "ENROLLED_APPROVAL_AUTHORITY", Authority())
    monkeypatch.setattr(worker, "ENROLLED_PROFILE", profile)
    http = HTTP(raw, pack_raw, profile)
    monkeypatch.setattr(worker, "session", lambda: http)
    monkeypatch.setattr(
        worker.runner,
        "attached_access",
        lambda session: SimpleNamespace(email=worker.runner.IDENTITY, token="synthetic"),
    )

    class Date:
        @staticmethod
        def now(tz):
            return NOW

    monkeypatch.setattr(worker, "datetime", Date)
    result = worker.bootstrap(
        "999",
        len(raw),
        r.sha(raw),
        environment(profile),
        approval_generation="42",
        approval_size=len(record),
        approval_digest=r.sha(record),
    )
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS"
    assert result["terminal_retained"] and result["publication_permitted"] is False
    provider_calls = [
        url for method, url, _ in http.calls if method == "POST" and url.startswith(r.ENDPOINT)
    ]
    assert provider_calls == [r.ENDPOINT + ":countTokens", r.ENDPOINT + ":generateContent"]


def test_capture_cli_does_not_export_sql_or_auth_error(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(prep, "ENROLLED_CAPTURE_ADAPTERS", (object(), object()))
    monkeypatch.setattr(
        a, "capture", lambda *args: (_ for _ in ()).throw(PermissionError("private DSN/token/body"))
    )
    assert prep.main(["capture", "--output", str(tmp_path)]) == 1
    assert capsys.readouterr().out == "STOP_PREPARE_INSPECT_ONLY\n"
