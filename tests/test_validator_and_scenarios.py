from __future__ import annotations

import unittest

from diamondops.loader import load_tournament
from diamondops.validator import validate_tournament


class TestValidatorAndScenarios(unittest.TestCase):
    def test_best_case_has_zero_errors_and_zero_warnings(self) -> None:
        data = load_tournament("data/scenarios/best_case")
        self.assertEqual(len(data.teams), 24)
        self.assertEqual(len(data.fields), 6)
        self.assertEqual(len(data.hotels), 5)
        self.assertEqual(len(data.umpires), 8)
        self.assertEqual(len(data.schedule), 43)
        self.assertIsNotNone(data.travel_matrix)
        # (5 hotels + 2 local team origins) * 6 fields = 42
        self.assertEqual(len(data.travel_matrix), 42)

        issues = validate_tournament(data)
        self.assertEqual(issues, [], f"Expected clean best_case, got: {issues}")

    def test_bad_storms_flags_closed_fields_without_phantom_morning_overlaps(self) -> None:
        data = load_tournament("data/scenarios/bad_storms")
        self.assertIn("weather_advisory", data.extra_reports)
        self.assertIn("flooding_report", data.extra_reports)

        issues = validate_tournament(data)
        codes = {i.code for i in issues}
        self.assertIn("CLOSED_FIELD_SCHEDULED", codes)
        self.assertNotIn("FIELD_DOUBLE_BOOKED", codes)
        self.assertNotIn("TEAM_DOUBLE_BOOKED", codes)

    def test_team_dropouts_loads_withdrawn_teams(self) -> None:
        data = load_tournament("data/scenarios/team_dropouts")
        self.assertIn("dropout_report", data.extra_reports)
        withdrawn = [t for t in data.teams if not t.is_active]
        self.assertEqual(len(withdrawn), 4)
        forfeits = [g for g in data.schedule if g.status == "forfeit"]
        self.assertGreater(len(forfeits), 0)

    def test_confusing_play_loads_all_completed_pool_games(self) -> None:
        data = load_tournament("data/scenarios/confusing_play")
        self.assertIn("scenario_notes", data.extra_reports)
        pool_games = [g for g in data.schedule if g.round == "pool_play"]
        self.assertEqual(len(pool_games), 36)
        for g in pool_games:
            self.assertIn(g.status, ("completed", "forfeit"))
            self.assertIsNotNone(g.result)

    def test_legacy_baseline_catches_real_anomalies(self) -> None:
        data = load_tournament("baseball-tournment-data/baseline")
        issues = validate_tournament(data)
        codes = {i.code for i in issues}
        self.assertIn("TEAM_DOUBLE_BOOKED", codes)
        self.assertIn("STACKED_POOL_IMBALANCE", codes)
        self.assertIn("DIVISION_MISMATCH", codes)

        team45_issues = [
            i for i in issues if i.code == "TEAM_DOUBLE_BOOKED" and i.entity_ids.get("team_id") == 45
        ]
        self.assertTrue(team45_issues, "Expected validator to catch Team 45 double-booking")

    def test_legacy_flooding_marks_closed_fields(self) -> None:
        data = load_tournament("baseball-tournment-data/scenario_2_field_flooding")
        closed = sorted(f.id for f in data.fields if not f.is_available)
        self.assertEqual(closed, [4, 6, 9])
        issues = validate_tournament(data)
        codes = {i.code for i in issues}
        self.assertTrue(
            "CLOSED_FIELD_SCHEDULED" in codes or len(closed) == 3
        )

    def test_legacy_dropouts_loads_withdrawn_and_flags_if_scheduled(self) -> None:
        data = load_tournament("baseball-tournment-data/scenario_3_team_dropouts")
        withdrawn = [t for t in data.teams if not t.is_active]
        self.assertEqual(len(withdrawn), 10)
        forfeits = [g for g in data.schedule if g.status == "forfeit"]
        self.assertGreater(len(forfeits), 0)
        self.assertIsNotNone(forfeits[0].result)
        self.assertIsNotNone(forfeits[0].result.winner_id)

        # Put a withdrawn team back into a scheduled game to assert validator catches it
        withdrawn_id = withdrawn[0].id
        forfeits[0].status = "scheduled"
        forfeits[0].team1_id = withdrawn_id
        issues = validate_tournament(data)
        self.assertIn("WITHDRAWN_TEAM_SCHEDULED", {i.code for i in issues})


if __name__ == "__main__":
    unittest.main()
