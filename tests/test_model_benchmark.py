from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from diamondops.loader import load_tournament
from diamondops.model_benchmark import (
    build_holdout_des_moines_storm_24,
    build_holdout_kc_uneven_32,
    build_scalable_tournament,
    evaluate_candidate,
    main,
    render_markdown_report,
    run_all_benchmarks,
    score_disruption_objective,
    score_schedule_objective,
    solve_greedy,
    solve_simulated_annealing,
)
from diamondops.offline import resolve_disruption
from diamondops.scheduler import OptimizationWeights, optimize_stage1
from diamondops.validator import validate_tournament


class TestModelBenchmark(unittest.TestCase):
    def test_stage1_objective_matches_cpsat_exactly(self) -> None:
        data = load_tournament("data/scenarios/best_case")
        w = OptimizationWeights()
        res = optimize_stage1(data, weights=w, time_limit_s=3.0)
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        self.assertIn("best_objective_bound", res.diagnostics)
        self.assertIn("optimality_gap_pct", res.diagnostics)
        self.assertGreaterEqual(res.diagnostics["optimality_gap_pct"], 0.0)

        indep_obj = score_schedule_objective(data, res.schedule, weights=w)
        self.assertAlmostEqual(indep_obj, res.objective_value or 0.0, delta=1.0)

        # Dropping a Stage 1 game must carry the 50,000+ unscheduled penalty (no free discount for PARTIAL schedules)
        import copy as _copy

        dropped = _copy.deepcopy(res.schedule)
        dropped[0].status = "postponed - tbd"
        dropped[0].start_time = None
        dropped[0].field_id = None
        dropped_obj = score_schedule_objective(data, dropped, weights=w)
        self.assertGreaterEqual(dropped_obj, indep_obj + 40000)

    def test_greedy_and_sa_stage1_and_disruption(self) -> None:
        best_case = load_tournament("data/scenarios/best_case")
        g1 = solve_greedy(best_case, mode="stage1")
        s1 = solve_simulated_annealing(best_case, mode="stage1", time_limit_s=0.4)
        ev_g1 = evaluate_candidate(
            "Greedy", best_case, g1["schedule"], g1["status"], g1["solve_seconds"], mode="stage1"
        )
        ev_s1 = evaluate_candidate("SA", best_case, s1["schedule"], s1["status"], s1["solve_seconds"], mode="stage1")
        self.assertEqual(ev_g1["errors"], 0)
        self.assertEqual(ev_s1["errors"], 0)
        self.assertLessEqual(ev_s1["objective"], ev_g1["objective"])

        bad_storms = load_tournament("data/scenarios/bad_storms")
        g_storm = solve_greedy(bad_storms, mode="disruption", now="2026-07-17T13:00:00", preset="minimal_churn")
        s_storm = solve_simulated_annealing(
            bad_storms, mode="disruption", now="2026-07-17T13:00:00", preset="minimal_churn", time_limit_s=0.4
        )
        ev_gs = evaluate_candidate(
            "Greedy",
            bad_storms,
            g_storm["schedule"],
            g_storm["status"],
            g_storm["solve_seconds"],
            mode="disruption",
            now="2026-07-17T13:00:00",
            preset="minimal_churn",
            movable_ids=g_storm["movable_ids"],
            impacted_ids=g_storm["impacted_ids"],
        )
        ev_ss = evaluate_candidate(
            "SA",
            bad_storms,
            s_storm["schedule"],
            s_storm["status"],
            s_storm["solve_seconds"],
            mode="disruption",
            now="2026-07-17T13:00:00",
            preset="minimal_churn",
            movable_ids=s_storm["movable_ids"],
            impacted_ids=s_storm["impacted_ids"],
        )
        self.assertEqual(ev_gs["errors"], 0)
        self.assertEqual(ev_ss["errors"], 0)
        self.assertLessEqual(ev_ss["objective"], ev_gs["objective"])

        # Sanity-check protect_top_seeds disruption scorer executes cleanly
        cp_res = resolve_disruption(bad_storms, now="2026-07-17T13:00:00", preset="protect_top_seeds", time_limit_s=2.0)
        obj_p = score_disruption_objective(
            bad_storms, cp_res.updated_schedule, "2026-07-17T13:00:00", preset="protect_top_seeds"
        )
        self.assertGreater(obj_p, 0)

    def test_holdout_and_scaling_builders(self) -> None:
        kc = build_holdout_kc_uneven_32()
        self.assertEqual(len(kc.teams), 32)
        self.assertEqual(len(kc.fields), 8)
        self.assertEqual(len(kc.schedule), 55)
        self.assertEqual([i for i in validate_tournament(kc) if i.severity == "error"], [])

        dm = build_holdout_des_moines_storm_24()
        self.assertEqual(len(dm.teams), 24)
        self.assertEqual(sum(1 for f in dm.fields if not f.is_available), 2)
        self.assertEqual(sum(1 for t in dm.teams if not t.is_active), 2)
        self.assertTrue(any(i.code == "CLOSED_FIELD_SCHEDULED" for i in validate_tournament(dm)))

        for n, expected_f, expected_g in ((24, 6, 43), (36, 9, 61), (48, 12, 79), (64, 16, 103)):
            ds = build_scalable_tournament(n)
            self.assertEqual(len(ds.teams), n)
            self.assertEqual(len(ds.fields), expected_f)
            self.assertEqual(len(ds.schedule), expected_g)
            self.assertEqual([i for i in validate_tournament(ds) if i.severity == "error"], [])

        with self.assertRaises(ValueError):
            build_scalable_tournament(10)

    def test_quick_benchmark_runner_markdown_and_cli(self) -> None:
        payload = run_all_benchmarks(quick=True)
        encoded = json.dumps(payload, allow_nan=False)
        self.assertIn("pillar_1_head_to_head", encoded)
        md = render_markdown_report(payload)
        self.assertIn("Pillar 1 — Head-to-Head", md)
        self.assertIn("Pillar 2 — Unseen Out-of-Sample Holdout Scenarios", md)
        self.assertIn("Pillar 3 — Tournament Scaling Stress Test", md)
        self.assertIn("Pillar 4 — Deep-Solve Optimality Gap & Stride Curve", md)

        with tempfile.TemporaryDirectory() as tmp:
            md_out = Path(tmp) / "report.md"
            json_out = Path(tmp) / "report.json"
            rc = main(["--quick", "--output-md", str(md_out), "--output-json", str(json_out)])
            self.assertEqual(rc, 0)
            self.assertTrue(md_out.exists() and md_out.stat().st_size > 200)
            self.assertTrue(json_out.exists() and json.loads(json_out.read_text())["quick"] is True)


if __name__ == "__main__":
    unittest.main()
