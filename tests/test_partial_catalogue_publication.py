"""A hold that names a code freezes that code; the rest of the catalogue publishes."""
from contextlib import nullcontext
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from mfdataindia.ingest.amfi_navall import ParseReport
from mfdataindia.jobs import nav_continuity as nav
from mfdataindia.jobs.nav_health import transition
from mfdataindia.load import family_continuity as family
from mfdataindia.load.amfi_to_store import load_parsed_amfi
from mfdataindia.store.postgres import PostgresStore
from test_family_continuity_dispositions import (
    DAY, FETCH, HASH, HELD, NAMES, Result, Store, fund, incoming, recorded, row, sources,
)

ROOT = Path(__file__).resolve().parents[1]
INTEGRITY = {"funds": 5, "nav_rows": 2, "nav_max_date": DAY, "missing_families": 0,
             "orphan_families": 0, "default_partition_rows": 0}
FROZEN = (("147265", "IDENTIFIERS_CHANGED"), ("154726", "IDENTIFIERS_CHANGED"))
FROZEN_CODES = [147265, 154726]


class Rows(Result):
    """A result whose missing row reads as None, as a real connection gives."""

    def fetchone(self):
        return self.rows[0] if self.rows else None


class Partial(Store):
    """The publication's connection, answering also what a partial publication asks."""

    def __init__(self, funds, *, recorded_rows=(), digests=(), prior=None, notes=None,
                 orphan_families=()):
        super().__init__(funds, recorded_rows=recorded_rows)
        self.digests, self.prior, self.notes = iter(digests), prior, notes
        #: Committed families no variant belongs to, as a rename can leave behind.
        self.orphan_families = set(orphan_families)
        self.fingerprints, self.presence, self.loads, self.presence_sql = [], [], [], []

    def execute(self, query, params=None):
        sql = " ".join(query.split())
        if "string_agg" in sql:
            self.fingerprints.append(params[0])
            return Result([{"digest": next(self.digests, "f" * 32)}])
        if "SET last_seen_in_source" in sql:
            self.presence.append(params)
            self.presence_sql.append(sql)
            return Result([])
        if "FROM mf.source_metadata" in sql:
            return Rows([] if self.notes is None else [{"notes": self.notes}])
        if "FROM mf.fund_family" in sql:
            keys = {row_["group_key"] for row_ in self.funds} | self.orphan_families
            return Result([{"group_key": key, "tlws_mf_id": key} for key in keys])
        return super().execute(query, params)

    def latest_full_snapshot(self, **options):
        return self.prior


def catalogue(*released):
    """147265 and 154726 held; 154728 released as recorded; a stable fund and a new one."""
    transitions = [incoming(code, scheme_name=NAMES[code]) for code in HELD]
    keys = sources(transitions, transitions)[2]
    funds = [fund(1, "Fixture Mutual Fund", "REGULAR", "GROWTH", ("INFTEST00001", None),
                  "STABLE FUND")]
    for code, (issuer, plan, (option, isins), _) in HELD.items():
        funds.append(fund(code, issuer, plan, option, isins, keys[code].key))
    feed = [row(1, "Fixture Mutual Fund", "REGULAR", "GROWTH", ("INFTEST00001", None),
                "Stable Fund"), *transitions,
            row(5, "Fixture Mutual Fund", "REGULAR", "GROWTH", ("INFTEST00005", None),
                "Brand New Fund")]
    return Partial(funds, recorded_rows=recorded(*released)), feed


def publish(store, feed, monkeypatch):
    def load(store_, schemes, **options):
        store.loads.append(([int(s.amfi_scheme_code) for s in schemes], options))
        return {"catalogue": "fixture"}

    monkeypatch.setattr(nav, "load_parsed_amfi", load)
    monkeypatch.setattr(family, "rebuild", lambda conn: None)
    monkeypatch.setattr(nav.source_evidence, "append",
                        lambda conn, **kw: {"tag_input": "fixture"})
    return nav.publish_catalogue(
        store, feed, ParseReport(data_rows=len(feed), distinct_amcs=1, distinct_categories=1),
        FETCH, as_of=DAY, feed_date=DAY, scope="FULL", integrity_manifest=lambda store: INTEGRITY,
        validate_completeness=lambda *a, **kw: {}, validate_summary=lambda *a, **kw: None)


def test_partition_freezes_codes_and_blocks_on_families():
    codes = (("2", "IDENTIFIERS_CHANGED"), ("3", "MEMBERSHIP_UNRESOLVED"),
             ("2", "SOURCE_CODE_CONFLICT"))
    assert family.freeze_partition(codes) == (frozenset({2, 3}), ())
    mixed = (*codes, ("OLD FUND", "RENAME_SPLIT_MERGE_OR_IDENTITY_CONFLICT"))
    assert family.freeze_partition(mixed) == (frozenset(), mixed)
    assert family.freeze_partition(()) == (frozenset(), ())


def test_a_code_hold_freezes_only_that_code_and_the_rest_publishes(monkeypatch):
    store, feed = catalogue(154728)
    result = publish(store, feed, monkeypatch)
    assert result["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert result["holds"] == FROZEN
    assert result["frozen_codes"] == FROZEN_CODES and result["hold_count"] == 2
    assert result["renames"] == []
    assert result["snapshot"] == {"snapshot_run_id": 1, **store.snapshot_runs[0]}
    # The stable fund, the released code and the new scheme go to the load; the
    # frozen codes go only to the flag sweep, to be spared.
    assert store.loads == [([1, 154728, 5], {"source_date": DAY, "include_nav": False,
                                              "hold_codes": FROZEN_CODES})]
    assert store.presence == [(DAY, FROZEN_CODES)]
    assert store.fingerprints == [FROZEN_CODES, FROZEN_CODES]
    assert [(r[0], r[1], r[2].obj) for r in store.hold_rows] == [(HASH, DAY, FROZEN)]
    # The ledger records what was published, and the roster it was published with.
    fetch, snapshot = store.fetches[0], store.snapshot_runs[0]
    assert (fetch["records_in"], fetch["records_ok"]) == (5, 3)
    assert (snapshot["records_in"], snapshot["records_ok"]) == (5, 3)
    assert fetch["notes"]["catalogue_holds"] == [list(hold) for hold in FROZEN]
    assert fetch["notes"]["dispositions_applied"] == [154728]


def test_presence_advances_only_the_presence_column(monkeypatch):
    store, feed = catalogue(154728)
    assert publish(store, feed, monkeypatch)["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    # One statement for every frozen code, and its SET clause names one column:
    # not updated_at, not is_active, nothing a frozen code must keep byte-identical.
    (statement,) = store.presence_sql
    assert statement.startswith("UPDATE mf.funds SET ")
    set_clause = statement[len("UPDATE mf.funds SET "):].split(" WHERE ", 1)[0]
    assert set_clause == "last_seen_in_source = GREATEST(last_seen_in_source, %s)"
    assert statement.endswith("WHERE amfi_scheme_code = ANY(%s)")


def test_a_family_hold_still_blocks_the_whole_catalogue(monkeypatch):
    store, feed = catalogue()
    issuer, plan, (option, isins), _ = HELD[154728]
    old = family.read_source([row(154728, issuer, plan, option, isins, "Old Gold Fund")])[0]
    next(fund_ for fund_ in store.funds
         if fund_["amfi_scheme_code"] == 154728).update(scheme_name="Old Gold Fund",
                                                        group_key=old[154728].key)
    feed = [incoming(154728, scheme_name="New Gold Fund") if s.amfi_scheme_code == "154728"
            else s for s in feed]
    assert publish(store, feed, monkeypatch) == {
        "state": "CATALOGUE_HELD",
        "holds": FROZEN + (("154728", "IDENTIFIERS_CHANGED"),
                           (old[154728].key, "RENAME_SPLIT_MERGE_OR_IDENTITY_CONFLICT"))}
    assert store.loads == store.presence == store.fetches == []
    assert len(store.hold_rows) == 1


@pytest.mark.parametrize("case, family_hold", [
    ("second_issuer", ("STABLE FUND", "MULTIPLE_ISSUERS")),
    ("orphan_family", ("ORPHAN FAMILY", "COMMITTED_FAMILY_MEMBERSHIP_INCONSISTENT")),
])
def test_the_other_family_level_reasons_also_block_the_whole_catalogue(monkeypatch, case,
                                                                       family_hold):
    """Neither of these names a code either, so neither can be partitioned.

    Both are raised by the real resolver; the rename conflict has its own case above.
    """
    store, feed = catalogue(154728)
    if case == "second_issuer":
        # Another issuer launches a scheme whose name keys to the stable fund's family.
        feed.append(row(6, "Other Mutual Fund", "REGULAR", "GROWTH", ("INFTEST00006", None),
                        "Stable Fund"))
    else:
        # A committed family with no variant, as the November rename left 25 of.
        store.orphan_families.add("ORPHAN FAMILY")
    assert publish(store, feed, monkeypatch) == {
        "state": "CATALOGUE_HELD", "holds": FROZEN + (family_hold,)}
    # Nothing publishes, not even the stable fund: no load, no presence mark, no ledger row.
    assert store.loads == store.presence == store.fetches == []
    assert [r[2].obj for r in store.hold_rows] == [FROZEN + (family_hold,)]


def test_nothing_left_to_publish_still_holds_the_catalogue(monkeypatch):
    transitions = [incoming(154726, scheme_name=NAMES[154726])]
    key = sources(transitions, transitions)[2][154726].key
    issuer, plan, (option, isins), _ = HELD[154726]
    store = Partial([fund(154726, issuer, plan, option, isins, key)])
    assert publish(store, transitions, monkeypatch) == {
        "state": "CATALOGUE_HELD", "holds": (("154726", "IDENTIFIERS_CHANGED"),)}
    assert store.loads == store.presence == store.fetches == []


def test_a_frozen_row_that_changes_rolls_the_publication_back(monkeypatch):
    store, feed = catalogue(154728)
    store.digests = iter(["1" * 32, "2" * 32])
    with pytest.raises(RuntimeError, match="frozen scheme's committed rows changed"):
        publish(store, feed, monkeypatch)
    assert store.fetches == [] and getattr(store, "snapshot_runs", []) == []
    assert len(store.loads) == 1 and store.presence == [(DAY, FROZEN_CODES)]


def test_prices_of_a_frozen_code_stay_withheld_while_released_ones_flow(monkeypatch):
    store, feed = catalogue(154728)
    assert publish(store, feed, monkeypatch)["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert store.prices == []
    published = nav.publish_prices(store, feed, FETCH, as_of=DAY)
    assert [price[0] for price in store.prices] == [1, 154728]
    assert published["load"]["inserted"] == 2


def test_a_rerun_replays_only_a_roster_that_has_not_changed(monkeypatch):
    store, feed = catalogue(154728)
    assert publish(store, feed, monkeypatch)["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    store.prior = {"snapshot_date": DAY, "content_hash": HASH, "source_fetch_id": 1}
    store.notes = store.fetches[0]["notes"]
    again = publish(store, feed, monkeypatch)
    # The replay carries the classification too: 147265 is served, 154726 is Direct.
    assert again == {"state": "CATALOGUE_PUBLISHED_WITH_HOLDS", "holds": FROZEN,
                     "frozen_codes": FROZEN_CODES, "hold_count": 2,
                     "consumer_impacting_holds": [147265], "snapshot": store.prior}
    assert len(store.fetches) == len(store.snapshot_runs) == len(store.hold_rows) == 1
    assert len(store.loads) == len(store.presence) == 1

    # Dispositions recorded since release the frozen codes: the same feed now
    # publishes them rather than echoing the roster it published with.
    store.recorded_rows.extend(recorded(*FROZEN_CODES))
    released = publish(store, feed, monkeypatch)
    assert released["state"] == "CATALOGUE_PUBLISHED" and "holds" not in released
    assert store.fetches[1]["notes"]["catalogue_holds"] == []
    assert sorted(store.loads[1][0]) == [1, 5, *FROZEN_CODES, 154728]
    assert len(store.presence) == 1 and len(store.snapshot_runs) == 2

    # From here the same feed is unchanged, and a prior that cannot be read is
    # never taken as proof of that.
    store.prior, store.notes = {**store.prior, "source_fetch_id": 2}, store.fetches[1]["notes"]
    assert publish(store, feed, monkeypatch)["state"] == "CATALOGUE_UNCHANGED"
    assert len(store.snapshot_runs) == 2
    store.notes = None
    assert publish(store, feed, monkeypatch)["state"] == "CATALOGUE_PUBLISHED"
    assert len(store.fetches) == 3


class Cursor:
    rowcount = 2

    def __init__(self):
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.executed.append((" ".join(query.split()), params))


def test_the_flag_sweep_spares_only_the_named_codes_and_still_clears_uncoded_flags():
    store = PostgresStore.__new__(PostgresStore)
    cursor = Cursor()
    store.transaction = lambda: nullcontext(SimpleNamespace(cursor=lambda: cursor))
    store.record_flags([], replace_source="AMFI")
    store.record_flags([], replace_source="AMFI", except_codes=(154726, 147265))
    sweep = ("WHERE source = %s AND resolved_at IS NULL "
             "AND (amfi_scheme_code IS NULL OR amfi_scheme_code <> ALL(%s))")
    (plain, plain_params), (spared, spared_params) = cursor.executed
    assert sweep in plain and sweep in spared
    assert plain_params == ("AMFI", []) and spared_params == ("AMFI", [147265, 154726])


def test_the_loader_hands_held_codes_to_the_flag_sweep_and_to_nothing_else():
    class Done:
        def as_dict(self):
            return {}

    flags, funds = [], []
    store = SimpleNamespace(
        load_amcs=lambda names: Done(),
        load_funds=lambda rows: funds.append(list(rows)) or Done(),
        record_flags=lambda rows, **options: flags.append(options) or Done())
    feed = [row(1, "Fixture Mutual Fund", "REGULAR", "GROWTH", ("INFTEST00001", None),
                "Stable Fund")]
    load_parsed_amfi(store, feed, include_nav=False, include_variants=False, hold_codes=[154726])
    assert flags == [{"replace_source": "AMFI", "except_codes": [154726]}]
    assert len(funds[0]) == 1


def test_the_daily_receipt_names_a_publication_with_holds_and_stays_an_alert(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from refresh_daily_v2 import receipt

    with_holds = {"state": "CATALOGUE_PUBLISHED_WITH_HOLDS", "holds": FROZEN,
                  "frozen_codes": FROZEN_CODES, "hold_count": 2}
    result = receipt({"state": "VERIFIED_PRICES", "load": {"inserted": 3, "updated": 0}},
                     with_holds, {"nav_last": DAY, "catalogue_snapshot_date": DAY}, FETCH,
                     as_of=DAY)
    # A hold still needs a human: exit 1, and the status the alerts know.
    assert result["status"] == "DAILY_REFRESH_CATALOGUE_HELD"
    assert (result["catalogue_state"], result["hold_count"], result["frozen_codes"]) == (
        "CATALOGUE_PUBLISHED_WITH_HOLDS", 2, FROZEN_CODES)
    assert result["health"]["catalogue_state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert result["health"]["hold_count"] == 2
    assert re.fullmatch(r"[0-9a-f]{64}", result["health"]["hold_roster_sha256"])
    # The snapshot advanced, so the catalogue does not read as stale.
    assert result["health"]["last_full_catalogue_age_days"] == 0

    held = receipt({"state": "NO_VERIFIED_PRICES", "rows": 0},
                   {"state": "CATALOGUE_HELD", "holds": FROZEN}, {"nav_last": DAY},
                   FETCH, as_of=DAY)
    assert held["status"] == "DAILY_REFRESH_CATALOGUE_HELD"
    assert (held["catalogue_state"], held["hold_count"], held["frozen_codes"]) == (
        "CATALOGUE_HELD", 2, [])
    good = receipt({"state": "NO_VERIFIED_PRICES", "rows": 0}, {"state": "CATALOGUE_UNCHANGED"},
                   {"nav_last": DAY}, FETCH, as_of=DAY)
    assert good["status"] == "DAILY_REFRESH_OK"
    assert (good["catalogue_state"], good["hold_count"], good["frozen_codes"]) == (
        "CATALOGUE_UNCHANGED", 0, [])


def test_health_transitions_treat_a_publication_with_holds_as_still_held():
    def state(catalogue_state, roster=None):
        current = {"catalogue_state": catalogue_state, "last_full_catalogue_age_days": 0}
        if roster:
            current["hold_roster_sha256"] = roster
        return current

    def hold(current, previous):
        return transition(current, previous, stale_after_days=3)["hold"]

    held = state("CATALOGUE_HELD", "a" * 64)
    partial = state("CATALOGUE_PUBLISHED_WITH_HOLDS", "b" * 64)
    published = state("CATALOGUE_PUBLISHED")
    # Publishing around the holds is a change, never a recovery.
    assert hold(partial, held) == "CHANGED_HOLD"
    assert hold(partial, partial) == "REPEAT_SUPPRESSED"
    assert hold({**partial, "hold_roster_sha256": "c" * 64}, partial) == "CHANGED_HOLD"
    assert hold(published, partial) == "RECOVERED"
    assert hold(partial, published) == "NEW_HOLD"
    assert hold({**partial, "hold_roster_sha256": None}, published) == "HOLD_ROSTER_UNAVAILABLE"


# -- a hold on an unserved scheme is not a failed refresh ---------------------------------

def refresh_daily_v2(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import refresh_daily_v2
    return refresh_daily_v2


def daily(module, store, feed, monkeypatch):
    """Publish, then the daily receipt the refresh prints for that publication."""
    result = publish(store, feed, monkeypatch)
    return module.receipt({"state": "NO_VERIFIED_PRICES", "rows": 0}, result,
                          {"nav_last": DAY, "catalogue_snapshot_date": DAY}, FETCH, as_of=DAY)


def committed(store, code, **changes):
    next(fund_ for fund_ in store.funds if fund_["amfi_scheme_code"] == code).update(changes)


def test_consumer_impacting_names_frozen_codes_served_under_their_committed_identity():
    def variant(code, in_scope, defunct):
        return family.Variant(code, "KEY", "Fixture Mutual Fund", "REGULAR", "GROWTH",
                              ("INFTEST00001", None), in_scope=in_scope, defunct=defunct)

    existing = {1: variant(1, True, False), 2: variant(2, False, False), 3: variant(3, True, True)}
    assert family.consumer_impacting({3, 2, 1}, existing) == [1]
    # A code with no committed identity is not served, so its hold touches nothing served.
    assert family.consumer_impacting({4}, existing) == []
    assert family.consumer_impacting(set(), existing) == []


def test_a_hold_on_an_unserved_scheme_alone_does_not_fail_the_refresh(monkeypatch):
    from mfdataindia.jobs import nav_health

    module = refresh_daily_v2(monkeypatch)
    store, feed = catalogue(147265, 154728)  # 154726 is Direct: the only hold left
    result = daily(module, store, feed, monkeypatch)
    assert result["catalogue_state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert result["catalogue"]["consumer_impacting_holds"] == []
    # The status is exactly the token the success metric counts; the job's exit
    # rule is status == OK, so this run exits 0.
    assert result["status"] == module.OK
    # It is still a hold: recorded, counted, and its frozen code named.
    assert (result["hold_count"], result["frozen_codes"]) == (1, [154726])
    assert (result["consumer_impacting_holds"], result["out_of_scope_holds"]) == ([], [154726])
    assert len(store.hold_rows) == 1
    # The health projection keeps it a hold and carries the split as a count.
    health = nav_health.project(result)
    assert health["catalogue_state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert (health["hold_count"], health["consumer_impacting_hold_count"]) == (1, 0)


def test_a_hold_on_a_served_scheme_still_fails_the_refresh(monkeypatch):
    module = refresh_daily_v2(monkeypatch)
    store, feed = catalogue(154726, 154728)  # 147265 is Regular, in scope: the only hold left
    result = daily(module, store, feed, monkeypatch)
    assert result["status"] == module.HELD  # the failures policy's token; exit 1
    assert (result["consumer_impacting_holds"], result["out_of_scope_holds"]) == ([147265], [])


def test_one_served_hold_among_unserved_ones_fails_the_refresh_and_is_named(monkeypatch):
    module = refresh_daily_v2(monkeypatch)
    store, feed = catalogue(154728)  # 147265 served, 154726 Direct
    result = daily(module, store, feed, monkeypatch)
    assert result["status"] == module.HELD
    assert result["frozen_codes"] == [147265, 154726]
    assert (result["consumer_impacting_holds"], result["out_of_scope_holds"]) == (
        [147265], [154726])


def test_a_served_code_that_is_defunct_as_committed_is_not_consumer_impacting(monkeypatch):
    module = refresh_daily_v2(monkeypatch)
    store, feed = catalogue(154726, 154728)  # 147265 held, in scope but defunct as committed
    committed(store, 147265, is_defunct=True)
    result = daily(module, store, feed, monkeypatch)
    assert result["catalogue"]["consumer_impacting_holds"] == []
    assert result["status"] == module.OK
    assert result["out_of_scope_holds"] == [147265]


def test_the_health_projection_agrees_with_the_daily_status_in_every_case(monkeypatch):
    from mfdataindia.jobs import nav_health

    module = refresh_daily_v2(monkeypatch)
    healthy = {"catalogue_state": "CATALOGUE_PUBLISHED", "last_full_catalogue_age_days": 0}
    # (released by disposition, committed changes, is the refresh a success?)
    cases = [((147265, 154728), {}, True), ((154726, 154728), {}, False), ((154728,), {}, False),
             ((154726, 154728), {147265: {"is_defunct": True}}, True)]
    for released, changes, success in cases:
        store, feed = catalogue(*released)
        for code, change in changes.items():
            committed(store, code, **change)
        result = daily(module, store, feed, monkeypatch)
        health = nav_health.project(result)
        assert (result["status"] == module.OK) is success
        # Health keeps every hold as a hold: the state and roster are as today,
        # and a recovery is reported only when every hold clears. The count of
        # consumer-impacting holds is what agrees with the daily status.
        assert health["catalogue_state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
        assert health["hold_count"] == result["hold_count"] == len(result["frozen_codes"])
        assert health["consumer_impacting_hold_count"] == len(result["consumer_impacting_holds"])
        assert (health["consumer_impacting_hold_count"] == 0) is success
        assert nav_health.transition(health, healthy, stale_after_days=3)["hold"] == "NEW_HOLD"
        assert nav_health.transition(healthy, health, stale_after_days=3)["hold"] == "RECOVERED"
        assert nav_health.transition(health, health, stale_after_days=3)["hold"] == "REPEAT_SUPPRESSED"


def test_with_no_holds_the_refresh_is_unchanged(monkeypatch):
    module = refresh_daily_v2(monkeypatch)
    store, feed = catalogue(147265, 154726, 154728)
    result = daily(module, store, feed, monkeypatch)
    assert result["status"] == module.OK
    assert (result["hold_count"], result["frozen_codes"], result["consumer_impacting_holds"],
            result["out_of_scope_holds"]) == (0, [], None, [])
    assert result["health"]["catalogue_state"] == "CATALOGUE_PUBLISHED"
    assert result["health"]["consumer_impacting_hold_count"] == 0


def test_a_publication_that_did_not_classify_its_holds_is_never_a_success(monkeypatch):
    # The fail-closed default: an absent classification is not "none".
    module = refresh_daily_v2(monkeypatch)
    result = module.receipt(
        {"state": "NO_VERIFIED_PRICES", "rows": 0},
        {"state": "CATALOGUE_PUBLISHED_WITH_HOLDS", "holds": FROZEN, "frozen_codes": FROZEN_CODES},
        {"nav_last": DAY}, FETCH, as_of=DAY)
    assert result["status"] == module.HELD
    assert result["consumer_impacting_holds"] is None and result["out_of_scope_holds"] == []
    assert result["health"]["catalogue_state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert result["health"]["consumer_impacting_hold_count"] == result["hold_count"] == 2
