from __future__ import annotations

import argparse
import copy
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from diamondops.loader import load_tournament
from diamondops.models import SeedingPolicy, TournamentData
from diamondops.offline import (
    VALID_PRESETS,
    compare_presets,
    print_preset_comparison,
    resolve_disruption,
)
from diamondops.planner import stress_test, suggest_game_duration
from diamondops.report import build_impact_report, print_impact_report
from diamondops.scheduler import optimize_stage1, optimize_stage2_bracket
from diamondops.seeding import compute_standings, seed_bracket
from diamondops.validator import validate_tournament


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, allow_nan=False))


def _default_now(data: TournamentData) -> str:
    flooding = data.extra_reports.get("flooding_report")
    if isinstance(flooding, dict) and flooding.get("reported_at"):
        return str(flooding["reported_at"])
    dropout = data.extra_reports.get("dropout_report")
    if isinstance(dropout, dict) and dropout.get("generated_at"):
        return str(dropout["generated_at"])
    starts = sorted(g.start_time for g in data.schedule if g.start_time)
    if starts:
        return starts[0]
    first_date = data.config.dates[0] if data.config.dates else "2026-07-17"
    return f"{first_date}T08:00:00"


def _cmd_validate(args: argparse.Namespace) -> int:
    data = load_tournament(args.data)
    issues = validate_tournament(data, transit_buffer_minutes=args.transit_buffer)
    errors = [i for i in issues if i.severity == "error"]
    warnings = [i for i in issues if i.severity == "warning"]

    if args.json:
        _emit_json(
            {
                "data_dir": args.data,
                "error_count": len(errors),
                "warning_count": len(warnings),
                "issues": [asdict(i) for i in issues],
            }
        )
    else:
        print(f"Validation: {args.data} -> {len(errors)} error(s), {len(warnings)} warning(s)")
        for issue in issues:
            print(f"  [{issue.severity.upper()}] {issue.code}: {issue.message}")

    if errors or (args.strict and warnings):
        return 1
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    data = load_tournament(args.data)
    guarantee = args.guarantee if args.guarantee is not None else data.config.pool_games_guarantee
    bracket_size = args.bracket_size if args.bracket_size is not None else data.config.bracket_size
    days = max(1, len(data.config.dates))
    open_field_objs = [f for f in data.fields if f.is_available]
    open_fields = len(open_field_objs)
    active_teams = sum(1 for t in data.teams if t.is_active)

    report = suggest_game_duration(
        teams=active_teams,
        guarantee=guarantee,
        fields=open_fields,
        days=days,
        start_hour=data.config.start_hour,
        end_hour=data.config.end_hour,
        min_game_length=data.config.min_game_length,
        max_game_length=data.config.max_game_length,
        buffer=data.config.buffer_minutes,
        bracket_size=bracket_size,
        field_configs=open_field_objs,
        unlit_curfew_hour=data.config.unlit_curfew_hour,
    )
    sweep = stress_test(
        teams=active_teams,
        guarantee=guarantee,
        fields=open_fields,
        days=days,
        start_hour=data.config.start_hour,
        end_hour=data.config.end_hour,
        min_game_length=data.config.min_game_length,
        max_game_length=data.config.max_game_length,
        buffer=data.config.buffer_minutes,
        bracket_size=bracket_size,
        field_configs=open_field_objs,
        unlit_curfew_hour=data.config.unlit_curfew_hour,
    )
    if args.json:
        _emit_json({"health_report": report, "stress_test": sweep})
    else:
        print(f"Capacity Plan: {data.config.name}")
        print(
            f"  Teams={report['teams']} | Games={report['games_required']} "
            f"(pool={report['pool_games']}, bracket={report['bracket_games']})"
        )
        print(
            f"  Recommended Length={report['game_length']}m + {report['buffer']}m buffer | "
            f"Slots={report['available_slots']} | Util={report['utilization']}% | Risk={report['risk']}"
        )
        for rec in report["recommendations"]:
            print(f"  - {rec}")
    return 0


def _cmd_seed(args: argparse.Namespace) -> int:
    data = load_tournament(args.data)
    policy = SeedingPolicy(
        ranking_metric=args.ranking_metric,
        forfeit_policy=args.forfeit_policy,
        revert_to_head_to_head=not args.no_revert_h2h,
    )
    standings = compute_standings(data.teams, data.schedule, policy=policy)
    bracket_size = args.bracket_size if args.bracket_size is not None else data.config.bracket_size
    bracket = seed_bracket(standings, data.schedule, bracket_size=bracket_size, policy=policy)

    if args.json:
        _emit_json(
            {
                "policy": asdict(policy),
                "pool_standings": {pool: [asdict(s) for s in rows] for pool, rows in standings.pool_standings.items()},
                "bracket": {
                    "bracket_size": bracket.bracket_size,
                    "byes": bracket.byes,
                    "seeded_teams": [asdict(s) for s in bracket.seeded_teams],
                    "round_one_matchups": [asdict(m) for m in bracket.round_one_matchups],
                    "warnings": bracket.warnings,
                },
            }
        )
    else:
        print(f"Standings & Seeding: {data.config.name} (forfeit_policy={policy.forfeit_policy})")
        for pool, rows in standings.pool_standings.items():
            print(f"  Pool {pool}:")
            for st in rows:
                print(
                    f"    #{st.pool_rank or '-'} {st.team_name} ({st.wins}-{st.losses}-{st.ties}, "
                    f"Win%={st.win_pct:.3f}, RA/IP={st.ra_per_inning:.3f})"
                )
        print(f"  Bracket ({bracket.bracket_size} teams, {bracket.byes} byes):")
        for m in bracket.round_one_matchups:
            opp = f"#{m.low_seed} {m.low_team_name}" if m.low_team_name else "BYE"
            print(f"    Slot {m.slot}: #{m.high_seed} {m.high_team_name} vs {opp}")
    return 0


def _cmd_optimize(args: argparse.Namespace) -> int:
    data = load_tournament(args.data)
    if args.stage == 2:
        standings = compute_standings(data.teams, data.schedule, policy=data.config.seeding_policy)
        bracket = seed_bracket(
            standings, data.schedule, bracket_size=data.config.bracket_size, policy=data.config.seeding_policy
        )
        res = optimize_stage2_bracket(
            data,
            bracket,
            time_limit_s=args.time_limit,
            assign_umpire_triads=args.assign_umpires,
        )
    else:
        res = optimize_stage1(
            data,
            time_limit_s=args.time_limit,
            assign_umpire_triads=args.assign_umpires,
        )

    opt_data = copy.deepcopy(data)
    opt_data.schedule = res.schedule
    impact = build_impact_report(data, opt_data, solve_seconds=res.solve_seconds)

    if args.json:
        _emit_json(
            {
                "stage": res.stage,
                "status": res.status,
                "solve_seconds": res.solve_seconds,
                "objective_value": res.objective_value,
                "impact_report": impact,
                "soft_warnings": res.soft_warnings,
                "diagnostics": res.diagnostics,
            }
        )
    else:
        print(f"Optimize ({res.stage}): {res.status} in {res.solve_seconds:.3f}s")
        print_impact_report(impact)
        if "umpire_assignment" in res.diagnostics:
            ua = res.diagnostics["umpire_assignment"]
            print(
                f"Umpire triads: {ua['assigned_slots']}/{ua['required_slots']} assigned "
                f"(home={ua['home_complex_rate']}%, max_daily={ua['max_daily_load']})"
            )

    return 0 if res.status in ("OPTIMAL", "FEASIBLE") else 1


def _cmd_resolve(args: argparse.Namespace) -> int:
    data = load_tournament(args.data)
    now_str = args.now or _default_now(data)

    if args.preset == "all":
        results = compare_presets(
            data,
            now=now_str,
            closed_field_ids=args.close_field,
            delay_minutes=args.delay,
            withdrawn_team_ids=args.withdraw_team,
            time_limit_s=args.time_limit,
        )
        if args.json:
            _emit_json(
                {
                    "now": now_str,
                    "presets": {
                        name: {
                            "status": r.status,
                            "solve_seconds": r.solve_seconds,
                            "metrics": r.metrics,
                            "summary": r.plain_english_summary,
                            "soft_warnings": r.soft_warnings,
                            "diffs": [asdict(d) for d in r.game_diffs],
                        }
                        for name, r in results.items()
                    },
                }
            )
        else:
            print_preset_comparison(results)
        return 0 if all(r.status in ("OPTIMAL", "FEASIBLE") for r in results.values()) else 1

    res = resolve_disruption(
        data,
        now=now_str,
        preset=args.preset,
        closed_field_ids=args.close_field,
        delay_minutes=args.delay,
        withdrawn_team_ids=args.withdraw_team,
        time_limit_s=args.time_limit,
    )
    if args.json:
        _emit_json(
            {
                "now": now_str,
                "preset": res.preset,
                "status": res.status,
                "solve_seconds": res.solve_seconds,
                "metrics": res.metrics,
                "summary": res.plain_english_summary,
                "soft_warnings": res.soft_warnings,
                "diffs": [asdict(d) for d in res.game_diffs],
            }
        )
    else:
        for line in res.plain_english_summary:
            print(line)
        print(f"Solve time: {res.solve_seconds:.3f}s | Validator errors: {res.metrics['validator_error_count']}")
    return 0 if res.status in ("OPTIMAL", "FEASIBLE") else 1


def _cmd_benchmark(args: argparse.Namespace) -> int:
    root = Path(args.root)
    rows: List[Dict[str, Any]] = []
    time_budget = float(args.time_limit)

    # 1. best_case: Stage 1 + umpire triads
    bc = load_tournament(str(root / "best_case"))
    r1 = optimize_stage1(bc, time_limit_s=time_budget, assign_umpire_triads=True)
    bc_opt = copy.deepcopy(bc)
    bc_opt.schedule = r1.schedule
    bc_errs = sum(1 for i in validate_tournament(bc_opt) if i.severity == "error")
    bc_imp = build_impact_report(bc, bc_opt, solve_seconds=r1.solve_seconds)
    rows.append(
        {
            "scenario": "best_case",
            "operation": "stage1+umpires",
            "status": r1.status,
            "solve_seconds": r1.solve_seconds,
            "errors": bc_errs,
            "note": f"travel {bc_imp['deltas']['top_seed_travel_savings_pct']:+.1f}%, gaps {bc_imp['optimized']['dead_gap_count']}",
        }
    )

    # 2. bad_storms: all 3 mitigation presets
    bs = load_tournament(str(root / "bad_storms"))
    bs_now = _default_now(bs)
    bs_results = compare_presets(bs, now=bs_now, time_limit_s=time_budget)
    for preset_name, r in bs_results.items():
        rows.append(
            {
                "scenario": "bad_storms",
                "operation": preset_name,
                "status": r.status,
                "solve_seconds": r.solve_seconds,
                "errors": r.metrics["validator_error_count"],
                "note": f"moved={r.metrics['moved_count']}, postp={r.metrics['postponed_count']}",
            }
        )

    # 3. team_dropouts: resolve + standings
    td = load_tournament(str(root / "team_dropouts"))
    td_res = resolve_disruption(td, now=_default_now(td), preset="minimal_churn", time_limit_s=time_budget)
    td_standings = compute_standings(td.teams, td_res.updated_schedule, policy=td.config.seeding_policy)
    rows.append(
        {
            "scenario": "team_dropouts",
            "operation": "resolve+seed",
            "status": td_res.status,
            "solve_seconds": td_res.solve_seconds,
            "errors": td_res.metrics["validator_error_count"],
            "note": f"pools={len(td_standings.pool_standings)}, forfeits={td_res.metrics['forfeited_count']}",
        }
    )

    # 4. confusing_play: standings + bracket seeding + Stage 2 + umpire triads
    cp = load_tournament(str(root / "confusing_play"))
    st = compute_standings(cp.teams, cp.schedule, policy=cp.config.seeding_policy)
    br = seed_bracket(st, cp.schedule, bracket_size=cp.config.bracket_size, policy=cp.config.seeding_policy)
    r2 = optimize_stage2_bracket(cp, br, time_limit_s=time_budget, assign_umpire_triads=True)
    cp_opt = copy.deepcopy(cp)
    cp_opt.schedule = r2.schedule
    cp_errs = sum(1 for i in validate_tournament(cp_opt) if i.severity == "error")
    rows.append(
        {
            "scenario": "confusing_play",
            "operation": "stage2+umpires",
            "status": r2.status,
            "solve_seconds": r2.solve_seconds,
            "errors": cp_errs,
            "note": f"top_seed={br.seeded_teams[0].team_name}",
        }
    )

    passed = all(
        row["status"] in ("OPTIMAL", "FEASIBLE") and row["errors"] == 0 and row["solve_seconds"] < time_budget
        for row in rows
    )

    if args.json:
        _emit_json({"passed": passed, "time_limit_s": time_budget, "benchmarks": rows})
    else:
        print("\nDIAMONDOPS SCENARIO BENCHMARK SUITE")
        print("=" * 84)
        print(f"{'Scenario':<16} {'Operation':<20} {'Status':<10} {'Time':>7} {'Err':>4}  {'Key Result'}")
        print("-" * 84)
        for row in rows:
            print(
                f"{row['scenario']:<16} {row['operation']:<20} {row['status']:<10} "
                f"{row['solve_seconds']:>6.3f}s {row['errors']:>4d}  {row['note']}"
            )
        print("-" * 84)
        print(f"Benchmark result: {'PASS' if passed else 'FAIL'} (target < {time_budget:.1f}s, 0 errors)")

    return 0 if passed else 1


def _cmd_proof_test(args: argparse.Namespace) -> int:
    from diamondops.director_proof import render_proof_markdown, run_director_proof_test

    keys = None if args.tournament == "all" else [args.tournament]
    payload = run_director_proof_test(
        tournament_keys=keys,
        time_limit_s=float(args.time_limit),
        root=args.root,
    )
    if args.output_md:
        md_path = Path(args.output_md)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_proof_markdown(payload), encoding="utf-8")
    if args.output_json:
        json_path = Path(args.output_json)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(payload, indent=2, allow_nan=False), encoding="utf-8")

    if args.json:
        _emit_json(payload)
    else:
        print("\nDIAMONDOPS LOCAL-DIRECTOR CO-PILOT PROOF TEST")
        print("=" * 84)
        for t in payload["tournaments"]:
            p1 = t["part1_audit_and_seeding"]
            p2 = t["part2_stage1_stage2"]
            p3 = t["part3_storm_recovery"]
            nb = p3["naive_batch_shift"]
            rec = p3["recommendation"] or {}
            rec_name = rec.get("preset", "minimal_churn")
            rec_m = p3["presets"].get(rec_name, {}).get("metrics", {})
            print(
                f"\n[{t['name']}] ({t['teams']}T, {t['complexes']} complexes / {t['fields']} fields, {t['games']} games)"
            )
            print(
                f"  Part 1 Audit:  {p1['error_count']} err, {p1['warning_count']} warn | {p1['dead_gaps']} dead gaps | {p1['complex_switches']} switches | pool collisions={p1['pool_collisions']}"
            )
            print(
                f"  Part 2 Opt:    S1={p2['stage1_status']} ({p2['stage1_seconds']:.2f}s, {p2['stage1_errors']} err) | S2={p2['stage2_status']} ({p2['stage2_seconds']:.2f}s, {p2['stage2_errors']} err)"
            )
            print(
                f"  Part 3 Storm:  Naive={nb['postponed_count']} postp / {nb['validator_error_count']} err  vs  Rec '{rec_name}'={rec_m.get('postponed_count', 0)} postp / {rec_m.get('validator_error_count', 0)} err"
            )
        if args.output_md:
            print(f"\nWrote Markdown report: {args.output_md}")
        if args.output_json:
            print(f"Wrote JSON results:    {args.output_json}")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    from diamondops.web.server import serve_dashboard

    serve_dashboard(host=args.host, port=args.port, open_browser=args.open)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="diamondops", description="DiamondOps Tournament Optimization CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate tournament data and schedules")
    p_val.add_argument("--data", required=True)
    p_val.add_argument("--transit-buffer", type=int, default=30)
    p_val.add_argument("--strict", action="store_true")
    p_val.add_argument("--json", action="store_true")
    p_val.set_defaults(func=_cmd_validate)

    p_plan = sub.add_parser("plan", help="Run tournament capacity planning and stress test")
    p_plan.add_argument("--data", required=True)
    p_plan.add_argument("--guarantee", type=int, default=None)
    p_plan.add_argument("--bracket-size", type=int, default=None)
    p_plan.add_argument("--json", action="store_true")
    p_plan.set_defaults(func=_cmd_plan)

    p_seed = sub.add_parser("seed", help="Compute pool standings and bracket seeding")
    p_seed.add_argument("--data", required=True)
    p_seed.add_argument(
        "--forfeit-policy", choices=("forfeit_wl_only", "void_withdrawn", "forfeit_full"), default="forfeit_wl_only"
    )
    p_seed.add_argument("--ranking-metric", choices=("win_pct", "points"), default="win_pct")
    p_seed.add_argument("--no-revert-h2h", action="store_true")
    p_seed.add_argument("--bracket-size", type=int, default=None)
    p_seed.add_argument("--json", action="store_true")
    p_seed.set_defaults(func=_cmd_seed)

    p_opt = sub.add_parser("optimize", help="Optimize schedule with OR-Tools CP-SAT")
    p_opt.add_argument("--data", required=True)
    p_opt.add_argument("--stage", type=int, choices=(1, 2), default=1)
    p_opt.add_argument("--assign-umpires", action="store_true")
    p_opt.add_argument("--time-limit", type=float, default=5.0)
    p_opt.add_argument("--json", action="store_true")
    p_opt.set_defaults(func=_cmd_optimize)

    p_res = sub.add_parser("resolve", help="Re-solve schedule after disruptions")
    p_res.add_argument("--data", required=True)
    p_res.add_argument("--now", default=None)
    p_res.add_argument("--preset", choices=VALID_PRESETS + ("all",), default="minimal_churn")
    p_res.add_argument("--close-field", type=int, action="append", default=None)
    p_res.add_argument("--delay", type=int, default=0)
    p_res.add_argument("--withdraw-team", type=int, action="append", default=None)
    p_res.add_argument("--time-limit", type=float, default=5.0)
    p_res.add_argument("--json", action="store_true")
    p_res.set_defaults(func=_cmd_resolve)

    p_bench = sub.add_parser("benchmark", help="Run end-to-end benchmark suite across 15U scenarios")
    p_bench.add_argument("--root", default="data/scenarios")
    p_bench.add_argument("--all", action="store_true")
    p_bench.add_argument("--time-limit", type=float, default=5.0)
    p_bench.add_argument("--json", action="store_true")
    p_bench.set_defaults(func=_cmd_benchmark)

    p_proof = sub.add_parser(
        "proof-test", help="Run 3-part Co-Pilot proof test on simulated local-director tournaments"
    )
    p_proof.add_argument("--tournament", choices=("all", "heartland_classic", "river_valley_bash"), default="all")
    p_proof.add_argument("--root", default="data/scenarios")
    p_proof.add_argument("--time-limit", type=float, default=5.0)
    p_proof.add_argument("--output-md", default=None)
    p_proof.add_argument("--output-json", default=None)
    p_proof.add_argument("--json", action="store_true")
    p_proof.set_defaults(func=_cmd_proof_test)

    p_serve = sub.add_parser("serve", help="Launch the FastAPI Director Dashboard web UI")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument("--open", action="store_true")
    p_serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
