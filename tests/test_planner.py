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

    def test_per_field_curfews_odd_pool_note_and_additive_storm_delta(self) -> None:
        from diamondops.models import Field

        fields = [
            Field(id=1, name="F1", address="", has_lights=True, curfew_hour=22),
            Field(id=2, name="F2", address="", has_lights=False, curfew_hour=20),
        ]
        rep = suggest_game_duration(
            teams=5,
            guarantee=3,
            fields=2,
            days=1,
            start_hour=8,
            end_hour=21,
            min_game_length=75,
            max_game_length=105,
            buffer=30,
            field_configs=fields,
            unlit_curfew_hour=19.0,
        )
        self.assertEqual(rep["odd_pool_matchup_note"], "1 team plays an extra pool game to balance matchups")
        self.assertIn(rep["odd_pool_matchup_note"], rep["recommendations"])
        # At 105m: F1=780//135=5, F2 (unlit 19:00)=660//135=4 -> 9 slots (8/9=88.9% >= 85%)
        # Auto-steps to 100m (130m slot): F1=780//130=6, F2=660//130=5 -> 11 slots (8/11=72.7%)
        self.assertEqual(rep["max_game_length_utilization"], 88.9)
        self.assertEqual(rep["game_length"], 100)
        self.assertEqual(rep["available_slots"], 11)

        all_f = [
            Field(id=1, name="F1", address="", has_lights=True, curfew_hour=22),
            Field(id=2, name="F2", address="", has_lights=True, curfew_hour=21),
            Field(id=3, name="F3", address="", has_lights=False, curfew_hour=20),
        ]
        impact = compute_storm_capacity_impact(
            teams=10,
            guarantee=3,
            total_fields=3,
            open_fields=2,
            dates=["2026-07-17", "2026-07-18"],
            start_hour=8,
            end_hour=21,
            min_game_length=75,
            max_game_length=105,
            buffer=30,
            now_iso="2026-07-17T13:00:00",
            completed_games=4,
            delay_minutes=30,
            all_fields=all_f,
            open_field_objs=all_f[:2],
            unlit_curfew_hour=20.5,
        )
        d = impact["delta"]
        self.assertEqual(
            impact["before"]["original_slots"]
            - d["flooded_field_slots_lost"]
            - d["elapsed_slots"]
            - d["delay_slots_lost"]
            + d["compression_slots_gained"],
            impact["after"]["remaining_slots"],
        )


if __name__ == "__main__":
    unittest.main()
