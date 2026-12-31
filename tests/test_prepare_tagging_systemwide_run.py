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


@pytest.mark.parametrize("joined", [False, True])
def test_actual_capture_pack_stage_approval_worker_roundtrip(monkeypatch, tmp_path, joined):
    from contextlib import contextmanager
    from pathlib import Path
    from types import SimpleNamespace
    from mfdataindia.enrichment import factsheet_tagging_batch_worker as worker
    from test_stage_tagging_systemwide_private_dev import Access
    from test_tagging_batch_worker import HTTP, environment
    from test_tagging_systemwide_runtime import NOW
    import stage_tagging_systemwide_private_dev as stager

    if joined:
        args, evidence = joined_case(monkeypatch, tmp_path)
    else:
        args, evidence = case(monkeypatch, tmp_path), {}
    pack_raw = prep.prepare(*args, **evidence)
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


def joined_case(monkeypatch, tmp_path, *, defunct=False):
    args = case(monkeypatch, tmp_path)
    census, tags, baseline = map(r.decode, args[:3])
    baseline_raw = args[2]
    old, new = baseline["dataset_version"], baseline["dataset_version"] + 1
    flags = [
        {
            "code": row["code"],
            "is_active": row["plan_type"] == "DIRECT",
            "is_defunct": defunct and row["plan_type"] == "DIRECT",
        }
        for row in census["rows"]
    ]
    status_raw = r.canonical(
        {"format": "mfdata-t8-status-projection-v1", "dataset_version": new, "rows": flags}
    )
    documents = sorted(
        (
            {"code": f["code"], "dimension": d["dimension"], "document": d}
            for f in tags["funds"]
            for d in f["assessments"]
        ),
        key=lambda x: (x["code"], x["dimension"]),
    )
    proof_raw = b"".join(r.canonical(x) + b"\n" for x in documents)
    counts = {
        "canonical_codes": len(flags),
        "nondefunct": sum(not x["is_defunct"] for x in flags),
        "defunct": sum(x["is_defunct"] for x in flags),
        "active_nondefunct": sum(x["is_active"] and not x["is_defunct"] for x in flags),
        "inactive_nondefunct": sum(not x["is_active"] and not x["is_defunct"] for x in flags),
    }
    sa = {
        "format": "mfdata-t8-status-authority-v1",
        "mode": "nav-equivalence",
        "read_only": True,
        "baseline_authority_sha256": r.sha(baseline_raw),
        "baseline_revision": census["state"],
        "actual_revision": dict(census["state"], dataset_version=new, nav_last="2026-12-31"),
        "counts": counts,
        "status_sha256": r.sha(status_raw),
        "status_bytes": len(status_raw),
        "tag_projection_proof": {
            "rows": len(documents),
            "canonical_bytes": len(proof_raw),
            "sha256": r.sha(proof_raw),
        },
        "tag_proof_kind": "SAME_TRANSACTION_FULL_DOCUMENT_DIGEST",
        "v5_tags_sha256": r.sha(args[1]),
        "selection": prep.JOIN_SELECTION,
        "old_status_equality_claimed": False,
        "pack_enrollment_authorized": False,
        "paid_execution_authorized": False,
        "publication_permitted": False,
        "baseline_nav_metadata": dict(
            dataset_version=old,
            nav_last=census["state"]["nav_last"],
            nav_first="2010-01-01",
            nav_rows=100,
            dataset_refreshed_at="2026-12-30T10:00:00Z",
        ),
        "actual_nav_metadata": dict(
            dataset_version=new,
            nav_last="2026-12-31",
            nav_first="2010-01-01",
            nav_rows=101,
            dataset_refreshed_at="2026-12-31T10:00:00Z",
        ),
    }
    sa_raw = r.canonical(sa)
    profile = dict(prep.ENROLLED_PREPARATION)
    profile["status_join"] = {
        "baseline_authority_sha256": r.sha(baseline_raw),
        "status_authority_sha256": r.sha(sa_raw),
        "status_projection_sha256": r.sha(status_raw),
        "baseline_dataset_version": old,
        "dataset_version": new,
    }
    monkeypatch.setattr(prep, "ENROLLED_PREPARATION", profile)
    composite, index_raw, observed_flags = prep.join_authority(
        args[0], args[1], baseline_raw, sa_raw, status_raw
    )
    assert observed_flags == flags
    args[2] = composite
    roster = r.decode(args[3])
    roster["dataset_version"] = new
    excluded = [x["code"] for x in flags if x["is_defunct"]]
    roster["rows"] = [x for x in roster["rows"] if x["code"] not in excluded]
    roster["excluded_canonical_codes"] = excluded
    args[3] = r.canonical(roster)
    if defunct:
        args[4], args[5], args[6] = [], [], {}
        args[7].update(
            source_page_count=0,
            eligible_page_count=0,
            source_manifest_sha256=r.sha(r.canonical([])),
            eligible_manifest_sha256=r.sha(r.canonical([])),
            source_witness_manifest_sha256=r.sha(r.canonical({})),
        )
    capture = args[7]["capture"]
    capture.update(
        dataset_version=new,
        authority_receipt_sha256=r.sha(composite),
        roster_sha256=r.sha(args[3]),
        reuse_index_sha256=r.sha(index_raw),
        roster_codes=len(roster["rows"]),
        field_slots=len(roster["rows"]) * 5,
    )
    profile.update(
        authority_receipt_sha256=r.sha(composite),
        excluded_canonical_codes=excluded,
        eligible_manifest_sha256=r.sha(r.canonical(args[5])),
        witness_manifest_sha256=r.sha(r.canonical(args[6])),
    )
    expected_pack = {
        "capture": capture,
        "roster_raw_b64": base64.b64encode(args[3]).decode(),
        "reuse_index_raw_b64": base64.b64encode(index_raw).decode(),
        "pages": args[4],
        "eligible_page_keys": args[5],
        "source_witness_receipts": args[6],
    }
    raw = r.canonical(expected_pack)
    args[7]["input_pack"].update(size=len(raw), sha256=r.sha(raw))
    evidence = dict(
        baseline_receipt_raw=baseline_raw, status_authority_raw=sa_raw, status_raw=status_raw
    )
    return args, evidence


@pytest.mark.parametrize("defunct", [False, True])
def test_joined_pack_preserves_original_bytes_and_uses_exact_current_flags(
    monkeypatch, tmp_path, defunct
):
    args, evidence = joined_case(monkeypatch, tmp_path, defunct=defunct)
    original_census, original_tags = args[:2]
    expected_index = r.decode(prep.compact(original_tags))
    raw = prep.prepare(*args, **evidence)
    pack = r.decode(raw)
    index = r.decode(base64.b64decode(pack["reuse_index_raw_b64"]))
    assert index["funds"] == expected_index["funds"] and index["capture_sha256"] == r.sha(
        original_tags
    )
    assert index["dataset_version"] == expected_index["dataset_version"] + 1
    assert args[:2] == [original_census, original_tags]
    receipt = r.decode(args[2])
    assert receipt["baseline_capture"]["dataset_version"] == expected_index["dataset_version"]
    assert receipt["status_authority"]["projection_sha256"] == r.sha(evidence["status_raw"])
    assert receipt["counts"]["inactive_nondefunct"] == 1
    roster = r.decode(base64.b64decode(pack["roster_raw_b64"]))
    assert 101 in {x["code"] for x in roster["rows"]}  # inactive is still selected
    assert roster["excluded_canonical_codes"] == ([102] if defunct else [])
    assert receipt["paid_execution_authorized"] is receipt["publication_permitted"] is False


@pytest.mark.parametrize(
    "fault",
    [
        "mode",
        "kind",
        "digest",
        "count",
        "snapshot",
        "source",
        "missing",
        "duplicate",
        "extra",
        "bool-flag",
        "version",
        "baseline",
        "live-authority",
    ],
)
def test_join_rejects_semantic_bad_status_even_with_pinned_bad_receipt(
    monkeypatch, tmp_path, fault
):
    args, evidence = joined_case(monkeypatch, tmp_path)
    sa, flags = r.decode(evidence["status_authority_raw"]), r.decode(evidence["status_raw"])
    if fault == "mode":
        sa["mode"] = "exact176"
    elif fault == "kind":
        sa["tag_proof_kind"] = "V5_CAPTURE_SAME_REVISION_METADATA_ONLY_NO_TAG_REREAD"
    elif fault == "digest":
        sa["tag_projection_proof"]["sha256"] = "0" * 64
    elif fault == "count":
        sa["counts"]["nondefunct"] = True
    elif fault == "snapshot":
        sa["v5_tags_sha256"] = "0" * 64
    elif fault == "source":
        sa["actual_revision"]["source_content_hash"] = "b" * 64
    elif fault == "missing":
        flags["rows"].pop()
    elif fault == "duplicate":
        flags["rows"][1] = flags["rows"][0]
    elif fault == "extra":
        flags["rows"].append(dict(code=999, is_active=True, is_defunct=False))
    elif fault == "bool-flag":
        flags["rows"][0]["is_active"] = 1
    elif fault == "version":
        sa["actual_revision"]["dataset_version"] += 1
    elif fault == "baseline":
        sa["baseline_authority_sha256"] = "0" * 64
    else:
        sa["pack_enrollment_authorized"] = True
    evidence["status_raw"] = r.canonical(flags)
    sa.update(status_sha256=r.sha(evidence["status_raw"]), status_bytes=len(evidence["status_raw"]))
    evidence["status_authority_raw"] = r.canonical(sa)
    profile = prep.ENROLLED_PREPARATION["status_join"]
    profile.update(
        status_authority_sha256=r.sha(evidence["status_authority_raw"]),
        status_projection_sha256=r.sha(evidence["status_raw"]),
    )
    with pytest.raises(ValueError):
        prep.prepare(*args, **evidence)
    assert not list(args[-1].iterdir())


@pytest.mark.parametrize(
    "fault",
    [
        "baseline-raw",
        "status-raw",
        "authority-raw",
        "tags-raw",
        "census-raw",
        "receipt-extra",
        "exclusions",
        "inactive-drop",
        "silent-relabel",
        "no-enrollment",
    ],
)
def test_join_input_and_projection_pins_never_self_authorize(monkeypatch, tmp_path, fault):
    args, evidence = joined_case(monkeypatch, tmp_path)
    if fault == "baseline-raw":
        evidence["baseline_receipt_raw"] += b" "
    elif fault == "status-raw":
        evidence["status_raw"] += b" "
    elif fault == "authority-raw":
        evidence["status_authority_raw"] += b" "
    elif fault == "tags-raw":
        args[1] += b" "
    elif fault == "census-raw":
        args[0] += b" "
    elif fault == "receipt-extra":
        doc = r.decode(args[2])
        doc["caller_can_enroll"] = True
        args[2] = r.canonical(doc)
        prep.ENROLLED_PREPARATION["authority_receipt_sha256"] = r.sha(args[2])
    elif fault in {"exclusions", "inactive-drop"}:
        roster = r.decode(args[3])
        if fault == "exclusions":
            roster["excluded_canonical_codes"] = [101]
        else:
            roster["rows"] = [x for x in roster["rows"] if x["code"] != 101]
        args[3] = r.canonical(roster)
    elif fault == "silent-relabel":
        tags = r.decode(args[1])
        tags["dataset_version"] += 1
        args[1] = r.canonical(tags)
    else:
        monkeypatch.setattr(prep, "ENROLLED_PREPARATION", None)
    with pytest.raises(ValueError):
        prep.prepare(*args, **evidence)
    assert not list(args[-1].iterdir())


def test_joined_cli_uses_only_profile_selected_evidence_files(monkeypatch, tmp_path):
    args, evidence = joined_case(monkeypatch, tmp_path)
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
    for name, key in [
        ("BASELINE_AUTHORITY.private.json", "baseline_receipt_raw"),
        ("STATUS_AUTHORITY.private.json", "status_authority_raw"),
        ("STATUS.private.json", "status_raw"),
    ]:
        (inputs / name).write_bytes(evidence[key])
    (inputs / "QUEUE.private.json").write_bytes(
        r.canonical(
            dict(pages=args[4], eligible_page_keys=args[5], source_witness_receipts=args[6])
        )
    )
    (inputs / "READY_DRAFT.private.json").write_bytes(r.canonical(args[7]))
    assert prep.main(["pack", "--inputs", str(inputs), "--output", str(args[-1])]) == 0
    assert (args[-1] / "RUN_INPUTS.private.json").read_bytes() == r.canonical(
        r.decode((args[-1] / "RUN_INPUTS.private.json").read_bytes())
    )


def test_legacy_single_capture_matches_frozen_40d_byte_golden(monkeypatch, tmp_path):
    # Independently measured by running admitted40d prepare and compact on case().
    args = case(monkeypatch, tmp_path)
    assert (
        r.sha(prep.compact(args[1]))
        == "7650c93cd828bd55cfb7d4a078387cf2746677393654e7a9daa9a53f9fc6e2ad"
    )
    assert (
        r.sha(prep.prepare(*args))
        == "07fe02503dc8134d0ff6ca8e1b214ceee8c5bd7231da5c487df2ea4dac229666"
    )


def test_join_wrong_baseline_snapshot_rejected_despite_repin(monkeypatch, tmp_path):
    args, evidence = joined_case(monkeypatch, tmp_path)
    base = r.decode(evidence["baseline_receipt_raw"])
    base["snapshot_id"] = "b" * 64
    evidence["baseline_receipt_raw"] = r.canonical(base)
    sa = r.decode(evidence["status_authority_raw"])
    sa["baseline_authority_sha256"] = r.sha(evidence["baseline_receipt_raw"])
    evidence["status_authority_raw"] = r.canonical(sa)
    prep.ENROLLED_PREPARATION["status_join"].update(
        baseline_authority_sha256=r.sha(evidence["baseline_receipt_raw"]),
        status_authority_sha256=r.sha(evidence["status_authority_raw"]),
    )
    with pytest.raises(ValueError, match="JOIN_BASELINE"):
        prep.prepare(*args, **evidence)
    assert not list(args[-1].iterdir())


def test_single_capture_caller_cannot_select_status_join(monkeypatch, tmp_path):
    args = case(monkeypatch, tmp_path)
    evidence = dict(baseline_receipt_raw=args[2], status_authority_raw=b"{}", status_raw=b"{}")
    with pytest.raises(ValueError, match="JOIN_MODE"):
        prep.prepare(*args, **evidence)
    with pytest.raises(ValueError, match="JOIN_UNARMED"):
        prep.join_authority(
            args[0],
            args[1],
            **{"baseline_raw": args[2], "status_authority_raw": b"{}", "status_raw": b"{}"},
        )
    assert not list(args[-1].iterdir())
