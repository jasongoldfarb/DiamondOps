from __future__ import annotations

import copy
import math
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from diamondops.loader import load_tournament
from diamondops.models import Field, Game, SeedingPolicy, Team, TournamentData, Umpire
from diamondops.offline import VALID_PRESETS, compare_presets, resolve_disruption
from diamondops.planner import stress_test, suggest_game_duration
from diamondops.report import build_impact_report, evaluate_schedule_metrics
from diamondops.scheduler import optimize_stage1, optimize_stage2_bracket
from diamondops.seeding import audit_pools, compute_standings, seed_bracket
from diamondops.validator import validate_tournament

REPO_ROOT = Path(__file__).resolve().parents[2]

SCENARIO_REGISTRY: Dict[str, Dict[str, Any]] = {
    "best_case": {
        "id": "best_case",
        "label": "Best Case (15U)",
        "description": "Balanced 24-team 15U Omaha tournament with 6 fields, 8 umpires, and a clean 43-game schedule.",
        "path": REPO_ROOT / "data" / "scenarios" / "best_case",
        "is_legacy": False,
        "badge": "Clean Baseline",
    },
    "bad_storms": {
        "id": "bad_storms",
        "label": "Bad Storms (15U)",
        "description": "Friday lightning delay (+2h) with flooded grass Fields 4 & 6 and frozen in-progress games.",
        "path": REPO_ROOT / "data" / "scenarios" / "bad_storms",
        "is_legacy": False,
        "badge": "Weather Crisis",
    },
    "team_dropouts": {
        "id": "team_dropouts",
        "label": "Team Dropouts (15U)",
        "description": "Four Friday-evening withdrawals leaving an asymmetric Pool B, forfeits, and a cancelled game.",
        "path": REPO_ROOT / "data" / "scenarios" / "team_dropouts",
        "is_legacy": False,
        "badge": "Withdrawals",
    },
    "confusing_play": {
        "id": "confusing_play",
        "label": "Confusing Play (15U)",
        "description": "3-way circular H2H ties, rain-shortened innings, 17-1 blowout cap, forfeit forks, and tie games.",
        "path": REPO_ROOT / "data" / "scenarios" / "confusing_play",
        "is_legacy": False,
        "badge": "Tiebreaker Lab",
    },
    "legacy_messy_baseline": {
        "id": "legacy_messy_baseline",
        "label": "Legacy Messy Baseline",
        "description": "Read-only raw external dataset showing stacked pools, double-bookings, and mixed 12U/14U placeholders.",
        "path": REPO_ROOT / "baseball-tournment-data" / "baseline",
        "is_legacy": True,
        "badge": "Chaos Fixture",
    },
}

VALID_FORFEIT_POLICIES = ("forfeit_wl_only", "void_withdrawn", "forfeit_full")
VALID_RANKING_METRICS = ("win_pct", "points")


def resolve_scenario_path(scenario_id: str) -> Path:
    entry = SCENARIO_REGISTRY.get(scenario_id)
    if entry is None:
        valid = ", ".join(SCENARIO_REGISTRY.keys())
        raise KeyError(f"Unknown scenario_id '{scenario_id}'. Valid options: {valid}")
    path = Path(entry["path"])
    if not path.exists():
        raise FileNotFoundError(f"Scenario directory not found for '{scenario_id}': {path}")
    return path


def list_scenarios() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for sid, meta in SCENARIO_REGISTRY.items():
        path = Path(meta["path"])
        try:
            rel_path = str(path.relative_to(REPO_ROOT))
        except ValueError:
            rel_path = str(path)
        items.append(
            {
                "id": sid,
                "label": meta["label"],
                "description": meta["description"],
                "path": rel_path,
                "is_legacy": bool(meta["is_legacy"]),
                "badge": meta["badge"],
                "available": path.exists(),
            }
        )
    return items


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


def _serialize_field(field_obj: Field) -> Dict[str, Any]:
    return {
        "id": field_obj.id,
        "name": field_obj.name,
        "complex": field_obj.complex or field_obj.name,
        "surface": field_obj.surface,
        "has_lights": field_obj.has_lights,
        "curfew_hour": field_obj.curfew_hour,
        "status": field_obj.status,
        "active": field_obj.active,
        "is_available": field_obj.is_available,
        "allowed_divisions": list(field_obj.allowed_divisions),
    }


def _serialize_team(team: Team) -> Dict[str, Any]:
    return {
        "id": team.id,
        "name": team.name,
        "seed": team.seed,
        "pool": team.pool,
        "division": team.division,
        "hotel_id": team.hotel_id,
        "organization": team.organization,
        "head_coach": team.head_coach,
        "status": team.status,
        "is_active": team.is_active,
    }


def _serialize_umpire(ump: Umpire) -> Dict[str, Any]:
    return {
        "id": ump.id,
        "name": ump.name,
        "home_complex": ump.home_complex,
        "available": ump.available,
        "certified_divisions": list(ump.certified_divisions),
    }


def _serialize_schedule(data: TournamentData, schedule: Sequence[Game]) -> List[Dict[str, Any]]:
    field_by_id = {f.id: f for f in data.fields}
    team_by_id = {t.id: t for t in data.teams}
    umpire_by_id = {u.id: u for u in data.umpires}
    top_cutoff = max(1, math.ceil(len(data.teams) * 0.25)) if data.teams else 0

    rows: List[Dict[str, Any]] = []
    for g in schedule:
        f_obj = field_by_id.get(g.field_id) if g.field_id is not None else None
        t1 = team_by_id.get(g.team1_id) if g.team1_id is not None else None
        t2 = team_by_id.get(g.team2_id) if g.team2_id is not None else None
        t1_label = t1.name if t1 else (g.team1_placeholder or "TBD")
        t2_label = t2.name if t2 else (g.team2_placeholder or "TBD")
        is_top_seed = bool((t1 and t1.seed <= top_cutoff) or (t2 and t2.seed <= top_cutoff))
        day = g.start_time[:10] if g.start_time and len(g.start_time) >= 10 else None
        time_str = g.start_time[11:16] if g.start_time and len(g.start_time) >= 16 else None

        rows.append(
            {
                "id": g.id,
                "round": g.round,
                "division": g.division,
                "pool": g.pool,
                "field_id": g.field_id,
                "field_name": f_obj.name if f_obj else None,
                "complex": (f_obj.complex or f_obj.name) if f_obj else None,
                "surface": f_obj.surface if f_obj else None,
                "has_lights": f_obj.has_lights if f_obj else None,
                "start_time": g.start_time,
                "original_start_time": g.original_start_time,
                "day": day,
                "time": time_str,
                "duration_minutes": g.duration_minutes,
                "team1_id": g.team1_id,
                "team2_id": g.team2_id,
                "team1_name": t1_label,
                "team2_name": t2_label,
                "team1_seed": t1.seed if t1 else None,
                "team2_seed": t2.seed if t2 else None,
                "is_top_seed": is_top_seed,
                "status": g.status,
                "umpire_ids": list(g.umpire_ids),
                "umpire_names": [
                    umpire_by_id[uid].name if uid in umpire_by_id else f"Ump #{uid}"
                    for uid in g.umpire_ids
                ],
                "score": (
                    f"{g.result.team1_score}-{g.result.team2_score}"
                    if g.result and g.result.team1_score is not None and g.result.team2_score is not None
                    else None
                ),
                "is_forfeit": bool(g.result and g.result.is_forfeit),
                "rain_shortened": bool(g.result and g.result.rain_shortened),
            }
        )
    return rows


def get_overview(
    scenario_id: str,
    guarantee: Optional[int] = None,
    bracket_size: Optional[int] = None,
) -> Dict[str, Any]:
    path = resolve_scenario_path(scenario_id)
    meta = SCENARIO_REGISTRY[scenario_id]
    data = load_tournament(str(path))

    if guarantee is not None and guarantee < 1:
        raise ValueError("guarantee must be >= 1")
    if bracket_size is not None and bracket_size < 0:
        raise ValueError("bracket_size must be >= 0")

    eff_guarantee = guarantee if guarantee is not None else data.config.pool_games_guarantee
    eff_bracket = bracket_size if bracket_size is not None else data.config.bracket_size

    issues = validate_tournament(data)
    errors = [i for i in issues if i.severity == "error"]
    warnings = [i for i in issues if i.severity == "warning"]
    code_counts = dict(Counter(i.code for i in issues).most_common())

    audit = audit_pools(data.teams)
    metrics = evaluate_schedule_metrics(data)

    active_teams = sum(1 for t in data.teams if t.is_active)
    open_fields = sum(1 for f in data.fields if f.is_available)
    dates = data.config.dates or sorted({g.start_time[:10] for g in data.schedule if g.start_time})
    days = max(1, len(dates))

    health_report = suggest_game_duration(
        teams=active_teams,
        guarantee=eff_guarantee,
        fields=open_fields,
        days=days,
        start_hour=data.config.start_hour,
        end_hour=data.config.end_hour,
        min_game_length=data.config.min_game_length,
        max_game_length=data.config.max_game_length,
        buffer=data.config.buffer_minutes,
        bracket_size=eff_bracket,
    )
    sweep = stress_test(
        teams=active_teams,
        guarantee=eff_guarantee,
        fields=open_fields,
        days=days,
        start_hour=data.config.start_hour,
        end_hour=data.config.end_hour,
        min_game_length=data.config.min_game_length,
        max_game_length=data.config.max_game_length,
        buffer=data.config.buffer_minutes,
        bracket_size=eff_bracket,
    )

    try:
        rel_path = str(path.relative_to(REPO_ROOT))
    except ValueError:
        rel_path = str(path)

    return {
        "scenario": {
            "id": scenario_id,
            "label": meta["label"],
            "description": meta["description"],
            "path": rel_path,
            "is_legacy": bool(meta["is_legacy"]),
            "badge": meta["badge"],
        },
        "tournament": {
            "name": data.config.name,
            "location": data.config.location,
            "dates": dates,
            "divisions": list(data.config.divisions),
            "pool_games_guarantee": data.config.pool_games_guarantee,
            "bracket_size": data.config.bracket_size,
            "min_game_length": data.config.min_game_length,
            "max_game_length": data.config.max_game_length,
            "buffer_minutes": data.config.buffer_minutes,
            "start_hour": data.config.start_hour,
            "end_hour": data.config.end_hour,
            "prime_start_hour": data.config.prime_start_hour,
            "prime_end_hour": data.config.prime_end_hour,
            "freeze_horizon_minutes": data.config.freeze_horizon_minutes,
            "default_now": _default_now(data),
        },
        "kpis": {
            "active_teams": active_teams,
            "total_teams": len(data.teams),
            "withdrawn_teams": len(data.teams) - active_teams,
            "open_fields": open_fields,
            "total_fields": len(data.fields),
            "closed_fields": len(data.fields) - open_fields,
            "total_games": len(data.schedule),
            "umpires_count": len(data.umpires),
            "error_count": len(errors),
            "warning_count": len(warnings),
            "is_balanced": audit.is_balanced,
            "utilization": health_report["utilization"],
            "risk": health_report["risk"],
            "overall_avg_travel_min": metrics["overall_avg_travel_min"],
            "top_seed_avg_travel_min": metrics["top_seed_avg_travel_min"],
            "has_travel_matrix": data.travel_matrix is not None,
        },
        "validation": {
            "error_count": len(errors),
            "warning_count": len(warnings),
            "code_counts": code_counts,
            "issues": [asdict(i) for i in issues],
        },
        "pool_audit": {
            "pool_counts": audit.pool_counts,
            "pool_mean_seeds": audit.pool_mean_seeds,
            "seed_spread": audit.seed_spread,
            "org_collisions": {
                pool: [{"name": name, "team_ids": tids} for name, tids in entries]
                for pool, entries in audit.org_collisions.items()
            },
            "coach_collisions": {
                pool: [{"name": name, "team_ids": tids} for name, tids in entries]
                for pool, entries in audit.coach_collisions.items()
            },
            "is_balanced": audit.is_balanced,
            "warnings": audit.warnings,
        },
        "capacity": {
            "effective_guarantee": eff_guarantee,
            "effective_bracket_size": eff_bracket,
            "health_report": health_report,
            "stress_test": sweep,
        },
        "fields": [_serialize_field(f) for f in data.fields],
        "teams": [_serialize_team(t) for t in data.teams],
        "umpires": [_serialize_umpire(u) for u in data.umpires],
        "schedule": _serialize_schedule(data, data.schedule),
        "metrics": metrics,
        "extra_reports": data.extra_reports,
    }


def run_seeding(
    scenario_id: str,
    forfeit_policy: str = "forfeit_wl_only",
    ranking_metric: str = "win_pct",
    revert_to_head_to_head: bool = True,
    pool_winners_seed_first: bool = True,
    run_diff_cap: int = 8,
    bracket_size: Optional[int] = None,
) -> Dict[str, Any]:
    if forfeit_policy not in VALID_FORFEIT_POLICIES:
        raise ValueError(f"Invalid forfeit_policy '{forfeit_policy}'. Must be one of {VALID_FORFEIT_POLICIES}")
    if ranking_metric not in VALID_RANKING_METRICS:
        raise ValueError(f"Invalid ranking_metric '{ranking_metric}'. Must be one of {VALID_RANKING_METRICS}")
    if run_diff_cap < 1:
        raise ValueError("run_diff_cap must be >= 1")
    if bracket_size is not None and bracket_size < 2:
        raise ValueError("bracket_size must be >= 2")

    data = load_tournament(str(resolve_scenario_path(scenario_id)))
    policy = SeedingPolicy(
        ranking_metric=ranking_metric,
        forfeit_policy=forfeit_policy,
        revert_to_head_to_head=bool(revert_to_head_to_head),
        pool_winners_seed_first=bool(pool_winners_seed_first),
        run_diff_cap=int(run_diff_cap),
    )
    standings = compute_standings(data.teams, data.schedule, policy=policy)
    eff_bracket = bracket_size if bracket_size is not None else data.config.bracket_size
    bracket = seed_bracket(standings, data.schedule, bracket_size=eff_bracket, policy=policy)

    return {
        "scenario_id": scenario_id,
        "policy": asdict(policy),
        "pool_standings": {
            pool: [asdict(s) for s in rows]
            for pool, rows in standings.pool_standings.items()
        },
        "overall_standings": [asdict(s) for s in standings.overall_standings],
        "warnings": list(standings.warnings),
        "bracket": {
            "bracket_size": bracket.bracket_size,
            "byes": bracket.byes,
            "seeded_teams": [asdict(s) for s in bracket.seeded_teams],
            "round_one_matchups": [asdict(m) for m in bracket.round_one_matchups],
            "warnings": list(bracket.warnings),
        },
    }


def run_optimize(
    scenario_id: str,
    stage: int = 1,
    assign_umpires: bool = True,
    time_limit_s: float = 5.0,
) -> Dict[str, Any]:
    if stage not in (1, 2):
        raise ValueError("stage must be 1 or 2")
    if not (0.5 <= float(time_limit_s) <= 30.0):
        raise ValueError("time_limit_s must be between 0.5 and 30.0")

    data = load_tournament(str(resolve_scenario_path(scenario_id)))
    if stage == 2:
        standings = compute_standings(data.teams, data.schedule, policy=data.config.seeding_policy)
        bracket = seed_bracket(
            standings,
            data.schedule,
            bracket_size=data.config.bracket_size,
            policy=data.config.seeding_policy,
        )
        res = optimize_stage2_bracket(
            data,
            bracket,
            time_limit_s=float(time_limit_s),
            assign_umpire_triads=bool(assign_umpires),
        )
    else:
        res = optimize_stage1(
            data,
            time_limit_s=float(time_limit_s),
            assign_umpire_triads=bool(assign_umpires),
        )

    opt_data = copy.deepcopy(data)
    opt_data.schedule = res.schedule
    impact = build_impact_report(data, opt_data, solve_seconds=res.solve_seconds)

    return {
        "scenario_id": scenario_id,
        "stage": res.stage,
        "stage_number": stage,
        "status": res.status,
        "solve_seconds": round(float(res.solve_seconds), 4),
        "objective_value": res.objective_value,
        "impact_report": impact,
        "soft_warnings": list(res.soft_warnings),
        "diagnostics": res.diagnostics,
        "baseline_schedule": _serialize_schedule(data, data.schedule),
        "optimized_schedule": _serialize_schedule(opt_data, res.schedule),
    }


def run_resolve(
    scenario_id: str,
    now: Optional[str] = None,
    preset: str = "all",
    closed_field_ids: Optional[Sequence[int]] = None,
    delay_minutes: int = 0,
    withdrawn_team_ids: Optional[Sequence[int]] = None,
    time_limit_s: float = 5.0,
) -> Dict[str, Any]:
    if preset != "all" and preset not in VALID_PRESETS:
        raise ValueError(f"Invalid preset '{preset}'. Must be 'all' or one of {VALID_PRESETS}")
    if int(delay_minutes) < 0:
        raise ValueError("delay_minutes must be >= 0")
    if not (0.5 <= float(time_limit_s) <= 30.0):
        raise ValueError("time_limit_s must be between 0.5 and 30.0")

    data = load_tournament(str(resolve_scenario_path(scenario_id)))
    now_str = now.strip() if isinstance(now, str) and now.strip() else _default_now(data)

    if preset == "all":
        results = compare_presets(
            data,
            now=now_str,
            closed_field_ids=closed_field_ids,
            delay_minutes=int(delay_minutes),
            withdrawn_team_ids=withdrawn_team_ids,
            time_limit_s=float(time_limit_s),
        )
    else:
        single = resolve_disruption(
            data,
            now=now_str,
            preset=preset,
            closed_field_ids=closed_field_ids,
            delay_minutes=int(delay_minutes),
            withdrawn_team_ids=withdrawn_team_ids,
            time_limit_s=float(time_limit_s),
        )
        results = {preset: single}

    serialized_presets: Dict[str, Any] = {}
    for name, res in results.items():
        serialized_presets[name] = {
            "preset": name,
            "status": res.status,
            "solve_seconds": round(float(res.solve_seconds), 4),
            "metrics": res.metrics,
            "summary": list(res.plain_english_summary),
            "soft_warnings": list(res.soft_warnings),
            "moved_games": list(res.moved_games),
            "postponed_games": list(res.postponed_games),
            "forfeited_games": list(res.forfeited_games),
            "cancelled_games": list(res.cancelled_games),
            "diffs": [asdict(d) for d in res.game_diffs],
            "updated_schedule": _serialize_schedule(data, res.updated_schedule),
        }

    return {
        "scenario_id": scenario_id,
        "now": now_str,
        "preset": preset,
        "presets": serialized_presets,
    }
