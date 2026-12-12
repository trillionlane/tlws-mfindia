"""Read-only FL03 evidence adapters. No cloud mutation, provisioning or CLI.

Production entry points create real MAIN capabilities and acquire evidence. Injected
clients/connections are test seams, not a way to authenticate caller JSON. Use an
existing mount, or explicitly select the reviewed single local reader proxy path.
No live execution is authorized by source code or a historical audit receipt.
"""

from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from time import monotonic
from uuid import UUID

import requests
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

import prepare_fl03_release as p
import fl03_reader_transport as reader_transport
import fl03_jobs_inventory as jobs_inventory
from mfdataindia.review.image_provenance import verify_image

PARENT = p.SERVICE.rsplit("/services/", 1)[0]
METADATA_RESPONSE_LIMIT = 4 * 1024 * 1024
# One authorized size/hash-only read observed 8,744,393 bytes on 2026-12-11.
# Smallest whole-MiB bound above that response; exact regional Run jobs URL only.
RUN_JOBS_RESPONSE_LIMIT = jobs_inventory.PAGE_BYTES
INSTANCE = "trillionlane-dev:asia-south1:tlws-mf-data-dev"
DATABASE, ROLE = "mfdataindia", "mfdata_verified_reader"
FORMAT = "mfdata-fl03-db-projection-preservation-v1"
CONTROLS = (
    "mf_nse.family_heads",
    "mf_nse.source_head",
    "mf_nse.route_match_head",
    "mf_nse.sip_head",
    "mf_tagging.head",
)
SETTINGS = (
    "SET LOCAL statement_timeout='5s'",
    "SET LOCAL lock_timeout='1s'",
    "SET LOCAL transaction_timeout='15s'",
    "SET LOCAL TIME ZONE 'UTC'",
    "SET LOCAL search_path=pg_catalog",
)
IDENTITY = """SELECT current_database() AS database,current_user AS principal,session_user AS session,
 current_setting('transaction_read_only') AS read_only,
 current_setting('transaction_isolation') AS isolation,
 current_setting('statement_timeout') AS statement_timeout,current_setting('lock_timeout') AS lock_timeout,
 current_setting('transaction_timeout') AS transaction_timeout,current_setting('TimeZone') AS timezone,
 current_setting('search_path') AS search_path,pg_current_snapshot()::text AS snapshot,
 transaction_timestamp() AS transaction_started_at,clock_timestamp() AS observed_at,
 (SELECT backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid()) AS session_started_at,
 (SELECT jsonb_build_object('super',rolsuper,'createdb',rolcreatedb,'createrole',rolcreaterole,
 'replication',rolreplication,'bypassrls',rolbypassrls) FROM pg_roles WHERE rolname=current_user) AS role_flags,
 (SELECT count(*) FROM pg_auth_members WHERE member=current_user::regrole::oid) AS membership_count"""
QUERIES = {
    "summary": (
        """SELECT dataset_version,source_content_hash,schemes_total,in_scope_total,in_scope_live,
 amcs,categories,nav_rows,nav_first,nav_last,enrichment_pct,refresh_reason,refreshed_at
 FROM mf.dataset_summary WHERE singleton LIMIT 2""",
        1,
    ),
    "variants": (
        """SELECT f.amfi_scheme_code,f.amc_id,a.amfi_amc_name,f.scheme_name,
 f.scheme_type,f.scheme_category,f.plan_type,f.plan_source,f.option_type,f.is_etf,f.in_scope,f.is_defunct,f.is_active,
 v.group_key AS variant_group_key,b.family_id AS durable_family_id,ff.tlws_mf_id AS canonical_family_id,
 ff.group_key AS family_group_key,ff.slug AS family_slug,ff.base_scheme_name AS family_name,
 legacy.tlws_mf_id AS group_key_family_id FROM mf.funds f JOIN mf.amcs a USING(amc_id)
 LEFT JOIN mf.fund_variants v USING(amfi_scheme_code)
 LEFT JOIN mf_identity.variant_families b USING(amfi_scheme_code)
 LEFT JOIN mf.fund_family ff ON ff.tlws_mf_id=b.family_id
 LEFT JOIN mf.fund_family legacy ON legacy.group_key=v.group_key
 ORDER BY f.amfi_scheme_code LIMIT 50001""",
        50000,
    ),
    "families": (
        "SELECT tlws_mf_id,group_key,slug,base_scheme_name FROM mf.fund_family ORDER BY tlws_mf_id LIMIT 50001",
        50000,
    ),
    "links": (
        "SELECT amfi_scheme_code,family_id FROM mf_identity.variant_families ORDER BY amfi_scheme_code LIMIT 50001",
        50000,
    ),
    "nse": (
        """SELECT source_snapshot_id,source_generation,match_snapshot_id,match_run_id,
 paired_source_generation,match_generation,mode,run_hash,matcher_profile,source_sha256,
 canonical_source_sha256,issuer_policy_sha256,snapshot_input_sha256,canonical_input_sha256,
 issuer_input_sha256,artifact_sha256,schema_version,source_rows,filename_generation_date,date_basis,
 canonical_variant_count,assessment_count,witness_count,confirmed_link_count,confirmed_variant_count,
 unlinked_variant_count,assessment_state_counts,pair_consistent FROM mf_nse.paired_v2_header LIMIT 2""",
        1,
    ),
    "tags": (
        """WITH bounded AS MATERIALIZED (SELECT code,dimension,document->>'snapshot_id' AS snapshot_id
 FROM mf_tagging.current ORDER BY code,dimension LIMIT 500001)
 SELECT count(*) AS assessment_rows,count(DISTINCT code) AS variant_codes,
 count(DISTINCT snapshot_id) AS snapshot_count,min(snapshot_id) AS first_snapshot_id,
 max(snapshot_id) AS last_snapshot_id,
 count(*) FILTER(WHERE snapshot_id IS NULL OR snapshot_id !~ '^[0-9a-f]{64}$') AS invalid_snapshot_rows
 FROM bounded""",
        1,
    ),
    "definitions": (
        "SELECT tag_id,policy_version,dimension,value FROM mf_tagging.definitions ORDER BY tag_id LIMIT 10001",
        10000,
    ),
}
REQUIRED_RELATIONS = (
    "mf.dataset_summary",
    "mf_nse.paired_v2_header",
    "mf_tagging.current",
    "mf_tagging.definitions",
)
ACCESS = (
    """WITH names(name) AS (VALUES """
    + ",".join("('" + n + "')" for n in REQUIRED_RELATIONS)
    + """),
 resolved AS (SELECT name,to_regclass(name)::oid AS oid FROM names)
 SELECT name,oid,CASE WHEN oid IS NULL THEN false ELSE has_table_privilege(current_user,oid,'SELECT') END AS readable
 FROM resolved ORDER BY name"""
)
QUERY_HASH = p.fingerprint(
    {"queries": QUERIES, "identity": IDENTITY, "access": ACCESS, "settings": SETTINGS}
)


def typed(value):
    if value is None or type(value) in (str, int, bool):
        return value
    if isinstance(value, (datetime, date, Decimal, UUID)):
        return {"type": type(value).__name__, "value": str(value)}
    if isinstance(value, (list, tuple)):
        return [typed(x) for x in value]
    if isinstance(value, dict) and all(type(k) is str for k in value):
        return {k: typed(v) for k, v in value.items()}
    raise p.ReleaseError("FL03_EVIDENCE_TYPE_INVALID")


def raw_json(value):
    return json.dumps(typed(value), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def unique(pairs):
    result = {}
    for key, value in pairs:
        p.require(key not in result, "FL03_DUPLICATE_JSON_MEMBER")
        result[key] = value
    return result


class Window:
    def __init__(self):
        self.started = monotonic()

    def remaining(self, maximum=30):
        left = 150 - (monotonic() - self.started)
        p.require(left > 0, "FL03_EVIDENCE_DEADLINE")
        return min(maximum, left)


class Recorder:
    """New private directory only; no overwrite, credential/header dumping or resume."""

    def __init__(self, path):
        self.root = Path(path)
        self.root.mkdir(mode=0o700)  # Existing path is an indeterminate prior attempt.
        p.require(not (self.root.stat().st_mode & 0o077), "FL03_PRIVATE_DIRECTORY_REQUIRED")
        self.records = []

    def write(self, name, raw):
        parts = Path(name).parts
        p.require(
            parts
            and all(x not in ("..", ".", "/") for x in parts)
            and not Path(name).is_absolute(),
            "FL03_EVIDENCE_PATH_INVALID",
        )
        path = self.root
        for part in parts[:-1]:
            path /= part
            if not path.exists():
                path.mkdir(mode=0o700)
            p.require(
                stat.S_ISDIR(path.lstat().st_mode) and not path.is_symlink(),
                "FL03_EVIDENCE_PATH_INVALID",
            )
        path /= parts[-1]
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        record = {"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        self.records.append(record)
        return record

    def json(self, name, value):
        return self.write(name, raw_json(value))


class OperatorAuth:
    """Existing configured operator only. Never an arbitrary cloud-command adapter."""

    def __init__(self):
        self._token = None

    def command(self, *args):
        p.require(args == ("auth", "print-access-token"), "FL03_AUTH_COMMAND_DENIED")
        if self._token is not None:
            return self._token
        result = subprocess.run(
            [
                "gcloud",
                "--configuration=codex-dev-observer",
                "--account=trillionlaneassetmanagement@gmail.com",
                *args,
            ],
            capture_output=True,
            timeout=30,
            text=True,
        )
        p.require(
            result.returncode == 0 and result.stdout.strip() and not result.stderr.strip(),
            "FL03_EXISTING_AUTH_UNAVAILABLE",
        )
        self._token = result.stdout.strip()
        return self._token


def bounded(response, limit, window):
    p.require(
        response.headers.get("Content-Encoding", "identity") == "identity",
        "FL03_RESPONSE_ENCODING_INVALID",
    )
    chunks, size = [], 0
    for chunk in response.iter_content(65536):
        window.remaining()
        size += len(chunk)
        p.require(size <= limit, "FL03_RESPONSE_TOO_LARGE")
        chunks.append(chunk)
    return b"".join(chunks)


def session():
    result = requests.Session()
    result.trust_env = False
    result.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
    return result


class JobsWindow:
    """Jobs phase is additionally bounded; the existing overall window is unchanged."""

    def __init__(self, overall):
        self.overall, self.started = overall, monotonic()

    def remaining(self, maximum=30):
        left = jobs_inventory.SECONDS - (monotonic() - self.started)
        p.require(left > 0, "FL03_INVENTORY_DEADLINE")
        return min(self.overall.remaining(maximum), left)


class Metadata:
    def __init__(self, auth, window, proof):
        self.auth, self.window = auth, window
        urls = metadata_urls(proof)
        self.allowed = frozenset(url for key, url in urls.items() if key != "jobs")
        self.limits = {url: RUN_JOBS_RESPONSE_LIMIT if key == "jobs" else METADATA_RESPONSE_LIMIT
                       for key, url in urls.items()}
        self.next_jobs_url = jobs_inventory.URL
        self.jobs_window = None
        self.jobs_seen, self.jobs_names, self.jobs_bytes = set(), set(), 0
        self.pending_jobs_body = None

    def get(self, url):
        is_jobs = url == self.next_jobs_url
        p.require(is_jobs or url in self.allowed, "FL03_METADATA_ORIGIN_DIFFERS")
        budget, limit = self.window, self.limits.get(url, METADATA_RESPONSE_LIMIT)
        if is_jobs:
            p.require(url not in self.jobs_seen and len(self.jobs_seen) < jobs_inventory.MAX_PAGES,
                      "FL03_INVENTORY_INCOMPLETE")
            self.jobs_seen.add(url)  # A failed request cannot be retried by this instance.
            self.next_jobs_url = None
            if self.jobs_window is None:
                self.jobs_window = JobsWindow(self.window)
            budget = self.jobs_window
            limit = min(RUN_JOBS_RESPONSE_LIMIT, jobs_inventory.TOTAL_BYTES - self.jobs_bytes)
            p.require(limit > 0, "FL03_INVENTORY_INCOMPLETE")
        with session() as client:
            token = self.auth.command("auth", "print-access-token")
            with client.get(
                url,
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                stream=True,
                timeout=budget.remaining(20),
                allow_redirects=False,
            ) as response:
                status = response.status_code
                body = bounded(response, limit, budget) if status == 200 else b""
                budget.remaining()
        if is_jobs and status == 200:
            self.pending_jobs_body = body
        return status, body

    def recorded_jobs_page(self, raw):
        """Advance only from the actual response after the caller retained its bytes."""
        p.require(raw is self.pending_jobs_body and raw is not None, "FL03_INVENTORY_INCOMPLETE")
        self.pending_jobs_body = None
        try:
            rows, next_token = jobs_inventory.page(raw)
            self.jobs_bytes += len(raw)
            p.require(self.jobs_bytes <= jobs_inventory.TOTAL_BYTES
                      and not self.jobs_names.intersection(row["name"] for row in rows),
                      "FL03_INVENTORY_INCOMPLETE")
            self.jobs_names.update(row["name"] for row in rows)
            if next_token:
                following = jobs_inventory.next_url(next_token)
                p.require(following not in self.jobs_seen
                          and len(self.jobs_seen) < jobs_inventory.MAX_PAGES,
                          "FL03_INVENTORY_INCOMPLETE")
                self.next_jobs_url = following
        except jobs_inventory.InventoryError as exc:
            raise p.ReleaseError(str(exc)) from None


def metadata_urls(proof):
    p.age(proof)
    candidate = p.candidate_name(proof.evidence()["source_sha"])
    return {
        "service": "https://run.googleapis.com/v2/" + p.SERVICE,
        "iam": "https://run.googleapis.com/v2/"
        + p.SERVICE
        + ":getIamPolicy?options.requestedPolicyVersion=3",
        "job": "https://run.googleapis.com/v2/" + p.JOB,
        "jobs": jobs_inventory.URL,
        "schedules": "https://cloudscheduler.googleapis.com/v1/" + PARENT + "/jobs?pageSize=100",
        "predecessor_revision": "https://run.googleapis.com/v2/"
        + p.SERVICE
        + "/revisions/"
        + p.PREDECESSOR,
        "candidate_lookup": "https://run.googleapis.com/v2/"
        + p.SERVICE
        + "/revisions/"
        + candidate,
    }


def jobs_snapshot(metadata, recorder, window):
    budget = JobsWindow(window)
    inventory = {"format": jobs_inventory.FORMAT, "parent": PARENT, "pages": []}
    url, seen, names, total = jobs_inventory.URL, set(), set(), 0
    for number in range(1, jobs_inventory.MAX_PAGES + 1):
        budget.remaining()
        p.require(url not in seen, "FL03_INVENTORY_INCOMPLETE")
        seen.add(url)
        started = p.utcnow().isoformat()
        status, raw = metadata.get(url)
        finished = p.utcnow().isoformat()
        prefix = f"metadata/jobs-page-{number:03d}"
        request = {"url": url, "method": "GET", "status": status,
                   "started_at": started, "finished_at": finished}
        recorder.json(prefix + "-request.json", request)
        budget.remaining()
        p.require(status == 200 and len(raw) <= RUN_JOBS_RESPONSE_LIMIT,
                  "FL03_METADATA_UNAVAILABLE")
        record = recorder.write(prefix + ".raw", raw)
        advance = getattr(metadata, "recorded_jobs_page", None)
        if advance is not None:
            advance(raw)
        total += len(raw)
        p.require(total <= jobs_inventory.TOTAL_BYTES, "FL03_INVENTORY_INCOMPLETE")
        try:
            rows, token = jobs_inventory.page(raw)
            p.require(not names.intersection(row["name"] for row in rows),
                      "FL03_INVENTORY_INCOMPLETE")
            names.update(row["name"] for row in rows)
            inventory["pages"].append({"url": url, "method": "GET", "status": status,
                                       "raw_json": raw.decode("utf-8"),
                                       "bytes": record["bytes"], "sha256": record["sha256"]})
            if not token:
                jobs_inventory.validate(inventory)
                budget.remaining()
                return inventory
            url = jobs_inventory.next_url(token)
        except jobs_inventory.InventoryError as exc:
            raise p.ReleaseError(str(exc)) from None
    raise p.ReleaseError("FL03_INVENTORY_INCOMPLETE")


def cloud_snapshot(metadata, proof, recorder, window, *, scheduler_pager=None):
    candidate = p.candidate_name(proof.evidence()["source_sha"])
    result, inventories = {}, {}
    for key, url in metadata_urls(proof).items():
        if key == "jobs":
            inventories[key] = jobs_snapshot(metadata, recorder, window)
            continue
        if key == "schedules" and scheduler_pager is not None:
            inventories[key] = scheduler_pager(metadata, recorder, window)
            continue
        window.remaining()
        started = p.utcnow().isoformat()
        status, raw = metadata.get(url)
        recorder.json(
            "metadata/" + key + "-request.json",
            {
                "url": url,
                "method": "GET",
                "status": status,
                "started_at": started,
                "finished_at": p.utcnow().isoformat(),
            },
        )
        if key == "candidate_lookup":
            p.require(status == 404, "FL03_CANDIDATE_RECONCILIATION_REQUIRED")
            result[key] = {"name": p.SERVICE + "/revisions/" + candidate, "http_status": 404}
            continue
        response_limit = RUN_JOBS_RESPONSE_LIMIT if key == "jobs" else METADATA_RESPONSE_LIMIT
        p.require(status == 200 and len(raw) <= response_limit, "FL03_METADATA_UNAVAILABLE")
        doc = json.loads(raw, object_pairs_hook=unique)
        p.require(isinstance(doc, dict), "FL03_METADATA_UNAVAILABLE")
        if key == "service":
            # Never retain an unexpected inline DSN while reporting config drift.
            p.validate_runtime(doc["template"])
        recorder.write("metadata/" + key + ".raw", raw)
        if key in {"jobs", "schedules"}:
            p.require(
                not doc.get("nextPageToken") and isinstance(doc.get("jobs"), list),
                "FL03_INVENTORY_INCOMPLETE",
            )
            rows = doc["jobs"]
            p.require(
                len({r["name"] for r in rows}) == len(rows)
                and all(r["name"].startswith(PARENT + "/jobs/") for r in rows),
                "FL03_INVENTORY_INCOMPLETE",
            )
            inventories[key] = {"parent": PARENT, "response": doc}
        else:
            result[key] = doc
    jobs = jobs_inventory.validate(inventories["jobs"])
    p.require([j for j in jobs if j["name"] == p.JOB] == [result["job"]], "FL03_JOB_LIST_DIFFERS")
    result["other_jobs"] = sorted([j for j in jobs if j["name"] != p.JOB], key=lambda j: j["name"])
    if scheduler_pager is not None:
        import fl03_scheduler_inventory
        scheduler_rows = fl03_scheduler_inventory.validate(inventories["schedules"])
    else:
        scheduler_rows = inventories["schedules"]["response"]["jobs"]
    result["schedules"] = sorted(scheduler_rows, key=lambda j: j["name"])
    result["inventory_evidence"] = inventories
    p.require(
        result["iam"].get("etag")
        and (
            not any("condition" in b for b in result["iam"].get("bindings", []))
            or result["iam"].get("version") == 3
        ),
        "FL03_IAM_BASELINE_MISSING",
    )
    return result


class OCI(requests.Session):
    """Recording session for the established verify_image resolver, never layers."""

    def __init__(self, image, recorder, prefix, window):
        super().__init__()
        self.trust_env = False
        self.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
        self.base = "https://" + p.REGISTRY.split("/")[0] + "/v2/" + p.REGISTRY.split("/", 1)[1]
        self.wanted = image.rsplit("@", 1)[1]
        self.recorder, self.prefix, self.window = recorder, prefix, window
        self.raw, self.docs = {}, []

    def get(self, url, **kwargs):
        names = ("index_json", "platform_json", "config_json")
        index = len(self.raw)
        p.require(index < 3 and p.digest(self.wanted), "FL03_OCI_REQUEST_DIFFERS")
        kind = "blobs" if index == 2 else "manifests"
        p.require(
            url == self.base + "/" + kind + "/" + self.wanted
            and kwargs.get("allow_redirects") is False,
            "FL03_OCI_REQUEST_DIFFERS",
        )
        headers = dict(kwargs["headers"])
        p.require(set(headers) == {"Authorization", "Accept"}, "FL03_OCI_REQUEST_DIFFERS")
        headers["Accept-Encoding"] = "identity"
        started = p.utcnow().isoformat()
        self.cookies.clear()
        try:
            with super().get(
                url,
                headers=headers,
                stream=True,
                allow_redirects=False,
                timeout=self.window.remaining(),
            ) as response:
                p.require(response.status_code == 200, "FL03_OCI_UNAVAILABLE")
                raw = bounded(response, 1024 * 1024, self.window)
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0]
                expected_type = (
                    "application/vnd.oci.image.index.v1+json",
                    "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.oci.image.config.v1+json",
                )[index]
                p.require(
                    content_type == expected_type
                    or (index == 2 and content_type == "application/octet-stream"),
                    "FL03_OCI_MEDIA_TYPE_DIFFERS",
                )
                p.require(
                    "sha256:" + hashlib.sha256(raw).hexdigest() == self.wanted
                    and response.headers.get("Docker-Content-Digest", self.wanted) == self.wanted,
                    "FL03_OCI_DIGEST_DIFFERS",
                )
                self.recorder.write(self.prefix + "/" + names[index] + ".raw", raw)
                self.recorder.json(
                    self.prefix + "/" + names[index] + "-response.json",
                    {
                        "url": url,
                        "status": 200,
                        "content_type": content_type,
                        "requested_digest": self.wanted,
                        "docker_content_digest": response.headers.get("Docker-Content-Digest"),
                        "started_at": started,
                        "finished_at": p.utcnow().isoformat(),
                    },
                )
                text = raw.decode("utf-8")
                doc = json.loads(text, object_pairs_hook=unique)
                self.docs.append(doc)
                self.raw[names[index]] = text
                if index == 0:
                    selected = [
                        m
                        for m in doc.get("manifests", [])
                        if m.get("platform") == {"os": "linux", "architecture": "amd64"}
                    ]
                    p.require(len(selected) == 1, "FL03_OCI_CHAIN_DIFFERS")
                    self.wanted = selected[0]["digest"]
                elif index == 1:
                    self.wanted = doc["config"]["digest"]
                result = requests.Response()
                result.status_code, result._content = 200, raw
                return result
        finally:
            self.cookies.clear()


def resolve(image, source, recorder, prefix, auth, window):
    with OCI(image, recorder, prefix, window) as reader:
        verify_image(auth, image, source, session=reader, include_resolution=True)
        p.require(len(reader.raw) == 3, "FL03_OCI_CHAIN_DIFFERS")
        original = deepcopy(reader.raw)
    fields = p.oci_fields(original, source)
    return original | fields | {"observed_at": p.utcnow().isoformat()}


def _read_database(conn, snapshot, recorder, window):
    """Consume exactly one fresh actual reader connection. Never connect/reconnect."""
    p.require(
        conn.autocommit
        and conn.row_factory is dict_row
        and conn.info.transaction_status == TransactionStatus.IDLE,
        "FL03_EXISTING_READER_TRANSPORT_REQUIRED",
    )
    started = p.utcnow()
    timings, results, total_bytes = {}, {}, 0
    rolled_back = 0

    def read(label, statement, bound):
        nonlocal total_bytes
        window.remaining()
        stamp, rows, query_bytes = monotonic(), [], 0
        recorder.json(
            "database/" + label + "-query.json",
            {
                "query_sha256": hashlib.sha256(statement.encode()).hexdigest(),
                "query_inventory_sha256": QUERY_HASH,
                "started_at": p.utcnow().isoformat(),
            },
        )
        with conn.execute(statement) as cursor:
            for row in cursor:
                p.require(isinstance(row, dict), "FL03_DB_ROW_INVALID")
                rows.append(row)
                p.require(len(rows) <= bound, "FL03_DB_ROW_LIMIT")
                row_bytes = len(raw_json(row))
                total_bytes += row_bytes
                query_bytes += row_bytes
                p.require(
                    query_bytes <= 32 * 1024 * 1024 and total_bytes <= 64 * 1024 * 1024,
                    "FL03_DB_BYTE_LIMIT",
                )
                window.remaining()
        timings[label] = {
            "elapsed_microseconds": round((monotonic() - stamp) * 1000000),
            "rows": len(rows),
        }
        recorder.json("database/" + label + ".json", rows)
        return rows

    def context(label):
        rows = read(label, IDENTITY, 1)
        p.require(len(rows) == 1, "FL03_DB_IDENTITY_DIFFERS")
        row = rows[0]
        p.require(
            all(
                row.get(k) == v
                for k, v in {
                    "database": DATABASE,
                    "principal": ROLE,
                    "session": ROLE,
                    "read_only": "on",
                    "isolation": "repeatable read",
                    "statement_timeout": "5s",
                    "lock_timeout": "1s",
                    "transaction_timeout": "15s",
                    "timezone": "UTC",
                    "search_path": "pg_catalog",
                }.items()
            ),
            "FL03_DB_IDENTITY_DIFFERS",
        )
        p.require(
            row["role_flags"]
            == {k: False for k in ("super", "createdb", "createrole", "replication", "bypassrls")}
            and row["membership_count"] == 0,
            "FL03_READER_ELEVATED",
        )
        now = p.utcnow()
        p.require(
            abs((now - row["observed_at"]).total_seconds()) <= 5
            and started - timedelta(seconds=5)
            <= row["session_started_at"]
            <= now + timedelta(seconds=5),
            "FL03_DB_FRESHNESS_DIFFERS",
        )
        return row

    try:
        for phase in ("initial", "fresh"):
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            for statement in SETTINGS:
                conn.execute(statement)
            before = context(phase + "-identity-before")
            if phase == "initial":
                access = read("access", ACCESS, len(REQUIRED_RELATIONS))
                p.require(
                    len(access) == len(REQUIRED_RELATIONS)
                    and {r["name"] for r in access} == set(REQUIRED_RELATIONS)
                    and all(r["oid"] and r["readable"] for r in access),
                    "FL03_PROJECTION_UNAVAILABLE",
                )
                for name, (statement, maximum) in QUERIES.items():
                    results[name] = read(name, statement, maximum)
                p.require(
                    len(results["summary"]) == len(results["nse"]) == len(results["tags"]) == 1,
                    "FL03_PROJECTION_SHAPE_DIFFERS",
                )
                tag = results["tags"][0]
                p.require(
                    0 < tag["assessment_rows"] <= 500000
                    and tag["snapshot_count"] == 1
                    and tag["invalid_snapshot_rows"] == 0
                    and tag["first_snapshot_id"] == tag["last_snapshot_id"]
                    and re.fullmatch("[0-9a-f]{64}", tag["first_snapshot_id"]),
                    "FL03_TAG_PROJECTION_DIFFERS",
                )
            summary = read(phase + "-summary-after", QUERIES["summary"][0], 1)
            p.require(summary == results["summary"], "FL03_DB_PROJECTION_DRIFT")
            after = context(phase + "-identity-after")
            p.require(
                {k: v for k, v in before.items() if k != "observed_at"}
                == {k: v for k, v in after.items() if k != "observed_at"},
                "FL03_DB_CONTEXT_DRIFT",
            )
            conn.execute("ROLLBACK")
            rolled_back += 1
        summary = results["summary"][0]
        content = {
            "format": FORMAT,
            "evidence_scope": "AUTHORIZED_READER_PROJECTIONS_ONLY",
            "read_only": True,
            "target": {
                "instance": INSTANCE,
                "database": DATABASE,
                "template_sha256": p.fingerprint(snapshot["service"]["template"]),
            },
            "identity": {
                "database": DATABASE,
                "current_user": ROLE,
                "session_user": ROLE,
                "method": "fresh_config_connection",
            },
            "catalogue": {
                "summary": typed(summary),
                "relations": {
                    k: {
                        "rows": len(results[k]),
                        "sha256": hashlib.sha256(raw_json(results[k])).hexdigest(),
                    }
                    for k in ("variants", "families", "links")
                },
            },
            "nse": {"scope": "PAIRED_HEADER_PROJECTION", "header": typed(results["nse"][0])},
            "nav": {
                "scope": "PERSISTED_DATASET_SUMMARY_NAV_PROJECTION",
                "summary": typed(
                    {
                        k: summary[k]
                        for k in (
                            "nav_rows",
                            "nav_first",
                            "nav_last",
                            "dataset_version",
                            "source_content_hash",
                        )
                    }
                ),
            },
            "tags": {
                "scope": "TAG_CURRENT_AND_DEFINITIONS_PROJECTIONS",
                "summary": results["tags"][0],
                "definitions_sha256": hashlib.sha256(raw_json(results["definitions"])).hexdigest(),
                "definitions_rows": len(results["definitions"]),
            },
            "controls": {name: "NOT_OBSERVED" for name in CONTROLS},
            "query_inventory_sha256": QUERY_HASH,
            "producer_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        }
        finished = p.utcnow()
        return (
            content,
            finished,
            {
                "started_at": started.isoformat(),
                "finished_at": finished.isoformat(),
                "timings": timings,
                "rollbacks": rolled_back,
                "outcome": "COMPLETE_READONLY_PROJECTION_OBSERVATION",
            },
        )
    except Exception:
        # No recovery SQL/reconnect after a failed read; caller closes the session.
        raise


def read_database(conn, snapshot, recorder, window):
    try:
        p.require(
            conn.info.host == "/cloudsql/" + INSTANCE
            and conn.info.dbname == DATABASE
            and conn.info.user == ROLE,
            "FL03_EXISTING_READER_TRANSPORT_REQUIRED",
        )
        p.validate_runtime(snapshot["service"]["template"])
        mounts = snapshot["service"]["template"].get("volumes", [])
        p.require(
            any(INSTANCE in v.get("cloudSqlInstance", {}).get("instances", []) for v in mounts),
            "FL03_READER_TARGET_DIFFERS",
        )
        content, finished, provenance = _read_database(conn, snapshot, recorder, window)
    finally:
        conn.close()  # Closing a failed read-only session aborts it; never claim an acknowledged ROLLBACK.
    p.require(conn.closed, "FL03_DB_CLEANUP_UNCERTAIN")
    provenance["connection_closed"] = True
    recorder.json(
        "database/receipt.json",
        {"content": content, "content_sha256": p.fingerprint(content), "provenance": provenance},
    )
    return content, finished


def read_managed_database(snapshot, recorder, window, *, allow_local_proxy=False):
    # The adapter validates exact serving config, credentials/identity and actual
    # connection endpoint. Use precisely the same fixed read-only SQL inventory.
    with reader_transport.acquire(snapshot, window, allow_local_proxy=allow_local_proxy) as lease:
        content, _, provenance = _read_database(lease.connection, snapshot, recorder, window)
    window.remaining()
    provenance["connection_closed"] = lease.proof["connection_closed"]
    provenance["transport"] = lease.proof
    finished = p.utcnow()
    recorder.json(
        "database/receipt.json",
        {"content": content, "content_sha256": p.fingerprint(content), "provenance": provenance},
    )
    return content, finished


def failure(recorder, phase, error):
    code = str(error) if type(error) is p.ReleaseError else ""
    recorder.json(
        "FAILED.json",
        {
            "outcome": "STOPPED_NO_RETRY",
            "phase": phase,
            "cause": code if re.fullmatch("FL03_[A-Z0-9_]+", code) else "FL03_EVIDENCE_UNAVAILABLE",
            "sqlstate": getattr(error, "sqlstate", None)
            if re.fullmatch("[A-Z0-9]{5}", str(getattr(error, "sqlstate", "")))
            else None,
            "publication": "NOT_ATTEMPTED",
        },
    )


@dataclass(frozen=True)
class Bundle:
    proof: p.VerifiedMain
    baseline: dict
    image: dict
    plan: dict


def collect_snapshot(proof, recorder, auth, connect_existing, window, *, allow_local_proxy=False):
    snapshot = cloud_snapshot(Metadata(auth, window, proof), proof, recorder, window)
    predecessor = resolve(
        p.CURRENT_TEMPLATE_IMAGE, p.CURRENT_SOURCE, recorder, "oci/predecessor", auth, window
    )
    snapshot["predecessor_image"] = {
        k: predecessor[k] for k in ("index_json", "platform_json", "config_json")
    }
    p.require(not (connect_existing is not None and allow_local_proxy), "FL03_READER_MODE_AMBIGUOUS")
    if connect_existing is not None:
        # Preserve the original externally supplied mounted-connection path.
        snapshot["database"], finished = read_database(connect_existing(), snapshot, recorder, window)
    else:
        snapshot["database"], finished = read_managed_database(
            snapshot, recorder, window, allow_local_proxy=allow_local_proxy
        )
    return snapshot, finished


def collect_initial(
    directory, verify_run_id, verify_attempt, build_run_id, build_attempt, *,
    connect_existing=None, allow_local_proxy=False
):
    recorder, window, auth = Recorder(directory), Window(), OperatorAuth()
    try:
        proof = p.verify_current_main(
            p.release.GitHubAPI(os.environ.get("GITHUB_TOKEN")), verify_run_id, verify_attempt
        )
        recorder.json("main-admission-evidence.json", proof.evidence())
        build = p._build_evidence(proof, build_run_id, build_attempt)
        recorder.json("image-build-evidence.json", build)
        image_ref = p.REGISTRY + "@" + build["app_digest"]
        observations = [
            resolve(
                image_ref,
                proof.evidence()["source_sha"],
                recorder,
                "oci/candidate/" + str(n),
                auth,
                window,
            )
            for n in (1, 2)
        ]
        image = {
            "source_sha": proof.evidence()["source_sha"],
            "registry": p.REGISTRY,
            "build_run_id": build_run_id,
            "build_run_attempt": build_attempt,
            "observations": observations,
        }
        snapshot, finished = collect_snapshot(
            proof, recorder, auth, connect_existing, window, allow_local_proxy=allow_local_proxy
        )
        plan = p.prepare(snapshot, p.fingerprint(snapshot), proof, image)
        window.remaining()
        p.require(
            timedelta(0) <= p.utcnow() - finished <= timedelta(seconds=60),
            "FL03_DB_RECEIPT_EXPIRED",
        )
        recorder.json("image-binding.json", image)
        recorder.json("baseline.json", snapshot)
        recorder.json("review-plan.json", plan)
        recorder.json(
            "manifest.json",
            {
                "source_sha": proof.evidence()["source_sha"],
                "admission_sha256": p.fingerprint(proof.evidence()),
                "evidence": recorder.records.copy(),
                "review_plan_sha256": p.fingerprint(plan),
                "authority": "NONE_SOURCE_REVIEW_ONLY",
            },
        )
        return Bundle(proof, snapshot, image, plan)
    except Exception as error:
        failure(recorder, "initial", error)
        raise p.ReleaseError("FL03_EVIDENCE_COLLECTION_STOPPED") from None


def before_submission(bundle, directory, *, reviewed_plan_sha256, connect_existing=None,
                      allow_local_proxy=False):
    p.require(
        type(bundle) is Bundle and type(bundle.proof) is p.VerifiedMain,
        "FL03_TRUSTED_CONSUMER_REQUIRED",
    )
    p.require(p.fingerprint(bundle.plan) == reviewed_plan_sha256, "FL03_REVIEWED_PLAN_DIFFERS")
    recorder, window, auth = Recorder(directory), Window(), OperatorAuth()
    finished = None

    def observe_snapshot(candidate):
        nonlocal finished
        p.require(
            candidate == p.candidate_name(bundle.proof.evidence()["source_sha"]),
            "FL03_CANDIDATE_DIFFERS",
        )
        snapshot, finished = collect_snapshot(
            bundle.proof, recorder, auth, connect_existing, window, allow_local_proxy=allow_local_proxy
        )
        return snapshot

    def observe_image():
        actual = resolve(
            p.REGISTRY + "@" + bundle.plan["image"]["manifest_digest"],
            bundle.proof.evidence()["source_sha"],
            recorder,
            "oci/candidate/final",
            auth,
            window,
        )
        return {k: actual[k] for k in ("index_json", "platform_json", "config_json")}

    try:
        request = p.submission_request(
            bundle.baseline,
            bundle.plan["baseline_sha256"],
            bundle.plan,
            bundle.image,
            bundle.proof,
            observe_snapshot=observe_snapshot,
            observe_image=observe_image,
        )
        window.remaining()
        p.require(
            finished is not None and timedelta(0) <= p.utcnow() - finished <= timedelta(seconds=60),
            "FL03_DB_RECEIPT_EXPIRED",
        )
        recorder.json(
            "manifest.json",
            {
                "source_sha": bundle.plan["source_sha"],
                "evidence": recorder.records.copy(),
                "authority": "NONE_READONLY_SUBMISSION_GATE_ONLY",
            },
        )
        return request  # NO submission transport, retries, traffic or mutation.
    except Exception as error:
        failure(recorder, "before-submit", error)
        raise p.ReleaseError("FL03_EVIDENCE_COLLECTION_STOPPED") from None
