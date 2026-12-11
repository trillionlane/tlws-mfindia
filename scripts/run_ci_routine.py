"""All units plus focused and affected native modules, with explicit exclusions."""

import argparse
import json
from pathlib import Path

import pytest

from ci_risk_policy import NATIVE_MODULES, digest, environment_plan, verify_plan
from run_ci_tests import Partition


class Routine(Partition):
    def __init__(self, previous, modules):
        super().__init__("remainder", previous)
        self.modules = frozenset(modules) | NATIVE_MODULES
        self.selection = None

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        all_ids = {item.nodeid.split("::", 1)[0] for item in items}
        if not self.modules <= all_ids:
            raise pytest.UsageError("missing selected routine test module")
        super().pytest_collection_modifyitems(config, items)
        selected, excluded = [], []
        for item in items:
            keep = (
                item.get_closest_marker("postgres") is None
                or item.nodeid.split("::", 1)[0] in self.modules
            )
            (selected if keep else excluded).append(item)
        self.selection = {
            "selected": [i.nodeid for i in selected],
            "excluded_native": [i.nodeid for i in excluded],
        }
        items[:] = selected
        config.hook.pytest_deselected(items=excluded)
        print(
            "\nCI routine selection: " + json.dumps({k: len(v) for k, v in self.selection.items()})
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--early-evidence", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.evidence.exists():
        parser.error("routine evidence already exists; use a fresh path")
    plan = verify_plan(environment_plan())
    if plan["mode"] != "routine" or plan["version"] != 2:
        raise ValueError("verified routine plan required")
    previous = json.loads(args.early_evidence.read_text())
    plugin = Routine(previous, plan["test_modules"])
    result = int(
        pytest.main(["tests/", "-q", "--durations=50", "--durations-min=0.1"], plugins=[plugin])
    )
    if result == 0 and (plugin.inventory is None or plugin.selection is None):
        return 5
    if result == 0:
        with args.evidence.open("x") as stream:
            json.dump(
                {
                    "format": "mfdata-ci-routine-receipt-v1",
                    "plan_binding": digest(plan),
                    "mode": "routine",
                    "full_native_acceptance": False,
                    "exit_code": 0,
                    "inventory": plugin.inventory,
                    "selection": plugin.selection,
                },
                stream,
            )
    return result


if __name__ == "__main__":
    raise SystemExit(main())
