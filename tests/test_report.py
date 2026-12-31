from __future__ import annotations

import contextlib
import io
import unittest

from diamondops.loader import load_tournament
from diamondops.models import Field, Game, Hotel, Team, TournamentConfig, TournamentData
from diamondops.report import (
    _percentile,
    build_impact_report,
    evaluate_schedule_metrics,
    print_assignments,
    print_impact_report,
)


class TestReport(unittest.TestCase):
    def test_percentile_edge_cases(self) -> None:
        self.assertEqual(_percentile([], 90.0), 0.0)
        self.assertEqual(_percentile([5.0], 90.0), 5.0)
        self.assertEqual(_percentile([10.0, 20.0], 50.0), 15.0)

    def test_print_assignments_outputs_rows(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            print_assignments([{"seed": 1, "team": "Omaha Patriots", "field": "Field 1"}])
        out = buf.getvalue()
        self.assertIn("TRAVEL REPORT", out)
        self.assertIn("Seed #1 -> Omaha Patriots -> Field 1", out)

    def test_print_impact_report_with_and_without_solve_seconds(self) -> None:
        base = load_tournament("data/scenarios/best_case")
        report_no_time = build_impact_report(base, base)
        buf1 = io.StringIO()
        with contextlib.redirect_stdout(buf1):
            print_impact_report(report_no_time)
        out1 = buf1.getvalue()
        self.assertIn("DIAMONDOPS SCHEDULE & TRAVEL IMPACT REPORT", out1)
        self.assertIn("Overall Avg Travel (min)", out1)
        self.assertNotIn("Solve time:", out1)

        report_with_time = build_impact_report(base, base, solve_seconds=1.234)
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            print_impact_report(report_with_time)
        self.assertIn("Solve time: 1.234s", buf2.getvalue())

    def test_metrics_auto_builds_matrix_and_handles_missing_coords(self) -> None:
        base = load_tournament("data/scenarios/best_case")
        base.travel_matrix = None
        metrics = evaluate_schedule_metrics(base)
        self.assertGreater(metrics["overall_avg_travel_min"], 0.0)

        no_coord_data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"]),
            hotels=[Hotel(id=1, name="H1", address="")],
            fields=[Field(id=1, name="F1", address="")],
            teams=[Team(id=1, name="T1", seed=1, hotel_id=1), Team(id=2, name="T2", seed=2, hotel_id=1)],
            schedule=[
                Game(id=1, round="pool_play", team1_id=1, team2_id=2, field_id=1, start_time="2026-07-17T10:00:00")
            ],
        )
        m_no_coords = evaluate_schedule_metrics(no_coord_data)
        self.assertEqual(m_no_coords["overall_avg_travel_min"], 0.0)
        self.assertEqual(m_no_coords["p90_travel_min"], 0.0)

    def test_trip_based_travel_avoids_doubleheader_double_count(self) -> None:
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"]),
            hotels=[Hotel(id=1, name="H1", address="", lat=41.2636, lng=-95.9301)],
            fields=[
                Field(id=1, name="Champ - F1", address="", complex="Champ", lat=41.2045, lng=-96.1568),
                Field(id=2, name="River - F2", address="", complex="River", lat=41.2682, lng=-95.9245),
            ],
            teams=[
                Team(id=1, name="T1", seed=1, hotel_id=1),
                Team(id=2, name="T2", seed=2, hotel_id=1),
            ],
            schedule=[
                Game(id=1, round="pool_play", team1_id=1, team2_id=2, field_id=1, start_time="2026-07-17T08:00:00"),
                Game(id=2, round="pool_play", team1_id=1, team2_id=2, field_id=1, start_time="2026-07-17T10:15:00"),
                # Same-day complex switch within 3h adds hop instead of full hotel commute
                Game(id=3, round="pool_play", team1_id=1, team2_id=2, field_id=2, start_time="2026-07-17T13:00:00"),
                # > 3h dead gap triggers return trip from hotel
                Game(id=4, round="pool_play", team1_id=1, team2_id=2, field_id=1, start_time="2026-07-17T18:30:00"),
            ],
        )
        m = evaluate_schedule_metrics(data)
        self.assertGreater(m["overall_avg_travel_min"], 0.0)
        self.assertEqual(m["dead_gap_count"], 2)
        self.assertEqual(m["same_complex_doubleheader_rate"], 33.3)


if __name__ == "__main__":
    unittest.main()
