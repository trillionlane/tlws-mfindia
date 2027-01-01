"""AMFI labelling a scheme it had published unlabelled continues that identity."""
import pytest

from mfdataindia.load import family_continuity as family
from test_family_continuity_dispositions import row

# The 1 Jan 2027 feed gives these schemes an explicit plan and option. Each was
# committed as UNLABELLED/UNKNOWN with the same issuer and ISINs, empty slots
# included, so the label completes the identity instead of changing it.
# code: issuer, ISINs, committed name, incoming (plan, option, name)
COMPLETED = {
    138875: ("PGIM India Mutual Fund", ("INF223J013N7", None), "PGIM India Arbitrage Fund",
             ("DIRECT", "GROWTH", "PGIM India Arbitrage Fund - Direct Plan - Growth")),
}
PGIM = 138875
ISSUER, ISINS = COMPLETED[PGIM][:2]


def committed(code):
    issuer, isins, name, _ = COMPLETED[code]
    return row(code, issuer, "UNLABELLED", "UNKNOWN", isins, name)


def labelled(code, *, issuer=None, plan=None, option=None, isins=None):
    known, known_isins, _, (known_plan, known_option, name) = COMPLETED[code]
    return row(code, issuer or known, plan or known_plan, option or known_option,
               isins or known_isins, name)


def resolves(old_rows, new_rows):
    """(before, incoming, resolution), as publish_catalogue builds them."""
    before, _ = family.read_source(old_rows)
    after, conflicts = family.read_source(new_rows)
    families = {variant.key: variant.key for variant in before.values() if variant.key}
    return before, after, family.resolve(before, families, after, conflicts)


def test_a_label_completion_is_released_and_needs_no_disposition(monkeypatch):
    old, new = committed(PGIM), labelled(PGIM)
    before, after, resolution = resolves([old], [new])
    assert resolution == family.Resolution((), ())
    assert family.matches(before[PGIM], after[PGIM])
    assert not family.released_by_disposition(before[PGIM], after[PGIM], None)
    # This rule alone releases it. Without it the hold is the one the DEV
    # operator listed on 1 Jan 2027.
    monkeypatch.setattr(family, "_label_completed", lambda old, new: False)
    assert resolves([old], [new])[2].holds == ((str(PGIM), "IDENTIFIERS_CHANGED"),)


@pytest.mark.parametrize("change", [
    {"isins": ("INF223J013N8", None)},  # an ISIN replaced under the completion
    {"isins": (None, "INF223J013N7")},  # the same ISIN moved to the other slot
    {"isins": ("INF223J013N7", "INF223J014N5")},  # an empty slot filled
    {"issuer": "Other Mutual Fund"},  # the issuer differs
])
def test_a_completion_that_also_changes_the_isins_or_issuer_still_holds(change):
    assert resolves([committed(PGIM)], [labelled(PGIM, **change)])[2].holds == (
        (str(PGIM), "IDENTIFIERS_CHANGED"),)


def test_an_explicit_plan_that_changes_still_holds():
    # REGULAR -> DIRECT under one ISIN pair is a plan change, never a completion.
    old = row(PGIM, ISSUER, "REGULAR", "GROWTH", ISINS,
              "PGIM India Arbitrage Fund-Regular Plan-Growth")
    assert resolves([old], [labelled(PGIM)])[2].holds == ((str(PGIM), "IDENTIFIERS_CHANGED"),)


def test_only_an_unlabelled_plan_with_an_unknown_option_can_complete():
    # A plan already explicit: the option arriving is a change the rules do not cover.
    explicit = row(PGIM, ISSUER, "DIRECT", "UNKNOWN", ISINS, "PGIM India Arbitrage Fund")
    assert resolves([explicit], [labelled(PGIM)])[2].holds == (
        (str(PGIM), "IDENTIFIERS_CHANGED"),)
    # An option already known: the plan arriving likewise.
    known = row(PGIM, ISSUER, "UNLABELLED", "GROWTH", ISINS, "PGIM India Arbitrage Fund-Growth")
    assert resolves([known], [labelled(PGIM)])[2].holds == ((str(PGIM), "IDENTIFIERS_CHANGED"),)


@pytest.mark.parametrize("plan, option", [
    ("UNLABELLED", "GROWTH"),  # the plan is still unknown
    ("DIRECT", "UNKNOWN"),  # the option is still unknown
    ("RETAIL", "GROWTH"),  # a plan label the feed does not use for these schemes
])
def test_only_explicit_labels_complete(plan, option):
    assert resolves([committed(PGIM)], [labelled(PGIM, plan=plan, option=option)])[2].holds == (
        (str(PGIM), "IDENTIFIERS_CHANGED"),)
