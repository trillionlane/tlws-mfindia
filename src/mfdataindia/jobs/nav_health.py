"""Pure candidate for bounded NAV/catalogue receipt telemetry; no I/O or alert send."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta

#: Catalogue states that leave one or more holds standing, whether the rest of
#: the catalogue published around them or nothing published at all.
HELD = frozenset({"CATALOGUE_HELD", "CATALOGUE_PUBLISHED_WITH_HOLDS"})
STATES = HELD | {"CATALOGUE_PUBLISHED", "CATALOGUE_UNCHANGED"}


def _codes(value):
    return type(value) is list and all(type(code) is int for code in value)


def _bounded_date(value, *, optional=False):
    if value is None and optional:
        return None
    if type(value) is str:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError("invalid date")
        value = date.fromisoformat(value)
    if type(value) is not date or value.year < 1900:
        raise ValueError("invalid date")
    return value


def project(receipt: dict) -> dict:
    """Project existing terminal receipt without changing its publication decision."""
    if type(receipt) is not dict:
        raise ValueError("invalid receipt")
    catalogue = receipt.get("catalogue")
    prices = receipt.get("prices")
    if type(catalogue) is not dict or type(prices) is not dict:
        raise ValueError("missing states")
    catalogue_state = catalogue.get("state")
    price_state = prices.get("state")
    if catalogue_state not in STATES:
        raise ValueError("unknown catalogue state")
    if price_state not in {"VERIFIED_PRICES", "NO_VERIFIED_PRICES"}:
        raise ValueError("unknown price state")

    load = prices.get("load") if price_state == "VERIFIED_PRICES" else None
    operations = None
    if load is not None:
        if type(load) is not dict:
            raise ValueError("invalid price load")
        inserted, updated = load.get("inserted"), load.get("updated")
        if type(inserted) is not int or type(updated) is not int or min(inserted, updated) < 0:
            raise ValueError("invalid price counts")
        operations = inserted + updated

    observed = _bounded_date(receipt.get("as_of"))
    last_good = _bounded_date(receipt.get("catalogue_snapshot_date"), optional=True)
    if "nav_last" not in receipt:
        raise ValueError("missing NAV date")
    nav_last = _bounded_date(receipt["nav_last"], optional=True)
    if last_good is not None and last_good > observed:
        raise ValueError("future catalogue date")
    if nav_last is not None and nav_last > observed + timedelta(days=1):
        raise ValueError("future NAV date")

    fingerprint = None
    hold_count = 0
    # A hold on an unserved code is still a hold for telemetry: the state stays
    # held and the roster is fingerprinted, so a recovery is reported only when
    # every hold clears. The count of consumer-impacting holds tells the two
    # apart. Without the publication's classification every hold counts as one.
    impacting = 0
    if catalogue_state in HELD:
        holds = catalogue.get("holds")
        if holds is None:
            hold_count = None
        elif type(holds) not in {list, tuple} or not 1 <= len(holds) <= 5000:
            raise ValueError("invalid holds")
        pairs = []
        for hold in holds or ():
            if type(hold) not in {list, tuple} or len(hold) != 2:
                raise ValueError("invalid hold")
            code, reason = hold
            if (type(code) is not str or type(reason) is not str
                    or not 1 <= len(code) <= 160 or not 1 <= len(reason) <= 80):
                raise ValueError("invalid hold values")
            pairs.append((code, reason))
        if len(set(pairs)) != len(pairs):
            raise ValueError("duplicate holds")
        if holds is not None:
            canonical = json.dumps(sorted(pairs), ensure_ascii=True, separators=(",", ":"))
            fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
            hold_count = len(pairs)
    elif "holds" in catalogue and catalogue["holds"]:
        raise ValueError("holds on successful catalogue")
    classified = catalogue.get("consumer_impacting_holds")
    if catalogue_state in HELD:
        impacting = len(classified) if _codes(classified) else hold_count

    return {
        "catalogue_state": catalogue_state,
        "price_state": price_state,
        "price_operations": operations,
        "price_operation_observed": operations is not None and operations > 0,
        "nav_last": nav_last.isoformat() if nav_last else None,
        "last_full_catalogue_date": last_good.isoformat() if last_good else None,
        "last_full_catalogue_age_days": (observed - last_good).days if last_good else None,
        "hold_count": hold_count,
        "hold_roster_sha256": fingerprint,
        "consumer_impacting_hold_count": impacting,
    }


def transition(current: dict, previous: dict | None, *, stale_after_days: int) -> dict:
    """Compare independent hold/stale signals; never send an alert."""
    if type(stale_after_days) is not int or not 1 <= stale_after_days <= 3650:
        raise ValueError("invalid stale threshold")
    if type(current) is not dict or current.get("catalogue_state") not in STATES:
        raise ValueError("invalid current state")
    age = current.get("last_full_catalogue_age_days")
    if age is not None and (type(age) is not int or age < 0):
        raise ValueError("invalid current age")
    prior_valid = (
        type(previous) is dict
        and previous.get("catalogue_state") in STATES
        and type(previous.get("last_full_catalogue_age_days")) is int
        and previous["last_full_catalogue_age_days"] >= 0
        and (previous["catalogue_state"] not in HELD
             or (type(previous.get("hold_roster_sha256")) is str
                 and re.fullmatch(r"[0-9a-f]{64}", previous["hold_roster_sha256"])))
    )
    if not prior_valid:
        return {"hold": "CANDIDATE_NO_DURABLE_CURSOR", "stale": "CANDIDATE_NO_DURABLE_CURSOR"}

    prior_age = previous["last_full_catalogue_age_days"]
    if age is None:
        stale = "NO_LAST_GOOD"
    elif age >= stale_after_days and prior_age < stale_after_days:
        stale = "STALE_CROSSED"
    elif age >= stale_after_days:
        stale = "STALE_REPEATED"
    elif prior_age >= stale_after_days:
        stale = "STALENESS_CLEARED"
    else:
        stale = "BELOW_THRESHOLD"

    if current["catalogue_state"] not in HELD:
        hold = "RECOVERED" if previous["catalogue_state"] in HELD else "HEALTHY"
    elif not current.get("hold_roster_sha256"):
        hold = "HOLD_ROSTER_UNAVAILABLE"
    elif previous["catalogue_state"] not in HELD:
        hold = "NEW_HOLD"
    elif current["hold_roster_sha256"] == previous["hold_roster_sha256"]:
        hold = "REPEAT_SUPPRESSED"
    else:
        hold = "CHANGED_HOLD"
    return {"hold": hold, "stale": stale}
