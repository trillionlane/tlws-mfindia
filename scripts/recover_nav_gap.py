"""Bounded, insert-only AMFI history recovery for a reviewed DEV date window."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mfdataindia.ingest.amfi_client import AmfiClient, SCHEME_TYPES  # noqa: E402
from mfdataindia.ingest.amfi_nav_history import parse_nav_history_report  # noqa: E402
from mfdataindia.load.amfi_to_store import nav_rows  # noqa: E402
from mfdataindia.store.dsn import resolve_dsn  # noqa: E402
from mfdataindia.store.locks import acquire_nav_data_operation_lock  # noqa: E402
from mfdataindia.store.postgres import PostgresStore  # noqa: E402


def fetch_window(client, start, end):
    batches = []
    for tp in SCHEME_TYPES:
        fetched = client.fetch_nav_history(start, end, tp)
        rows, report = parse_nav_history_report(fetched.text)
        if (not report.header_rows or report.quarantined or report.unparsed_date
                or report.unparsed_nav or any(row.nav_date is None or not start <= row.nav_date <= end for row in rows)):
            raise RuntimeError(f"invalid AMFI history report for scheme type {tp}")
        batches.append((tp, fetched, rows, list(nav_rows(rows, source="AMFI_HISTORY"))))
    if not any(prices for _, _, _, prices in batches):
        raise RuntimeError("AMFI history window returned no priced rows")
    return batches


def reviewed_missing(conn, batches, *, start, end):
    """Select an exact source-day Regular roster in the caller's transaction."""
    observed = {}
    for tp, fetched, schemes, _ in batches:
        for scheme in schemes:
            if scheme.nav_date is None or not start <= scheme.nav_date <= end:
                continue
            key = (int(scheme.amfi_scheme_code), scheme.nav_date)
            if key in observed:
                raise RuntimeError("duplicate AMFI history scheme/date, identical or conflicting")
            observed[key] = (scheme, tp, fetched.content_sha256)

    eligible = {}
    for key, (scheme, tp, source_hash) in observed.items():
        if (scheme.plan_type != "REGULAR" or scheme.plan_source != "COLUMN"
                or scheme.is_defunct or scheme.nav is None or scheme.nav <= 0):
            continue
        price = list(nav_rows([scheme], source="AMFI_HISTORY"))
        if len(price) != 1:
            raise RuntimeError("positive AMFI history row did not map to one NAV")
        eligible[key] = (price[0], tp, source_hash)

    codes = sorted({code for code, _ in eligible})
    fund_rows = conn.execute("""
        SELECT f.amfi_scheme_code, f.plan_type, f.plan_source, f.in_scope,
               f.is_active, f.is_defunct, f.first_seen_in_source,
               f.last_seen_in_source, v.group_key, fam.tlws_mf_id
        FROM mf.funds f
        LEFT JOIN mf.fund_variants v USING (amfi_scheme_code)
        LEFT JOIN mf.fund_family fam ON fam.group_key = v.group_key
        WHERE f.amfi_scheme_code = ANY(%s)
        ORDER BY f.amfi_scheme_code
    """, (codes,)).fetchall()
    funds = {r["amfi_scheme_code"]: r for r in fund_rows}
    if len(funds) != len(fund_rows):
        raise RuntimeError("duplicate current fund mapping")
    committed_rows = conn.execute("""
        SELECT amfi_scheme_code, nav_date, nav
        FROM mf.nav_history WHERE nav_date BETWEEN %s AND %s
    """, (start, end)).fetchall()
    committed = {(r["amfi_scheme_code"], r["nav_date"]): r["nav"] for r in committed_rows}
    if len(committed) != len(committed_rows):
        raise RuntimeError("duplicate committed NAV key")

    selected = []
    canonical = []
    holds = Counter()
    held = []
    skipped = Counter()
    for key, (price, tp, source_hash) in sorted(eligible.items()):
        code, day = key
        nav = Decimal(price[2]).quantize(Decimal("0.0001"))
        previous = committed.get(key)
        if previous is not None and Decimal(previous).quantize(Decimal("0.0001")) != nav:
            raise RuntimeError("existing NAV differs from official history; insert-only abort")
        if previous is not None:
            continue
        fund = funds.get(code)
        if fund is None:
            skipped["NO_CURRENT_FUND"] += 1
            continue
        if not fund["in_scope"]:
            skipped["CURRENT_OUT_OF_SCOPE"] += 1
            continue
        if (fund["plan_type"] != "REGULAR" or fund["plan_source"] != "COLUMN"
                or not fund["is_active"] or fund["is_defunct"]
                or not fund["group_key"] or not fund["tlws_mf_id"]
                or fund["first_seen_in_source"] is None
                or fund["last_seen_in_source"] is None
                or not fund["first_seen_in_source"] <= day <= fund["last_seen_in_source"]):
            holds["CURRENT_IDENTITY_OR_LIFECYCLE"] += 1
            held.append([
                code, day.isoformat(), str(nav), tp, source_hash,
                "CURRENT_IDENTITY_OR_LIFECYCLE", fund["plan_type"], fund["plan_source"],
                fund["in_scope"], fund["is_active"], fund["is_defunct"],
                (fund["first_seen_in_source"].isoformat()
                 if fund["first_seen_in_source"] is not None else None),
                (fund["last_seen_in_source"].isoformat()
                 if fund["last_seen_in_source"] is not None else None),
                str(fund["group_key"]) if fund["group_key"] is not None else None,
                str(fund["tlws_mf_id"]) if fund["tlws_mf_id"] is not None else None,
            ])
            continue
        selected.append(price)
        canonical.append([code, day.isoformat(), str(nav), tp, source_hash, fund["tlws_mf_id"]])
    digest = hashlib.sha256(json.dumps(canonical, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    hold_digest = hashlib.sha256(json.dumps(held, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    return selected, digest, holds, hold_digest, skipped


def postcommit_readback(conn, rows, fetch_ids, source_hashes, *, start, end, prior_version):
    """Verify exact committed keys and the three source records after commit.

    A failure is an uncertain committed outcome: the operator must inspect it,
    never replay the window automatically.
    """
    expected = {(int(code), day): (Decimal(nav).quantize(Decimal("0.0001")), source)
                for code, day, nav, source, _ in rows}
    if len(expected) != len(rows) or len(fetch_ids) != 3 or len(set(fetch_ids)) != 3:
        raise RuntimeError("postcommit readback input differs from reviewed write")
    committed = conn.execute("""
        SELECT amfi_scheme_code, nav_date, nav, source
        FROM mf.nav_history
        WHERE amfi_scheme_code = ANY(%s) AND nav_date BETWEEN %s AND %s
    """, (sorted({code for code, _ in expected}), start, end)).fetchall()
    found = {(r["amfi_scheme_code"], r["nav_date"]): r for r in committed
             if (r["amfi_scheme_code"], r["nav_date"]) in expected}
    if len(found) != len(expected):
        raise RuntimeError("postcommit NAV keys incomplete or duplicated")
    for key, (nav, source) in expected.items():
        got = found[key]
        if Decimal(got["nav"]).quantize(Decimal("0.0001")) != nav or got["source"] != source:
            raise RuntimeError("postcommit NAV value or provenance differs")
    metadata = conn.execute("""
        SELECT fetch_id, source, entity_kind, entity_key, content_hash
        FROM mf.source_metadata WHERE fetch_id = ANY(%s)
    """, (fetch_ids,)).fetchall()
    by_id = {r["fetch_id"]: r for r in metadata}
    if len(by_id) != 3:
        raise RuntimeError("postcommit source records incomplete or duplicated")
    for tp, fetch_id, source_hash in zip(SCHEME_TYPES, fetch_ids, source_hashes, strict=True):
        got = by_id[fetch_id]
        if (got["source"] != "AMFI_HISTORY" or got["entity_kind"] != "NAV_HISTORY"
                or got["entity_key"] != f"gap:tp{tp}:{start}:{end}"
                or got["content_hash"] != source_hash):
            raise RuntimeError("postcommit source record differs")
    summary = conn.execute("SELECT dataset_version FROM mf.dataset_summary WHERE singleton").fetchone()
    if not summary or summary["dataset_version"] != prior_version + 1:
        raise RuntimeError("postcommit dataset version differs from one reviewed advance")
    digest_rows = [[code, day.isoformat(), str(nav), source]
                   for (code, day), (nav, source) in sorted(expected.items())]
    digest = hashlib.sha256(json.dumps(digest_rows, separators=(",", ":")).encode()).hexdigest()
    return {"dataset_version": summary["dataset_version"],
            "committed_rows": len(expected), "committed_key_value_sha256": digest,
            "source_fetch_ids": fetch_ids}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-date", type=date.fromisoformat, required=True)
    parser.add_argument("--to-date", type=date.fromisoformat, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-version", type=int)
    parser.add_argument("--expected-rows", type=int)
    parser.add_argument("--source-sha256", nargs=3, metavar="SHA256")
    parser.add_argument("--expected-roster-sha256")
    parser.add_argument("--expected-holds", type=int, default=0)
    parser.add_argument("--expected-hold-sha256", default=hashlib.sha256(b"[]").hexdigest())
    args = parser.parse_args(argv)
    start, end = args.from_date, args.to_date
    if not 0 <= (end - start).days < 14:
        parser.error("date window must contain 1 to 14 days")
    if args.apply and (not args.expected_version or not args.expected_rows or not args.source_sha256
                       or not args.expected_roster_sha256
                       or len(args.expected_roster_sha256) != 64
                       or any(ch not in "0123456789abcdef" for ch in args.expected_roster_sha256)):
        parser.error("--apply requires reviewed version, positive rows, three source hashes and roster SHA256")
    if args.apply and (args.expected_holds < 0 or len(args.expected_hold_sha256) != 64
                       or any(ch not in "0123456789abcdef" for ch in args.expected_hold_sha256)
                       or (args.expected_holds == 0
                           and args.expected_hold_sha256 != hashlib.sha256(b"[]").hexdigest())):
        parser.error("--apply requires exact nonnegative held count and SHA256")
    dsn = resolve_dsn(None, purpose="AMFI NAV gap recovery")
    batches = fetch_window(AmfiClient(min_delay=1, max_retries=0, timeout=120), start, end)
    hashes = [fetch.content_sha256 for _, fetch, _, _ in batches]
    if args.apply and hashes != args.source_sha256:
        raise RuntimeError("AMFI history content differs from the reviewed inputs")

    if args.apply:
        with PostgresStore(dsn) as store, store.transaction() as conn:
            conn.execute("SET LOCAL lock_timeout = '5s'")
            conn.execute("SET LOCAL statement_timeout = '480s'")
            conn.execute("SET LOCAL transaction_timeout = '840s'")
            identity = conn.execute(
                "SELECT current_database() AS database, current_user AS principal"
            ).fetchone()
            if identity != {"database": "mfdataindia", "principal": "mfdata_ingest"}:
                raise RuntimeError("NAV recovery requires the existing MFData ingestion connection")
            acquire_nav_data_operation_lock(conn)
            version = conn.execute("SELECT dataset_version FROM mf.dataset_summary WHERE singleton").fetchone()
            if not version or version["dataset_version"] != args.expected_version:
                raise RuntimeError("dataset version differs from the reviewed baseline")
            rows, roster_sha, holds, hold_sha, skipped = reviewed_missing(
                conn, batches, start=start, end=end)
            if (len(rows) != args.expected_rows or roster_sha != args.expected_roster_sha256
                    or sum(holds.values()) != args.expected_holds
                    or hold_sha != args.expected_hold_sha256):
                raise RuntimeError("reviewed NAV roster, lifecycle or count differs")
            result = store.upsert_nav(iter(rows), ensure_partitions=False)
            if result.updated or result.inserted != len(rows) or result.quarantined:
                raise RuntimeError("NAV recovery did not insert exactly the reviewed missing keys")
            fetch_ids = []
            for tp, fetch, _, source_rows in batches:
                fetch_ids.append(store.record_fetch(fetch.as_source_metadata(
                    "AMFI_HISTORY", "NAV_HISTORY", f"gap:tp{tp}:{start}:{end}"
                ) | {"records_in": len(source_rows)}))
            published = store.refresh_dataset_summary("amfi_nav_gap_recovery")
            if published["nav_last"] < max(row[1] for row in rows):
                raise RuntimeError("published summary did not reflect the recovered NAVs")
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            conn.read_only = True
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            verified = postcommit_readback(conn, rows, fetch_ids, hashes,
                                           start=start, end=end, prior_version=args.expected_version)
        print(json.dumps({"state": "INSERTED_MISSING_NAV", "rows": len(rows),
                          "by_date": dict(sorted(Counter(str(r[1]) for r in rows).items())),
                          "postcommit": verified}))
    else:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            conn.read_only = True
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            version = conn.execute("SELECT dataset_version FROM mf.dataset_summary WHERE singleton").fetchone()
            rows, roster_sha, holds, hold_sha, skipped = reviewed_missing(
                conn, batches, start=start, end=end)
        print(json.dumps({
            "state": "REVIEW_MISSING_NAV", "expected_version": version["dataset_version"],
            "source_sha256": hashes, "expected_rows": len(rows),
            "roster_sha256": roster_sha, "holds": dict(holds),
            "expected_holds": sum(holds.values()), "hold_sha256": hold_sha,
            "skipped": dict(skipped),
            "by_date": dict(sorted(Counter(str(r[1]) for r in rows).items())),
        }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
