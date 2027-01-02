"""Versioned AMFI refresh with stable family IDs and independent price commits."""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
import sys

import psycopg
from psycopg.rows import dict_row

from refresh_daily import (
    IST, integrity_manifest, parse_navall, snapshot_scope, validate_dataset_summary,
    validate_feed, validate_full_snapshot_completeness,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mfdataindia.ingest.amfi_client import AmfiClient  # noqa: E402
from mfdataindia.jobs import nav_continuity as nav  # noqa: E402
from mfdataindia.jobs.nav_health import project as health_projection  # noqa: E402
from mfdataindia.load import family_continuity as family  # noqa: E402
from mfdataindia.store.dsn import resolve_dsn  # noqa: E402
from mfdataindia.store.postgres import PostgresStore  # noqa: E402

OPTIONAL_MIGRATIONS = (
    "046_fund_family_continuity.sql",
    "047_tag_input_publications.sql",
    "058_catalogue_dispositions.sql",
)
OWNER = {"database": "mfdataindia", "principal": "mfdata_admin"}
DISPOSITION_FIELDS = frozenset({
    "amfi_scheme_code", "old_option", "old_isins", "new_option", "new_isins",
    "reason", "evidence", "approved_by",
})


#: The daily status tokens. Both alert policies match these by exact equality:
#: the 'missing successful refresh' metric counts ``jsonPayload.status="DAILY_REFRESH_OK"``
#: and the failures policy counts ``jsonPayload.status="DAILY_REFRESH_CATALOGUE_HELD"``.
#: A refresh that froze only unserved schemes is a success and says exactly ``OK``.
OK = "DAILY_REFRESH_OK"
HELD = "DAILY_REFRESH_CATALOGUE_HELD"
WITH_HOLDS = "CATALOGUE_PUBLISHED_WITH_HOLDS"


def receipt(prices, catalogue, freshness, fetch, *, as_of):
    state = catalogue["state"]
    holds = catalogue.get("holds") or ()
    frozen = list(catalogue.get("frozen_codes") or ())
    # Only the publication can say which frozen codes are served under their
    # committed identity, and it says so only when it published around holds.
    # An absent classification is never taken as "none".
    classified = catalogue.get("consumer_impacting_holds")
    impacting = list(classified) if type(classified) is list else None
    if state in {"CATALOGUE_PUBLISHED", "CATALOGUE_UNCHANGED"} or impacting == []:
        status = OK
    else:
        status = HELD
    result = {
        "status": status,
        "as_of": as_of,
        "fetch": {"content_sha256": fetch.content_sha256},
        "prices": prices,
        "catalogue": catalogue,
        # A hold still needs a human, published around or not, and is still
        # recorded and listed; these fields tell the outcomes apart without
        # touching the status the alerts match.
        "catalogue_state": state,
        "hold_count": len(holds),
        "frozen_codes": frozen,
        "consumer_impacting_holds": impacting,
        "out_of_scope_holds": sorted(set(frozen) - set(impacting)) if impacting is not None else [],
        **freshness,
    }
    try:
        result["health"] = health_projection(result)
    except (KeyError, TypeError, ValueError):
        # Optional telemetry cannot turn a held catalogue into success or
        # suppress the original final receipt if its shape is unexpected.
        result["health"] = {"state": "UNAVAILABLE"}
    return result


def require_owner(store, action):
    """The one owner-connection check shared by --install and --record-dispositions."""
    identity = store.connect().execute(
        "SELECT current_database() AS database, current_user AS principal"
    ).fetchone()
    if identity != OWNER:
        raise RuntimeError(f"{action} requires the existing owner connection")


def live_feed():
    """Fetch and parse the live feed exactly as the scheduled refresh does."""
    fetch = AmfiClient(min_delay=0, max_retries=0, timeout=120).fetch_navall()
    schemes, _ = parse_navall(fetch.text)
    return fetch, family.normalize_issuers(schemes)


def classify(old, new) -> str:
    """Name how a held code's committed ISIN tuple became the incoming one."""
    if old == new:
        return "LABEL_ONLY"
    if any(was is not None and was != now for was, now in zip(old, new)):
        return "ISIN_REPLACED"
    if old[0] is None and new[0] is not None and old[1] == new[1]:
        return "PAYOUT_SLOT_FILLED"
    if old[1] is None and new[1] is not None and old[0] == new[0]:
        return "REINVEST_SLOT_FILLED"
    return "OTHER"


def _view(variant):
    return {"issuer": variant.issuer, "plan": variant.plan, "option": variant.option,
            "isins": list(variant.isins), "name": variant.name,
            "in_scope": variant.in_scope, "defunct": variant.defunct}


def hold_view(conn, schemes):
    """Current holds before any disposition applies; identifier holds carry their pattern.

    Dispositions are deliberately not passed to resolve(), so a transition that
    already has one is still listed, with ``disposition_exists`` set.
    """
    existing, keys = family.read_identities(conn)
    source, conflicts = family.read_source(family.bind_held_zerodha_issuers(schemes, existing))
    resolution = family.resolve(existing, keys, source, conflicts)
    recorded = family.read_dispositions(conn)
    holds, other = [], []
    for key, reason in resolution.holds:
        if reason != "IDENTIFIERS_CHANGED":
            other.append([key, reason])
            continue
        code = int(key)
        old, new = existing[code], source[code]
        holds.append({
            "code": code, "reason": reason, "committed": _view(old), "incoming": _view(new),
            "option_changed": old.option != new.option,
            # The resolver never releases an issuer or plan change, whatever is recorded.
            "releasable": old.issuer == new.issuer and old.plan == new.plan,
            "pattern": classify(old.isins, new.isins),
            "disposition_exists": (old.option, new.option, old.isins, new.isins)
            in recorded.get(code, ()),
        })
    holds.sort(key=lambda hold: hold["code"])
    return holds, other


def list_holds(dsn):
    fetch, schemes = live_feed()
    # Use a fresh read-only snapshot, including with a writer DSN.
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        conn.read_only = True
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        holds, other = hold_view(conn, schemes)
    return {"as_of": datetime.now(IST).date(), "source_hash": fetch.content_sha256,
            "holds": holds, "other_holds": other}


class Rejected(ValueError):
    """The disposition file does not release current holds exactly; nothing is written."""


def _isins(value, field):
    if (not isinstance(value, list) or len(value) != 2
            or any(item is not None and (not isinstance(item, str) or not item.strip())
                   for item in value)):
        raise Rejected(f"{field} must be a two-item list of ISINs or null")
    return tuple(value)


TEXT_FIELDS = ("old_option", "new_option", "reason", "evidence", "approved_by")


def disposition_rows(rows):
    """Validate the file's shape; return (code, old option, new option, old, new, texts...)."""
    if not isinstance(rows, list) or not rows:
        raise Rejected("the file must hold a non-empty JSON list of dispositions")
    parsed, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != DISPOSITION_FIELDS:
            raise Rejected("each disposition needs exactly the fields "
                           + ", ".join(sorted(DISPOSITION_FIELDS)))
        code = row["amfi_scheme_code"]
        if type(code) is not int or code <= 0:
            raise Rejected("amfi_scheme_code must be a positive integer")
        if any(not isinstance(row[field], str) or not row[field].strip()
               for field in TEXT_FIELDS):
            raise Rejected(f"code {code}: {' and '.join(TEXT_FIELDS)} must be non-empty text")
        old = _isins(row["old_isins"], "old_isins")
        new = _isins(row["new_isins"], "new_isins")
        if (row["old_option"], old) == (row["new_option"], new):
            # Nothing to release: an issuer or plan difference is never covered.
            raise Rejected(f"code {code}: the transition changes no option or ISIN")
        transition = (code, row["old_option"], row["new_option"], old, new)
        if transition in seen:
            raise Rejected(f"code {code}: the same transition appears more than once")
        seen.add(transition)
        parsed.append((*transition, row["reason"], row["evidence"], row["approved_by"]))
    return parsed


def record_dispositions(dsn, source, *, inline=False):
    """Insert reviewed dispositions that each release one current hold, or none at all.

    ``source`` is a file path or, with ``inline``, the JSON document itself, for a runtime
    whose filesystem cannot be populated. Either way it is parsed and validated before the
    feed is fetched or the store is opened.
    """
    try:
        document = json.loads(source if inline else Path(source).read_text(encoding="utf-8"))
    except OSError as unreadable:
        raise Rejected("the disposition file could not be read") from unreadable
    except ValueError as invalid:
        raise Rejected(f"the disposition {'argument' if inline else 'file'} is not "
                       "valid JSON") from invalid
    rows = disposition_rows(document)
    fetch, schemes = live_feed()
    with PostgresStore(dsn, use_copy=True) as store:
        require_owner(store, "recording catalogue dispositions")
        conn = store.connect()
        if not family.dispositions_installed(conn):
            raise Rejected("the optional schema is not installed; run --install first")
        # One snapshot for the hold check and the inserts it authorises.
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with conn.transaction():
            holds, _ = hold_view(conn, schemes)
            current = {(hold["code"], hold["committed"]["option"], hold["incoming"]["option"],
                        tuple(hold["committed"]["isins"]), tuple(hold["incoming"]["isins"])):
                       (hold["disposition_exists"], hold["releasable"]) for hold in holds}
            for code, old_option, new_option, old, new, *_ in rows:
                key = (code, old_option, new_option, old, new)
                if key not in current:
                    raise Rejected(f"code {code}: {old_option} {list(old)} -> {new_option} "
                                   f"{list(new)} is not a current IDENTIFIERS_CHANGED hold")
                exists, releasable = current[key]
                if not releasable:
                    raise Rejected(f"code {code}: issuer or plan changed as well, which no "
                                   "disposition can release")
                if exists:
                    raise Rejected(f"code {code}: this transition already has a disposition")
            # executemany is a cursor method; a psycopg connection has none.
            with conn.cursor() as cur:
                cur.executemany("""
                    INSERT INTO mf_identity.catalogue_dispositions
                        (amfi_scheme_code, old_option, old_isin_payout, old_isin_reinvest,
                         new_option, new_isin_payout, new_isin_reinvest,
                         reason, evidence, approved_by, source_hash)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, [(code, old_option, *old, new_option, *new,
                       reason, evidence, approved_by, fetch.content_sha256)
                      for code, old_option, new_option, old, new, reason, evidence, approved_by
                      in rows])
    return {"recorded": [{"amfi_scheme_code": code, "old_option": old_option,
                          "new_option": new_option, "old_isins": list(old), "new_isins": list(new)}
                         for code, old_option, new_option, old, new, *_ in rows],
            "source_hash": fetch.content_sha256}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="Read NAV and catalogue freshness")
    mode.add_argument("--list-holds", action="store_true",
                      help="Show current catalogue holds against the live AMFI feed")
    mode.add_argument("--record-dispositions", metavar="FILE",
                      help="Record reviewed option and ISIN transitions that each release one "
                           "current hold")
    mode.add_argument("--record-dispositions-json", metavar="JSON",
                      help="The same, with the document given inline, for a runtime whose "
                           "filesystem cannot be populated")
    mode.add_argument("--install", action="store_true", help="Install the optional family identity schema")
    opts = parser.parse_args(argv)
    dsn = resolve_dsn(None, purpose="the governed AMFI continuity refresh")
    if opts.install:
        root = Path(__file__).resolve().parents[1]
        with PostgresStore(dsn, use_copy=True) as store:
            require_owner(store, "family identity installation")
            applied = store.apply_migrations(root / "sql/optional", files=OPTIONAL_MIGRATIONS)
        print(json.dumps({"applied": applied}, sort_keys=True))
        return 0
    if opts.list_holds:
        print(json.dumps(list_holds(dsn), default=str, sort_keys=True))
        return 0
    # Either disposition mode takes this one path; only where the document comes from differs.
    # Tested with `is not None` so an empty argument is refused here, not left to fall through
    # to the daily refresh.
    if opts.record_dispositions is not None or opts.record_dispositions_json is not None:
        inline = opts.record_dispositions_json is not None
        try:
            result = record_dispositions(
                dsn, opts.record_dispositions_json if inline else opts.record_dispositions,
                inline=inline)
        except Rejected as rejected:
            print(json.dumps({"state": "REJECTED", "reason": str(rejected), "recorded": []},
                             sort_keys=True))
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0
    if opts.status:
        # Use a fresh read-only transaction, including with a writer DSN.
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            conn.read_only = True
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            row = conn.execute("""
                SELECT nav_last, dataset_version, (
                    SELECT max(snapshot_date) FROM mf.source_snapshot_runs
                    WHERE source='AMFI' AND snapshot_scope='FULL'
                ) AS catalogue_snapshot_date
                FROM mf.dataset_summary WHERE singleton
            """).fetchone()
        print(json.dumps(row, default=str, sort_keys=True))
        return 0
    scope = snapshot_scope()
    if scope != "FULL":
        parser.error("continuity refresh requires FULL scope")
    as_of = datetime.now(IST).date()
    fetch = AmfiClient(min_delay=0, max_retries=0, timeout=120).fetch_navall()
    schemes, report = parse_navall(fetch.text)
    feed_date = validate_feed(schemes, report, as_of=as_of)
    schemes = family.normalize_issuers(schemes)
    with PostgresStore(dsn) as store:
        # Require the stable identity schema before any data publication.
        store.connect().execute("SELECT 1 FROM mf_identity.variant_families LIMIT 0")
        prices = nav.publish_prices(store, schemes, fetch, as_of=as_of)
        # Keep stdout to one final receipt for the post-success tag hook.
        print(json.dumps({"prices": prices}, default=str, sort_keys=True), file=sys.stderr, flush=True)
        catalogue = nav.publish_catalogue(
            store, schemes, report, fetch, as_of=as_of, feed_date=feed_date, scope=scope,
            integrity_manifest=integrity_manifest,
            validate_completeness=validate_full_snapshot_completeness,
            validate_summary=validate_dataset_summary,
        )
        result = receipt(prices, catalogue, nav.freshness(store), fetch, as_of=as_of)
        print(json.dumps(result, default=str, sort_keys=True), flush=True)
    return 0 if result["status"] == OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
