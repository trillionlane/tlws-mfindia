"""Private V2 durable-family discovery. No ingestion, taxonomy guessing or writes."""

from datetime import date
import hashlib
import json
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb

from mfdataindia.api.queries import _plan_predicate

PATH = "/api/internal/v2/fund-families"
MAPPING_FILE = "config/fund-family-taxonomy-v2.json"
MAPPING_SHA256 = "6b16a030c8a681e7ae6d765f847de10b850888e955e59d487ffe43654200fa78"
MAX_VARIANTS = 50000
BroadFamily = Literal[
    "equity", "debt", "hybrid", "index", "etf", "fund_of_funds", "solution_oriented", "life_cycle"
]


class FamilyDiscoveryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    plan: Literal["regular"] = "regular"
    q: str | None = Field(default=None, min_length=1, max_length=200)
    amc: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, min_length=1, max_length=200)
    option: Literal["GROWTH", "IDCW", "DIVIDEND", "BONUS", "UNKNOWN"] | None = None
    broad_family: BroadFamily | None = None
    collection: Literal["childrens_funds"] | None = None
    live: bool = True
    page: int = Field(default=1, ge=1, le=100000)
    per_page: int = Field(default=50, ge=1, le=50)
    sort: Literal["name", "nav", "aum", "expense", "return_5y"] = "name"
    expected_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class FamilyDiscoveryItem(BaseModel):
    tlws_mf_id: str
    slug: str
    amfi_scheme_code: int
    scheme_name: str
    amfi_amc_name: str
    scheme_type: str
    source_scheme_type: str | None
    scheme_category: str
    plan_type: Literal["REGULAR", "UNLABELLED"]
    plan_source: str
    option_type: str
    variant_count: int
    broad_family: BroadFamily | None
    broad_family_label: str | None
    mapping_status: Literal["mapped", "unmapped"]
    collections: list[str]
    sort_value: float | None
    latest_nav: float | None = Field(
        description="Latest NAV of the selected representative AMFI code only; null when absent. No sibling fallback or quality verdict."
    )
    latest_nav_date: date | None = Field(
        description="Date of that same representative NAV observation; null when absent. Does not date AUM, expense or return."
    )


class FamilyDiscoveryCategoryPair(BaseModel):
    scheme_type: str
    source_scheme_type: str | None
    scheme_category: str
    broad_family: BroadFamily | None
    mapping_status: Literal["mapped", "unmapped"]
    origin: Literal["pinned", "observed_unmapped"]
    family_count: int = Field(ge=0)


class FamilyDiscoveryCategoryGroup(BaseModel):
    broad_family: BroadFamily | Literal["unmapped"]
    scheme_category: str
    family_count: int = Field(ge=0)


class FamilyDiscoveryCategoryFacets(BaseModel):
    groups: list[FamilyDiscoveryCategoryGroup] = Field(
        description="Subcategories keyed by broad_family bucket and exact scheme_category, including pinned zeros and explicit unmapped groups."
    )
    pairs: list[FamilyDiscoveryCategoryPair] = Field(
        description="All 104 exact pinned pairs, including zeros, plus unpinned unmapped pairs observed under the facet filters."
    )


class FamilyDiscoveryPage(BaseModel):
    plan: Literal["regular"]
    total: int
    page: int
    per_page: int
    sort: str
    results: list[FamilyDiscoveryItem]
    broad_family_counts: dict[str, int] = Field(
        description="Distinct Regular families before both broad_family and category; unmapped is a status bucket."
    )
    broad_family_labels: dict[str, str]
    category_facets: FamilyDiscoveryCategoryFacets
    mapping_version: str
    mapping_sha256: str
    catalogue_revision: str
    catalogue_dataset_version: int | None
    snapshot_semantics: Literal["CATALOGUE_CHANGE_DETECTOR_NOT_HELD_CROSS_PAGE_SNAPSHOT"]


class FamilyDiscoveryError(BaseModel):
    detail: str


def taxonomy(path=None):
    """Immutable policy construction is cheap; no cached security/data verdict."""
    if path is None:
        root = (
            Path("/app")
            if (Path("/app") / MAPPING_FILE).is_file()
            else Path(__file__).resolve().parents[3]
        )
        path = root / MAPPING_FILE
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MAPPING_SHA256:
        raise ValueError("FAMILY_DISCOVERY_MAPPING_DIFFERS")
    value = json.loads(raw)
    entries = value["entries"]
    keys = [(e["scheme_type"], e["scheme_category"]) for e in entries]
    if len(entries) != 104 or len(set(keys)) != len(keys):
        raise ValueError("FAMILY_DISCOVERY_MAPPING_DIFFERS")
    return value


def _category_counts(mapping, observed_pairs):
    """Project disjoint exact-pair counts after the base pair-identity guard."""
    primary = {**dict.fromkeys(mapping["labels"], 0), "unmapped": 0}
    groups = {}
    pairs = []
    counts = {(row["scheme_type"], row["scheme_category"]): row["n"] for row in observed_pairs}

    def add_pair(scheme_type, scheme_category, source_type, broad, status, origin, n):
        bucket = broad or "unmapped"
        primary[bucket] += n
        key = (bucket, scheme_category)
        groups[key] = groups.get(key, 0) + n
        pairs.append(
            {
                "scheme_type": scheme_type,
                "source_scheme_type": source_type,
                "scheme_category": scheme_category,
                "broad_family": broad,
                "mapping_status": status,
                "origin": origin,
                "family_count": n,
            }
        )

    for entry in mapping["entries"]:
        key = (entry["scheme_type"], entry["scheme_category"])
        add_pair(
            *key,
            entry["source_scheme_type"],
            entry["broad_family"],
            entry["mapping_status"],
            "pinned",
            counts.pop(key, 0),
        )
    for key, n in sorted(counts.items()):
        add_pair(*key, None, None, "unmapped", "observed_unmapped", n)

    return primary, {
        "groups": [
            {"broad_family": broad, "scheme_category": label, "family_count": n}
            for (broad, label), n in sorted(groups.items())
        ],
        "pairs": pairs,
    }


def read_page(conn, query: FamilyDiscoveryQuery):
    mapping = taxonomy()
    params = query.model_dump()
    params.update(
        taxonomy=Jsonb(
            [
                {**e, "broad_family_label": mapping["labels"].get(e["broad_family"])}
                for e in mapping["entries"]
            ]
        ),
        mapping_hash=MAPPING_SHA256,
        census_limit=MAX_VARIANTS + 1,
        like_q="%" + query.q + "%" if query.q is not None else None,
        offset=(query.page - 1) * query.per_page,
    )
    joins, metric = "", "NULL::numeric"
    if query.sort == "nav":
        joins = """LEFT JOIN LATERAL (SELECT nav FROM mf.nav_history n
                   WHERE n.amfi_scheme_code=r.amfi_scheme_code ORDER BY nav_date DESC LIMIT 1) metric ON true"""
        metric = "metric.nav"
    elif query.sort != "name":
        field = {"aum": "aum", "expense": "expense_ratio", "return_5y": "return_5year"}[query.sort]
        joins = f"""LEFT JOIN LATERAL (SELECT {field} FROM mf.current_fund_facts f
                    WHERE f.amfi_scheme_code=r.amfi_scheme_code OFFSET 0) metric ON true"""
        metric = "metric." + field
    order = (
        "sort_value ASC NULLS LAST, "
        if query.sort == "expense"
        else "sort_value DESC NULLS LAST, "
        if query.sort != "name"
        else ""
    )
    order += 'scheme_name COLLATE "C", amfi_scheme_code, tlws_mf_id'
    # Facets and representatives share the filtered variant population and
    # snapshot. Only representatives apply the broad and exact-category filters.
    result = conn.execute(
        f"""
        WITH taxonomy AS (
            SELECT * FROM jsonb_to_recordset(%(taxonomy)s::jsonb) AS t(
                scheme_type text,source_scheme_type text,scheme_category text,
                broad_family text,broad_family_label text,mapping_status text,collections jsonb)
        ), base AS MATERIALIZED (
            SELECT f.amfi_scheme_code,f.amc_id,a.amfi_amc_name,f.scheme_name,f.scheme_type,
                   f.scheme_category,f.plan_type,f.plan_source,f.option_type,f.isin_primary,
                   b.family_id AS tlws_mf_id,ff.slug,
                   t.source_scheme_type,t.broad_family,t.broad_family_label,
                   coalesce(t.mapping_status,'unmapped') AS mapping_status,
                   coalesce(t.collections,'[]'::jsonb) AS collections
            FROM mf.funds f JOIN mf.amcs a USING(amc_id)
            LEFT JOIN mf_identity.variant_families b USING(amfi_scheme_code)
            LEFT JOIN mf.fund_family ff ON ff.tlws_mf_id=b.family_id
            LEFT JOIN taxonomy t ON t.scheme_type=f.scheme_type AND t.scheme_category=f.scheme_category
            WHERE f.in_scope AND {_plan_predicate("regular")}
              AND (NOT %(live)s OR NOT f.is_defunct)
            ORDER BY f.amfi_scheme_code LIMIT %(census_limit)s
        ), conflicting_category_families AS MATERIALIZED (
            SELECT tlws_mf_id FROM base GROUP BY tlws_mf_id
            HAVING count(DISTINCT (scheme_type,scheme_category))>1
        ), facet_population AS MATERIALIZED (
            SELECT * FROM base
            WHERE NOT EXISTS (SELECT 1 FROM conflicting_category_families)
              AND (%(q)s::text IS NULL OR scheme_name ILIKE %(like_q)s
                   OR amfi_scheme_code::text=%(q)s OR isin_primary=%(q)s)
              AND (%(amc)s::text IS NULL OR amfi_amc_name=%(amc)s)
              AND (%(option)s::text IS NULL OR option_type=%(option)s)
              AND (%(collection)s::text IS NULL OR collections ? %(collection)s)
        ), picked AS (
            SELECT *,row_number() OVER (PARTITION BY tlws_mf_id ORDER BY
                     (option_type='GROWTH') DESC,(plan_type='REGULAR') DESC,amfi_scheme_code) AS rn,
                   count(*) OVER (PARTITION BY tlws_mf_id) AS variant_count
            FROM facet_population
            WHERE (%(category)s::text IS NULL OR scheme_category=%(category)s)
              AND (%(broad_family)s::text IS NULL OR broad_family=%(broad_family)s)
        ), representatives AS MATERIALIZED (SELECT * FROM picked WHERE rn=1), scored AS (
            SELECT r.tlws_mf_id,r.slug,r.amfi_scheme_code,r.scheme_name,r.amfi_amc_name,
                   r.scheme_type,r.source_scheme_type,r.scheme_category,r.plan_type,r.plan_source,
                   r.option_type,r.variant_count,r.broad_family,r.broad_family_label,
                   r.mapping_status,r.collections,{metric} AS sort_value
            FROM representatives r {joins}
        ), page AS (SELECT * FROM scored ORDER BY {order} LIMIT %(per_page)s OFFSET %(offset)s),
        enriched_page AS (
            SELECT page.*,n.nav AS latest_nav,n.nav_date AS latest_nav_date FROM page
            LEFT JOIN LATERAL (SELECT nav,nav_date FROM mf.nav_history n
                WHERE n.amfi_scheme_code=page.amfi_scheme_code
                ORDER BY nav_date DESC LIMIT 1) n ON true
        ), pair_counts AS (
            SELECT scheme_type,scheme_category,count(DISTINCT tlws_mf_id) AS n
            FROM facet_population GROUP BY scheme_type,scheme_category
        )
        SELECT (SELECT count(*) FROM base) AS base_count,
               (SELECT count(*) FROM base WHERE tlws_mf_id IS NULL OR slug IS NULL) AS missing_links,
               (SELECT count(*) FROM (SELECT tlws_mf_id FROM base GROUP BY tlws_mf_id
                 HAVING count(DISTINCT amc_id)>1) x) AS ambiguous_families,
               (SELECT count(*) FROM conflicting_category_families) AS conflicting_category_families,
               (SELECT count(*) FROM representatives) AS total,
               coalesce((SELECT jsonb_agg(to_jsonb(enriched_page) ORDER BY {order}) FROM enriched_page),'[]'::jsonb) AS results,
               coalesce((SELECT jsonb_agg(to_jsonb(pair_counts)) FROM pair_counts),'[]'::jsonb) AS pairs,
               (SELECT dataset_version FROM mf.dataset_summary WHERE singleton) AS dataset_version,
               (SELECT encode(sha256(convert_to(jsonb_build_array('family-discovery-v2',%(mapping_hash)s::text,
                   coalesce(jsonb_agg(to_jsonb(base) ORDER BY amfi_scheme_code),'[]'::jsonb))::text,'UTF8')),'hex')
                FROM base) AS revision
        """,
        params,
    ).fetchone()
    if result["base_count"] > MAX_VARIANTS:
        raise HTTPException(503, detail="FAMILY_DISCOVERY_CENSUS_BOUND")
    if (
        result["missing_links"]
        or result["ambiguous_families"]
        or result["conflicting_category_families"]
    ):
        raise HTTPException(503, detail="FAMILY_DISCOVERY_IDENTITY_UNAVAILABLE")
    if query.expected_revision is not None and query.expected_revision != result["revision"]:
        raise HTTPException(409, detail="FAMILY_DISCOVERY_REVISION_CHANGED")
    broad_counts, category_facets = _category_counts(mapping, result["pairs"])
    return {
        "plan": "regular",
        "total": result["total"],
        "page": query.page,
        "per_page": query.per_page,
        "sort": query.sort,
        "results": result["results"],
        "broad_family_counts": broad_counts,
        "broad_family_labels": mapping["labels"],
        "category_facets": category_facets,
        "mapping_version": mapping["mapping_version"],
        "mapping_sha256": MAPPING_SHA256,
        "catalogue_revision": result["revision"],
        "catalogue_dataset_version": result["dataset_version"],
        "snapshot_semantics": "CATALOGUE_CHANGE_DETECTOR_NOT_HELD_CROSS_PAGE_SNAPSHOT",
    }
