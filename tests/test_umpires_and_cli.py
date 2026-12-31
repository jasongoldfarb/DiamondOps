from __future__ import annotations

import contextlib
import copy
import io
import json
import unittest

from diamondops import cli
from diamondops.loader import load_tournament
from diamondops.models import Field, Game, Hotel, Team, TournamentConfig, TournamentData, Umpire
from diamondops.scheduler import optimize_stage1
from diamondops.umpires import assign_umpires, recommended_umpire_time_limit
from diamondops.validator import validate_tournament


class TestUmpiresAndCLI(unittest.TestCase):
    def test_assign_umpires_best_case_zero_conflicts(self) -> None:
        data = load_tournament("data/scenarios/best_case")
        res = assign_umpires(data, time_limit_s=2.0)
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(res.unassigned_slots, 0)
        self.assertLess(res.solve_seconds, 2.0)
        self.assertGreater(res.home_complex_rate, 50.0)

        check = copy.deepcopy(data)
        check.schedule = res.schedule
        issues = validate_tournament(check, transit_buffer_minutes=30)
        ump_issues = [i for i in issues if i.code in ("UMPIRE_DOUBLE_BOOKED", "UMPIRE_TRANSIT_BUFFER")]
        self.assertEqual(ump_issues, [], f"Unexpected umpire issues: {ump_issues}")

        ump_by_id = {u.id: u for u in data.umpires}
        for g in res.schedule:
            self.assertEqual(len(g.umpire_ids), 2, f"Game {g.id} ({g.round}) umpire count")
            for uid in g.umpire_ids:
                self.assertIn(g.division, ump_by_id[uid].certified_divisions)

    def test_validator_flags_tight_field_turnaround_warning(self) -> None:
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"], buffer_minutes=30),
            hotels=[Hotel(id=1, name="H", address="", lat=41.2, lng=-96.1)],
            fields=[Field(id=1, name="F1", complex="A", address="", lat=41.2, lng=-96.1)],
            teams=[Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 5)],
            schedule=[
                Game(
                    id=1,
                    round="pool_play",
                    field_id=1,
                    start_time="2026-07-17T08:00:00",
                    duration_minutes=105,
                    team1_id=1,
                    team2_id=2,
                ),
                Game(
                    id=2,
                    round="pool_play",
                    field_id=1,
                    start_time="2026-07-17T10:00:00",
                    duration_minutes=105,
                    team1_id=3,
                    team2_id=4,
                ),
            ],
        )
        issues = validate_tournament(data)
        self.assertTrue(any(i.code == "FIELD_TURNAROUND_BUFFER" and i.severity == "warning" for i in issues))

    def test_assign_umpires_understaffed_warns_gracefully(self) -> None:
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"]),
            hotels=[Hotel(id=1, name="H", address="", lat=41.2, lng=-96.1)],
            fields=[
                Field(id=1, name="F1", complex="A", address="", lat=41.2, lng=-96.1),
                Field(id=2, name="F2", complex="A", address="", lat=41.2, lng=-96.1),
                Field(id=3, name="F3", complex="A", address="", lat=41.2, lng=-96.1),
            ],
            teams=[Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 7)],
            umpires=[
                Umpire(id=1, name="U1", home_complex="A", certified_divisions=["15U"]),
                Umpire(id=2, name="U2", home_complex="A", certified_divisions=["12U"]),  # wrong division
            ],
            schedule=[
                Game(id=1, round="pool_play", field_id=1, start_time="2026-07-17T10:00:00", team1_id=1, team2_id=2),
                Game(id=2, round="pool_play", field_id=2, start_time="2026-07-17T10:00:00", team1_id=3, team2_id=4),
                Game(id=3, round="pool_play", field_id=3, start_time="2026-07-17T10:00:00", team1_id=5, team2_id=6),
            ],
        )
        res = assign_umpires(data, time_limit_s=2.0)
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(res.required_slots, 6)
        self.assertEqual(res.assigned_slots, 1)
        self.assertEqual(res.unassigned_slots, 5)
        self.assertEqual(len(res.warnings), 3)
        self.assertTrue(all("Under-staffed" in w for w in res.warnings))

    def test_validator_flags_umpire_overlap_and_transit_buffers(self) -> None:
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"]),
            hotels=[Hotel(id=1, name="H", address="", lat=41.2, lng=-96.1)],
            fields=[
                Field(id=1, name="West F1", complex="West", address="", lat=41.2, lng=-96.15),
                Field(id=2, name="East F2", complex="East", address="", lat=41.26, lng=-95.92),
            ],
            teams=[
                Team(id=1, name="T1", seed=1, hotel_id=1, head_coach="Coach X"),
                Team(id=2, name="T2", seed=2, hotel_id=1, head_coach="Coach Y"),
                Team(id=3, name="T3", seed=3, hotel_id=1, head_coach="Coach X"),
                Team(id=4, name="T4", seed=4, hotel_id=1, head_coach="Coach Z"),
            ],
            umpires=[
                Umpire(id=1, name="U1", home_complex="West"),
                Umpire(id=2, name="U2", home_complex="West"),
            ],
            schedule=[
                Game(
                    id=1,
                    round="pool_play",
                    field_id=1,
                    start_time="2026-07-17T08:00:00",
                    duration_minutes=105,
                    team1_id=1,
                    team2_id=2,
                    umpire_ids=[1, 2],
                ),
                # Umpire 2 overlaps Game 1; Umpire 1 & Coach X have only 15m cross-complex transit (< 30m)
                Game(
                    id=2,
                    round="pool_play",
                    field_id=2,
                    start_time="2026-07-17T10:00:00",
                    duration_minutes=90,
                    team1_id=3,
                    team2_id=4,
                    umpire_ids=[1],
                ),
                Game(
                    id=3,
                    round="pool_play",
                    field_id=2,
                    start_time="2026-07-17T08:30:00",
                    duration_minutes=90,
                    team1_id=None,
                    team2_id=None,
                    umpire_ids=[2],
                ),
            ],
        )
        codes = {i.code for i in validate_tournament(data, transit_buffer_minutes=30)}
        self.assertIn("UMPIRE_DOUBLE_BOOKED", codes)
        self.assertIn("UMPIRE_TRANSIT_BUFFER", codes)
        self.assertIn("COACH_TRANSIT_BUFFER", codes)

    def test_optimize_stage1_with_umpire_triads(self) -> None:
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"]),
            hotels=[Hotel(id=1, name="H", address="", lat=41.2045, lng=-96.1568)],
            fields=[
                Field(id=1, name="F1", complex="A", address="", lat=41.2045, lng=-96.1568, surface="turf"),
                Field(id=2, name="F2", complex="A", address="", lat=41.2048, lng=-96.1558, surface="grass"),
            ],
            teams=[Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 5)],
            umpires=[
                Umpire(id=1, name="U1", home_complex="A"),
                Umpire(id=2, name="U2", home_complex="A"),
                Umpire(id=3, name="U3", home_complex="A"),
                Umpire(id=4, name="U4", home_complex="A"),
            ],
            schedule=[
                Game(id=1, round="pool_play", team1_id=1, team2_id=2, duration_minutes=90),
                Game(id=2, round="pool_play", team1_id=3, team2_id=4, duration_minutes=90),
            ],
        )
        res = optimize_stage1(data, time_limit_s=3.0, assign_umpire_triads=True)
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        self.assertIn("umpire_assignment", res.diagnostics)
        self.assertEqual(res.diagnostics["umpire_assignment"]["unassigned_slots"], 0)
        self.assertTrue(all(len(g.umpire_ids) == 2 for g in res.schedule))

    def test_recommended_umpire_time_limit_and_multidiv_assignment(self) -> None:
        from diamondops.cpsat_stress import build_multidivision_44

        self.assertEqual(recommended_umpire_time_limit(20), 2.0)
        self.assertEqual(recommended_umpire_time_limit(45), 2.0)
        self.assertEqual(recommended_umpire_time_limit(87), 10.44)
        self.assertEqual(recommended_umpire_time_limit(200), 15.0)

        md = build_multidivision_44(overload_coach=False)
        res = optimize_stage1(md, time_limit_s=15.0, assign_umpire_triads=True)
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        ua = res.diagnostics.get("umpire_assignment", {})
        self.assertIn(ua.get("status"), ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(ua.get("required_slots"), 174)
        self.assertGreaterEqual(ua.get("assigned_slots", 0), 160)

    def test_cli_all_subcommands_console_and_json(self) -> None:
        def run_cli(argv: list) -> tuple:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(argv)
            return code, buf.getvalue()

        # validate
        code, out = run_cli(["validate", "--data", "data/scenarios/best_case"])
        self.assertEqual(code, 0)
        self.assertIn("0 error(s)", out)
        code, out = run_cli(["validate", "--data", "data/scenarios/best_case", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["error_count"], 0)

        # plan
        code, out = run_cli(["plan", "--data", "data/scenarios/best_case"])
        self.assertEqual(code, 0)
        self.assertIn("Capacity Plan:", out)
        code, out = run_cli(["plan", "--data", "data/scenarios/best_case", "--json"])
        self.assertEqual(code, 0)
        self.assertIn("health_report", json.loads(out))

        # seed
        code, out = run_cli(["seed", "--data", "data/scenarios/confusing_play"])
        self.assertEqual(code, 0)
        self.assertIn("Bracket (8 teams", out)
        code, out = run_cli(
            ["seed", "--data", "data/scenarios/confusing_play", "--forfeit-policy", "void_withdrawn", "--json"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["policy"]["forfeit_policy"], "void_withdrawn")

        # optimize stage 2
        code, out = run_cli(["optimize", "--data", "data/scenarios/confusing_play", "--stage", "2", "--assign-umpires"])
        self.assertEqual(code, 0)
        self.assertIn("Umpire triads:", out)
        code, out = run_cli(["optimize", "--data", "data/scenarios/confusing_play", "--stage", "2", "--json"])
        self.assertEqual(code, 0)
        self.assertIn(json.loads(out)["status"], ("OPTIMAL", "FEASIBLE"))

        # resolve (single preset + all)
        code, out = run_cli(["resolve", "--data", "data/scenarios/bad_storms", "--preset", "minimal_churn"])
        self.assertEqual(code, 0)
        self.assertIn("Preset 'minimal_churn'", out)
        code, out = run_cli(["resolve", "--data", "data/scenarios/bad_storms", "--preset", "minimal_churn", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["metrics"]["validator_error_count"], 0)
        code, out = run_cli(["resolve", "--data", "data/scenarios/team_dropouts", "--preset", "all", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(
            set(json.loads(out)["presets"].keys()), {"minimal_churn", "compress_and_extend", "protect_top_seeds"}
        )

        # benchmark --all
        code, out = run_cli(["benchmark", "--all"])
        self.assertEqual(code, 0)
        self.assertIn("Benchmark result: PASS", out)
        code, out = run_cli(["benchmark", "--all", "--json"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["passed"])


if __name__ == "__main__":
    unittest.main()
