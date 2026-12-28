from __future__ import annotations

import unittest

from diamondops.planner import (
    bracket_games,
    calculate_byes,
    compute_storm_capacity_impact,
    stress_test,
    suggest_game_duration,
    total_games,
)


class TestPlanner(unittest.TestCase):
    def test_calculate_byes(self) -> None:
        self.assertEqual(calculate_byes(0), 0)
        self.assertEqual(calculate_byes(1), 0)
        self.assertEqual(calculate_byes(8), 0)
        self.assertEqual(calculate_byes(14), 2)
        self.assertEqual(calculate_byes(24, bracket_size=32), 8)

    def test_total_games_and_bracket_games(self) -> None:
        self.assertEqual(bracket_games(8), 7)
        self.assertEqual(bracket_games(32, teams=24), 23)
        self.assertEqual(total_games(24, 3), 36)
        self.assertEqual(total_games(24, 3, bracket_size=8), 43)
        self.assertEqual(total_games(24, 3, all_teams_bracket=True), 59)
        self.assertEqual(total_games(24, 2, all_teams_bracket=True), 47)

    def test_all_teams_bracket_capacity_and_stress_test(self) -> None:
        report = suggest_game_duration(
            teams=24,
            guarantee=3,
            fields=6,
            days=3,
            start_hour=8,
            end_hour=21,
            min_game_length=75,
            max_game_length=105,
            buffer=15,
            all_teams_bracket=True,
        )
        self.assertEqual(report["pool_games"], 36)
        self.assertEqual(report["bracket_games"], 23)
        self.assertEqual(report["games_required"], 59)
        self.assertEqual(report["byes"], 8)
        self.assertEqual(report["bracket_format"], "all_teams")
        self.assertEqual(report["available_slots"], 108)

        rows = stress_test(
            24, 3, 6, 3, 8, 21, min_game_length=75, max_game_length=105, buffer=15, all_teams_bracket=True
        )
        cur = next(r for r in rows if r["teams"] == 24)
        self.assertEqual(cur["games_required"], 59)
        nxt = next(r for r in rows if r["teams"] == 26)
        # 26 teams * 3 / 2 = 39 pool + 25 bracket = 64 games
        self.assertEqual(nxt["games_required"], 64)

    def test_compute_storm_capacity_impact(self) -> None:
        impact = compute_storm_capacity_impact(
            teams=24,
            guarantee=3,
            total_fields=6,
            open_fields=4,
            dates=["2026-07-17", "2026-07-18", "2026-07-19"],
            start_hour=8,
            end_hour=21,
            min_game_length=75,
            max_game_length=105,
            buffer=15,
            now_iso="2026-07-17T13:00:00",
            completed_games=12,
            delay_minutes=30,
            all_teams_bracket=True,
        )
        self.assertEqual(impact["before"]["original_slots"], 108)
        self.assertEqual(impact["before"]["games_required"], 59)
        self.assertEqual(impact["after"]["completed_games"], 12)
        self.assertEqual(impact["after"]["remaining_games"], 47)
        self.assertLess(impact["after"]["remaining_slots"], 108)
        self.assertGreater(impact["delta"]["flooded_field_slots_lost"], 0)
        self.assertGreater(impact["delta"]["elapsed_slots"], 0)
        self.assertGreater(impact["delta"]["slots_lost"], 0)

    def test_suggest_game_duration_shortens_under_load(self) -> None:
        report = suggest_game_duration(
            teams=22,
            guarantee=4,
            fields=4,
            days=2,
            start_hour=8,
            end_hour=20,
            min_game_length=75,
            max_game_length=105,
            buffer=10,
        )
        self.assertEqual(report["games_required"], 44)
        self.assertEqual(report["game_length"], 90)
        self.assertGreater(report["max_game_length_utilization"], 85.0)
        self.assertLess(report["utilization"], 85.0)
        self.assertTrue(report["recommendations"])
        # Verify per-field daily slot rounding
        daily_min = (20 - 8) * 60
        expected_per_field = daily_min // (report["game_length"] + 10)
        self.assertEqual(report["slots_per_field_per_day"], expected_per_field)
        self.assertEqual(report["available_slots"], expected_per_field * 4 * 2)

    def test_stress_test_returns_sweep_rows(self) -> None:
        rows = stress_test(18, 4, 4, 2, 8, 20)
        self.assertTrue(rows)
        counts = [r["teams"] for r in rows]
        self.assertIn(18, counts)
        for row in rows:
            for key in ("teams", "games_required", "game_length", "available_slots", "utilization", "risk", "status"):
                self.assertIn(key, row)


if __name__ == "__main__":
    unittest.main()
