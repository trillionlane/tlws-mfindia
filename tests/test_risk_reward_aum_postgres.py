"""Risk-reward's peers carry the baseline AUM; the subject carries the view's. Native.

Where the live-facts graph is activated, ``mf.current_fund_facts`` evaluates the
graph on every read, and the official-facts overlay inside it costs minutes per
evaluation on DEV, whatever shape asks for it. So ``risk_reward`` reads the peer
set's AUM from ``mf.fund_facts``, the baseline, set-based, and the subject's own
record from the view, once. This pins both halves against the repository's own
graph, activated as DEV serves it:

* the peers' AUM equals ``fund_facts.aum`` for every code, and differs from the
  view's exactly where an overlay AUM exists: the stated, bounded deviation;
* the subject's AUM equals the view's, overlaid value included.

The graph is built with the repository's own builder for the shape DEV serves,
and ``mf.current_fund_facts`` is then pointed at the resolved projection, as
activation does.
"""
from decimal import Decimal
from pathlib import Path

from psycopg import sql
import pytest

from mfdataindia.api import queries
from test_nav_family_continuity import scheme
from test_nav_family_continuity_postgres import nav_store as nav_store  # noqa: F401
from test_nav_family_continuity_postgres import start

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
OPTIONAL = ROOT / "sql/optional"
#: code: (baseline aum, overlay values as a jsonb literal, or None for no overlay row)
CASES = {
    1: ("100", None),                 # baseline only: both halves agree
    2: (None, '{"aum": 200}'),        # overlay only: the view has an AUM, the baseline none
    3: ("300", '{"aum": 400.25}'),    # both: the view says the overlay, the baseline says 300
    4: (None, "{}"),                  # neither
}
#: An overlay row with no aum and no baseline row: in the view, not in the baseline.
OVERLAY_ONLY = (6, '{"nav": 1.5}')
NO_FACTS = 5  # a fund with neither a baseline row nor an overlay row
CODES = [*CASES, OVERLAY_ONLY[0], NO_FACTS]
#: The activated view, by code: the overlaid AUM where one exists.
VIEW = [(1, Decimal("100")), (2, Decimal("200")), (3, Decimal("400.25")), (4, None), (6, None)]
#: The baseline alone.
BASELINE = [(1, Decimal("100")), (2, None), (3, Decimal("300")), (4, None)]


def builder(name, marker):
    """A projection file's DO block, from ``marker`` to the end, verbatim."""
    text = (OPTIONAL / name).read_text(encoding="utf-8")
    return text[text.index(marker):]


def view_aum(conn, codes):
    return [dict(row) for row in conn.execute(
        "SELECT amfi_scheme_code AS code, aum FROM mf.current_fund_facts "
        "WHERE amfi_scheme_code = ANY(%(codes)s) ORDER BY 1", {"codes": codes})]


def baseline_aum(conn, codes):
    return [dict(row) for row in conn.execute(
        "SELECT amfi_scheme_code AS code, aum FROM mf.fund_facts "
        "WHERE amfi_scheme_code = ANY(%(codes)s) ORDER BY 1", {"codes": codes})]


def subject_aum(conn, code):
    """The subject's own record, exactly as ``risk_reward`` reads it."""
    return dict(conn.execute(sql.SQL(queries._SUBJECT), {"code": code}).fetchone())


def peers_aum(conn, codes):
    """The peers' AUM over the set, exactly as ``risk_reward`` reads it."""
    return [dict(row) for row in conn.execute(
        sql.SQL("SELECT peers.amfi_scheme_code AS code, b.aum "
                "FROM unnest(%(codes)s::int[]) AS peers(amfi_scheme_code){} ORDER BY 1").format(
            sql.SQL(queries._PEERS_AUM)), {"codes": codes})]


def pairs(rows):
    return [(row["code"], row["aum"]) for row in rows]


@pytest.fixture
def core(nav_store):
    """The schemes with their baseline rows, on a database without the graph."""
    start(nav_store, [scheme(code, f"Fixture Fund {code}", f"INFTEST0000{code}") for code in CODES])
    conn = nav_store.connect()
    with nav_store.transaction() as owner:
        for code, (aum, _) in CASES.items():
            owner.execute("INSERT INTO mf.fund_facts (amfi_scheme_code, source, aum, sebi_category_name)"
                          " VALUES (%s, 'MANUAL', %s, 'Fixture Category')", (code, aum))
    return conn


@pytest.fixture
def graph(core, nav_store):
    """``core`` with the live-facts graph built and activated, the shape DEV serves.

    Baseline is 033's copy of the then-current core view. The overlay has the
    ``jsonb_object_agg`` shape every definition of current_values has, over a
    fixture table. The resolved view takes the ``amc_book_core_projection_v1``
    shape, a UNION ALL with an overlay-only branch. Then ``mf.current_fund_facts``
    is pointed at it, as activation does on DEV.
    """
    with nav_store.transaction() as owner:
        owner.execute("CREATE SCHEMA mf_live_facts")
        owner.execute("""
            DO $$ DECLARE definition text; BEGIN
                SELECT pg_get_viewdef('mf.current_fund_facts'::regclass,true) INTO definition;
                EXECUTE 'CREATE VIEW mf_live_facts.baseline AS '||definition;
            END $$
        """)
        owner.execute('CREATE TABLE mf_live_facts.fixture_values '
                      '(code integer PRIMARY KEY, "values" jsonb NOT NULL)')
        owner.execute('CREATE VIEW mf_live_facts.current_values AS '
                      'SELECT f.code, jsonb_object_agg(e.key, e.value) AS values '
                      'FROM mf_live_facts.fixture_values f, jsonb_each(f."values") AS e(key, value) '
                      'GROUP BY f.code')
        for code, values in [*[(code, values) for code, (_, values) in CASES.items() if values is not None],
                             OVERLAY_ONLY]:
            owner.execute("INSERT INTO mf_live_facts.fixture_values VALUES (%s, %s::jsonb)", (code, values))
        owner.execute(builder("amc_book_core_projection_v1.sql.inc",
                              "DO $$ DECLARE baseline_projection text;"))
        owner.execute("CREATE OR REPLACE VIEW mf.current_fund_facts AS SELECT * FROM mf_live_facts.resolved")
    return core


def test_native_without_the_graph_both_halves_are_the_core_view(core):
    view = view_aum(core, [*CASES])
    assert pairs(view) == BASELINE
    assert peers_aum(core, [*CASES]) == view
    for row in view:
        assert subject_aum(core, row["code"])["aum"] == row["aum"]


def test_native_peers_carry_the_baseline_and_the_subject_the_view(graph):
    # The cases discriminate: activated, the view carries the overlay and
    # differs from the baseline exactly where an overlay AUM exists.
    view = view_aum(graph, CODES)
    assert pairs(view) == VIEW
    assert pairs(baseline_aum(graph, [*CASES])) == BASELINE
    # The peers: the baseline, row for row. Code 3 shows the deviation, 300
    # where the view says 400.25; code 6 is in the view and not in the baseline.
    assert peers_aum(graph, [*CASES]) == baseline_aum(graph, [*CASES])
    assert [row["code"] for row in peers_aum(graph, CODES)] == [*CASES, OVERLAY_ONLY[0]]
    assert peers_aum(graph, CODES)[-1]["aum"] is None
    # The subject: exactly the view, the overlaid value included, for every
    # code the view knows.
    for row in view:
        record = subject_aum(graph, row["code"])
        assert (record["amfi_scheme_code"], record["aum"]) == (row["code"], row["aum"])
    assert subject_aum(graph, 3)["aum"] == Decimal("400.25")
