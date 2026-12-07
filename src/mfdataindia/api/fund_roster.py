"""Catalogue-only discovery for the private Regular-fund roster importer."""

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from psycopg import Connection

PATH = "/api/internal/v1/fund-roster"


class FundRosterQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Literal["regular"]
    amc: str | None = Field(default=None, min_length=1, max_length=200)
    limit: int = Field(default=100, ge=1, le=100)
    after_code: int | None = Field(default=None, ge=1, lt=2**31)
    expected_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class FundRosterItem(BaseModel):
    amfi_scheme_code: int
    amc_id: int
    scheme_name: str
    plan_type: Literal["REGULAR", "UNLABELLED"]
    option_type: Literal["GROWTH", "IDCW", "DIVIDEND", "BONUS", "UNKNOWN"]


class FundRosterPage(BaseModel):
    scope: Literal["regular"]
    amc: str | None
    catalogue_revision: str
    total: int
    items: list[FundRosterItem]
    next_after_code: int | None


class FundRosterError(BaseModel):
    detail: str


def read_page(conn: Connection, query: FundRosterQuery) -> dict:
    """Count, fingerprint and page the same catalogue snapshot in the caller's transaction."""
    params = {
        "amc": query.amc,
        "after": query.after_code or 0,
        "lookahead": query.limit + 1,
    }
    population = "FROM mf.funds f WHERE f.in_scope AND NOT f.is_defunct"
    if query.amc is not None:
        amc = conn.execute(
            "SELECT amc_id FROM mf.amcs WHERE amfi_amc_name = %(amc)s", params
        ).fetchone()
        if amc is None:
            raise HTTPException(404, detail="FUND_ROSTER_AMC_NOT_FOUND")
        params["amc_id"] = amc["amc_id"]
        population += " AND f.amc_id = %(amc_id)s"

    # Bind the scan to the selected AMC and the fields returned to Insights.
    # Daily NAV/facts updates do not change this catalogue-only fingerprint.
    summary = conn.execute(
        f"""
        SELECT count(*) AS total,
               encode(sha256(convert_to(jsonb_build_array(
                   'fund-roster-v1', 'regular', %(amc)s::text,
                   jsonb_agg(jsonb_build_array(
                       f.amfi_scheme_code, f.amc_id, f.scheme_name, f.plan_type, f.option_type
                   ) ORDER BY f.amfi_scheme_code)
               )::text, 'UTF8')), 'hex') AS revision
        {population}
        """,
        params,
    ).fetchone()
    revision = summary["revision"]
    if query.expected_revision is not None and revision != query.expected_revision:
        raise HTTPException(409, detail="FUND_ROSTER_REVISION_CHANGED")

    rows = conn.execute(
        f"""
        SELECT f.amfi_scheme_code, f.amc_id, f.scheme_name, f.plan_type, f.option_type
        {population} AND f.amfi_scheme_code > %(after)s
        ORDER BY f.amfi_scheme_code
        LIMIT %(lookahead)s
        """,
        params,
    ).fetchall()
    items = rows[: query.limit]
    return {
        "scope": query.scope,
        "amc": query.amc,
        "catalogue_revision": revision,
        "total": summary["total"],
        "items": items,
        "next_after_code": items[-1]["amfi_scheme_code"] if len(rows) > query.limit else None,
    }
