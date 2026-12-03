"""Preserved Rev5 database guards and reviewed source reuse; provider-free."""

import ast
import hashlib
import importlib
import json
import re
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "scripts/nse_ops"))
MODULE = importlib.import_module("database_core")


class PreservedGuardTests(unittest.TestCase):
    def contract(self):
        return json.loads((ROOT / "scripts/nse_ops/profile.json").read_text())

    def state(self, root):
        return MODULE.State(Path(root) / "result.json", "manifest")

    def catalogue_pair(self):
        groups = {
            "roles": [
                {"oid": 10, "rolname": "postgres"},
                {"oid": 16587, "rolname": "mfdata_admin"},
                {"oid": 17000, "rolname": "mfdata_verified_reader"},
            ],
            "memberships": [],
            "namespaces": [{"oid": 2200, "nspname": "mf", "acl": []}],
            "relations": [
                {"oid": 3000 + index, "nspname": "mf", "relname": name, "acl": []}
                for index, name in enumerate(("funds", "amcs", "nav_history", "dataset_summary"))
            ],
            "columns": [],
            "databases": [],
            "functions": [],
            "defaults": [],
            "policies": [],
        }
        before = json.loads(json.dumps(groups))
        after = json.loads(json.dumps(groups))
        flags = {
            "rolsuper": False,
            "rolinherit": False,
            "rolcreaterole": False,
            "rolcreatedb": False,
            "rolcanlogin": True,
            "rolreplication": False,
            "rolbypassrls": False,
            "rolconfig": {"is_null": True, "sha256": None, "utf8_bytes": 0},
        }
        after["roles"].extend(
            [
                {"oid": 18001, "rolname": "mfdata_nse_owner", **flags},
                {"oid": 18002, "rolname": "mfdata_nse_ingest", **flags},
            ]
        )
        after["memberships"] = [
            {
                "roleid": 18001,
                "member": 16587,
                "grantor": 10,
                "admin_option": True,
                "inherit_option": False,
                "set_option": False,
            },
            {
                "roleid": 18002,
                "member": 16587,
                "grantor": 10,
                "admin_option": True,
                "inherit_option": False,
                "set_option": False,
            },
            {
                "roleid": 18001,
                "member": 16587,
                "grantor": 16587,
                "admin_option": False,
                "inherit_option": False,
                "set_option": True,
            },
        ]
        after["namespaces"][0]["acl"] = [[16587, 18002, "USAGE", False]]
        for row in after["relations"]:
            row["acl"] = [[16587, 18002, "SELECT", False]]
        return (before, after)

    def test_stage_entry_clears_attribution(self):
        with tempfile.TemporaryDirectory() as root:
            state = self.state(root)
            state.validator = "old"
            state.query_id = "q-old"
            state.principal = "old"
            state.transaction_effect = "UNKNOWN"
            state.enter("NEW")
            self.assertIsNone(state.validator)
            self.assertIsNone(state.query_id)
            self.assertIsNone(state.principal)
            self.assertEqual(state.transaction_effect, "NOT_STARTED")

    def test_commit_failure_is_not_recorded_as_returned(self):

        class Connection:
            def commit(self):
                raise RuntimeError("synthetic")

        with tempfile.TemporaryDirectory() as root:
            state = self.state(root)
            state.transaction_effect = "ACTIVE_OR_PENDING"
            with self.assertRaises(RuntimeError):
                MODULE.commit(state, "ADMIN_COMMIT_RETURNED", Connection())
            self.assertEqual(state.transaction_effect, "COMMIT_OUTCOME_UNKNOWN")
            self.assertEqual(state.committed_phases, [])
            self.assertFalse(
                any((x["label"] == "ADMIN_COMMIT_RETURNED" for x in state.result["checkpoints"]))
            )
            self.assertEqual(state.result["unresolved_operations"], ["op-0001"])
            self.assertEqual(state.result["operations"][0]["status"], "OUTCOME_UNKNOWN")

    def test_commit_acknowledgement_loss_is_not_reclassified_by_idle_cleanup(self):

        class Status:
            name = "IDLE"

        class Info:
            transaction_status = Status()

        class Raw:
            info = Info()
            rollback_calls = 0

            def commit(self):
                raise RuntimeError("acknowledgement lost")

            def rollback(self):
                self.rollback_calls += 1

            def close(self):
                return None

        with tempfile.TemporaryDirectory() as root:
            state = self.state(root)
            state.enter("ADMIN_CREATE")
            state.principal = "mfdata_admin"
            connection = MODULE.TrackedConnection(Raw(), state, "mfdata_admin")
            with self.assertRaisesRegex(RuntimeError, "acknowledgement lost"):
                MODULE.commit(state, "ADMIN_COMMIT_RETURNED", connection)
            connection.__exit__(RuntimeError, RuntimeError("acknowledgement lost"), None)
            self.assertEqual(connection.raw.rollback_calls, 0)
            self.assertEqual(state.transaction_effect, "COMMIT_OUTCOME_UNKNOWN_PRESERVED")
            self.assertEqual(state.result["operations"][0]["status"], "OUTCOME_UNKNOWN")
            self.assertEqual(state.committed_phases, [])
            self.assertEqual(state.result["checkpoints"][-1]["status"], "UNKNOWN")

    def test_tracked_connection_marks_query_and_fails_close_on_rollback_error(self):

        class Status:
            name = "INTRANS"

        class Info:
            transaction_status = Status()

        class Raw:
            info = Info()

            def execute(self, query, *args, **kwargs):
                return "cursor"

            def rollback(self):
                raise RuntimeError("hidden")

            def close(self):
                return None

        with tempfile.TemporaryDirectory() as root:
            state = self.state(root)
            connection = MODULE.TrackedConnection(Raw(), state, "actor")
            self.assertEqual(connection.execute("SELECT 1"), "cursor")
            self.assertEqual(state.query_id, "q0001")
            with self.assertRaisesRegex(RuntimeError, "hidden"):
                connection.__exit__(None, None, None)
            self.assertEqual(state.transaction_effect, "ROLLBACK_FAILED_ON_CONTEXT_EXIT")
            self.assertEqual(state.result["checkpoints"][-1]["status"], "FAIL")

    def test_transaction_limits_use_bound_set_config_for_all_three_settings(self):

        class Cursor:
            def __init__(self, row):
                self.row = row

            def fetchone(self):
                return self.row

        class Connection:
            def __init__(self):
                self.calls = []

            def execute(self, query, params=()):
                self.calls.append((query, params))
                displayed = {
                    "statement_timeout": "10s",
                    "lock_timeout": "5s",
                    "transaction_timeout": "1min",
                }[params[0]]
                return Cursor({"displayed": displayed})

        with tempfile.TemporaryDirectory() as root:
            state = self.state(root)
            connection = Connection()
            MODULE.set_timeouts(state, "actor", connection, self.contract())
        self.assertEqual(len(connection.calls), 3)
        self.assertEqual(
            [call[1] for call in connection.calls],
            [
                ("statement_timeout", "10000"),
                ("lock_timeout", "5000"),
                ("transaction_timeout", "60000"),
            ],
        )
        self.assertTrue(
            all(
                (
                    call[0] == "SELECT set_config(%s,%s,true) AS displayed"
                    for call in connection.calls
                )
            )
        )

    def test_transaction_limit_wrong_effective_value_fails(self):

        class Cursor:
            def __init__(self, row):
                self.row = row

            def fetchone(self):
                return self.row

        class Connection:
            def execute(self, query, params=()):
                return Cursor({"displayed": "9999ms"})

        with tempfile.TemporaryDirectory() as root:
            with self.assertRaisesRegex(RuntimeError, "TRANSACTION_LOCAL_TIMEOUT_DIFFERS"):
                MODULE.set_timeouts(self.state(root), "actor", Connection(), self.contract())

    def test_expected_roles_edges_and_acls_preserve_reader_projection(self):
        before, after = self.catalogue_pair()
        reader = {"sha256": "stable", "value": {"relations": [{"select": True}]}}
        receipt = MODULE.validate_poststate_catalogue(
            before, after, reader, json.loads(json.dumps(reader)), admin_oid=16587,
            bootstrap_oid=10, cloud_sql=False,
        )
        self.assertEqual(receipt["added_roles"], ["mfdata_nse_ingest", "mfdata_nse_owner"])
        self.assertEqual(receipt["added_membership_edges"], 3)
        self.assertEqual(
            receipt["changed_relation_acls"],
            ["mf.amcs", "mf.dataset_summary", "mf.funds", "mf.nav_history"],
        )

    def test_cloud_sql_accepts_only_the_observed_owner_set_grant(self):
        before, after = self.catalogue_pair()
        before["roles"][0]["rolname"] = after["roles"][0]["rolname"] = "cloudsqladmin"
        owner_set_grant = {**after["memberships"][-1], "grantor": 10}
        after["memberships"] = [owner_set_grant]
        expected = {"sha256": "unchanged"}
        delta = MODULE.validate_poststate_catalogue(
            before, after, expected, expected, admin_oid=16587, bootstrap_oid=10, cloud_sql=True,
        )
        self.assertEqual(delta["added_membership_edges"], 1)
        for field, drift in (("grantor", 16587), ("roleid", 18002), ("member", 17000),
                             ("admin_option", True), ("inherit_option", True), ("set_option", False)):
            with self.subTest(field=field):
                after["memberships"] = [{**owner_set_grant, field: drift}]
                with self.assertRaisesRegex(RuntimeError, "BOOT03_MEMBERSHIP_DELTA_DIFFERS"):
                    MODULE.validate_poststate_catalogue(
                        before, after, expected, expected,
                        admin_oid=16587, bootstrap_oid=10, cloud_sql=True,
                    )

    def test_cloud_sql_does_not_accept_automatic_or_duplicate_memberships(self):
        initial, final = MODULE.expected_nse_memberships(16587, 10, cloud_sql=True)
        admin = "mfdata_admin"
        direct = {"granted_role": "mfdata_nse_owner", "member": admin, "grantor_oid": 10,
                  "admin_option": False, "inherit_option": False, "set_option": True}
        self.assertTrue(MODULE.matches_nse_memberships([], initial, admin))
        self.assertFalse(MODULE.matches_nse_memberships([direct], initial, admin))
        self.assertTrue(MODULE.matches_nse_memberships([direct], final, admin))
        self.assertFalse(MODULE.matches_nse_memberships([direct, direct], final, admin))

    def test_canonical_reader_grant_drift_fails(self):
        before, after = self.catalogue_pair()
        reader_before = {
            "sha256": "before",
            "value": {"relations": [{"select": True, "insert": False}]},
        }
        reader_after = {
            "sha256": "after",
            "value": {"relations": [{"select": True, "insert": True}]},
        }
        with self.assertRaisesRegex(RuntimeError, "READER_CAPABILITY_CHANGED"):
            MODULE.validate_poststate_catalogue(
                before, after, reader_before, reader_after, admin_oid=16587,
                bootstrap_oid=10, cloud_sql=False,
            )


def test_database_core_preserves_reviewed_sql_and_other_guards():
    tree = ast.parse((ROOT / "scripts/nse_ops/database_core.py").read_text())
    # Pin the complete correction, and independently compare against the
    # deployed B3 source with only the membership correction omitted.
    assert semantic_hash(tree) == "4a01eac0daecc428b7a5ebf5b1a9bc9e45dee13adb8128664590849669645514"
    changed = {
        "expected_nse_memberships", "matches_nse_memberships", "account_expected_catalogue_delta",
        "validate_poststate_catalogue", "database_sequence",
    }
    unchanged = ast.Module(body=[
        node for node in tree.body if not (isinstance(node, ast.FunctionDef) and node.name in changed)
    ], type_ignores=[])
    assert semantic_hash(unchanged) == "0019f61140011a0f2c503b2ce7f51db343b8568d0741f3cac8d5f31c32102f2a"
    sql = sorted(
        node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
        and isinstance(node.value, str) and re.match(
            r"^\s*(BEGIN|SELECT|CREATE|GRANT|SET|ALTER|WITH|REVOKE|INSERT|UPDATE|DELETE|TRUNCATE)\b",
            node.value, re.I,
        )
    )
    assert hashlib.sha256(json.dumps(sql, separators=(",", ":")).encode()).hexdigest() == (
        "71ff07374a5bd1d280e79ca144a19aa7ec0b231948590725f15e6d0d32a1405c"
    )


def test_reviewed_http_probe_has_no_semantic_delta():
    tree = ast.parse((ROOT / "scripts/nse_ops/private_probe.py").read_text())
    assert semantic_hash(tree) == "d3b148456d3f8bd1fa3d84705fb545018e7f04042c6b3432bb9733906ac59733"


def semantic_hash(tree):
    # Python3.13 changed ast.dump empty-field rendering. Compare actual parsed
    # structure using a stable representation, never formatted dump text.
    def structural(node):
        if isinstance(node, ast.AST):
            return [
                type(node).__name__,
                {
                    key: structural(value)
                    for key, value in ast.iter_fields(node)
                    if value is not None and value != []
                },
            ]
        if isinstance(node, list):
            return [structural(value) for value in node]
        return node

    return hashlib.sha256(
        json.dumps(structural(tree), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
