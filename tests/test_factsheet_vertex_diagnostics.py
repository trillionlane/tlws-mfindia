"""Synthetic provider errors only; no credential lookup, HTTP or model calls."""

from copy import deepcopy
import hashlib
import json
from importlib.metadata import version

import pytest
from pydantic import ValidationError

from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_dev as dev
from mfdataindia.enrichment import factsheet_vertex_run as run
from test_factsheet_vertex import prepared, Response, Session

SECRET = "SYNTHETIC_SECRET_MARKER"


def provider_error():
    return {
        "error": {
            "code": 400,
            "status": "INVALID_ARGUMENT",
            "message": SECRET,
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.BadRequest",
                    "fieldViolations": [
                        {"field": "generation_config.response_schema", "description": SECRET},
                        {"field": SECRET, "description": SECRET},
                    ],
                }
            ],
        }
    }


def test_provider_array_cardinality_is_deferred_to_unchanged_local_validation():
    fields = v.schema()["properties"]["fields"]
    assert "minItems" not in fields and "maxItems" not in fields
    assert "maxItems" not in fields["items"]["properties"]["names"]
    assert "maxItems" not in fields["items"]["properties"]["evidence"]
    assert fields["items"]["required"] == [
        "field",
        "status",
        "value",
        "names",
        "raw_value",
        "unit",
        "field_date",
        "reason",
        "evidence",
    ]
    assert v.generation_config()["thinkingConfig"] == {
        "thinkingLevel": "MINIMAL",
        "includeThoughts": False,
    }


def test_real_transport_keeps_safe_400_context_without_provider_message():
    session = Session([Response(provider_error(), status=400)])
    transport = run.VertexHTTP(run.Access(run.IDENTITY, SECRET), session=session)
    with pytest.raises(run.Stop, match="REQUEST_REJECTED") as error:
        transport.call("generateContent", {})
    assert error.value.diagnostic == {
        "http_status": 400,
        "provider_status": "INVALID_ARGUMENT",
        "field_paths": ["generationConfig.responseSchema"],
        "body_state": "PARSED",
    }
    assert SECRET not in json.dumps(error.value.diagnostic)
    assert SECRET not in str(error.value) and len(session.calls) == 1


@pytest.mark.parametrize("count", [0, 5, 7])
def test_local_six_field_count_remains_strict(count):
    _, reply = prepared()
    reply["fields"] = (reply["fields"] * 2)[:count]
    with pytest.raises(ValidationError):
        v.ModelReply.model_validate_json(v.canonical(reply))


def test_local_six_distinct_fields_remain_strict():
    case, reply = prepared()
    reply["fields"][0] = deepcopy(reply["fields"][1])
    with pytest.raises(ValueError, match="SIX_DISTINCT_MODEL_FIELDS_REQUIRED"):
        v.compare_reply(case, v.canonical(reply))


@pytest.mark.parametrize("kind", ["names", "evidence", "typed-span"])
def test_local_names_and_evidence_limits_remain_strict(kind):
    _, reply = prepared()
    field = reply["fields"][0]
    if kind == "names":
        field["names"] = ["name"] * 16
    elif kind == "evidence":
        field["evidence"] = [{"page": 18, "first_line": 1, "last_line": 1, "quote": "x"}] * 9
    else:
        field["evidence"] = [{"page": True, "first_line": 1, "last_line": 1, "quote": "x"}]
    with pytest.raises(ValidationError):
        v.ModelReply.model_validate_json(v.canonical(reply))


@pytest.mark.parametrize(
    "body,state",
    [
        (b"not-json", "INVALID_JSON"),
        (b"\xff", "INVALID_JSON"),
        (b'{"error":{},"error":{"message":"SYNTHETIC_SECRET_MARKER"}}', "INVALID_JSON"),
        (b"[", "INVALID_JSON"),
        (b"[]", "INVALID_SHAPE"),
        (b'{"error":null}', "INVALID_SHAPE"),
        (b'{"error":{"status":[],"details":null}}', "PARSED"),
        (b"x" * (16384 + 1), "OVERSIZE"),
        (b"[" * 2000, "INVALID_JSON"),
    ],
)
def test_invalid_malformed_or_oversize_error_body_cannot_replace_http_cause(body, state):
    response = Response(status=400)
    reads = []

    def read(bound, **kwargs):
        reads.append((bound, kwargs))
        return body[:bound]

    response.raw.read = read
    session = Session([response])
    transport = run.VertexHTTP(run.Access(run.IDENTITY, SECRET), session=session)
    with pytest.raises(run.Stop, match="REQUEST_REJECTED") as error:
        transport.call("generateContent", {})
    assert error.value.diagnostic["body_state"] == state
    assert error.value.diagnostic["http_status"] == 400
    assert error.value.diagnostic["field_paths"] == []
    assert reads == [(run.MAX_ERROR_RESPONSE_BYTES + 1, {"decode_content": True})]
    assert SECRET not in v.canonical(error.value.diagnostic).decode()
    assert len(session.calls) == 1


@pytest.mark.parametrize("fault", ["read", "cleanup", "cleanup-stop"])
def test_error_read_or_cleanup_failure_preserves_earliest_safe_cause(fault):
    class Broken(Response):
        def __exit__(self, *args):
            if fault == "cleanup":
                raise OSError(SECRET)
            if fault == "cleanup-stop":
                raise run.Stop(SECRET)
            return False

    response = Broken(provider_error(), status=400)
    if fault == "read":

        def unreadable(*args, **kwargs):
            raise OSError(SECRET)

        response.raw.read = unreadable
    session = Session([response])
    transport = run.VertexHTTP(run.Access(run.IDENTITY, SECRET), session=session)
    with pytest.raises(run.Stop, match="REQUEST_REJECTED") as error:
        transport.call("generateContent", {})
    assert error.value.diagnostic["http_status"] == 400
    assert error.value.diagnostic["body_state"] == ("UNAVAILABLE" if fault == "read" else "PARSED")
    assert SECRET not in str(error.value) and SECRET not in repr(error.value.diagnostic)
    assert len(session.calls) == 1


def test_unknown_status_reason_paths_and_messages_never_leave_transport():
    payload = provider_error()
    payload["error"]["status"] = SECRET
    payload["error"]["details"] += [
        {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": SECRET},
        {"@type": SECRET, "fieldViolations": [{"field": SECRET}]},
    ]
    session = Session([Response(payload, status=400)])
    with pytest.raises(run.Stop) as error:
        run.VertexHTTP(run.Access(run.IDENTITY, SECRET), session=session).call(
            "generateContent", {}
        )
    assert error.value.diagnostic["provider_status"] is None
    assert error.value.diagnostic["field_paths"] == ["generationConfig.responseSchema"]
    assert set(error.value.diagnostic) == {
        "http_status",
        "provider_status",
        "field_paths",
        "body_state",
    }
    assert SECRET not in repr(error.value.diagnostic)


def test_diagnostic_field_allowlist_is_exact_deduplicated_and_copied():
    payload = provider_error()
    violations = payload["error"]["details"][0]["fieldViolations"]
    violations[:] = [{"field": field} for field in run.PROVIDER_FIELDS]
    violations.append({"field": "generationConfig.responseSchema." + SECRET})
    diagnostic = run.provider_diagnostic(Response(payload, status=400))
    expected = sorted(set(run.PROVIDER_FIELDS.values()))
    assert diagnostic["field_paths"] == expected and len(expected) == 4
    error = run.ProviderStop("REQUEST_REJECTED", diagnostic)
    diagnostic["field_paths"].append(SECRET)
    detached = error.diagnostic
    detached["field_paths"].append(SECRET)
    assert error.diagnostic["field_paths"] == expected
    assert SECRET not in repr(error.diagnostic)


@pytest.mark.parametrize("fail_stop_write", [False, True])
@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained PDF pilot requires old pinned image")
def test_actual_main_and_durable_receipt_keep_400_and_ambiguity_without_replay(
    monkeypatch, tmp_path, capsys, fail_stop_write
):
    from test_factsheet_vertex_dev import HTTP, inputs, approve, fake_wall
    from mfdataindia.enrichment import factsheet_vertex_dev as worker

    _, path, content, env, reply = inputs(monkeypatch, tmp_path)

    class ErrorHTTP(HTTP):
        def post(self, url, **kwargs):
            if url == v.ENDPOINT + ":generateContent":
                self.posts.append((url, kwargs))
                return Response(provider_error(), status=400)
            if fail_stop_write and kwargs.get("params", {}).get("name", "").endswith(
                "stopped.json"
            ):
                self.posts.append((url, kwargs))
                raise OSError(SECRET)
            return super().post(url, **kwargs)

    http = ErrorHTTP(content, reply)
    monkeypatch.setattr(run, "attached_access", lambda: run.Access(run.IDENTITY, SECRET))
    monkeypatch.setattr(run.requests, "Session", lambda: http)
    monkeypatch.setattr(worker, "process_wall", fake_wall)
    monkeypatch.setattr(worker.sys, "platform", "linux")
    args = ["execute", "--runtime", str(path), *approve(path)]
    assert worker.main(args, environment=env) == 1
    stdout = capsys.readouterr().out
    result = json.loads(stdout)
    assert result["state"] == "SUBMISSION_UNKNOWN_STOP"
    assert result["effect"] == "SUBMISSION_POSSIBLE" and result["unknown_submission_possible"]
    assert result["reason"] == "REQUEST_REJECTED" and result["rpc_submissions"] == 2
    assert result["paid_submissions"] == 1 and result["known_response_count"] == 0
    assert result["provider_diagnostic"]["http_status"] == 400
    assert result["provider_diagnostic"]["field_paths"] == ["generationConfig.responseSchema"]
    assert result.get("diagnostic_persistence_failed", False) == fail_stop_write
    assert SECRET not in stdout and result["publication"] == "NOT_ATTEMPTED"
    records = [value for name, value in http.objects.items() if name.endswith("stopped.json")]
    if not fail_stop_write:
        assert len(records) == 1
        assert json.loads(records[0])["provider_diagnostic"] == result["provider_diagnostic"]
    assert len([url for url, _ in http.posts if url.startswith(v.ENDPOINT)]) == 2
    assert worker.main(args, environment=env) == 1
    again = json.loads(capsys.readouterr().out)
    assert again["effect"] == "UNKNOWN_PRIOR_OPERATION"
    assert len([url for url, _ in http.posts if url.startswith(v.ENDPOINT)]) == 2


def test_public_projection_carries_only_the_safe_diagnostic_contract():
    diagnostic = run.provider_diagnostic(Response(provider_error(), status=400))
    result = dev.public({"reason": "REQUEST_REJECTED", "provider_diagnostic": diagnostic})
    assert result["provider_diagnostic"] == diagnostic
    assert SECRET not in json.dumps(result)


def test_rehashed_old_wire_is_not_silently_admitted_as_the_new_source_profile():
    case, _ = prepared()
    fields = case["vertex_request"]["generationConfig"]["responseSchema"]["properties"]["fields"]
    fields.update(minItems=6, maxItems=6)
    fields["items"]["properties"]["names"]["maxItems"] = 15
    fields["items"]["properties"]["evidence"]["maxItems"] = 8
    case["vertex_request_sha256"] = hashlib.sha256(v.canonical(case["vertex_request"])).hexdigest()
    with pytest.raises(ValueError, match="FIXED_PREPARED_PAYLOAD_DIFFERS"):
        v.verify_prepared(case)
