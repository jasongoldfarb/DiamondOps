from __future__ import annotations

import copy

from diamondops.loader import load_tournament
from diamondops.report import build_impact_report, print_impact_report
from diamondops.scheduler import optimize_stage1

DATA_DIR = "data/scenarios/best_case"

if __name__ == "__main__":
    baseline = load_tournament(DATA_DIR)
    result = optimize_stage1(baseline, time_limit_s=5.0, assign_umpire_triads=True)
    optimized = copy.deepcopy(baseline)
    optimized.schedule = result.schedule

    print(f"Stage 1 Status: {result.status} ({result.solve_seconds:.3f}s)")
    report = build_impact_report(baseline, optimized, solve_seconds=result.solve_seconds)
    print_impact_report(report)

    ua = result.diagnostics.get("umpire_assignment")
    if ua:
        print(
            f"\nUmpire Triads: {ua['assigned_slots']}/{ua['required_slots']} assigned | "
            f"Home Complex: {ua['home_complex_rate']}% | Max Daily Load: {ua['max_daily_load']}"
        )
