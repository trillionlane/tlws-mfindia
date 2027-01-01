"""AMFI labelling a scheme it had published unlabelled continues that identity."""
from collections import Counter

import pytest

from mfdataindia.ingest.amfi_navall import parse_navall
from mfdataindia.load import family_continuity as family
from test_family_continuity_dispositions import row

# The 66 LABEL_ONLY holds listed in DEV on 1 Jan 2027, as AMFI published them. The
# feed gives each scheme its plan and option in the two columns; the scheme name,
# the issuer and both ISIN slots are what was committed.
# issuer: scheme name: code: (ISINs, incoming plan, incoming option)
LABELLED = {
    "PGIM India Mutual Fund": {"PGIM India Arbitrage Fund": {
        138875: (("INF223J013N7", None), "DIRECT", "GROWTH"),
        138876: (("INF223J019N4", None), "REGULAR", "GROWTH"),
        138877: (("INF223J019M6", "INF223J014N5"), "DIRECT", "IDCW"),
        138878: (("INF223J011N1", "INF223J016N0"), "DIRECT", "IDCW")}},
    "Sundaram Mutual Fund": {
        "SUNDARAM LONG TERM MICRO CAP TAX ADVANTAGE FUND SERIES IV": {
            139989: (("INF903JA1534", None), "DIRECT", "IDCW"),
            139990: (("INF903JA1526", None), "DIRECT", "GROWTH"),
            139991: (("INF903JA1518", None), "REGULAR", "IDCW"),
            139992: (("INF903JA1500", None), "REGULAR", "GROWTH")},
        "SUNDARAM LONG TERM MICRO CAP TAX ADVANTAGE SERIES V": {
            141139: (("INF903JA1930", None), "REGULAR", "GROWTH"),
            141140: (("INF903JA1948", None), "REGULAR", "IDCW"),
            141141: (("INF903JA1955", None), "DIRECT", "GROWTH"),
            141142: (("INF903JA1963", None), "DIRECT", "IDCW")},
        "SUNDARAM LONG TERM MICRO CAP TAX ADVANTAGE FUND SERIES VI": {
            141564: (("INF903JA1AZ0", None), "DIRECT", "GROWTH"),
            141565: (("INF903JA1AX5", None), "REGULAR", "GROWTH"),
            141566: (("INF903JA1AY3", None), "REGULAR", "IDCW"),
            141567: (("INF903JA1BA1", None), "DIRECT", "IDCW")},
        "Sundaram Long Term Tax Advantage Fund Series III": {
            142151: (("INF903JA1BR5", None), "REGULAR", "GROWTH"),
            142152: (("INF903JA1BS3", None), "REGULAR", "IDCW"),
            142153: (("INF903JA1BT1", None), "DIRECT", "GROWTH"),
            142154: (("INF903JA1BU9", None), "DIRECT", "IDCW")},
        "Sundaram Long Term Tax Advantage Fund Series IV": {
            143077: (("INF903JA1CX1", None), "REGULAR", "GROWTH"),
            143078: (("INF903JA1CY9", None), "REGULAR", "IDCW"),
            143079: (("INF903JA1CZ6", None), "DIRECT", "GROWTH"),
            143080: (("INF903JA1DA7", None), "DIRECT", "IDCW")}},
    "HSBC Mutual Fund": {
        "HSBC Ultra Short Term Fund": {
            147907: (("INF336L01OW1", None), "REGULAR", "GROWTH"),
            147908: (("INF336L01OR1", None), "DIRECT", "GROWTH"),
            147909: ((None, "INF336L01OX9"), "REGULAR", "IDCW"),
            147910: ((None, "INF336L01OS9"), "DIRECT", "IDCW"),
            147911: ((None, "INF336L01OY7"), "REGULAR", "IDCW"),
            147912: ((None, "INF336L01OT7"), "DIRECT", "IDCW"),
            147915: (("INF336L01OV3", "INF336L01OU5"), "DIRECT", "IDCW"),
            147916: (("INF336L01PA4", "INF336L01OZ4"), "REGULAR", "IDCW")},
        "HSBC Short Term Fund": {
            151062: (("INF917K01CM6", None), "REGULAR", "BONUS"),
            151063: (("INF917K01CH6", "INF917K01CI4"), "REGULAR", "IDCW"),
            151064: (("INF917K01CJ2", "INF917K01CK0"), "REGULAR", "IDCW"),
            151065: (("INF917K01CL8", None), "REGULAR", "GROWTH"),
            151067: (("INF917K01IQ4", None), "DIRECT", "GROWTH"),
            151068: (("INF917K01IP6", "INF917K01IO9"), "DIRECT", "IDCW"),
            151069: (("INF917K01IS0", "INF917K01IR2"), "DIRECT", "IDCW"),
            151070: (("INF917K01VR5", "INF917K01VQ7"), "DIRECT", "IDCW"),
            151071: (("INF917K01VT1", "INF917K01VS3"), "REGULAR", "IDCW")},
        "HSBC Small Cap Fund": {
            151130: (("INF917K01QA1", None), "DIRECT", "GROWTH"),
            151131: (("INF917K01QB9", "INF917K01XQ3"), "REGULAR", "IDCW"),
            151132: (("INF917K01PZ0", "INF917K01XP5"), "DIRECT", "IDCW"),
            151133: (("INF917K01QC7", None), "REGULAR", "GROWTH")}},
    "Bank of India Mutual Fund": {"BANK OF INDIA OVERNIGHT FUND": {
        149412: ((None, None), "UNLABELLED", "IDCW"),
        149414: ((None, None), "UNLABELLED", "IDCW")}},
    "DSP Mutual Fund": {
        "DSP FMP Series - 267 - 1172 Days": {
            150842: (("INF740KA1YL4", None), "DIRECT", "GROWTH"),
            150843: (("INF740KA1YI0", None), "REGULAR", "GROWTH")},
        "DSP FMP Series - 270 - 1172 Days": {
            151447: (("INF740KA1YO8", None), "REGULAR", "GROWTH"),
            151449: (("INF740KA1YR1", None), "DIRECT", "GROWTH"),
            151450: (("INF740KA1YS9", "INF740KA1YT7"), "DIRECT", "IDCW")}},
    "Zerodha CASE Mutual Fund": {"Zerodha CASE Nifty 8-13 Yr G-Sec ETF": {
        153811: (("INF0R8F01133", None), "UNLABELLED", "UNKNOWN")}},
    "quant Mutual Fund": {"quant Silver ETF": {
        154625: (("INF966L01EI5", None), "DIRECT", "GROWTH")}},
    "UTI Mutual Fund": {"UTI Balanced Hybrid Fund": {
        154628: (("INF789F1AH18", None), "DIRECT", "GROWTH"),
        154629: (("INF789F1AH34", None), "DIRECT", "IDCW"),
        154630: (("INF789F1AH00", None), "REGULAR", "GROWTH"),
        154631: (("INF789F1AH26", None), "REGULAR", "IDCW")}},
    "ICICI Prudential Mutual Fund": {
        "ICICI Prudential Life Cycle Fund 2031": {
            154563: (("INF109K1A591", None), "REGULAR", "GROWTH"),
            154564: (("INF109K1A609", None), "DIRECT", "GROWTH")},
        "ICICI Prudential Life Cycle Fund 2036": {
            154577: (("INF109K1A575", None), "REGULAR", "GROWTH"),
            154578: (("INF109K1A583", None), "DIRECT", "GROWTH")},
        "ICICI Prudential Life Cycle Fund 2041": {
            154579: (("INF109K1A617", None), "REGULAR", "GROWTH"),
            154580: (("INF109K1A625", None), "DIRECT", "GROWTH")},
        "ICICI Prudential Dynamic Asset Allocation Passive FOF": {
            154661: (("INF109K1A641", None), "DIRECT", "GROWTH"),
            154662: (("INF109K1A633", None), "REGULAR", "GROWTH")}},
}
#: The plans two of them were committed with. Every other row is UNLABELLED/UNKNOWN.
COMMITTED_PLANS = {154625: "DIRECT", 153811: "DIRECT"}
#: The three that are not completions, and why the rule leaves each one held.
NOT_COMPLETIONS = {
    149412: "the plan is still unknown: an option on an unlabelled plan",
    149414: "the plan is still unknown: an option on an unlabelled plan",
    153811: "the feed lost the plan label: a regression",
}
#: The one completion whose plan was already explicit: DIRECT/UNKNOWN -> DIRECT/GROWTH.
EXPLICIT_PLAN = 154625
# code: issuer, name, ISINs, committed (plan, option), incoming (plan, option)
LISTED = {
    code: (issuer, name, isins, (COMMITTED_PLANS.get(code, "UNLABELLED"), "UNKNOWN"),
           (plan, option))
    for issuer, names in LABELLED.items()
    for name, codes in names.items()
    for code, (isins, plan, option) in codes.items()
}
PGIM = 138875
#: Eight of the completions, one per issuer and option, through the full transition.
SAMPLE = [138875, 138876, 147909, 151062, 151070, 139989, 154631, 154662]


def committed(code):
    issuer, name, isins, (plan, option), _ = LISTED[code]
    return row(code, issuer, plan, option, isins, name)


def incoming(code, *, issuer=None, plan=None, option=None, isins=None):
    known, name, known_isins, _, (known_plan, known_option) = LISTED[code]
    return row(code, issuer or known, plan or known_plan, option or known_option,
               isins or known_isins, name)


def resolves(old_rows, new_rows):
    """(before, incoming, resolution), as publish_catalogue builds them."""
    before, _ = family.read_source(old_rows)
    after, conflicts = family.read_source(new_rows)
    families = {variant.key: variant.key for variant in before.values() if variant.key}
    return before, after, family.resolve(before, families, after, conflicts)


@pytest.mark.parametrize("code", SAMPLE)
def test_a_label_completion_is_released_and_needs_no_disposition(code, monkeypatch):
    old, new = committed(code), incoming(code)
    before, after, resolution = resolves([old], [new])
    assert resolution == family.Resolution((), ())
    assert family.matches(before[code], after[code])
    assert not family.released_by_disposition(before[code], after[code], None)
    # This rule alone releases it. Without it the hold is the one the DEV
    # operator listed on 1 Jan 2027.
    monkeypatch.setattr(family, "_label_completed", lambda old, new: False)
    assert resolves([old], [new])[2].holds == ((str(code), "IDENTIFIERS_CHANGED"),)


@pytest.mark.parametrize("change", [
    {"isins": ("INF223J013N8", None)},  # an ISIN replaced under the completion
    {"isins": (None, "INF223J013N7")},  # the same ISIN moved to the other slot
    {"isins": ("INF223J013N7", "INF223J014N5")},  # an empty slot filled
    {"issuer": "Other Mutual Fund"},  # the issuer differs
])
def test_a_completion_that_also_changes_the_isins_or_issuer_still_holds(change):
    assert resolves([committed(PGIM)], [incoming(PGIM, **change)])[2].holds == (
        (str(PGIM), "IDENTIFIERS_CHANGED"),)


def test_an_explicit_plan_that_changes_still_holds():
    # REGULAR -> DIRECT under one ISIN pair is a plan change, never a completion.
    old = row(PGIM, LISTED[PGIM][0], "REGULAR", "GROWTH", LISTED[PGIM][2], LISTED[PGIM][1])
    assert resolves([old], [incoming(PGIM)])[2].holds == ((str(PGIM), "IDENTIFIERS_CHANGED"),)


def test_an_option_already_known_cannot_complete():
    issuer, name, isins, _, (plan, option) = LISTED[PGIM]
    # An option already known: the plan arriving is a change the rules do not cover.
    known = row(PGIM, issuer, "UNLABELLED", option, isins, name)
    assert resolves([known], [incoming(PGIM)])[2].holds == ((str(PGIM), "IDENTIFIERS_CHANGED"),)


def test_an_option_arriving_on_an_explicit_plan_completes_and_needs_no_disposition(monkeypatch):
    # The same completion from the other direction: 154625 was committed DIRECT
    # with no option, and the feed names the option and changes nothing else.
    old, new = committed(EXPLICIT_PLAN), incoming(EXPLICIT_PLAN)
    before, after, resolution = resolves([old], [new])
    assert resolution == family.Resolution((), ())
    assert (before[EXPLICIT_PLAN].plan, before[EXPLICIT_PLAN].option) == ("DIRECT", "UNKNOWN")
    assert (after[EXPLICIT_PLAN].plan, after[EXPLICIT_PLAN].option) == ("DIRECT", "GROWTH")
    assert family.matches(before[EXPLICIT_PLAN], after[EXPLICIT_PLAN])
    assert not family.released_by_disposition(before[EXPLICIT_PLAN], after[EXPLICIT_PLAN], None)
    # This rule alone releases it.
    monkeypatch.setattr(family, "_label_completed", lambda old, new: False)
    assert resolves([old], [new])[2].holds == ((str(EXPLICIT_PLAN), "IDENTIFIERS_CHANGED"),)


def test_a_plan_already_explicit_must_stay_what_it_was():
    # DIRECT -> REGULAR is a plan change even with identical ISINs and a named option.
    old, new = committed(EXPLICIT_PLAN), incoming(EXPLICIT_PLAN, plan="REGULAR")
    assert resolves([old], [new])[2].holds == ((str(EXPLICIT_PLAN), "IDENTIFIERS_CHANGED"),)


@pytest.mark.parametrize("plan, option", [
    ("UNLABELLED", "GROWTH"),  # the plan is still unknown
    ("DIRECT", "UNKNOWN"),  # the option is still unknown
    ("RETAIL", "GROWTH"),  # a plan label the feed does not use for these schemes
])
def test_only_explicit_labels_complete(plan, option):
    assert resolves([committed(PGIM)], [incoming(PGIM, plan=plan, option=option)])[2].holds == (
        (str(PGIM), "IDENTIFIERS_CHANGED"),)


@pytest.mark.parametrize("code", sorted(NOT_COMPLETIONS), ids=NOT_COMPLETIONS.get)
def test_the_three_rows_that_are_not_completions_stay_held(code):
    holds = ((str(code), "IDENTIFIERS_CHANGED"),)
    if code == 153811:  # an unlabelled ETF has no variant key, so its membership goes too
        holds += ((str(code), "MEMBERSHIP_UNRESOLVED"),)
    assert resolves([committed(code)], [incoming(code)])[2].holds == holds


def test_the_january_listing_releases_exactly_the_completions():
    assert len(LISTED) == 66
    before, after, resolution = resolves([committed(code) for code in LISTED],
                                         [incoming(code) for code in LISTED])
    assert resolution.renames == ()
    assert resolution.holds == (
        ("149412", "IDENTIFIERS_CHANGED"), ("149414", "IDENTIFIERS_CHANGED"),
        ("153811", "IDENTIFIERS_CHANGED"), ("153811", "MEMBERSHIP_UNRESOLVED"))
    released = [code for code in LISTED if code not in NOT_COMPLETIONS]
    assert len(released) == 63
    assert all(family.matches(before[code], after[code]) for code in released)
    assert all(not family.released_by_disposition(before[c], after[c], None) for c in released)
    assert Counter(after[code].plan for code in released) == {"REGULAR": 30, "DIRECT": 33}


def feed(codes):
    """The 1 Jan 2027 feed for these codes: the labels sit in the two columns."""
    lines = ["Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;"
             "Plan;Option;Net Asset Value;Date",
             "Open Ended Schemes(Debt Scheme - Floating Rate Fund)"]
    issuer = None
    for code in sorted(codes, key=lambda code: (LISTED[code][0], code)):
        known, name, isins, _, (plan, option) = LISTED[code]
        if known != issuer:
            lines.append(known)
            issuer = known
        lines.append(";".join([
            str(code), isins[0] or "-", isins[1] or "-", name,
            {"REGULAR": "Regular Plan", "DIRECT": "Direct Plan"}.get(plan, ""),
            option.title(), "10.0000", "01-Jan-2027"]))
    return "\n".join(lines)


def test_the_regular_completions_enter_the_served_universe_and_the_direct_stay_out():
    # All 66 were committed with a blank Plan column, so none is in scope today.
    released = [code for code in LISTED if code not in NOT_COMPLETIONS]
    schemes, _ = parse_navall(feed(released))
    source, _ = family.read_source(family.normalize_issuers(schemes))
    in_scope = {code for code in released if source[code].in_scope}
    assert len(in_scope) == 30
    assert in_scope == {code for code in released if source[code].plan == "REGULAR"}
    assert all(source[code].plan == "DIRECT" for code in released if code not in in_scope)
