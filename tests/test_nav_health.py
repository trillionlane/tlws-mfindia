"""Provider-free recurrence candidate checks; no production import or write."""

import unittest

from mfdataindia.jobs.nav_health import project, transition


A = {134026, 136110, 154855, 154856, 154866, 154867, 154868, 154869}
B = A | {151533}
C = B | {144836, 144839, 145044, 145051, 146960, 146962, 148505,
         148508, 150569, 150570, 150573, 152315, 152316, 152674,
         152676, 153670, 153671}
D = C - {150570}


def receipt(codes, *, inserted=1, updated=0, state="CATALOGUE_HELD"):
    return {"as_of": "2026-12-19", "catalogue_snapshot_date": "2026-11-18",
            "nav_last": "2026-12-19",
            "prices": {"state": "VERIFIED_PRICES", "load": {"inserted": inserted, "updated": updated}},
            "catalogue": {"state": state,
                          "holds": [[str(code), "IDENTIFIERS_CHANGED"] for code in codes]}}


class TestNavHealthCandidate(unittest.TestCase):
    def test_four_rosters_change_without_allowlisting(self):
        states = [project(receipt(sorted(codes))) for codes in (A, B, C, D)]
        self.assertEqual([x["hold_count"] for x in states], [8, 9, 26, 25])
        self.assertEqual(len({x["hold_roster_sha256"] for x in states}), 4)
        self.assertEqual(project(receipt(sorted(D, reverse=True)))["hold_roster_sha256"],
                         states[-1]["hold_roster_sha256"])
        self.assertEqual(transition(states[1], states[0], stale_after_days=7)["hold"], "CHANGED_HOLD")
        self.assertEqual(transition(states[2], states[1], stale_after_days=7)["hold"], "CHANGED_HOLD")
        self.assertEqual(transition(states[3], states[2], stale_after_days=7)["hold"], "CHANGED_HOLD")
        self.assertEqual(transition(states[3], states[3], stale_after_days=7),
                         {"hold": "REPEAT_SUPPRESSED", "stale": "STALE_REPEATED"})

    def test_price_and_catalogue_are_independent(self):
        positive = project(receipt(sorted(A)))
        zero = project(receipt(sorted(A), inserted=0))
        self.assertTrue(positive["price_operation_observed"])
        self.assertFalse(zero["price_operation_observed"])
        self.assertEqual(positive["price_state"], "VERIFIED_PRICES")
        self.assertEqual(positive["catalogue_state"], "CATALOGUE_HELD")
        self.assertEqual(positive["last_full_catalogue_date"], "2026-11-18")
        self.assertEqual(positive["last_full_catalogue_age_days"], 31)
        self.assertEqual(positive["nav_last"], "2026-12-19")
        self.assertEqual(transition(positive, None, stale_after_days=7),
                         {"hold": "CANDIDATE_NO_DURABLE_CURSOR",
                          "stale": "CANDIDATE_NO_DURABLE_CURSOR"})

    def test_recovery_and_malformed_stop(self):
        held = project(receipt(sorted(A)))
        good = receipt([], state="CATALOGUE_PUBLISHED")
        good["catalogue"]["holds"] = []
        self.assertEqual(transition(project(good), held, stale_after_days=7)["hold"], "RECOVERED")
        for bad in (None, {}, receipt(list(A) + [next(iter(A))]),
                    receipt(A, inserted=-1)):
            with self.assertRaises(ValueError):
                project(bad)

    def test_dates_are_bounded_and_absence_does_not_claim_advancement(self):
        good = receipt(A, inserted=0)
        good["nav_last"] = "2026-12-20"
        self.assertEqual(project(good)["nav_last"], "2026-12-20")
        self.assertFalse(project(good)["price_operation_observed"])
        for field, value in (("nav_last", "2026-12-21"), ("nav_last", "20261219"),
                             ("nav_last", "bad"), ("as_of", None),
                             ("catalogue_snapshot_date", "2026-12-21")):
            bad = receipt(A)
            bad[field] = value
            with self.assertRaises(ValueError):
                project(bad)
        missing = receipt(A)
        del missing["nav_last"]
        with self.assertRaises(ValueError):
            project(missing)

    def test_stale_crossing_and_repeated_roster_are_independent(self):
        previous = receipt(A)
        previous["as_of"] = "2026-11-24"
        previous["nav_last"] = "2026-11-24"
        current = receipt(A)
        current["as_of"] = "2026-11-25"
        current["nav_last"] = "2026-11-25"
        prior_state, current_state = project(previous), project(current)
        self.assertEqual(transition(current_state, prior_state, stale_after_days=7),
                         {"hold": "REPEAT_SUPPRESSED", "stale": "STALE_CROSSED"})
        later = receipt(A)
        later["as_of"] = "2026-11-26"
        later["nav_last"] = "2026-11-26"
        self.assertEqual(transition(project(later), current_state, stale_after_days=7),
                         {"hold": "REPEAT_SUPPRESSED", "stale": "STALE_REPEATED"})

    def test_corrupt_cursor_changed_reason_and_healthy_noop(self):
        held = project(receipt(A))
        assert transition(held, {"catalogue_state": "CATALOGUE_HELD"},
                          stale_after_days=7)["hold"] == "CANDIDATE_NO_DURABLE_CURSOR"
        altered = receipt(A)
        altered["catalogue"]["holds"][0][1] = "SOURCE_CODE_CONFLICT"
        self.assertEqual(transition(project(altered), held, stale_after_days=7)["hold"],
                         "CHANGED_HOLD")
        good = receipt([], state="CATALOGUE_UNCHANGED")
        good["catalogue"]["holds"] = []
        good_state = project(good)
        self.assertEqual(transition(good_state, good_state, stale_after_days=7)["hold"],
                         "HEALTHY")
        with self.assertRaises(ValueError):
            transition(held, good_state, stale_after_days=0)

    def test_bad_optional_health_never_changes_original_hold_status(self):
        from pathlib import Path
        from types import SimpleNamespace
        import sys

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        from refresh_daily_v2 import receipt as final_receipt

        result = final_receipt(
            {"state": "VERIFIED_PRICES", "load": {"inserted": -1, "updated": 0}},
            {"state": "CATALOGUE_HELD", "holds": [["134026", "IDENTIFIERS_CHANGED"]]},
            {"catalogue_snapshot_date": "2026-11-18"},
            SimpleNamespace(content_sha256="a" * 64), as_of="2026-12-19",
        )
        self.assertEqual(result["status"], "DAILY_REFRESH_CATALOGUE_HELD")
        self.assertEqual(result["health"], {"state": "UNAVAILABLE"})

    def test_unserved_holds_are_still_held_and_counted_as_not_consumer_impacting(self):
        published = receipt([153811], state="CATALOGUE_PUBLISHED_WITH_HOLDS")
        published["catalogue"]["frozen_codes"] = [153811]
        # Without the publication's classification every hold counts as impacting.
        unclassified = project(published)
        self.assertEqual(unclassified["catalogue_state"], "CATALOGUE_PUBLISHED_WITH_HOLDS")
        self.assertEqual(unclassified["hold_count"], 1)
        self.assertEqual(unclassified["consumer_impacting_hold_count"], 1)

        published["catalogue"]["consumer_impacting_holds"] = []
        unserved = project(published)
        # Still a hold for telemetry, so a recovery is reported only when every
        # hold clears; the count alone says none is served.
        self.assertEqual(unserved["catalogue_state"], "CATALOGUE_PUBLISHED_WITH_HOLDS")
        self.assertEqual((unserved["hold_count"], unserved["consumer_impacting_hold_count"]), (1, 0))
        self.assertEqual(unserved["hold_roster_sha256"], unclassified["hold_roster_sha256"])
        healthy = {"catalogue_state": "CATALOGUE_PUBLISHED", "last_full_catalogue_age_days": 31}
        self.assertEqual(transition(unserved, healthy, stale_after_days=7)["hold"], "NEW_HOLD")
        self.assertEqual(transition(healthy, unserved, stale_after_days=7)["hold"], "RECOVERED")
        self.assertEqual(transition(unserved, unclassified, stale_after_days=7)["hold"], "REPEAT_SUPPRESSED")

        published["catalogue"]["consumer_impacting_holds"] = [153811]
        self.assertEqual(project(published)["consumer_impacting_hold_count"], 1)
        # A classification that is not a list of codes is no classification.
        for bad in (None, "153811", ["153811"], [1.5]):
            published["catalogue"]["consumer_impacting_holds"] = bad
            self.assertEqual(project(published)["consumer_impacting_hold_count"], 1)
        published["catalogue"]["consumer_impacting_holds"] = []
        published["catalogue"]["state"] = "CATALOGUE_PUBLISHED"
        published["catalogue"]["holds"] = []
        self.assertEqual(project(published)["consumer_impacting_hold_count"], 0)


if __name__ == "__main__":
    unittest.main()
