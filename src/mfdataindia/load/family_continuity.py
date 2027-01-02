"""Resolve AMFI catalogue changes against existing family identities."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from uuid import uuid4

from psycopg.types.json import Jsonb

from mfdataindia.ingest.amfi_navall import AmfiScheme
from mfdataindia.load.amfi_to_store import clean_isin, variant_rows
from mfdataindia.load.fund_family import tags_for
from mfdataindia.load.normalise import base_scheme_key, slugify

# Issuer continuity confirmed by official Addendum No. 21/2026-27.
# Resolve the feed label to the existing AMC row and its registered bindings.
ISSUER_ALIASES = {"Zerodha CASE Mutual Fund": "Zerodha Mutual Fund"}

# The DEV catalogue hold affected only these existing variants. The committed
# issuer may already use the newer label after an earlier NAV refresh.
ZERODHA_ISSUER_LABELS = frozenset((*ISSUER_ALIASES, *ISSUER_ALIASES.values()))
ZERODHA_HELD_CODES = frozenset({
    152156, 152157, 152327, 152476, 152667, 152668, 153011, 153413, 153436,
    153656, 153757, 153811, 153837, 153905, 153906, 153932, 154109, 154306,
    154321, 154436, 154437, 154619, 154697, 154764, 154813,
})

# NSE/NMFTM/72131 lists the payout and reinvestment ISINs for both plans.
# The prior AMFI rows published only payout; the current feed fills the second slot.
SUNDARAM_IDCW_SLOTS = {
    154124: ("DIRECT", "INF903JA1MA8", "INF903JA1MB6"),
    154125: ("REGULAR", "INF903JA1MD2", "INF903JA1ME0"),
}

# Exact additions seen in the 20 Dec 2026 AMFI feed. The payout ISIN was
# already committed; issuer KIM/SID or AMFI SSD documents the reinvestment
# ISIN for these plan/option pairs. The February 2026 issuer SSD ZIP supplies
# the complete Overnight payout/reinvestment pairs.
SUNDARAM_IDCW_ADDITIONS = {
    144836: ("DIRECT", "INF903JA1FB0", "INF903JA1FC8", "SUNDARAM SERVICES FUND"),
    144839: ("REGULAR", "INF903JA1EY5", "INF903JA1EZ2", "SUNDARAM SERVICES FUND"),
    145044: ("REGULAR", "INF903JA1FK1", "INF903JA1FP0", "SUNDARAM MONEY MARKET FUND"),
    145051: ("DIRECT", "INF903JA1FS4", "INF903JA1FX4", "SUNDARAM MONEY MARKET FUND"),
    146960: ("REGULAR", "INF903JA1HA8", "INF903JA1HF7", "SUNDARAM OVERNIGHT FUND"),
    146962: ("DIRECT", "INF903JA1HH3", "INF903JA1HM3", "SUNDARAM OVERNIGHT FUND"),
    148505: ("REGULAR", "INF903JA1JA4", "INF903JA1JB2", "SUNDARAM LARGE CAP FUND FORMERLY KNOW AS SUNDARAM BLUE CHIP FUND"),
    148508: ("DIRECT", "INF903JA1JD8", "INF903JA1JE6", "SUNDARAM LARGE CAP FUND FORMERLY KNOW AS SUNDARAM BLUE CHIP FUND"),
    150569: ("REGULAR", "INF903JA1LC6", "INF903JA1LD4", "SUNDARAM FLEXICAP FUND"),
    150573: ("DIRECT", "INF903JA1LF9", "INF903JA1LG7", "SUNDARAM FLEXICAP FUND"),
    152315: ("REGULAR", "INF903JA1LI3", "INF903JA1LJ1", "SUNDARAM MULTI ASSET ALLOCATION FUND"),
    152316: ("DIRECT", "INF903JA1LL7", "INF903JA1LM5", "SUNDARAM MULTI ASSET ALLOCATION FUND"),
    152674: ("REGULAR", "INF903JA1LO1", "INF903JA1LP8", "SUNDARAM BUSINESS CYCLE FUND"),
    152676: ("DIRECT", "INF903JA1LR4", "INF903JA1LS2", "SUNDARAM BUSINESS CYCLE FUND"),
    153670: ("DIRECT", "INF903JA1LU8", "INF903JA1LT0", "SUNDARAM MULTI FACTOR FUND"),
    153671: ("REGULAR", "INF903JA1LX2", "INF903JA1LW4", "SUNDARAM MULTI FACTOR FUND"),
}

# The committed pairs for these monthly IDCW variants differ from the current
# October 2026 SSD and AMFI feed. The SSD identifies 134026 as Direct and
# 136110 as Regular, with Direct HC5/HD3 and Regular HE1/HF8. Historical
# listings conflict, so require exact committed and incoming tuples and an
# independent source decision before treating this as a correction.
UTI_MONTHLY_IDCW_CORRECTION = {
    134026: ("DIRECT", ("INF789FC1HE1", "INF789FC1HF8"),
             ("INF789FC1HC5", "INF789FC1HD3")),
    136110: ("REGULAR", ("INF789FC1HC5", "INF789FC1HD3"),
             ("INF789FC1HE1", "INF789FC1HF8")),
}

# Official UTI/NSE NFO and ongoing notices name these newly listed variants.
UTI_NEW_ISINS = {
    154855: ("DIRECT", "GROWTH", "INF789F1AI09", "UTI NIFTY INDIA NEW AGE CONSUMPTION INDEX FUND"),
    154856: ("REGULAR", "GROWTH", "INF789F1AH91", "UTI NIFTY INDIA NEW AGE CONSUMPTION INDEX FUND"),
    154866: ("DIRECT", "GROWTH", "INF789F1AI25", "UTI FINANCIAL SERVICES DEBT FUND"),
    154867: ("REGULAR", "GROWTH", "INF789F1AI17", "UTI FINANCIAL SERVICES DEBT FUND"),
    154868: ("DIRECT", "IDCW", "INF789F1AI41", "UTI FINANCIAL SERVICES DEBT FUND"),
    154869: ("REGULAR", "IDCW", "INF789F1AI33", "UTI FINANCIAL SERVICES DEBT FUND"),
}

# The 1 Jan 2027 feed labels schemes it had published without a plan, without
# an option, or without both. Unknown becoming known completes an identity; it
# does not change it, provided the code, the issuer and both ISIN slots are
# exactly what was committed. A plan already published stays what it was: only
# its option arrives. Only these explicit labels count, so a novel value stays
# a change.
LABELLED_PLANS = frozenset({"REGULAR", "DIRECT"})
LABELLED_OPTIONS = frozenset({"GROWTH", "IDCW", "DIVIDEND", "BONUS"})


@dataclass(frozen=True)
class Variant:
    code: int
    key: str
    issuer: str
    plan: str
    option: str
    isins: tuple[str | None, str | None]
    name: str = ""
    in_scope: bool = False
    defunct: bool = False


@dataclass(frozen=True)
class Rename:
    family_id: str
    old_key: str
    new_key: str
    codes: tuple[int, ...]


@dataclass(frozen=True)
class Resolution:
    renames: tuple[Rename, ...]
    holds: tuple[tuple[str, str], ...]


def normalize_issuers(schemes: list[AmfiScheme]) -> list[AmfiScheme]:
    return [
        replace(scheme, amc=ISSUER_ALIASES[scheme.amc])
        if scheme.amc in ISSUER_ALIASES else scheme
        for scheme in schemes
    ]


def bind_held_zerodha_issuers(
    schemes: list[AmfiScheme], existing: dict[int, Variant],
) -> list[AmfiScheme]:
    """Use the committed AMC row for the known label-only changes."""
    labels = {existing[code].issuer for code in ZERODHA_HELD_CODES & existing.keys()}
    if len(labels) != 1 or not labels <= ZERODHA_ISSUER_LABELS:
        return schemes
    committed_label, = labels
    bound = []
    for scheme in schemes:
        if (scheme.amc in ZERODHA_ISSUER_LABELS and scheme.amc != committed_label
                and scheme.amfi_scheme_code.isascii() and scheme.amfi_scheme_code.isdecimal()):
            code = int(scheme.amfi_scheme_code)
            old = existing.get(code) if code in ZERODHA_HELD_CODES else None
            if (old is not None and old.key and old.key == base_scheme_key(scheme.scheme_name)
                    and any(old.isins)
                    and (scheme.plan_type, scheme.option,
                         clean_isin(scheme.isin_div_payout_or_growth),
                         clean_isin(scheme.isin_div_reinvestment)) == (old.plan, old.option, *old.isins)):
                scheme = replace(scheme, amc=committed_label)
        bound.append(scheme)
    return bound


def read_identities(conn) -> tuple[dict[int, Variant], dict[str, str]]:
    rows = conn.execute("""
        SELECT f.amfi_scheme_code, COALESCE(v.group_key, '') AS group_key,
               a.amfi_amc_name, f.plan_type, f.option_type, f.isin_growth_or_div_payout,
               f.isin_div_reinvest, f.scheme_name, f.in_scope, f.is_defunct
        FROM mf.funds f JOIN mf.amcs a USING(amc_id)
        LEFT JOIN mf.fund_variants v USING(amfi_scheme_code)
        ORDER BY f.amfi_scheme_code
    """).fetchall()
    variants = {
        r["amfi_scheme_code"]: Variant(
            r["amfi_scheme_code"], r["group_key"], r["amfi_amc_name"],
            r["plan_type"], r["option_type"],
            (clean_isin(r["isin_growth_or_div_payout"]), clean_isin(r["isin_div_reinvest"])),
            r["scheme_name"], r["in_scope"], r["is_defunct"],
        )
        for r in rows
    }
    families = conn.execute("SELECT group_key, tlws_mf_id FROM mf.fund_family").fetchall()
    return variants, {row["group_key"]: row["tlws_mf_id"] for row in families}


def read_source(schemes: list[AmfiScheme]) -> tuple[dict[int, Variant], set[int]]:
    keys: dict[int, set[str]] = defaultdict(set)
    for code, key, *_ in variant_rows(schemes):
        keys[code].add(key)
    incoming: dict[int, Variant] = {}
    conflicts = {code for code, values in keys.items() if len(values) != 1}
    for scheme in schemes:
        if not scheme.amfi_scheme_code.isascii() or not scheme.amfi_scheme_code.isdecimal():
            continue
        code = int(scheme.amfi_scheme_code)
        group = keys.get(code, set())
        row = Variant(
            code, next(iter(group)) if len(group) == 1 else "",
            scheme.amc, scheme.plan_type, scheme.option,
            (clean_isin(scheme.isin_div_payout_or_growth), clean_isin(scheme.isin_div_reinvestment)),
            scheme.scheme_name, scheme.in_scope, scheme.is_defunct,
        )
        if code in incoming and incoming[code] != row:
            conflicts.add(code)
        incoming[code] = row
    return incoming, conflicts


Isins = tuple[str | None, str | None]
#: One exact committed -> incoming transition: old option, new option, old ISINs,
#: new ISINs. Per AMFI code, the transitions a reviewed disposition releases.
Transition = tuple[str, str, Isins, Isins]
Dispositions = dict[int, set[Transition]]


def dispositions_installed(conn) -> bool:
    return conn.execute(
        "SELECT to_regclass('mf_identity.catalogue_dispositions') IS NOT NULL AS present"
    ).fetchone()["present"]


def read_dispositions(conn) -> Dispositions:
    """Load the recorded transitions; none until the optional schema is installed.

    Stored labels and ISINs are compared exactly, never normalised: a row written
    outside ``refresh_daily_v2.py --record-dispositions`` simply does not match.
    """
    if not dispositions_installed(conn):
        return {}
    rows = conn.execute("""
        SELECT amfi_scheme_code, old_option, new_option, old_isin_payout, old_isin_reinvest,
               new_isin_payout, new_isin_reinvest
        FROM mf_identity.catalogue_dispositions
    """).fetchall()
    dispositions: dict[int, set[Transition]] = defaultdict(set)
    for r in rows:
        dispositions[r["amfi_scheme_code"]].add((
            r["old_option"], r["new_option"],
            (r["old_isin_payout"], r["old_isin_reinvest"]),
            (r["new_isin_payout"], r["new_isin_reinvest"])))
    return dict(dispositions)


def _identifiers_continue(
    old: Variant, new: Variant, dispositions: Dispositions | None = None,
) -> bool:
    if _documented_2026_transition(old, new):
        return True
    if _label_completed(old, new):
        return True
    if (old.code, old.issuer, old.plan) != (new.code, new.issuer, new.plan):
        # No disposition covers an issuer or plan change.
        return False
    if old.option == new.option and old.isins == new.isins:
        return True
    if (dispositions is not None
            and (old.option, new.option, old.isins, new.isins) in dispositions.get(old.code, ())):
        return True
    if old.option != new.option:
        return False
    evidence = SUNDARAM_IDCW_SLOTS.get(old.code)
    if evidence is None:
        return False
    plan, payout, reinvestment = evidence
    return (old.issuer == "Sundaram Mutual Fund" and old.plan == plan and old.option == "IDCW"
            and old.key == new.key == "SUNDARAM INCOME PLUS ARBITRAGE ACTIVE FOF"
            and old.isins == (payout, None) and new.isins == (payout, reinvestment))


def _label_completed(old: Variant, new: Variant) -> bool:
    """AMFI later labels a scheme it had published with an unknown option.

    An unlabelled plan may become REGULAR or DIRECT. A plan already explicit
    stays what it was and only its option arrives. An issuer, an ISIN slot or
    an option already known makes it a change like any other. Empty ISIN slots
    must match too: a filled slot is not a label.
    """
    if not (old.code == new.code and old.issuer == new.issuer and old.isins == new.isins
            and old.option == "UNKNOWN" and new.option in LABELLED_OPTIONS):
        return False
    if old.plan == "UNLABELLED":
        return new.plan in LABELLED_PLANS
    return old.plan in LABELLED_PLANS and new.plan == old.plan


def _documented_2026_transition(old: Variant, new: Variant) -> bool:
    if old.code != new.code or old.issuer != new.issuer or old.key != new.key:
        return False
    sundaram = SUNDARAM_IDCW_ADDITIONS.get(old.code)
    if sundaram:
        plan, payout, reinvestment, key = sundaram
        return (old.issuer == "Sundaram Mutual Fund" and old.plan == new.plan == plan
                and old.option == new.option == "IDCW" and old.key == key
                and old.name == new.name
                and old.isins == (payout, None) and new.isins == (payout, reinvestment))
    monthly = UTI_MONTHLY_IDCW_CORRECTION.get(old.code)
    if monthly:
        plan, prior, incoming = monthly
        return (old.issuer == "UTI Mutual Fund" and old.plan == new.plan == plan
                and old.option == new.option == "IDCW"
                and old.key == "UTI BANKING PSU DEBT FUND" and old.name == new.name
                and old.isins == prior and new.isins == incoming)
    uti = UTI_NEW_ISINS.get(old.code)
    if uti:
        plan, option, isin, key = uti
        return (old.issuer == "UTI Mutual Fund" and old.plan == new.plan == plan
                and old.option == new.option == option and old.key == key
                and old.name == new.name
                and old.isins == (None, None) and new.isins == (isin, None))
    return (old.code == 151533 and old.issuer == "Aditya Birla Sun Life Mutual Fund"
            and old.plan == new.plan == "UNLABELLED" and old.key == new.key == ""
            and old.option == "UNKNOWN" and new.option == "IDCW"
            and old.isins == new.isins == ("INF209KB18T9", None)
            and old.name == "Aditya Birla Sun Life CRISIL Liquid Overnight ETF"
            and new.name == "Aditya Birla Sun Life CRISIL Liquid Overnight ETF-IDCW")


def matches(old: Variant, new: Variant, dispositions: Dispositions | None = None) -> bool:
    return any(old.isins) and _identifiers_continue(old, new, dispositions)


def released_by_disposition(
    old: Variant, new: Variant, dispositions: Dispositions | None,
) -> bool:
    """True when only a recorded disposition lets ``new`` continue ``old``."""
    return _identifiers_continue(old, new, dispositions) and not _identifiers_continue(old, new)


def resolve(
    before: dict[int, Variant], families: dict[str, str],
    incoming: dict[int, Variant], conflicts: set[int],
    *, dispositions: Dispositions | None = None,
) -> Resolution:
    current_members: dict[str, set[int]] = defaultdict(set)
    next_members: dict[str, set[int]] = defaultdict(set)
    holds: set[tuple[str, str]] = {(str(code), "SOURCE_CODE_CONFLICT") for code in conflicts}
    for code, old in before.items():
        if old.key:
            current_members[old.key].add(code)
        new = incoming.get(code)
        if new and not _identifiers_continue(old, new, dispositions):
            holds.add((str(code), "IDENTIFIERS_CHANGED"))
        key = new.key if new and new.key else old.key
        if old.key and new and not new.key:
            holds.add((str(code), "MEMBERSHIP_UNRESOLVED"))
        if key:
            next_members[key].add(code)
    for code in incoming.keys() - before.keys():
        if incoming[code].key:
            next_members[incoming[code].key].add(code)
    for key, codes in next_members.items():
        issuers = {(incoming.get(code) or before[code]).issuer for code in codes}
        if len(issuers) != 1:
            holds.add((key, "MULTIPLE_ISSUERS"))
    for key in set(families) ^ set(current_members):
        holds.add((key, "COMMITTED_FAMILY_MEMBERSHIP_INCONSISTENT"))

    renames = []
    for old_key, codes in current_members.items():
        changed = {incoming[code].key for code in codes
                   if code in incoming and incoming[code].key and incoming[code].key != old_key}
        if not changed:
            continue
        new_key = next(iter(changed)) if len(changed) == 1 else ""
        if (not new_key or new_key in families or old_key not in families
                or next_members[new_key] != codes
                or any(code not in incoming or code in conflicts or incoming[code].key != new_key
                       or not matches(before[code], incoming[code], dispositions)
                       for code in codes)):
            holds.add((old_key, "RENAME_SPLIT_MERGE_OR_IDENTITY_CONFLICT"))
            continue
        renames.append(Rename(families[old_key], old_key, new_key, tuple(sorted(codes))))
    return Resolution(tuple(sorted(renames, key=lambda row: row.old_key)), tuple(sorted(holds)))


def apply_renames(conn, renames: tuple[Rename, ...], incoming: dict[int, Variant], *,
                  source_hash: str, snapshot_date) -> None:
    """Called in the catalogue transaction after source and membership checks."""
    for rename in renames:
        family = conn.execute("""
            SELECT base_scheme_name, slug FROM mf.fund_family
            WHERE tlws_mf_id = %s AND group_key = %s FOR UPDATE
        """, (rename.family_id, rename.old_key)).fetchone()
        if family is None:
            raise RuntimeError("family changed since reconciliation")
        rows = conn.execute("""
            SELECT amfi_scheme_code FROM mf.fund_variants
            WHERE group_key = %s ORDER BY amfi_scheme_code FOR UPDATE
        """, (rename.old_key,)).fetchall()
        if tuple(row["amfi_scheme_code"] for row in rows) != rename.codes:
            raise RuntimeError("family membership changed since reconciliation")
        conn.execute("""
            UPDATE mf.fund_family SET group_key = %s, updated_at = now()
            WHERE tlws_mf_id = %s
        """, (rename.new_key, rename.family_id))
        conn.execute("""
            UPDATE mf.fund_variants v
            SET group_key = %s, base_scheme_name = incoming.name, updated_at = now()
            FROM unnest(%s::integer[], %s::text[]) AS incoming(code, name)
            WHERE v.group_key = %s AND v.amfi_scheme_code = incoming.code
        """, (rename.new_key, list(rename.codes),
              [incoming[code].name for code in rename.codes], rename.old_key))
        conn.execute("""
            INSERT INTO mf_identity.family_renames
                (family_id, former_key, current_key, former_name, former_slug, source_hash,
                 source_date, scheme_codes)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (rename.family_id, rename.old_key, rename.new_key, family["base_scheme_name"],
              family["slug"], source_hash, snapshot_date, Jsonb(rename.codes)))


def rebuild(conn) -> None:
    """Maintain legacy group keys and stable URLs alongside the durable mapping."""
    representatives = conn.execute("""
        SELECT DISTINCT ON (v.group_key)
               v.group_key, f.scheme_name AS base_scheme_name, a.amfi_amc_name,
               ff.asset_class, ff.sub_asset_class, ff.risk_level
        FROM mf.fund_variants v JOIN mf.funds f USING(amfi_scheme_code)
        JOIN mf.amcs a USING(amc_id) LEFT JOIN mf.fund_facts ff USING(amfi_scheme_code)
        ORDER BY v.group_key, f.in_scope DESC, (f.plan_type='REGULAR') DESC,
                 (f.option_type='GROWTH') DESC, (ff.amfi_scheme_code IS NOT NULL) DESC,
                 f.amfi_scheme_code
    """).fetchall()
    with conn.cursor() as cur:
        cur.executemany("""
            INSERT INTO mf.fund_family (tlws_mf_id, group_key, base_scheme_name, slug, tags)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (group_key) DO UPDATE SET
                base_scheme_name = EXCLUDED.base_scheme_name, tags = EXCLUDED.tags, updated_at = now()
            WHERE (mf.fund_family.base_scheme_name, mf.fund_family.tags)
                IS DISTINCT FROM (EXCLUDED.base_scheme_name, EXCLUDED.tags)
        """, [
            (str(uuid4()), row["group_key"], row["base_scheme_name"], slugify(row["base_scheme_name"]),
             tags_for(row["amfi_amc_name"], row["asset_class"], row["sub_asset_class"], row["risk_level"]))
            for row in representatives
        ])
    conn.execute("""
        INSERT INTO mf_identity.variant_families (amfi_scheme_code, family_id)
        SELECT v.amfi_scheme_code, f.tlws_mf_id
        FROM mf.fund_variants v JOIN mf.fund_family f USING(group_key)
        ON CONFLICT (amfi_scheme_code) DO NOTHING
    """)
    bad = conn.execute("""
        SELECT EXISTS (
            SELECT 1 FROM mf.fund_variants v
            LEFT JOIN mf_identity.variant_families b USING(amfi_scheme_code)
            LEFT JOIN mf.fund_family f ON f.group_key = v.group_key
            WHERE b.family_id IS NULL OR b.family_id IS DISTINCT FROM f.tlws_mf_id
        ) OR EXISTS (
            SELECT 1 FROM mf.fund_family f
            WHERE NOT EXISTS (SELECT 1 FROM mf.fund_variants v WHERE v.group_key = f.group_key)
        ) AS failed
    """).fetchone()
    if bad["failed"]:
        raise RuntimeError("fund family identity integrity check failed")


#: Holds that name a scheme code. Each freezes that code alone; every other
#: hold names a family, which cannot be split per code.
CODE_HOLD_REASONS = frozenset({
    "IDENTIFIERS_CHANGED", "MEMBERSHIP_UNRESOLVED", "SOURCE_CODE_CONFLICT",
})


def freeze_partition(
    holds: tuple[tuple[str, str], ...],
) -> tuple[frozenset[int], tuple[tuple[str, str], ...]]:
    """Split a resolution's holds into the codes to freeze and the ones that block.

    Returns ``(frozen codes, ())`` when every hold names a code, so the rest of
    the catalogue may publish around them, and ``(frozenset(), holds)`` when any
    hold names a family, so nothing publishes.
    """
    if all(reason in CODE_HOLD_REASONS for _, reason in holds):
        return frozenset(int(key) for key, _ in holds), ()
    return frozenset(), holds


def consumer_impacting(frozen, existing) -> list[int]:
    """Frozen codes whose hold changes something a consumer can see.

    Only a code served under its committed identity, in scope and not defunct,
    is impacted: the catalogue moved on while it stayed frozen. A hold on an
    unserved scheme is still recorded and listed, but changes nothing served.
    """
    return sorted(code for code in frozen
                  if code in existing and existing[code].in_scope and not existing[code].defunct)


def frozen_rows_fingerprint(conn, codes) -> str:
    """Digest every committed row a frozen code owns, minus the presence column.

    ``last_seen_in_source`` records that the feed still lists the scheme, and a
    frozen code is listed; everything else has to come out byte-identical from
    a publication that froze it.
    """
    codes = sorted(codes)
    if not codes:
        return ""
    row = conn.execute("""
        SELECT md5(string_agg(frozen.payload::text, '|' ORDER BY frozen.relation,
                              frozen.payload::text)) AS digest
        FROM (
            SELECT 1 AS relation, to_jsonb(f) - 'last_seen_in_source' AS payload
                FROM mf.funds f WHERE amfi_scheme_code = ANY(%s)
            UNION ALL
            SELECT 2 AS relation, to_jsonb(v) AS payload
                FROM mf.fund_variants v WHERE amfi_scheme_code = ANY(%s)
            UNION ALL
            SELECT 3 AS relation, to_jsonb(b) AS payload
                FROM mf_identity.variant_families b WHERE amfi_scheme_code = ANY(%s)
        ) frozen
    """, (codes, codes, codes)).fetchone()
    return row["digest"] or ""


def mark_present(conn, codes, as_of) -> None:
    """Record that the feed still lists each frozen code, and nothing else about it."""
    codes = sorted(codes)
    if codes:
        conn.execute("""
            UPDATE mf.funds SET last_seen_in_source = GREATEST(last_seen_in_source, %s)
            WHERE amfi_scheme_code = ANY(%s)
        """, (as_of, codes))
