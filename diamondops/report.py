from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from diamondops.models import Field, Team, TournamentData
from diamondops.travel import (
    ensure_travel_matrix,
    estimate_complex_drive_minutes,
    get_team_drive_minutes,
)
from diamondops.validator import validate_tournament


def print_assignments(assignments: List[Dict[str, Any]]) -> None:
    """Legacy demo helper preserved for backwards compatibility."""
    print("\nTRAVEL REPORT")
    print("=" * 40)
    for row in assignments:
        print(f"Seed #{row['seed']} -> {row['team']} -> {row['field']}")


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return round(ordered[lo], 2)
    frac = idx - lo
    return round(ordered[lo] * (1.0 - frac) + ordered[hi] * frac, 2)


def evaluate_schedule_metrics(
    data: TournamentData,
    top_seed_fraction: float = 0.25,
) -> Dict[str, Any]:
    """Compute quantitative Time, Travel, Surface, Stickiness, and Validation metrics."""
    field_by_id: Dict[int, Field] = {f.id: f for f in data.fields}
    team_by_id: Dict[int, Team] = {t.id: t for t in data.teams}
    matrix = ensure_travel_matrix(data)

    top_cutoff = max(1, math.ceil(len(data.teams) * top_seed_fraction))
    top_ids = {t.id for t in data.teams if t.seed <= top_cutoff}

    ps = data.config.prime_start_hour
    pe = data.config.prime_end_hour

    all_per_game_travel: List[float] = []
    all_travel: List[float] = []
    top_travel: List[float] = []
    all_slots = 0
    all_prime = 0
    top_slots = 0
    top_prime = 0
    top_early_or_late = 0
    top_turf = 0

    team_day_games: Dict[Tuple[int, str], List[Tuple[datetime, datetime, Optional[int]]]] = defaultdict(list)
    top_all_complexes: Dict[int, List[Tuple[datetime, str]]] = defaultdict(list)

    for g in data.schedule:
        if not g.start_time or g.field_id is None:
            continue
        if g.status.strip().lower() in ("cancelled", "forfeit", "bye", "postponed - tbd"):
            continue
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=g.duration_minutes)
        day_str = st.date().isoformat()
        f_obj = field_by_id.get(g.field_id)
        is_prime = ps <= st.hour < pe
        is_early_late = st.hour <= ps - 2 or st.hour >= pe + 1
        is_turf = f_obj is not None and f_obj.surface.strip().lower() == "turf"
        cmp_name = (f_obj.complex or f_obj.name) if f_obj else ""

        for tid in (g.team1_id, g.team2_id):
            if tid is None or tid not in team_by_id:
                continue
            t_obj = team_by_id[tid]
            all_slots += 1
            if is_prime:
                all_prime += 1

            mins = get_team_drive_minutes(t_obj, g.field_id, matrix, field_by_id=field_by_id)
            if mins is not None:
                all_per_game_travel.append(mins)

            team_day_games[(tid, day_str)].append((st, en, g.field_id))

            if tid in top_ids:
                top_slots += 1
                if is_prime:
                    top_prime += 1
                if is_early_late:
                    top_early_or_late += 1
                if is_turf:
                    top_turf += 1
                if cmp_name:
                    top_all_complexes[tid].append((st, cmp_name))

    dead_gaps = 0
    dh_pairs = 0
    dh_same_complex = 0
    for (tid, _day_str), items in team_day_games.items():
        t_obj = team_by_id[tid]
        ordered = sorted(items, key=lambda x: x[0])
        for i, (_st_curr, _en_curr, fid_curr) in enumerate(ordered):
            if fid_curr is None:
                continue
            if i == 0:
                trip_min = get_team_drive_minutes(t_obj, fid_curr, matrix, field_by_id=field_by_id)
                if trip_min is not None:
                    all_travel.append(trip_min)
                    if tid in top_ids:
                        top_travel.append(trip_min)
            else:
                _, end_prev, fid1 = ordered[i - 1]
                start_next, _, fid2 = ordered[i]
                gap_min = (start_next - end_prev).total_seconds() / 60.0
                if gap_min > 180.0:
                    dead_gaps += 1
                    trip_min = get_team_drive_minutes(t_obj, fid_curr, matrix, field_by_id=field_by_id)
                    if trip_min is not None:
                        all_travel.append(trip_min)
                        if tid in top_ids:
                            top_travel.append(trip_min)
                f1 = field_by_id.get(fid1 or -1)
                f2 = field_by_id.get(fid2 or -1)
                if f1 and f2:
                    dh_pairs += 1
                    if (f1.complex or f1.name) == (f2.complex or f2.name):
                        dh_same_complex += 1
                    elif gap_min <= 180.0:
                        hop = estimate_complex_drive_minutes(f1, f2)
                        if hop is None:
                            hop = get_team_drive_minutes(t_obj, fid_curr, matrix, field_by_id=field_by_id)
                        if hop is not None:
                            all_travel.append(hop)
                            if tid in top_ids:
                                top_travel.append(hop)

    top_complex_switches = 0
    for c_list in top_all_complexes.values():
        ordered_c = sorted(c_list, key=lambda x: x[0])
        for i in range(len(ordered_c) - 1):
            if ordered_c[i][1] != ordered_c[i + 1][1]:
                top_complex_switches += 1

    issues = validate_tournament(data)
    error_count = sum(1 for i in issues if i.severity == "error")
    warning_count = sum(1 for i in issues if i.severity == "warning")

    return {
        "overall_avg_travel_min": round(sum(all_travel) / len(all_travel), 2) if all_travel else 0.0,
        "per_game_avg_travel_min": round(sum(all_per_game_travel) / len(all_per_game_travel), 2)
        if all_per_game_travel
        else 0.0,
        "top_seed_avg_travel_min": round(sum(top_travel) / len(top_travel), 2) if top_travel else 0.0,
        "p90_travel_min": _percentile(all_travel, 90.0),
        "overall_prime_time_pct": round((all_prime / all_slots) * 100.0, 1) if all_slots else 0.0,
        "top_seed_prime_time_pct": round((top_prime / top_slots) * 100.0, 1) if top_slots else 0.0,
        "top_seed_early_or_late_games": top_early_or_late,
        "dead_gap_count": dead_gaps,
        "same_complex_doubleheader_rate": round((dh_same_complex / dh_pairs) * 100.0, 1) if dh_pairs else 100.0,
        "top_seed_turf_pct": round((top_turf / top_slots) * 100.0, 1) if top_slots else 0.0,
        "top_seed_complex_switches": top_complex_switches,
        "validator_error_count": error_count,
        "validator_warning_count": warning_count,
    }


def build_impact_report(
    baseline: TournamentData,
    optimized: TournamentData,
    top_seed_fraction: float = 0.25,
    solve_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Compare baseline vs. optimized schedule metrics into a JSON-serializable report."""
    base_m = evaluate_schedule_metrics(baseline, top_seed_fraction=top_seed_fraction)
    opt_m = evaluate_schedule_metrics(optimized, top_seed_fraction=top_seed_fraction)

    def pct_reduction(old: float, new: float) -> float:
        if old <= 0:
            return 0.0
        return round(((old - new) / old) * 100.0, 1)

    deltas = {
        "travel_savings_pct": pct_reduction(base_m["overall_avg_travel_min"], opt_m["overall_avg_travel_min"]),
        "top_seed_travel_savings_pct": pct_reduction(
            base_m["top_seed_avg_travel_min"], opt_m["top_seed_avg_travel_min"]
        ),
        "top_seed_prime_time_gain_pts": round(opt_m["top_seed_prime_time_pct"] - base_m["top_seed_prime_time_pct"], 1),
        "top_seed_turf_gain_pts": round(opt_m["top_seed_turf_pct"] - base_m["top_seed_turf_pct"], 1),
        "dead_gap_delta": opt_m["dead_gap_count"] - base_m["dead_gap_count"],
        "top_seed_complex_switches_delta": (opt_m["top_seed_complex_switches"] - base_m["top_seed_complex_switches"]),
    }

    report: Dict[str, Any] = {
        "baseline": base_m,
        "optimized": opt_m,
        "deltas": deltas,
    }
    if solve_seconds is not None:
        report["solve_seconds"] = round(float(solve_seconds), 4)
    return report


def print_impact_report(report: Dict[str, Any]) -> None:
    b = report["baseline"]
    o = report["optimized"]
    d = report["deltas"]
    print("\nDIAMONDOPS SCHEDULE & TRAVEL IMPACT REPORT")
    print("=" * 56)
    print(f"{'Metric':<32} {'Baseline':>10} {'Optimized':>10}")
    print("-" * 56)
    print(f"{'Overall Avg Travel (min)':<32} {b['overall_avg_travel_min']:>10.2f} {o['overall_avg_travel_min']:>10.2f}")
    print(
        f"{'Top-Seed Avg Travel (min)':<32} {b['top_seed_avg_travel_min']:>10.2f} {o['top_seed_avg_travel_min']:>10.2f}"
    )
    print(
        f"{'Top-Seed Core Hours (%)':<32} {b['top_seed_prime_time_pct']:>10.1f} {o['top_seed_prime_time_pct']:>10.1f}"
    )
    print(
        f"{'Top-Seed Early/Late Games':<32} {b['top_seed_early_or_late_games']:>10d} {o['top_seed_early_or_late_games']:>10d}"
    )
    print(f"{'Top-Seed Turf Share (%)':<32} {b['top_seed_turf_pct']:>10.1f} {o['top_seed_turf_pct']:>10.1f}")
    print(
        f"{'Top-Seed Complex Switches':<32} {b['top_seed_complex_switches']:>10d} {o['top_seed_complex_switches']:>10d}"
    )
    print(
        f"{'Same-Complex DH Rate (%)':<32} {b['same_complex_doubleheader_rate']:>10.1f} {o['same_complex_doubleheader_rate']:>10.1f}"
    )
    print(f"{'Dead Gaps (> 3h)':<32} {b['dead_gap_count']:>10d} {o['dead_gap_count']:>10d}")
    print("-" * 56)
    print(
        f"Overall travel savings: {d['travel_savings_pct']:+.1f}% | "
        f"Top-seed travel savings: {d['top_seed_travel_savings_pct']:+.1f}%"
    )
    if "solve_seconds" in report:
        print(f"Solve time: {report['solve_seconds']:.3f}s")
