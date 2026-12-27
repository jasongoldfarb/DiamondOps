from __future__ import annotations

import copy
import json
import unittest
from datetime import datetime, timedelta

from diamondops.loader import load_tournament
from diamondops.models import SeedingPolicy
from diamondops.report import build_impact_report
from diamondops.scheduler import optimize_stage1, optimize_stage2_bracket
from diamondops.seeding import compute_standings, seed_bracket
from diamondops.validator import validate_tournament


class TestScheduler(unittest.TestCase):
    def test_stage1_best_case_valid_fast_and_improves_logistics(self) -> None:
        baseline = load_tournament("data/scenarios/best_case")
        result = optimize_stage1(baseline, time_limit_s=5.0)

        self.assertIn(result.status, ("OPTIMAL", "FEASIBLE"), f"Unexpected status: {result.status} ({result.diagnostics})")
        self.assertLess(result.solve_seconds, 5.0)

        optimized = copy.deepcopy(baseline)
        optimized.schedule = result.schedule

        issues = validate_tournament(optimized)
        errors = [i for i in issues if i.severity == "error"]
        self.assertEqual(errors, [], f"Expected 0 errors from Stage 1 schedule, got: {errors}")

        report = build_impact_report(baseline, optimized, solve_seconds=result.solve_seconds)
        # Must be strictly JSON-serializable without NaN/Infinity
        serialized = json.dumps(report, allow_nan=False)
        self.assertTrue(serialized)

        base_m = report["baseline"]
        opt_m = report["optimized"]
        self.assertGreaterEqual(opt_m["top_seed_prime_time_pct"], base_m["top_seed_prime_time_pct"])
        self.assertLessEqual(opt_m["top_seed_early_or_late_games"], base_m["top_seed_early_or_late_games"])
        self.assertLessEqual(opt_m["top_seed_avg_travel_min"], base_m["top_seed_avg_travel_min"])
        self.assertGreaterEqual(opt_m["top_seed_turf_pct"], base_m["top_seed_turf_pct"])

    def test_unlit_field_curfew_and_coach_no_overlap(self) -> None:
        baseline = load_tournament("data/scenarios/best_case")
        result = optimize_stage1(baseline, time_limit_s=5.0)
        self.assertIn(result.status, ("OPTIMAL", "FEASIBLE"))

        field_by_id = {f.id: f for f in baseline.fields}
        for g in result.schedule:
            if g.field_id == 6 and g.start_time:
                f6 = field_by_id[6]
                self.assertFalse(f6.has_lights)
                end_dt = datetime.fromisoformat(g.start_time) + timedelta(minutes=g.duration_minutes)
                self.assertLessEqual(end_dt.hour * 60 + end_dt.minute, f6.curfew_hour * 60)

        team_by_id = {t.id: t for t in baseline.teams}
        coach_windows = []
        for g in result.schedule:
            if not g.start_time:
                continue
            st = datetime.fromisoformat(g.start_time)
            en = st + timedelta(minutes=g.duration_minutes)
            for tid in (g.team1_id, g.team2_id):
                if tid in team_by_id and team_by_id[tid].head_coach == "Coach Miller":
                    coach_windows.append((g.id, tid, st, en))
        coach_windows.sort(key=lambda x: x[2])
        for i in range(len(coach_windows) - 1):
            _, _, _, end1 = coach_windows[i]
            _, _, start2, _ = coach_windows[i + 1]
            self.assertLessEqual(end1, start2, f"Coach Miller overlap: {coach_windows[i]} vs {coach_windows[i + 1]}")

    def test_stage2_bracket_on_confusing_play(self) -> None:
        data = load_tournament("data/scenarios/confusing_play")
        orig_pool = {g.id: (g.field_id, g.start_time) for g in data.schedule if g.round == "pool_play"}

        standings = compute_standings(data.teams, data.schedule, policy=SeedingPolicy())
        bracket = seed_bracket(standings, data.schedule, bracket_size=8)

        result = optimize_stage2_bracket(data, bracket, time_limit_s=5.0)
        self.assertIn(result.status, ("OPTIMAL", "FEASIBLE"), f"Unexpected status: {result.status} ({result.diagnostics})")
        self.assertLess(result.solve_seconds, 2.0)

        # Pool play untouched
        for g in result.schedule:
            if g.round == "pool_play":
                self.assertEqual((g.field_id, g.start_time), orig_pool[g.id])

        by_id = {g.id: g for g in result.schedule}
        qfs = [g for g in result.schedule if g.round == "quarterfinal"]
        self.assertEqual(len(qfs), 4)
        for qf in qfs:
            self.assertIsNotNone(qf.team1_id)
            self.assertIsNotNone(qf.team2_id)

        # Bracket feeder precedence
        for g in result.schedule:
            if g.round in ("semifinal", "championship"):
                g_start = datetime.fromisoformat(g.start_time)
                for fid in (g.feeder_game1_id, g.feeder_game2_id):
                    if fid is not None:
                        fg = by_id[fid]
                        fg_end = datetime.fromisoformat(fg.start_time) + timedelta(minutes=fg.duration_minutes)
                        self.assertGreaterEqual((g_start - fg_end).total_seconds() / 60.0, 30.0)

        # Top seed (#1) QF should be in prime time on a turf field
        seed1_id = bracket.seeded_teams[0].team_id
        seed1_qf = next(g for g in qfs if seed1_id in (g.team1_id, g.team2_id))
        seed1_start = datetime.fromisoformat(seed1_qf.start_time)
        self.assertGreaterEqual(seed1_start.hour, data.config.prime_start_hour)
        self.assertLess(seed1_start.hour, data.config.prime_end_hour)
        field_by_id = {f.id: f for f in data.fields}
        self.assertEqual(field_by_id[seed1_qf.field_id].surface, "turf")

        opt_data = copy.deepcopy(data)
        opt_data.schedule = result.schedule
        bracket_errors = [
            i for i in validate_tournament(opt_data) if i.severity == "error"
        ]
        self.assertEqual(bracket_errors, [], f"Expected 0 bracket errors, got: {bracket_errors}")

    def test_infeasible_returns_diagnostics_gracefully(self) -> None:
        data = load_tournament("data/scenarios/best_case")
        for f in data.fields:
            f.active = False
            f.status = "closed - maintenance"

        result = optimize_stage1(data, time_limit_s=2.0)
        self.assertEqual(result.status, "INFEASIBLE")
        self.assertTrue(result.diagnostics.get("reason"))


if __name__ == "__main__":
    unittest.main()
