"""Current catalogue-composition policy: its SQL derives from the predecessor by
three fixed schema predicates, and the module carries no connector or executor."""
import json
from pathlib import Path

from mfdataindia.review import broad_reader_policy as policy
from mfdataindia.review import reader_access_correction as historical

ROOT = Path(__file__).resolve().parents[1]


def test_catalogue_composition_is_only_three_fixed_schema_predicate_inverses():
    literal = ",".join("'" + schema + "'" for schema in policy.SCHEMAS)
    rel, ns = "n.nspname IN (" + literal + ")", "n.nspname IN (" + literal + ",'public')"
    assert policy.STATE_SQL.count(rel) == 2 and policy.STATE_SQL.count(ns) == 1
    restored = policy.STATE_SQL.replace(rel, "n.nspname IN ('mf','mf_review')").replace(
        ns, "n.nspname IN ('mf','mf_review','public')"
    )
    assert restored == historical.STATE_SQL


def test_new_module_has_no_secret_provider_connector_or_old_private_executor_calls():
    source = (ROOT / "src/mfdataindia/review/broad_reader_policy.py").read_text()
    for forbidden in (
        "psycopg.connect(",
        "os.environ",
        "subprocess.",
        "gcloud",
        "run_change(",
        "historical._",
        "engine._execute",
        "SET ROLE",
        "pg_read_all_data",
    ):
        assert forbidden not in source, forbidden
    operations = json.loads(
        (ROOT / "docs/BROAD_READER_POLICY_OPERATIONS_20261026.json").read_text()
    )
    assert "No Insights code edits here" in operations["Insights_owner"]
