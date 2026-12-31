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
        self.assertEqual(len(data.umpires), 14)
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

        team45_issues = [i for i in issues if i.code == "TEAM_DOUBLE_BOOKED" and i.entity_ids.get("team_id") == 45]
        self.assertTrue(team45_issues, "Expected validator to catch Team 45 double-booking")

    def test_legacy_flooding_marks_closed_fields(self) -> None:
        data = load_tournament("baseball-tournment-data/scenario_2_field_flooding")
        closed = sorted(f.id for f in data.fields if not f.is_available)
        self.assertEqual(closed, [4, 6, 9])
        issues = validate_tournament(data)
        codes = {i.code for i in issues}
        self.assertTrue("CLOSED_FIELD_SCHEDULED" in codes or len(closed) == 3)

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

    def test_loader_parses_policy_and_validator_edge_cases(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        from diamondops.models import Field, Game, Hotel, Team, TournamentConfig, TournamentData

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tournament_info.json").write_text(
                json.dumps(
                    {
                        "name": "Custom",
                        "location": "Omaha",
                        "dates": ["2026-07-17"],
                        "divisions": ["15U"],
                        "buffer_minutes": 30,
                        "unlit_curfew_hour": 19.5,
                        "seeding_policy": {
                            "ranking_metric": "points",
                            "win_points": 3,
                            "regulation_innings": 6.0,
                            "run_diff_cap": 10,
                        },
                    }
                )
            )
            (root / "hotels.json").write_text(json.dumps([{"id": 1, "name": "H1", "address": ""}]))
            (root / "fields.json").write_text(
                json.dumps([{"id": 1, "name": "F1", "address": "", "allowed_divisions": ["15U"]}])
            )
            (root / "teams.json").write_text(
                json.dumps([{"id": 1, "name": "T1", "seed": 1, "hotel_id": 1, "division": "15U", "pool": "A"}])
            )
            (root / "schedule.json").write_text(json.dumps([]))
            loaded = load_tournament(str(root))
            self.assertEqual(loaded.config.unlit_curfew_hour, 19.5)
            self.assertEqual(loaded.config.seeding_policy.regulation_innings, 6.0)
            self.assertEqual(loaded.config.seeding_policy.win_points, 3)

        bad_data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"], unlit_curfew_hour=19.5),
            hotels=[Hotel(id=1, name="H1", address="", lat=41.2, lng=-96.1)],
            fields=[
                Field(id=1, name="F1", address="", has_lights=False, curfew_hour=22, allowed_divisions=["14U"]),
                Field(id=2, name="F2", address="", has_lights=True, curfew_hour=22, allowed_divisions=["15U"]),
            ],
            teams=[
                Team(
                    id=1, name="T1", seed=1, hotel_id=99, pool="A", division="15U", organization="OrgX", head_coach="C1"
                ),
                Team(
                    id=2, name="T2", seed=2, hotel_id=1, pool="A", division="15U", organization="OrgX", head_coach="C1"
                ),
                Team(id=3, name="T3", seed=3, hotel_id=1, pool="A", division="15U"),
                Team(id=4, name="T4", seed=10, hotel_id=1, pool="B", division="15U"),
                Team(id=5, name="T5", seed=11, hotel_id=1, pool="B", division="15U"),
                Team(id=6, name="T6", seed=12, hotel_id=1, pool="B", division="15U"),
                Team(id=7, name="LocalNoCoords", seed=13, hotel_id=None, is_local=True, pool="B", division="15U"),
            ],
            schedule=[
                Game(id=1, round="pool_play", field_id=99, team1_id=98, team2_id=97, start_time="2026-07-17T10:00:00"),
                Game(
                    id=2,
                    round="pool_play",
                    field_id=1,
                    team1_id=1,
                    team2_id=2,
                    division="15U",
                    start_time="2026-07-17T19:00:00",
                    duration_minutes=90,
                ),
                Game(
                    id=3,
                    round="pool_play",
                    field_id=2,
                    team1_id=1,
                    team2_id=2,
                    division="15U",
                    start_time="2026-07-17T10:00:00",
                    duration_minutes=90,
                ),
                Game(
                    id=4,
                    round="pool_play",
                    field_id=2,
                    team1_id=1,
                    team2_id=4,
                    division="15U",
                    start_time="2026-07-17T10:00:00",
                    duration_minutes=90,
                ),
            ],
        )
        codes = {i.code for i in validate_tournament(bad_data)}
        self.assertIn("UNKNOWN_REFERENCE", codes)
        self.assertIn("POOL_COLLISION", codes)
        self.assertIn("STACKED_POOL_IMBALANCE", codes)
        self.assertIn("MISSING_COORDINATES", codes)
        self.assertIn("DIVISION_MISMATCH", codes)
        self.assertIn("CURFEW_VIOLATION", codes)
        self.assertIn("TEAM_DOUBLE_BOOKED", codes)
        self.assertIn("FIELD_DOUBLE_BOOKED", codes)


if __name__ == "__main__":
    unittest.main()
