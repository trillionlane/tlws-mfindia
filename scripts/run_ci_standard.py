"""Run all collected non-postgres tests; retain every selected/excluded node ID."""

import argparse
import json
import os
from pathlib import Path
import pytest
from ci_standard_policy import environment_plan
from ci_risk_policy import verify_plan, digest


class NonPostgres:
    def __init__(self):
        self.inventory = None

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        ids = [i.nodeid for i in items]
        if not ids or len(ids) != len(set(ids)):
            raise pytest.UsageError("invalid standard inventory")
        selected = [i for i in items if i.get_closest_marker("postgres") is None]
        excluded = [i for i in items if i.get_closest_marker("postgres") is not None]
        if not selected or not excluded:
            raise pytest.UsageError("incomplete collection partition")
        self.inventory = {
            "all": sorted(ids),
            "selected": [i.nodeid for i in selected],
            "excluded_postgres": [i.nodeid for i in excluded],
        }
        items[:] = selected
        config.hook.pytest_deselected(items=excluded)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--evidence", type=Path, required=True)
    a = p.parse_args()
    if a.evidence.exists():
        raise ValueError("fresh evidence required")
    if os.environ.get("MF_TEST_DSN"):
        raise ValueError("STANDARD forbids database DSN")
    v = verify_plan(environment_plan())
    if v["mode"] != "standard":
        raise ValueError("standard plan required")
    plugin = NonPostgres()
    code = int(pytest.main(["tests/", "-q", "--durations=25"], plugins=[plugin]))
    if plugin.inventory is None:
        return 5
    receipt = {
        "format": "mfdata-standard-tests-v2",
        "plan_binding": digest(v),
        "exit_code": code,
        "sql_coverage": "NOT_RUN_BY_POLICY",
        "full_native_acceptance": False,
        "inventory": plugin.inventory,
        "inventory_sha256": digest(plugin.inventory),
    }
    with a.evidence.open("x") as f:
        json.dump(receipt, f, sort_keys=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
