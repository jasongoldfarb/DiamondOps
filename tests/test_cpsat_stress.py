from __future__ import annotations

import copy
import json
import random
import tempfile
import unittest
from pathlib import Path

from diamondops.cpsat_stress import (
    build_multidivision_44,
    build_tier_tournament,
    main,
    render_stress_markdown,
    run_all_stress_tests,
)
from diamondops.loader import load_tournament
from diamondops.scheduler import _resolve_solve_profile, optimize_stage1
from diamondops.validator import validate_tournament


class TestCPSATStressAndHardening(unittest.TestCase):
    def test_solve_mode_profiles_and_validation(self) -> None:
        w_pub, t_pub = _resolve_solve_profile("publish", None, 5.0)
        self.assertEqual(w_pub.start_stride_minutes, 15)
        self.assertEqual(t_pub, 30.0)

        w_int, t_int = _resolve_solve_profile("interactive", None, 15.0)
        self.assertEqual(w_int.start_stride_minutes, 30)
        self.assertEqual(t_int, 5.0)

        with self.assertRaises(ValueError):
            _resolve_solve_profile("bogus", None, 5.0)

    def test_shuffled_input_order_determinism(self) -> None:
        bc = load_tournament("data/scenarios/best_case")
        base_res = optimize_stage1(bc, time_limit_s=10.0, max_deterministic_time=1.0)
        base_sig = tuple((g.id, g.field_id, g.start_time) for g in sorted(base_res.schedule, key=lambda x: x.id))

        for seed in (1, 2):
            perm = copy.deepcopy(bc)
            rng = random.Random(seed)
            rng.shuffle(perm.teams)
            rng.shuffle(perm.fields)
            rng.shuffle(perm.schedule)
            res = optimize_stage1(perm, time_limit_s=10.0, max_deterministic_time=1.0)
            sig = tuple((g.id, g.field_id, g.start_time) for g in sorted(res.schedule, key=lambda x: x.id))
            self.assertEqual(sig, base_sig)
            self.assertEqual(res.objective_value, base_res.objective_value)

    def test_tier_and_multidivision_builders(self) -> None:
        for nt, nf in ((8, 2), (16, 4), (24, 6)):
            ds = build_tier_tournament(nt, nf)
            self.assertEqual(len(ds.teams), nt)
            self.assertEqual(len(ds.fields), nf)
            self.assertGreater(len(ds.schedule), nt)

        unlit = build_tier_tournament(16, 4, all_unlighted=True)
        self.assertTrue(all(not f.has_lights for f in unlit.fields))

        sprawl = build_tier_tournament(24, 6, sprawling=True)
        self.assertEqual(len({f.complex for f in sprawl.fields}), 5)

        md = build_multidivision_44()
        self.assertEqual(len(md.teams), 44)
        self.assertEqual(len(md.fields), 12)
        self.assertEqual(sorted({t.division for t in md.teams}), ["12U", "14U", "15U"])

    def test_quick_stress_suite_markdown_and_cli(self) -> None:
        payload = run_all_stress_tests(quick=True)
        encoded = json.dumps(payload, allow_nan=False)
        self.assertIn("pillar_1_cascading", encoded)
        self.assertTrue(payload["pillar_4_adversarial"]["determinism"]["passed"])
        md = render_stress_markdown(payload)
        self.assertIn("Pillar 1 — Cascading 4-Wave Sequential Disruptions", md)
        self.assertIn("Pillar 5 — Weight Sensitivity & Pareto Frontier", md)

        with tempfile.TemporaryDirectory() as tmp:
            md_out = Path(tmp) / "stress.md"
            json_out = Path(tmp) / "stress.json"
            rc = main(["--quick", "--output-md", str(md_out), "--output-json", str(json_out)])
            self.assertEqual(rc, 0)
            self.assertTrue(md_out.exists() and md_out.stat().st_size > 200)
            self.assertTrue(json_out.exists() and json.loads(json_out.read_text())["quick"] is True)


if __name__ == "__main__":
    unittest.main()
