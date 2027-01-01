#!/usr/bin/env python3
"""Apply pending forward migrations with checksum verification."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mfdataindia.store.dsn import DsnError, describe_dsn, resolve_dsn  # noqa: E402
from mfdataindia.store.postgres import PostgresStore  # noqa: E402
from mfdataindia.audit import nav_integrity  # noqa: E402
from mfdataindia.jobs.nav_calculations import any_observed, recompute_stale  # noqa: E402


def stale_assessments(conn) -> list[int]:
    """Codes whose quality assessment is missing or behind the current summary.

    Small tables only; whether a code has any NAV is probed separately, one
    code at a time, by the caller.
    """
    return [row["amfi_scheme_code"] for row in conn.execute(
        "SELECT r.amfi_scheme_code FROM mf.nav_source_revisions r "
        "LEFT JOIN mf.nav_quality_assessments q USING(amfi_scheme_code) "
        "CROSS JOIN mf.dataset_summary ds WHERE ds.singleton AND "
        "(q.assessed_source_revision IS DISTINCT FROM r.revision "
        "OR q.assessed_dataset_version IS DISTINCT FROM ds.dataset_version "
        "OR q.methodology_version IS DISTINCT FROM %s) ORDER BY 1",
        (nav_integrity.METHODOLOGY_VERSION,))]


def main() -> int:
    try:
        dsn = resolve_dsn(purpose="the migration runner")
    except DsnError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.info("target database: %s", describe_dsn(dsn))
    with PostgresStore(dsn, use_copy=True) as store:
        applied = store.apply_migrations(ROOT / "sql")
        # Seed the new projections BEFORE deployment promotes a strict API.
        # Retry also repairs an interrupted baseline after 022 itself committed.
        # Published/source facts and authoritative NAVs are never rewritten.
        with store.transaction() as conn:
            from mfdataindia.store.locks import acquire_nav_data_operation_lock

            acquire_nav_data_operation_lock(conn)
            conn.execute("SET LOCAL statement_timeout = '120s'")
            # Neither check joins or EXISTS-joins mf.nav_history. The planner
            # flattens either into an aggregate over every partition, a scan of
            # the whole NAV table, which exceeded this timeout on a deploy with
            # nothing stale to find. Each stale code is probed on its key instead,
            # and with nothing stale the NAV table is not read at all.
            codes = recompute_stale(conn)
            if any_observed(conn, stale_assessments(conn)):
                nav_integrity.assess(conn, verify_current=True)
        logging.info("versioned calculation baseline ready; recomputed %d funds", len(codes))
        # Current eligible enrollment is explicit trusted creator metadata.
        # A reader-reconciliation failure must not undo unrelated migration or
        # ingestion work; the hook reports it without claiming API readiness.
        from mfdataindia.datasets.enrollment import after_migrations, emit_report
        with store.transaction() as conn:
            enrollment = after_migrations(conn)
        logging.info("consumer dataset reconciliation: %s", emit_report(enrollment))
    if applied:
        logging.info("applied %d migration(s): %s", len(applied), ", ".join(applied))
    else:
        logging.info("schema already current; no migrations applied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
