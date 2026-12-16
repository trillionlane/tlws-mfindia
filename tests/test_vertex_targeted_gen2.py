"""Closed observed GEN2 shape; real three-consumer gates with synthetic transport."""

import copy
from datetime import datetime, timezone

import pytest
from test_vertex_targeted_setup import recipe, s
import operate_vertex_targeted_dev as operator


REQUEST = "b0fa8de546ee7d7f32fe999911d11a587a6fffd831f0228449fedc9d5581fc7e"
ACTUAL = "967685db9bf1945682b4f2b386b9da851e373d3a1f7b122dfe7be482d36912e8"


def observed():
    r = recipe("create-job")
    m, template = r["manifest"], r["job_template"]
    m["operation"] = "op-amcreader-targeted-20261216b"
    m["source_commit"] = "c2f319d4d15c6af2762a6fc9df0bb4906698b814"
    m["image"] = dict(
        index="2dd0d789f598f9aa68c8d443e8362f61fea09d3ecc9b4cad9dba28f80922f9cd",
        platform="cf46cbff388d1f85c579c165f2eefd7cfffc705f1a22e516d75bb43a0ad91004",
        config="8afa2bc81539cad852627cdc98c7a8e5a64b237e9211193ee32123881929bf86",
    )
    prefix = "amc-reader-vertex/targeted-v1/" + m["operation"] + "/"
    image = "asia-south1-docker.pkg.dev/" + s.i.REPO + "@sha256:" + m["image"]["index"]
    task = template["template"]
    task["containers"][0]["image"] = image
    task["containers"][0]["env"] = [
        dict(name="DEPLOYMENT_GIT_SHA", value=m["source_commit"]),
        dict(name="MFDATA_VERTEX_IMAGE", value=image),
    ]
    global REQUEST, ACTUAL
    REQUEST = s.digest(s.i.canonical(template))
    task["executionEnvironment"] = "EXECUTION_ENVIRONMENT_GEN2"
    ACTUAL = s.digest(s.i.canonical(template))
    m.update(job_template_sha256=ACTUAL, job_uid="fixture-uid", job_etag="fixture-etag")
    return m, prefix, template


def test_original_request_and_observed_readback_require_their_own_pins(tmp_path):
    m, prefix, template = observed()
    original = copy.deepcopy(template)
    original["template"].pop("executionEnvironment")
    m["job_template_sha256"] = REQUEST
    s.validate_template(original, m, prefix)
    with pytest.raises(s.i.Stop, match="JOB_SCOPE"):
        s.validate_template(original, m, prefix, readback=True)
    with pytest.raises(s.i.Stop, match="JOB_PIN"):
        s.validate_template(template, m, prefix, readback=True)
    m["job_template_sha256"] = ACTUAL
    s.validate_template(template, m, prefix, readback=True)
    job = dict(
        name=s.i.JOB,
        uid=m["job_uid"],
        etag=m["job_etag"],
        terminalCondition=dict(type="Ready", state="CONDITION_SUCCEEDED"),
        template=template,
    )
    calls = []

    class Cloud:
        def request(self, method, url):
            calls.append((method, url))
            return job

    result = s.job_readback(Cloud(), m, prefix, tmp_path)
    assert calls == [("GET", s.JOB_URL)]
    assert result["template_sha256"] == ACTUAL
    assert template["template"]["executionEnvironment"] == "EXECUTION_ENVIRONMENT_GEN2"
    m["job_template_sha256"] = ACTUAL
    with pytest.raises(s.i.Stop, match="JOB_SCOPE"):
        s.validate_template(template, m, prefix)
    s.validate_template(template, m, prefix, readback=True)
    s.validate_template(
        original, m, prefix
    )  # CREATE full bytes bound by protected recipe, not observed hash


@pytest.mark.parametrize("change", ["GEN1", "GEN3", "UNSPECIFIED", "extra", "timeout", "enum_null"])
def test_setup_rejects_every_other_gen2_shape_even_with_self_hash(change):
    m, prefix, template = observed()
    task = template["template"]
    if change == "extra":
        task["unreviewed"] = True
    elif change == "timeout":
        task["timeout"] = "1501s"
    elif change == "enum_null":
        task["executionEnvironment"] = None
    else:
        task["executionEnvironment"] = "EXECUTION_ENVIRONMENT_" + change
    m["job_template_sha256"] = s.digest(s.i.canonical(template))
    with pytest.raises(s.i.Stop):
        s.validate_template(template, m, prefix, readback=True)


class AfterJobGuards(Exception):
    pass


@pytest.mark.parametrize("consumer", ["inspector", "launcher"])
@pytest.mark.parametrize("drift", [None, "GEN1", "extra", "stale_pin"])
def test_actual_read_consumers_keep_exact_approved_actual_pin(consumer, drift, monkeypatch):
    monkeypatch.setattr(operator, "execution_image", lambda ready: ready["image"])
    m, prefix, template = observed()
    if drift == "GEN1":
        template["template"]["executionEnvironment"] = "EXECUTION_ENVIRONMENT_GEN1"
    elif drift == "extra":
        template["template"]["unreviewed"] = True
    if drift == "stale_pin":
        m["job_template_sha256"] = REQUEST
    job = dict(
        name=s.i.JOB,
        uid=m["job_uid"],
        etag=m["job_etag"],
        terminalCondition=dict(type="Ready", state="CONDITION_SUCCEEDED"),
        template=template,
    )
    calls = []
    if consumer == "inspector":
        reader = s.i.Inspector(m, prefix, "post", None, "unused-fixture-token")

        def get(url):
            calls.append(url)
            if url == reader.job_url:
                return job, s.i.canonical(job)
            raise AfterJobGuards

        reader.get = get
        invoke = reader.run
        rejected = s.i.Stop
    else:
        reader = operator.Google.__new__(operator.Google)
        reader.binding_name = prefix + "binding/runtime.json"
        reader.now = lambda: datetime(2026, 12, 16, 14, 45, tzinfo=timezone.utc)

        def get(method, url, **kwargs):
            assert method == "GET"
            calls.append(url)
            if url == operator.JOB_URL:
                return job
            raise AfterJobGuards

        reader.json = get
        binding = dict(
            job_uid=m["job_uid"],
            job_etag=m["job_etag"],
            image=template["template"]["containers"][0]["image"],
            source_commit=m["source_commit"],
            timeout_seconds=1500,
            start_window_start="2026-12-16T14:30:00+00:00",
            start_window_end="2026-12-16T15:30:00+00:00",
        )

        def invoke():
            return reader.verify_ready(
                s.i.JOB,
                dict(
                    template_sha256=m["job_template_sha256"],
                    image=binding["image"],
                    runtime_source_commit=m["source_commit"],
                ),
                binding,
            )

        rejected = ValueError
    with pytest.raises(AfterJobGuards if drift is None else rejected):
        invoke()
    assert len(calls) == (2 if drift is None else 1)


@pytest.mark.parametrize("mode", [None, "readback", 1])
def test_mode_is_internal_boolean_and_cannot_be_coerced(mode):
    m, prefix, template = observed()
    with pytest.raises(s.i.Stop, match="JOB_SCOPE"):
        s.validate_template(template, m, prefix, readback=mode)
