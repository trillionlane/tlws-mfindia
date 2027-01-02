"""A recorded disposition releases exactly one reviewed identity transition."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timezone
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
import pytest

from mfdataindia.ingest.amfi_client import FetchResult
from mfdataindia.ingest.amfi_navall import ParseReport, parse_navall
from mfdataindia.jobs import nav_continuity as nav
from mfdataindia.load import family_continuity as family
from test_nav_family_continuity import DAY, scheme, sundaram_idcw, zerodha

ROOT = Path(__file__).resolve().parents[1]

# The three transitions that held the DEV catalogue from 29 Dec 2026. AMFI filled
# the empty payout/growth slot and left the reinvestment ISIN unchanged; 154728's
# option label also moved from a bare REINVESTMENT (parsed as UNKNOWN) to IDCW.
# code: issuer, plan, committed (option, ISINs), incoming (option, ISINs)
HELD = {
    147265: ("Kotak Mahindra Mutual Fund", "REGULAR",
             ("IDCW", (None, "INF174KA1EB2")), ("IDCW", ("INF174KA1EA4", "INF174KA1EB2"))),
    154726: ("Shriram Mutual Fund", "DIRECT",
             ("IDCW", (None, "INF680P01695")), ("IDCW", ("INF680P01679", "INF680P01695"))),
    154728: ("Shriram Mutual Fund", "REGULAR",
             ("UNKNOWN", (None, "INF680P01703")), ("IDCW", ("INF680P01687", "INF680P01703"))),
}
RELEASES = {code: {(old[0], new[0], old[1], new[1])} for code, (_, _, old, new) in HELD.items()}


def row(code, issuer, plan, option, isins, name=None):
    return replace(scheme(code, name or f"Fund {code}", isins[0], amc=issuer, plan=plan),
                   option=option, isin_div_reinvestment=isins[1])


def sources(old_rows, new_rows):
    """(before, family ids, incoming, conflicts), as publish_catalogue builds them."""
    before, _ = family.read_source(old_rows)
    after, conflicts = family.read_source(new_rows)
    return before, {row_.key: row_.key for row_ in before.values()}, after, conflicts


def held(code, new_rows, dispositions=None):
    before, _, after, conflicts = sources(
        [row(code, *HELD[code][:2], *HELD[code][2])], new_rows)
    return family.resolve(before, {before[code].key: before[code].key}, after, conflicts,
                          dispositions=dispositions)


def incoming(code, option=None, isins=None, **change):
    return replace(row(code, *HELD[code][:2], option or HELD[code][3][0],
                       isins or HELD[code][3][1]), **change)


def test_disposition_releases_exactly_its_transition():
    code = 154728  # the one whose option label changed as well
    assert held(code, [incoming(code)]).holds == (("154728", "IDENTIFIERS_CHANGED"),)
    assert held(code, [incoming(code)], RELEASES) == family.Resolution((), ())
    before, _, after, _ = sources([row(code, *HELD[code][:2], *HELD[code][2])], [incoming(code)])
    assert family.released_by_disposition(before[code], after[code], RELEASES)
    assert not family.released_by_disposition(before[code], after[code], None)


@pytest.mark.parametrize("other", [
    {"isins": ("INF680P01699", "INF680P01703")},  # a different ISIN in the filled slot
    {"isins": ("INF680P01687", "INF680P01799")},  # the approved payout; reinvestment replaced
    {"option": "GROWTH"},  # a different incoming option
    # Not here: only the option label moving, slot still empty. An unknown option
    # AMFI later names completes the identity by rule (D9); see
    # test_family_continuity_label_completion.py.
])
def test_same_code_with_a_different_incoming_transition_still_holds(other):
    assert held(154728, [incoming(154728, **other)], RELEASES).holds == (
        ("154728", "IDENTIFIERS_CHANGED"),)


def test_disposition_for_another_code_or_committed_transition_releases_nothing():
    for dispositions in (
            {154726: RELEASES[154728]},
            {154728: {("UNKNOWN", "IDCW", (None, "INF680P01618"), HELD[154728][3][1])}}):
        assert held(154728, [incoming(154728)], dispositions).holds == (
            ("154728", "IDENTIFIERS_CHANGED"),)


@pytest.mark.parametrize("change", [{"amc": "Other Mutual Fund"}, {"plan_type": "DIRECT"}])
def test_changed_issuer_or_plan_still_holds_with_a_matching_disposition(change):
    assert held(154728, [incoming(154728, **change)], RELEASES).holds == (
        ("154728", "IDENTIFIERS_CHANGED"),)


def test_changed_option_needs_its_recorded_transition():
    # (c3) the same ISIN transition recorded without the option change releases nothing
    isins_only = {154728: {("IDCW", "IDCW", HELD[154728][2][1], HELD[154728][3][1])}}
    assert held(154728, [incoming(154728)], isins_only).holds == (
        ("154728", "IDENTIFIERS_CHANGED"),)
    # (c4) with the recorded option transition it is released
    assert held(154728, [incoming(154728)], RELEASES) == family.Resolution((), ())
    # An option AMFI names where the committed one was unknown completes the identity by
    # rule (D9): with the recorded pair or without it, there is no hold to release.
    label = ("IDCW", (None, "INF680P01703"))
    recorded = {154728: {("UNKNOWN", "IDCW", label[1], label[1])}}
    assert held(154728, [incoming(154728, option="IDCW", isins=label[1])], recorded).holds == ()
    assert held(154728, [incoming(154728, option="IDCW", isins=label[1])]).holds == ()


def test_matches_honours_dispositions_so_an_approved_transition_does_not_block_a_rename():
    code = 154728
    before, ids, after, conflicts = sources(
        [row(code, *HELD[code][:2], *HELD[code][2], "Old Gold Fund")],
        [incoming(code, scheme_name="New Gold Fund")])
    old_key = before[code].key
    blocked = family.resolve(before, ids, after, conflicts)
    assert blocked.renames == ()
    assert set(blocked.holds) == {(str(code), "IDENTIFIERS_CHANGED"),
                                  (old_key, "RENAME_SPLIT_MERGE_OR_IDENTITY_CONFLICT")}
    assert family.resolve(before, ids, after, conflicts, dispositions=RELEASES) == (
        family.Resolution((family.Rename(old_key, old_key, after[code].key, (code,)),), ()))


NAMES = {
    147265: "Kotak Floating Interest Rates Fund-Regular Plan-IDCW",
    154726: "Shriram Gold ETF Passive FOF-Direct Plan-IDCW",
    154728: "Shriram Gold ETF Passive FOF-Regular Plan-IDCW",
}


def test_three_december_transitions_go_held_then_released():
    old = [row(code, *HELD[code][:2], *HELD[code][2], NAMES[code]) for code in HELD]
    new = [incoming(code, scheme_name=NAMES[code]) for code in HELD]
    args = sources(old, new)
    decision = family.resolve(*args)
    assert decision.renames == ()
    assert decision.holds == tuple(sorted((str(code), "IDENTIFIERS_CHANGED") for code in HELD))
    assert family.resolve(*args, dispositions=RELEASES) == family.Resolution((), ())
    # Releasing two leaves the third exactly where it was.
    partial = {code: RELEASES[code] for code in (147265, 154726)}
    assert family.resolve(*args, dispositions=partial).holds == (
        ("154728", "IDENTIFIERS_CHANGED"),)


CASES = {
    "zerodha-rename": (zerodha(True), family.normalize_issuers(zerodha(False))),
    "sundaram-idcw": (sundaram_idcw(with_reinvestment=False),
                      sundaram_idcw(with_reinvestment=True)),
    "split-or-conflict": (
        [scheme(1, "Old Index Fund", "INFTEST00001"),
         scheme(2, "Old Index Fund", "INFTEST00002", plan="DIRECT"),
         scheme(3, "Stable Equity Fund", "INFTEST00003")],
        [scheme(1, "New Index Fund", "INFTEST00099"),
         scheme(2, "Old Index Fund", "INFTEST00002", plan="DIRECT"),
         scheme(3, "Stable Equity Fund", "INFTEST00003")]),
    "whole-family-rename": (
        [scheme(1, "Old Fund", "INFTEST00001"),
         scheme(2, "Old Fund", "INFTEST00002", plan="DIRECT")],
        [scheme(1, "New Fund", "INFTEST00001")]),
}
# (rename count, hold reasons) each fixture produces today.
TODAY = {
    "zerodha-rename": (25, set()),
    "sundaram-idcw": (0, set()),
    "split-or-conflict": (0, {"RENAME_SPLIT_MERGE_OR_IDENTITY_CONFLICT", "IDENTIFIERS_CHANGED"}),
    "whole-family-rename": (0, {"RENAME_SPLIT_MERGE_OR_IDENTITY_CONFLICT"}),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_without_disposition_rows_resolution_is_unchanged(case):
    args = sources(*CASES[case])
    current = family.resolve(*args)
    renames, reasons = TODAY[case]
    assert len(current.renames) == renames and {reason for _, reason in current.holds} == reasons
    unrelated = {999999: {("IDCW", "GROWTH", (None, "INFTEST00001"), ("INFTEST00002", "X"))}}
    assert family.resolve(*args, dispositions={}) == current
    assert family.resolve(*args, dispositions=unrelated) == current


def test_released_by_disposition_counts_only_transitions_that_needed_it():
    before, _ = family.read_source(sundaram_idcw(with_reinvestment=False))
    after, _ = family.read_source(sundaram_idcw(with_reinvestment=True))
    hardcoded = {154124: {("IDCW", "IDCW", before[154124].isins, after[154124].isins)}}
    assert family.released_by_disposition(before[154124], after[154124], hardcoded) is False
    assert family.released_by_disposition(after[154124], after[154124], hardcoded) is False


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0]

    def __iter__(self):
        return iter(self.rows)


def disposition(code, old_option, new_option, old, new):
    return {"amfi_scheme_code": code, "old_option": old_option, "new_option": new_option,
            "old_isin_payout": old[0], "old_isin_reinvest": old[1],
            "new_isin_payout": new[0], "new_isin_reinvest": new[1]}


def recorded(*codes):
    return [disposition(code, HELD[code][2][0], HELD[code][3][0], HELD[code][2][1],
                        HELD[code][3][1]) for code in codes]


def test_read_dispositions_keeps_the_option_and_empty_slots_and_waits_for_the_schema():
    class Connection:
        def __init__(self, present=True, rows=()):
            self.present, self.rows, self.queries = present, list(rows), []

        def execute(self, query, params=None):
            self.queries.append(query)
            return Result([{"present": self.present}] if "to_regclass" in query else self.rows)

    rows = [*recorded(154728), disposition(154728, "UNKNOWN", "IDCW", (None, "X"), ("Y", "X"))]
    assert family.read_dispositions(Connection(rows=rows)) == {
        154728: {("UNKNOWN", "IDCW", (None, "INF680P01703"), ("INF680P01687", "INF680P01703")),
                 ("UNKNOWN", "IDCW", (None, "X"), ("Y", "X"))}}
    absent = Connection(present=False, rows=rows)
    assert family.read_dispositions(absent) == {}
    assert family.dispositions_installed(absent) is False
    assert len(absent.queries) == 2 and all("to_regclass" in q for q in absent.queries)


# -- operator commands and publication, with only the database and the feed faked --

FEED = "\n".join([
    "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;"
    "Net Asset Value;Date",
    "Open Ended Schemes(Debt Scheme - Floating Rate Fund)",
    "Kotak Mahindra Mutual Fund",
    "147265;INF174KA1EA4;INF174KA1EB2;Kotak Floating Interest Rates Fund-Regular Plan-IDCW;"
    "Regular Plan;IDCW;10.1234;31-Dec-2026",
    "Open Ended Schemes(Solution Oriented Scheme - Gold ETF Fund of Fund)",
    "Shriram Mutual Fund",
    "154726;INF680P01679;INF680P01695;Shriram Gold ETF Passive FOF-Direct Plan-IDCW;"
    "Direct Plan;IDCW;10.1234;31-Dec-2026",
    "154728;INF680P01687;INF680P01703;Shriram Gold ETF Passive FOF-Regular Plan-IDCW;"
    "Regular Plan;IDCW;10.1234;31-Dec-2026",
    "Open Ended Schemes(Debt Scheme - Floater Fund)",
    "Fixture Mutual Fund",
    "160001;INFTEST00001;INFTEST00099;Replaced ISIN Fund-Regular Plan-IDCW;"
    "Regular Plan;IDCW;10.1234;31-Dec-2026",
    "160002;INFTEST00003;INFTEST00004;Label Only Fund-Regular Plan-IDCW;"
    "Regular Plan;IDCW;10.1234;31-Dec-2026",
    "170000;INFTEST00011;INFTEST00012;Conflicting Rows Fund-Regular Plan-IDCW;"
    "Regular Plan;IDCW;10.1234;31-Dec-2026",
    "170000;INFTEST00021;INFTEST00022;Conflicting Rows Fund-Regular Plan-IDCW;"
    "Regular Plan;IDCW;10.1234;31-Dec-2026",
])
HASH = "c" * 64
FETCH = FetchResult("https://portal.amfiindia.com/spages/NAVAll.txt", 200, FEED, HASH, len(FEED),
                    datetime(2026, 12, 31, 15, tzinfo=timezone.utc), 0, "FIXTURE")
# Everything a held code shows in --list-holds, as (code, option_changed, pattern). 160002,
# "Label Only Fund", is no longer listed: its committed option was unknown and AMFI named it
# with the ISINs unchanged, which completes the identity by rule (D9).
LISTING = [(147265, False, "PAYOUT_SLOT_FILLED"), (154726, False, "PAYOUT_SLOT_FILLED"),
           (154728, True, "PAYOUT_SLOT_FILLED"), (160001, False, "ISIN_REPLACED")]


def fund(code, issuer, plan, option, isins, key):
    return {"amfi_scheme_code": code, "group_key": key, "amfi_amc_name": issuer,
            "plan_type": plan, "option_type": option, "isin_growth_or_div_payout": isins[0],
            "isin_div_reinvest": isins[1], "scheme_name": f"Fund {code}",
            "in_scope": plan == "REGULAR", "is_defunct": False}


def committed_funds():
    """What mf.funds would hold if the live feed had made these changes."""
    incoming, _ = family.read_source(family.normalize_issuers(parse_navall(FEED)[0]))
    rows = [fund(code, issuer, plan, old[0], old[1], incoming[code].key)
            for code, (issuer, plan, old, _) in HELD.items()]
    fixtures = [("Fixture Mutual Fund", 160001, "IDCW", ("INFTEST00001", "INFTEST00002")),
                ("Fixture Mutual Fund", 160002, "UNKNOWN", ("INFTEST00003", "INFTEST00004"))]
    return [*rows, *(fund(code, issuer, "REGULAR", option, isins, incoming[code].key)
                     for issuer, code, option, isins in fixtures)]


def dispositions(*codes):
    return [{"amfi_scheme_code": code, "old_option": HELD[code][2][0],
             "old_isins": list(HELD[code][2][1]), "new_option": HELD[code][3][0],
             "new_isins": list(HELD[code][3][1]), "reason": "AMFI filled the empty payout slot",
             "evidence": "AMFI NAVAll.txt 29 Dec 2026", "approved_by": "owner"} for code in codes]


class Cursor:
    """What a psycopg cursor offers. ``executemany`` lives here, not on the connection."""

    def __init__(self, conn):
        self.conn = conn

    def executemany(self, query, params):
        assert "INSERT INTO mf_identity.catalogue_dispositions" in query
        self.conn.inserts.extend(params)
        columns = ("amfi_scheme_code", "old_option", "old_isin_payout", "old_isin_reinvest",
                   "new_option", "new_isin_payout", "new_isin_reinvest")
        self.conn.pending.extend(dict(zip(columns, row[:7])) for row in params)


class Database:
    """Answers only what the refresh and its operator commands ask of a connection.

    Shaped like a psycopg connection: it has ``execute``, ``transaction`` and
    ``cursor``, and no ``executemany``, so a caller that reaches for one on the
    connection fails here as it would against the real driver.
    """

    def __init__(self, funds=(), *, recorded_rows=(), installed=True, principal="mfdata_admin"):
        self.funds, self.recorded_rows, self.installed, self.principal = (
            list(funds), list(recorded_rows), installed, principal)
        self.inserts, self.hold_rows, self.snapshots, self.prices, self.fetches = [], [], [], [], []
        self.read_only = self.isolation_level = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def connect(self):
        return self

    @contextmanager
    def cursor(self):
        yield Cursor(self)

    @contextmanager
    def transaction(self, savepoint_name=None, force_rollback=False):
        # PostgreSQL takes the isolation level from the connection at BEGIN, and a
        # write becomes visible to later reads only once the block commits.
        self.snapshots.append(self.isolation_level)
        self.pending = []
        try:
            yield self
        except BaseException:
            raise
        self.recorded_rows.extend(self.pending)

    def execute(self, query, params=None):
        sql = " ".join(query.split())
        if "current_database()" in sql:
            return Result([{"database": "mfdataindia", "principal": self.principal}])
        if "to_regclass" in sql:
            return Result([{"present": self.installed}])
        if "FROM mf.funds f" in sql:
            return Result(self.funds)
        if "FROM mf.fund_family" in sql:
            return Result([{"group_key": key, "tlws_mf_id": key}
                           for key in {row_["group_key"] for row_ in self.funds}])
        if "FROM mf_identity.catalogue_dispositions" in sql:
            return Result(self.recorded_rows)
        if sql.endswith("AS acquired"):
            return Result([{"acquired": True}])
        if sql.endswith("AS released"):
            return Result([{"released": True}])
        if "INSERT INTO mf_identity.catalogue_holds" in sql:
            self.hold_rows.append(params)
            return Result([])
        if "FROM mf.nav_source_revisions" in sql:
            return Result([])  # no calculation is stale in a fixture catalogue
        raise AssertionError(sql)


class Store(Database):
    """The same connection as PostgresStore presents it to the publication jobs."""

    autocommit = True
    info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)

    def latest_full_snapshot(self, **options):
        return None

    @contextmanager
    def transaction(self):
        yield self

    def upsert_nav(self, rows):
        self.prices.extend(rows)
        count = {"inserted": len(self.prices), "updated": 0}
        return SimpleNamespace(**count, as_dict=lambda: dict(count))

    def record_fetch(self, meta):
        self.fetches.append(meta)
        return len(self.fetches)

    def record_snapshot_run(self, **fields):
        self.snapshot_runs = getattr(self, "snapshot_runs", []) + [fields]
        return {"snapshot_run_id": len(self.snapshot_runs), **fields}

    def refresh_dataset_summary(self, name, **options):
        self.summaries = getattr(self, "summaries", []) + [name]


def test_the_fake_connection_has_no_executemany_as_psycopg_has_none():
    # The operator insert path reached for executemany on the connection, which
    # psycopg does not have; a fake that offered one hid it until DEV. Keep the fake honest.
    with pytest.raises(AttributeError):
        Database().executemany("INSERT INTO mf_identity.catalogue_dispositions VALUES (%s)", [])
    with Database().cursor() as cur:
        assert hasattr(cur, "executemany")


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("refresh_daily_v2")
    calls = []

    def client(**options):
        calls.append(options)
        return SimpleNamespace(fetch_navall=lambda: FETCH)

    def resolve_dsn(explicit, *, purpose):
        return "postgresql://fixture"

    monkeypatch.setattr(module, "AmfiClient", client)
    monkeypatch.setattr(module, "resolve_dsn", resolve_dsn)
    return module, calls


def listing(module, monkeypatch, capsys, database):
    opened = {}

    def connect(dsn, **options):
        opened.update(options)
        return database

    monkeypatch.setattr(module.psycopg, "connect", connect)
    assert module.main(["--list-holds"]) == 0
    return json.loads(capsys.readouterr().out), opened


def test_list_holds_classifies_the_december_transitions_and_exits_zero(cli, monkeypatch, capsys):
    module, calls = cli
    database = Database(committed_funds())
    report, opened = listing(module, monkeypatch, capsys, database)
    assert calls == [{"min_delay": 0, "max_retries": 0, "timeout": 120}]
    assert opened == {"row_factory": dict_row} and database.read_only is True
    assert database.isolation_level == psycopg.IsolationLevel.REPEATABLE_READ
    assert database.inserts == []
    assert report["source_hash"] == HASH and date.fromisoformat(report["as_of"])
    assert report["other_holds"] == [["170000", "SOURCE_CODE_CONFLICT"]]
    assert [h["releasable"] for h in report["holds"]] == [True] * 4
    assert [(h["code"], h["option_changed"], h["pattern"], h["disposition_exists"])
            for h in report["holds"]] == [(*entry, False) for entry in LISTING]
    # The code whose option AMFI named completes by rule and needs no disposition, so the
    # operator is not asked for one.
    assert 160002 not in [h["code"] for h in report["holds"]]
    regular = report["holds"][2]
    assert regular["committed"] == {
        "issuer": "Shriram Mutual Fund", "plan": "REGULAR", "option": "UNKNOWN",
        "isins": [None, "INF680P01703"], "name": "Fund 154728",
        "in_scope": True, "defunct": False}
    assert regular["incoming"] == {
        "issuer": "Shriram Mutual Fund", "plan": "REGULAR", "option": "IDCW",
        "isins": ["INF680P01687", "INF680P01703"], "name": NAMES[154728],
        "in_scope": True, "defunct": False}


def test_list_holds_marks_recorded_dispositions_and_survives_the_absent_schema(cli, monkeypatch,
                                                                              capsys):
    module, _ = cli
    for installed, rows in ((True, recorded(154728)), (False, recorded(154728))):
        database = Database(committed_funds(), recorded_rows=rows, installed=installed)
        report, _ = listing(module, monkeypatch, capsys, database)
        assert [(h["code"], h["disposition_exists"]) for h in report["holds"]] == [
            (147265, False), (154726, False), (154728, installed), (160001, False)]


def test_record_dispositions_rejects_a_file_that_misses_a_current_hold_and_writes_nothing(
        cli, monkeypatch, tmp_path, capsys):
    module, _ = cli
    database = Database(committed_funds())
    monkeypatch.setattr(module, "PostgresStore", lambda dsn, **options: database)
    path = tmp_path / "dispositions.json"
    mismatch = dispositions(147265, 154726, 154728)
    mismatch[2]["old_option"] = "IDCW"  # the committed label is UNKNOWN, so this is not the hold
    path.write_text(json.dumps(mismatch))
    assert module.main(["--record-dispositions", str(path)]) == 1
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["state"] == "REJECTED" and rejected["recorded"] == []
    assert ("code 154728: IDCW [None, 'INF680P01703'] -> IDCW ['INF680P01687', 'INF680P01703'] "
            "is not a current IDENTIFIERS_CHANGED hold") == rejected["reason"]
    assert database.inserts == []
    # The refused run still computed its holds under one snapshot.
    assert database.snapshots == [psycopg.IsolationLevel.REPEATABLE_READ]

    path.write_text(json.dumps(dispositions(147265, 154726, 154728)))
    assert module.main(["--record-dispositions", str(path)]) == 0
    text = ("AMFI filled the empty payout slot", "AMFI NAVAll.txt 29 Dec 2026", "owner", HASH)
    expected = [
        (147265, "IDCW", None, "INF174KA1EB2", "IDCW", "INF174KA1EA4", "INF174KA1EB2", *text),
        (154726, "IDCW", None, "INF680P01695", "IDCW", "INF680P01679", "INF680P01695", *text),
        (154728, "UNKNOWN", None, "INF680P01703", "IDCW", "INF680P01687", "INF680P01703", *text)]
    assert json.loads(capsys.readouterr().out) == {
        "recorded": [{"amfi_scheme_code": code, "old_option": HELD[code][2][0],
                      "new_option": HELD[code][3][0], "old_isins": list(HELD[code][2][1]),
                      "new_isins": list(HELD[code][3][1])} for code in sorted(HELD)],
        "source_hash": HASH}
    assert database.inserts == expected
    assert database.snapshots == [psycopg.IsolationLevel.REPEATABLE_READ] * 2

    # Recording the same transitions again is refused, not silently repeated.
    assert module.main(["--record-dispositions", str(path)]) == 1
    assert "already has a disposition" in json.loads(capsys.readouterr().out)["reason"]


def test_record_dispositions_refuses_a_row_the_resolver_could_never_release(cli, monkeypatch,
                                                                           tmp_path, capsys):
    module, _ = cli
    funds = committed_funds()
    # The committed issuer differs from the feed's. The option and ISIN transition is the
    # familiar one, but the resolver never releases an issuer change, whatever is recorded.
    next(row for row in funds if row["amfi_scheme_code"] == 154728)["amfi_amc_name"] = (
        "Other Mutual Fund")
    database = Database(funds)
    report, _ = listing(module, monkeypatch, capsys, database)
    assert [h["releasable"] for h in report["holds"]] == [True, True, False, True]
    monkeypatch.setattr(module, "PostgresStore", lambda dsn, **options: database)
    path = tmp_path / "dispositions.json"
    path.write_text(json.dumps(dispositions(147265, 154728)))
    assert module.main(["--record-dispositions", str(path)]) == 1
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["state"] == "REJECTED" and rejected["recorded"] == []
    assert rejected["reason"] == ("code 154728: issuer or plan changed as well, which no "
                                  "disposition can release")
    # The releasable row in the same file is not written either.
    assert database.inserts == []


def test_record_dispositions_rejects_malformed_files_before_any_write(cli, monkeypatch, tmp_path,
                                                                      capsys):
    module, _ = cli
    database = Database(committed_funds())
    monkeypatch.setattr(module, "PostgresStore", lambda dsn, **options: database)
    path = tmp_path / "dispositions.json"
    valid = dispositions(154728)[0]
    cases = {
        "not JSON": "{",
        "not a list": json.dumps(valid),
        "empty": "[]",
        "missing field": json.dumps([{k: v for k, v in valid.items() if k != "old_option"}]),
        "unknown field": json.dumps([{**valid, "note": "typo"}]),
        "code": json.dumps([{**valid, "amfi_scheme_code": "154728"}]),
        "blank option": json.dumps([{**valid, "new_option": " "}]),
        "isins": json.dumps([{**valid, "old_isins": ["INF680P01703"]}]),
        "blank isin": json.dumps([{**valid, "old_isins": [None, " "]}]),
        "blank evidence": json.dumps([{**valid, "evidence": " "}]),
        "duplicate": json.dumps(dispositions(154728, 154728)),
        "changes nothing": json.dumps([{**valid, "new_option": valid["old_option"],
                                       "new_isins": valid["old_isins"]}]),
    }
    for label, text in cases.items():
        path.write_text(text)
        assert module.main(["--record-dispositions", str(path)]) == 1, label
        assert json.loads(capsys.readouterr().out)["recorded"] == [], label
    assert module.main(["--record-dispositions", str(tmp_path / "absent.json")]) == 1
    capsys.readouterr()
    assert database.snapshots == [] and database.inserts == []


def test_record_dispositions_requires_the_owner_and_the_installed_schema(cli, monkeypatch,
                                                                        tmp_path, capsys):
    module, _ = cli
    path = tmp_path / "dispositions.json"
    path.write_text(json.dumps(dispositions(154728)))
    foreign = Database(committed_funds(), principal="mfdata_ingest")
    monkeypatch.setattr(module, "PostgresStore", lambda dsn, **options: foreign)
    with pytest.raises(RuntimeError, match="recording catalogue dispositions requires the existing "
                                           "owner connection"):
        module.main(["--record-dispositions", str(path)])
    absent = Database(committed_funds(), installed=False)
    monkeypatch.setattr(module, "PostgresStore", lambda dsn, **options: absent)
    assert module.main(["--record-dispositions", str(path)]) == 1
    assert "run --install" in json.loads(capsys.readouterr().out)["reason"]
    assert foreign.inserts == absent.inserts == [] and absent.snapshots == []


def recording(module, monkeypatch, capsys, argv):
    """Run one recording command against a fresh committed catalogue."""
    database = Database(committed_funds())
    monkeypatch.setattr(module, "PostgresStore", lambda dsn, **options: database)
    code = module.main(argv)
    return code, json.loads(capsys.readouterr().out), database.inserts, database.snapshots


def test_record_dispositions_json_records_what_the_file_form_records(cli, monkeypatch, tmp_path,
                                                                     capsys):
    module, _ = cli
    mismatch = dispositions(147265, 154726, 154728)
    mismatch[2]["old_option"] = "IDCW"  # the committed label is UNKNOWN, so this is not the hold
    path = tmp_path / "dispositions.json"
    outcomes = {}
    for label, document in (("refused", mismatch), ("recorded", dispositions(147265, 154726,
                                                                           154728))):
        path.write_text(json.dumps(document))
        from_file = recording(module, monkeypatch, capsys, ["--record-dispositions", str(path)])
        inline = recording(module, monkeypatch, capsys,
                           ["--record-dispositions-json", json.dumps(document)])
        assert inline == from_file, label
        outcomes[label] = inline
    refused, recorded = outcomes["refused"], outcomes["recorded"]
    assert refused[0] == 1 and refused[1]["state"] == "REJECTED" and refused[1]["recorded"] == []
    assert refused[2] == [] and refused[3] == [psycopg.IsolationLevel.REPEATABLE_READ]
    assert recorded[0] == 0
    assert [row[:7] for row in recorded[2]] == [
        (147265, "IDCW", None, "INF174KA1EB2", "IDCW", "INF174KA1EA4", "INF174KA1EB2"),
        (154726, "IDCW", None, "INF680P01695", "IDCW", "INF680P01679", "INF680P01695"),
        (154728, "UNKNOWN", None, "INF680P01703", "IDCW", "INF680P01687", "INF680P01703")]
    assert recorded[1]["source_hash"] == HASH
    assert recorded[1]["recorded"][0] == {
        "amfi_scheme_code": 147265, "old_option": "IDCW", "new_option": "IDCW",
        "old_isins": [None, "INF174KA1EB2"], "new_isins": ["INF174KA1EA4", "INF174KA1EB2"]}
    assert recorded[3] == [psycopg.IsolationLevel.REPEATABLE_READ]


def test_record_dispositions_json_is_exclusive_with_the_other_modes(cli):
    module, _ = cli
    for argv in (["--record-dispositions-json", "[]", "--record-dispositions", "x"],
                 ["--record-dispositions-json", "[]", "--list-holds"],
                 ["--record-dispositions-json", "[]", "--status"],
                 ["--record-dispositions-json", "[]", "--install"]):
        with pytest.raises(SystemExit) as stopped:
            module.main(argv)
        assert stopped.value.code == 2


def test_record_dispositions_json_rejects_a_bad_document_before_any_connection(cli, monkeypatch,
                                                                               capsys):
    module, calls = cli

    def unopened(*args, **options):
        raise AssertionError("the store was opened")

    monkeypatch.setattr(module, "PostgresStore", unopened)
    for label, argument in {"empty": "", "blank": " ", "not JSON": "[{"}.items():
        assert module.main(["--record-dispositions-json", argument]) == 1, label
        rejected = json.loads(capsys.readouterr().out)
        assert rejected == {"state": "REJECTED", "recorded": [],
                            "reason": "the disposition argument is not valid JSON"}, label
    # Valid JSON that is not a valid document takes the shared validation path.
    lacking = {k: v for k, v in dispositions(154728)[0].items() if k != "evidence"}
    for label, argument in {"not a list": "{}", "empty list": "[]",
                            "missing field": json.dumps([lacking])}.items():
        assert module.main(["--record-dispositions-json", argument]) == 1, label
        rejected = json.loads(capsys.readouterr().out)
        assert rejected["state"] == "REJECTED" and rejected["recorded"] == [], label
    # An empty path is refused the same way instead of falling through to the daily refresh.
    assert module.main(["--record-dispositions", ""]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert refused["reason"] == "the disposition file could not be read"
    assert calls == []  # no feed was fetched for any of them


def test_install_applies_the_dispositions_migration_and_modes_are_exclusive(cli, monkeypatch,
                                                                          capsys):
    module, _ = cli
    database = Database()
    applied = {}

    def apply_migrations(root, files):
        applied.update(root=root, files=files)
        return list(files)

    database.apply_migrations = apply_migrations
    monkeypatch.setattr(module, "PostgresStore", lambda dsn, **options: database)
    assert module.main(["--install"]) == 0
    assert applied == {"root": ROOT / "sql/optional", "files": (
        "046_fund_family_continuity.sql", "047_tag_input_publications.sql",
        "058_catalogue_dispositions.sql")}
    assert list(json.loads(capsys.readouterr().out)) == ["applied"]
    for argv in (["--list-holds", "--record-dispositions", "x"], ["--list-holds", "--status"],
                 ["--record-dispositions", "x", "--install"]):
        with pytest.raises(SystemExit) as stopped:
            module.main(argv)
        assert stopped.value.code == 2
    assert database.inserts == []


class Published(Exception):
    """Raised at the first write a released catalogue would make."""


def publish_catalogue(store, schemes):
    def reached(_store):
        raise Published

    return nav.publish_catalogue(
        store, schemes, ParseReport(data_rows=len(schemes), distinct_amcs=1, distinct_categories=1),
        FETCH, as_of=DAY, feed_date=DAY, scope="FULL", integrity_manifest=reached,
        validate_completeness=lambda *a, **kw: {}, validate_summary=lambda *a, **kw: None)


def committed_store(code, new, recorded_rows=()):
    rows = [incoming(code, scheme_name=NAMES[code])]
    key = sources(rows, rows)[2][code].key
    issuer, plan, (old_option, old_isins), _ = HELD[code]
    committed = [fund(code, issuer, plan, old_option, old_isins, key)]
    return Store(committed, recorded_rows=recorded_rows), rows


def test_publish_catalogue_consults_recorded_dispositions():
    hold = family.Resolution((), (("154728", "IDENTIFIERS_CHANGED"),))
    absent, rows = committed_store(154728, HELD[154728][3][1])
    assert publish_catalogue(absent, rows) == {"state": "CATALOGUE_HELD", "holds": hold.holds}
    assert [(r[0], r[1], r[2].obj) for r in absent.hold_rows] == [(HASH, DAY, hold.holds)]
    isins_only = [disposition(154728, "IDCW", "IDCW", HELD[154728][2][1], HELD[154728][3][1])]
    near, rows = committed_store(154728, HELD[154728][3][1], isins_only)
    assert publish_catalogue(near, rows) == {"state": "CATALOGUE_HELD", "holds": hold.holds}
    exact, rows = committed_store(154728, HELD[154728][3][1], recorded(154728))
    with pytest.raises(Published):
        publish_catalogue(exact, rows)
    assert exact.hold_rows == []


def test_publish_catalogue_names_the_codes_a_disposition_released_in_its_receipt(monkeypatch):
    monkeypatch.setattr(nav, "load_parsed_amfi", lambda *a, **kw: {"catalogue": "fixture"})
    monkeypatch.setattr(family, "rebuild", lambda conn: None)
    appended = []
    monkeypatch.setattr(nav.source_evidence, "append",
                        lambda conn, **kw: appended.append(kw) or {"tag_input": "fixture"})
    integrity = {"funds": 1, "nav_rows": 1, "nav_max_date": DAY, "missing_families": 0,
                 "orphan_families": 0, "default_partition_rows": 0}

    def publish(store, rows):
        return nav.publish_catalogue(
            store, rows, ParseReport(data_rows=len(rows), distinct_amcs=1, distinct_categories=1),
            FETCH, as_of=DAY, feed_date=DAY, scope="FULL",
            integrity_manifest=lambda store: integrity,
            validate_completeness=lambda *a, **kw: {}, validate_summary=lambda *a, **kw: None)

    released, rows = committed_store(154728, HELD[154728][3][1], recorded(154728))
    assert publish(released, rows)["state"] == "CATALOGUE_PUBLISHED"
    receipt = released.fetches[0]
    assert receipt["entity_kind"] == "LATEST_NAV"
    assert receipt["notes"]["dispositions_applied"] == [154728]
    assert appended[0]["source_kind"] == "full-catalogue"
    assert released.snapshot_runs[0]["snapshot_scope"] == "FULL"

    # A publication that relied on no disposition says so, rather than omitting the field.
    issuer, plan = HELD[154728][:2]
    option, isins = HELD[154728][3]
    key = sources(rows, rows)[2][154728].key
    unchanged = Store([fund(154728, issuer, plan, option, isins, key)])
    assert publish(unchanged, rows)["state"] == "CATALOGUE_PUBLISHED"
    assert unchanged.fetches[0]["notes"]["dispositions_applied"] == []


def test_prices_flow_only_once_the_exact_disposition_is_recorded():
    withheld = {"state": "NO_VERIFIED_PRICES", "rows": 0}
    absent, rows = committed_store(154728, HELD[154728][3][1])
    assert nav.publish_prices(absent, rows, FETCH, as_of=DAY) == withheld
    other_option = [disposition(154728, "UNKNOWN", "GROWTH",
                                HELD[154728][2][1], HELD[154728][3][1])]
    near, rows = committed_store(154728, HELD[154728][3][1], other_option)
    assert nav.publish_prices(near, rows, FETCH, as_of=DAY) == withheld
    assert absent.prices == near.prices == near.fetches == []
    exact, rows = committed_store(154728, HELD[154728][3][1], recorded(154728))
    assert nav.publish_prices(exact, rows, FETCH, as_of=DAY) == {
        "state": "VERIFIED_PRICES", "load": {"inserted": 1, "updated": 0}}
    assert [(price[0], price[1]) for price in exact.prices] == [(154728, DAY)]
    assert exact.fetches[0]["entity_kind"] == "NAV_HISTORY"
    assert exact.fetches[0]["records_ok"] == 1 and exact.summaries == ["amfi_verified_nav_prices"]


@pytest.mark.parametrize("old,new,pattern", [
    ((None, "B"), ("A", "B"), "PAYOUT_SLOT_FILLED"),
    (("A", None), ("A", "B"), "REINVEST_SLOT_FILLED"),
    (("A", "B"), ("A", "C"), "ISIN_REPLACED"),
    (("A", "B"), ("C", "B"), "ISIN_REPLACED"),
    (("A", "B"), ("A", None), "ISIN_REPLACED"),
    ((None, "B"), ("C", "D"), "ISIN_REPLACED"),  # a replacement outranks a filled slot
    (("A", "B"), ("A", "B"), "LABEL_ONLY"),
    ((None, None), ("A", "B"), "OTHER"),
])
def test_classify_names_the_change(cli, old, new, pattern):
    assert cli[0].classify(old, new) == pattern
