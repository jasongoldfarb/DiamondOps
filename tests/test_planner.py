from __future__ import annotations

import unittest

from diamondops.planner import bracket_games, calculate_byes, stress_test, suggest_game_duration, total_games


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
