"""Pure candidate for bounded NAV/catalogue receipt telemetry; no I/O or alert send."""

from __future__ import annotations

import hashlib
import json
from datetime import date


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
    if catalogue_state not in {"CATALOGUE_HELD", "CATALOGUE_PUBLISHED", "CATALOGUE_UNCHANGED"}:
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

    observed = receipt.get("as_of")
    last_good = receipt.get("catalogue_snapshot_date")
    if isinstance(observed, str):
        observed = date.fromisoformat(observed)
    if isinstance(last_good, str):
        last_good = date.fromisoformat(last_good)
    if type(observed) is not date or (last_good is not None and type(last_good) is not date):
        raise ValueError("invalid dates")
    if last_good is not None and last_good > observed:
        raise ValueError("future catalogue date")

    fingerprint = None
    hold_count = 0
    if catalogue_state == "CATALOGUE_HELD":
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

    return {
        "catalogue_state": catalogue_state,
        "price_state": price_state,
        "price_operations": operations,
        "price_operation_observed": operations is not None and operations > 0,
        "last_full_catalogue_date": last_good.isoformat() if last_good else None,
        "last_full_catalogue_age_days": (observed - last_good).days if last_good else None,
        "hold_count": hold_count,
        "hold_roster_sha256": fingerprint,
    }


def transition(current: dict, previous: dict | None) -> str:
    """Compare against a separately verified durable cursor; never send an alert."""
    if type(current) is not dict or current.get("catalogue_state") not in {
        "CATALOGUE_HELD", "CATALOGUE_PUBLISHED", "CATALOGUE_UNCHANGED"
    }:
        raise ValueError("invalid current state")
    if previous is None:
        return "CANDIDATE_NO_DURABLE_CURSOR"
    if type(previous) is not dict or previous.get("catalogue_state") not in {
        "CATALOGUE_HELD", "CATALOGUE_PUBLISHED", "CATALOGUE_UNCHANGED"
    }:
        raise ValueError("invalid durable cursor")
    if current["catalogue_state"] != "CATALOGUE_HELD":
        return "RECOVERED" if previous["catalogue_state"] == "CATALOGUE_HELD" else "HEALTHY"
    if previous["catalogue_state"] != "CATALOGUE_HELD":
        return "NEW_HOLD"
    if not current.get("hold_roster_sha256") or not previous.get("hold_roster_sha256"):
        return "HOLD_ROSTER_UNAVAILABLE"
    if current["hold_roster_sha256"] == previous.get("hold_roster_sha256"):
        return "REPEAT_SUPPRESSED"
    return "CHANGED_HOLD"
