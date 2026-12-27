from __future__ import annotations

import copy
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from diamondops.models import Field, Game, Team, TournamentData, TravelMatrix
from diamondops.seeding import BracketSeedingResult
from diamondops.travel import build_travel_matrix

TICKS_PER_DAY = 96  # 15-minute increments
UNLIT_CURFEW_TICKS = 20 * 4 + 2  # 20:30


def assign_fields(teams: List[Team], fields: List[Field]) -> List[Dict[str, Any]]:
    """Legacy demo helper preserved for backwards compatibility."""
    ranked = sorted(teams, key=lambda t: t.seed)
    active = sorted([f for f in fields if f.active], key=lambda f: f.name)

    assignments: List[Dict[str, Any]] = []
    for team, f in zip(ranked, active):
        assignments.append({"team": team.name, "seed": team.seed, "field": f.name})
    return assignments


@dataclass
class OptimizationWeights:
    """Calibrated weights implementing Time > Travel > Other (surface + stickiness)."""

    time_prime_penalty: int = 0
    time_shoulder_penalty: int = 80
    time_undesirable_penalty: int = 240
    dead_gap_penalty: int = 180
    travel_per_minute: int = 10
    grass_field_penalty: int = 55
    complex_switch_penalty: int = 450
    higher_seed_stickiness_penalty: int = 90
    higher_seed_same_field_bonus: int = 25
    max_daily_games_penalty: int = 600
    travel_regret_cap_minutes: float = 12.0
    travel_regret_penalty_per_min: int = 40
    top_seed_fraction: float = 0.25
    min_rest_minutes: int = 30
    slot_step_minutes: int = 15
    start_stride_minutes: int = 30


@dataclass
class ScheduleOptimizationResult:
    stage: str
    status: str  # "OPTIMAL", "FEASIBLE", "INFEASIBLE", "MODEL_INVALID"
    solve_seconds: float
    objective_value: Optional[float]
    schedule: List[Game]
    soft_warnings: List[str] = field(default_factory=list)
    diagnostics: Dict[str, Any] = field(default_factory=dict)


def _ensure_travel_matrix(data: TournamentData) -> Optional[TravelMatrix]:
    if data.travel_matrix is not None:
        return data.travel_matrix
    if data.hotels and data.fields:
        if all(h.lat is not None and h.lng is not None for h in data.hotels) and all(
            f.lat is not None and f.lng is not None for f in data.fields
        ):
            return build_travel_matrix(data.hotels, data.fields)
    return None


def _resolve_dates(data: TournamentData) -> List[str]:
    if data.config.dates:
        return list(data.config.dates)
    dates = sorted(
        {
            datetime.fromisoformat(g.start_time).date().isoformat()
            for g in data.schedule
            if g.start_time
        }
    )
    if dates:
        return dates
    return ["2026-07-17", "2026-07-18", "2026-07-19"]


def _iso_to_tick(iso_str: str, date_to_idx: Dict[str, int], step: int) -> int:
    dt = datetime.fromisoformat(iso_str)
    day_key = dt.date().isoformat()
    if day_key not in date_to_idx:
        # Handle dates outside configured range gracefully via delta from day 0
        first_date = datetime.fromisoformat(sorted(date_to_idx, key=lambda d: date_to_idx[d])[0]).date()
        day_idx = (dt.date() - first_date).days
    else:
        day_idx = date_to_idx[day_key]
    minute_of_day = dt.hour * 60 + dt.minute
    return day_idx * TICKS_PER_DAY + (minute_of_day // step)


def _tick_to_iso(tick: int, dates: List[str], step: int) -> str:
    day_idx = tick // TICKS_PER_DAY
    rem_ticks = tick % TICKS_PER_DAY
    minutes = rem_ticks * step
    base_date = datetime.fromisoformat(dates[0]).date() + timedelta(days=day_idx)
    dt = datetime(base_date.year, base_date.month, base_date.day, minutes // 60, minutes % 60)
    return dt.isoformat()


def _field_curfew_tick(f: Field, step: int) -> int:
    curfew_min = int(f.curfew_hour) * 60
    if not f.has_lights:
        curfew_min = min(curfew_min, 20 * 60 + 30)
    return curfew_min // step


def _time_tier_cost(hour: int, data: TournamentData, weights: OptimizationWeights) -> int:
    ps = data.config.prime_start_hour
    pe = data.config.prime_end_hour
    if ps <= hour < pe:
        return weights.time_prime_penalty
    if hour == ps - 1 or hour == pe:
        return weights.time_shoulder_penalty
    return weights.time_undesirable_penalty


def _candidate_starts_for_game(
    game: Game,
    dates: List[str],
    data: TournamentData,
    weights: OptimizationWeights,
    stage: str,
) -> List[int]:
    step = weights.slot_step_minutes
    stride_ticks = max(1, weights.start_stride_minutes // step)
    dur_ticks = max(1, math.ceil(game.duration_minutes / step))
    num_days = len(dates)
    start_tick_day = int(data.config.start_hour * 60) // step
    end_tick_day = int(data.config.end_hour * 60) // step

    rname = game.round.strip().lower()
    windows: List[Tuple[int, int, int]] = []  # (day_idx, min_start_in_day, max_end_in_day)

    if num_days >= 3:
        if rname == "pool_play":
            windows.append((0, start_tick_day, end_tick_day))
            windows.append((1, start_tick_day, (13 * 60 + 30) // step))
        elif rname in ("quarterfinal", "round_of_16", "round_of_32"):
            windows.append((1, (14 * 60) // step, end_tick_day))
        elif rname == "semifinal":
            windows.append((2, start_tick_day, (15 * 60) // step))
        elif rname == "championship":
            windows.append((2, (12 * 60) // step, end_tick_day))
        else:
            for d in range(num_days):
                windows.append((d, start_tick_day, end_tick_day))
    elif num_days == 2:
        if rname == "pool_play":
            windows.append((0, start_tick_day, end_tick_day))
        else:
            windows.append((1, start_tick_day, end_tick_day))
    else:
        windows.append((0, start_tick_day, end_tick_day))

    ticks: List[int] = []
    for d_idx, lo, hi in windows:
        if d_idx >= num_days:
            continue
        t = lo
        while t + dur_ticks <= hi:
            ticks.append(d_idx * TICKS_PER_DAY + t)
            t += stride_ticks

    # Stage 2 fallback: ensure bracket games have enough room even if round name varies
    if not ticks and stage == "stage2_bracket":
        for d_idx in range(max(0, num_days - 2), num_days):
            t = start_tick_day
            while t + dur_ticks <= end_tick_day:
                ticks.append(d_idx * TICKS_PER_DAY + t)
                t += stride_ticks

    return sorted(set(ticks))


def _game_team_weights(
    game: Game,
    team_by_id: Dict[int, Team],
    top_seed_cutoff: int,
    seed_override: Optional[Dict[int, int]],
    stage: str,
) -> Dict[int, int]:
    """
    Return {team_id: weight} for objective scaling.
    Higher-seeded teams carry higher weight; in Stage 2 bracket play the higher seed dominates (5:1).
    """
    result: Dict[int, int] = {}
    tids = [tid for tid in (game.team1_id, game.team2_id) if tid is not None and tid in team_by_id]
    if not tids:
        return result

    def eff_seed(tid: int) -> int:
        if seed_override and tid in seed_override:
            return seed_override[tid]
        return team_by_id[tid].seed

    if stage == "stage2_bracket" and len(tids) == 2:
        s1, s2 = eff_seed(tids[0]), eff_seed(tids[1])
        if s1 <= s2:
            result[tids[0]] = 5
            result[tids[1]] = 1
        else:
            result[tids[1]] = 5
            result[tids[0]] = 1
        return result

    for tid in tids:
        s = eff_seed(tid)
        if s <= max(1, top_seed_cutoff // 2):
            result[tid] = 4
        elif s <= top_seed_cutoff:
            result[tid] = 3
        elif s <= top_seed_cutoff * 2:
            result[tid] = 2
        else:
            result[tid] = 1
    return result


def _collect_soft_warnings(
    schedule: List[Game],
    field_by_id: Dict[int, Field],
    team_by_id: Dict[int, Team],
    travel_matrix: Optional[TravelMatrix],
    weights: OptimizationWeights,
    seed_override: Optional[Dict[int, int]],
) -> List[str]:
    warnings: List[str] = []
    team_games_by_day: Dict[Tuple[int, str], List[Tuple[datetime, datetime, Game]]] = defaultdict(list)

    for g in schedule:
        if not g.start_time or g.field_id is None:
            continue
        if g.status.strip().lower() in ("cancelled", "forfeit", "postponed - tbd"):
            continue
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=g.duration_minutes)
        day_str = st.date().isoformat()
        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                team_games_by_day[(tid, day_str)].append((st, en, g))

        if travel_matrix is not None:
            for tid in (g.team1_id, g.team2_id):
                if tid is None or tid not in team_by_id:
                    continue
                t_obj = team_by_id[tid]
                mins = travel_matrix.get_minutes(t_obj.hotel_id, g.field_id)
                compat = [f for f in field_by_id.values() if f.is_available and g.division in f.allowed_divisions]
                if compat:
                    best = min(travel_matrix.get_minutes(t_obj.hotel_id, f.id) for f in compat)
                    if mins - best > weights.travel_regret_cap_minutes + 0.05:
                        warnings.append(
                            f"Travel regret: Team '{t_obj.name}' Game {g.id} drive {mins:.1f}m "
                            f"exceeds best option {best:.1f}m by {mins - best:.1f}m"
                        )

    for (tid, day_str), items in sorted(team_games_by_day.items()):
        ordered = sorted(items, key=lambda x: x[0])
        t_name = team_by_id[tid].name
        if len(ordered) > 2:
            warnings.append(f"Daily load: Team '{t_name}' has {len(ordered)} games on {day_str} (> 2)")
        for i in range(len(ordered) - 1):
            _, end_prev, g1 = ordered[i]
            start_next, _, g2 = ordered[i + 1]
            gap_min = (start_next - end_prev).total_seconds() / 60.0
            if gap_min > 180.0:
                warnings.append(
                    f"Dead gap: Team '{t_name}' waits {int(gap_min)}m between Game {g1.id} and Game {g2.id} on {day_str}"
                )
            f1 = field_by_id.get(g1.field_id or -1)
            f2 = field_by_id.get(g2.field_id or -1)
            if f1 and f2 and f1.complex and f2.complex and f1.complex != f2.complex:
                warnings.append(
                    f"Complex switch: Team '{t_name}' moves {f1.complex} -> {f2.complex} on {day_str}"
                )

    return warnings


def _solve_schedule(
    data: TournamentData,
    schedule: List[Game],
    movable_game_ids: Set[int],
    stage: str,
    weights: OptimizationWeights,
    time_limit_s: float,
    seed_override: Optional[Dict[int, int]] = None,
) -> ScheduleOptimizationResult:
    from ortools.sat.python import cp_model

    t0 = time.perf_counter()
    step = weights.slot_step_minutes
    dates = _resolve_dates(data)
    date_to_idx = {d: i for i, d in enumerate(dates)}
    field_by_id = {f.id: f for f in data.fields}
    team_by_id = {t.id: t for t in data.teams}
    travel_matrix = _ensure_travel_matrix(data)

    complex_names = sorted({f.complex or f.name for f in data.fields})
    complex_idx = {name: i for i, name in enumerate(complex_names)}

    top_seed_cutoff = max(1, math.ceil(len(data.teams) * weights.top_seed_fraction))
    if seed_override:
        top_seed_team_ids = {tid for tid, s in seed_override.items() if s <= max(4, top_seed_cutoff)}
    else:
        top_seed_team_ids = {t.id for t in data.teams if t.seed <= top_seed_cutoff}

    game_by_id = {g.id: g for g in schedule}
    compatible_fields: Dict[int, List[Field]] = {}
    valid_starts_map: Dict[int, List[int]] = {}

    for g in schedule:
        if g.id not in movable_game_ids:
            continue
        compat = [
            f
            for f in data.fields
            if f.is_available and (not g.division or g.division in f.allowed_divisions)
        ]
        if not compat:
            return ScheduleOptimizationResult(
                stage=stage,
                status="INFEASIBLE",
                solve_seconds=round(time.perf_counter() - t0, 4),
                objective_value=None,
                schedule=schedule,
                diagnostics={"reason": f"Game {g.id} ({g.division}) has no compatible open fields"},
            )
        candidates = _candidate_starts_for_game(g, dates, data, weights, stage)
        # Filter out starts that cannot finish before ANY compatible field's curfew
        dur_ticks = max(1, math.ceil(g.duration_minutes / step))
        max_curfew = max(_field_curfew_tick(f, step) for f in compat)
        candidates = [st for st in candidates if (st % TICKS_PER_DAY) + dur_ticks <= max_curfew]
        if not candidates:
            return ScheduleOptimizationResult(
                stage=stage,
                status="INFEASIBLE",
                solve_seconds=round(time.perf_counter() - t0, 4),
                objective_value=None,
                schedule=schedule,
                diagnostics={"reason": f"Game {g.id} ({g.round}) has no valid time slots before curfew"},
            )
        compatible_fields[g.id] = compat
        valid_starts_map[g.id] = candidates

    model = cp_model.CpModel()
    buf_ticks = max(0, math.ceil(data.config.buffer_minutes / step))
    rest_ticks = max(0, math.ceil(weights.min_rest_minutes / step))

    start_idx_var: Dict[int, Any] = {}
    start_tick_var: Dict[int, Any] = {}
    day_var: Dict[int, Any] = {}
    start_in_day_var: Dict[int, Any] = {}
    present: Dict[Tuple[int, int], Any] = {}
    complex_var: Dict[int, Any] = {}
    field_idx_var: Dict[int, Any] = {}

    field_intervals: Dict[int, List[Any]] = defaultdict(list)
    team_intervals: Dict[int, List[Any]] = defaultdict(list)
    coach_intervals: Dict[str, List[Any]] = defaultdict(list)

    objective_terms: List[Any] = []
    max_horizon_tick = len(dates) * TICKS_PER_DAY + TICKS_PER_DAY

    # Fixed/locked intervals for non-movable scheduled/completed/in_progress games.
    # Collected as raw tuples so historical fixed games never falsely conflict with
    # each other under rest/buffer padding; every movable game enforces strict
    # disjunctive no-overlap + rest/buffer against each fixed game on the same resource.
    fixed_field_windows: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
    fixed_team_windows: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
    fixed_coach_windows: Dict[str, List[Tuple[int, int]]] = defaultdict(list)
    for g in schedule:
        if g.id in movable_game_ids:
            continue
        if g.status.strip().lower() not in ("scheduled", "in_progress", "completed", "delayed"):
            continue
        if not g.start_time or g.field_id is None:
            continue
        st = _iso_to_tick(g.start_time, date_to_idx, step)
        dur = max(1, math.ceil(g.duration_minutes / step))
        fixed_field_windows[g.field_id].append((st, st + dur))
        seen_coaches: Set[str] = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                fixed_team_windows[tid].append((st, st + dur))
                coach = team_by_id[tid].head_coach
                if coach and coach not in seen_coaches:
                    seen_coaches.add(coach)
                    fixed_coach_windows[coach].append((st, st + dur))

    # Decision variables for movable games
    for g in schedule:
        if g.id not in movable_game_ids:
            continue
        candidates = valid_starts_map[g.id]
        dur = max(1, math.ceil(g.duration_minutes / step))

        s_idx = model.NewIntVar(0, len(candidates) - 1, f"sidx_{g.id}")
        s_tick = model.NewIntVarFromDomain(cp_model.Domain.FromValues(candidates), f"st_{g.id}")
        model.AddElement(s_idx, candidates, s_tick)

        d_vals = [t // TICKS_PER_DAY for t in candidates]
        d_var = model.NewIntVar(min(d_vals), max(d_vals), f"day_{g.id}")
        model.AddElement(s_idx, d_vals, d_var)

        ind_vals = [t % TICKS_PER_DAY for t in candidates]
        ind_var = model.NewIntVar(min(ind_vals), max(ind_vals), f"ind_{g.id}")
        model.AddElement(s_idx, ind_vals, ind_var)

        start_idx_var[g.id] = s_idx
        start_tick_var[g.id] = s_tick
        day_var[g.id] = d_var
        start_in_day_var[g.id] = ind_var

        # Field assignment + curfew + field no-overlap
        compat = compatible_fields[g.id]
        f_bools: List[Any] = []
        c_terms: List[Any] = []
        fi_terms: List[Any] = []
        for f in compat:
            b = model.NewBoolVar(f"p_{g.id}_{f.id}")
            present[(g.id, f.id)] = b
            f_bools.append(b)
            c_terms.append(complex_idx[f.complex or f.name] * b)
            fi_terms.append(f.id * b)

            # Curfew enforcement
            curfew = _field_curfew_tick(f, step)
            model.Add(ind_var + dur <= curfew).OnlyEnforceIf(b)

            end_buf = model.NewIntVar(0, max_horizon_tick, f"eb_{g.id}_{f.id}")
            opt_iv = model.NewOptionalIntervalVar(s_tick, dur + buf_ticks, end_buf, b, f"iv_f_{g.id}_{f.id}")
            field_intervals[f.id].append(opt_iv)

            # Enforce no-overlap + buffer against fixed games on this field
            for f_idx_w, (f_st, f_en) in enumerate(fixed_field_windows.get(f.id, [])):
                after_b = model.NewBoolVar(f"af_{g.id}_{f.id}_{f_idx_w}")
                model.Add(s_tick >= f_en + buf_ticks).OnlyEnforceIf([b, after_b])
                model.Add(s_tick + dur + buf_ticks <= f_st).OnlyEnforceIf([b, after_b.Not()])

        model.AddExactlyOne(f_bools)

        c_var = model.NewIntVar(0, max(0, len(complex_names) - 1), f"cmp_{g.id}")
        model.Add(c_var == sum(c_terms))
        complex_var[g.id] = c_var

        fi_var = model.NewIntVar(min(f.id for f in compat), max(f.id for f in compat), f"fid_{g.id}")
        model.Add(fi_var == sum(fi_terms))
        field_idx_var[g.id] = fi_var

        # Team and linked-coach no-overlap intervals
        seen_coaches = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                end_rest = model.NewIntVar(0, max_horizon_tick, f"er_{g.id}_{tid}")
                team_intervals[tid].append(model.NewIntervalVar(s_tick, dur + rest_ticks, end_rest, f"iv_t_{g.id}_{tid}"))
                for t_idx_w, (f_st, f_en) in enumerate(fixed_team_windows.get(tid, [])):
                    after_t = model.NewBoolVar(f"at_{g.id}_{tid}_{t_idx_w}")
                    model.Add(s_tick >= f_en + rest_ticks).OnlyEnforceIf(after_t)
                    model.Add(s_tick + dur + rest_ticks <= f_st).OnlyEnforceIf(after_t.Not())
                coach = team_by_id[tid].head_coach
                if coach and coach not in seen_coaches:
                    seen_coaches.add(coach)
                    end_crest = model.NewIntVar(0, max_horizon_tick, f"ec_{g.id}_{coach}")
                    coach_intervals[coach].append(
                        model.NewIntervalVar(s_tick, dur + rest_ticks, end_crest, f"iv_c_{g.id}_{coach}")
                    )
                    for c_idx_w, (f_st, f_en) in enumerate(fixed_coach_windows.get(coach, [])):
                        after_c = model.NewBoolVar(f"ac_{g.id}_{coach}_{c_idx_w}")
                        model.Add(s_tick >= f_en + rest_ticks).OnlyEnforceIf(after_c)
                        model.Add(s_tick + dur + rest_ticks <= f_st).OnlyEnforceIf(after_c.Not())

        # --- Objective terms: Time > Travel > Other ---
        t_weights = _game_team_weights(g, team_by_id, top_seed_cutoff, seed_override, stage)
        game_weight = sum(t_weights.values()) if t_weights else (3 if g.round in ("quarterfinal", "semifinal", "championship") else 1)

        # 1. Time tier penalty
        tier_costs = [
            _time_tier_cost((t % TICKS_PER_DAY) * step // 60, data, weights) * game_weight
            for t in candidates
        ]
        # In Stage 1, give slight preference for later Championship / QF prime slots
        tc_var = model.NewIntVar(0, max(tier_costs) if tier_costs else 0, f"tc_{g.id}")
        model.AddElement(s_idx, tier_costs, tc_var)
        objective_terms.append(tc_var)

        # 2. Travel + relative regret cap (linear in present[g, f])
        if travel_matrix is not None and t_weights:
            for tid, tw in t_weights.items():
                hotel_id = team_by_id[tid].hotel_id
                best_mins = min(travel_matrix.get_minutes(hotel_id, f.id) for f in compat)
                for f in compat:
                    mins = travel_matrix.get_minutes(hotel_id, f.id)
                    travel_cost = int(round(mins * weights.travel_per_minute * tw))
                    regret = max(0.0, mins - best_mins - weights.travel_regret_cap_minutes)
                    regret_cost = int(round(regret * weights.travel_regret_penalty_per_min))
                    if travel_cost + regret_cost > 0:
                        objective_terms.append((travel_cost + regret_cost) * present[(g.id, f.id)])

        # 3. Surface quality (turf preferred over grass, scaled by seed importance)
        surface_weight = game_weight
        if g.round in ("semifinal", "championship"):
            surface_weight = max(surface_weight, 6)
        elif g.round == "quarterfinal" and g.team1_id is None:
            # Stage 1 pre-allocation: favor turf for top seed bracket paths
            surface_weight = 4 if "Seed #1" in (g.team1_placeholder or "") or "Seed #2" in (g.team1_placeholder or "") else 2
        for f in compat:
            if f.surface.strip().lower() != "turf":
                objective_terms.append(weights.grass_field_penalty * surface_weight * present[(g.id, f.id)])

    # Add hard no-overlap constraints
    for ivs in field_intervals.values():
        if len(ivs) > 1:
            model.AddNoOverlap(ivs)
    for ivs in team_intervals.values():
        if len(ivs) > 1:
            model.AddNoOverlap(ivs)
    for ivs in coach_intervals.values():
        if len(ivs) > 1:
            model.AddNoOverlap(ivs)

    # Hard bracket feeder precedence
    for g in schedule:
        if g.id not in movable_game_ids:
            continue
        for feeder_id in (g.feeder_game1_id, g.feeder_game2_id):
            if feeder_id is None or feeder_id not in game_by_id:
                continue
            fg = game_by_id[feeder_id]
            fg_dur = max(1, math.ceil(fg.duration_minutes / step))
            if feeder_id in start_tick_var:
                model.Add(start_tick_var[g.id] >= start_tick_var[feeder_id] + fg_dur + rest_ticks)
            elif fg.start_time:
                fg_start = _iso_to_tick(fg.start_time, date_to_idx, step)
                model.Add(start_tick_var[g.id] >= fg_start + fg_dur + rest_ticks)

            # Stage 2 higher-seed bracket path stickiness (keep QF -> SF -> Champ at same complex)
            if stage == "stage2_bracket" and feeder_id in complex_var and g.id in complex_var:
                same_c = model.NewBoolVar(f"bsame_{feeder_id}_{g.id}")
                model.Add(complex_var[g.id] == complex_var[feeder_id]).OnlyEnforceIf(same_c)
                model.Add(complex_var[g.id] != complex_var[feeder_id]).OnlyEnforceIf(same_c.Not())
                objective_terms.append(weights.higher_seed_stickiness_penalty * 2 * same_c.Not())

    # Team-level soft rules: same-complex doubleheaders, dead gaps (>3h), daily cap (>2), top-seed stickiness
    movable_games_by_team: Dict[int, List[Game]] = defaultdict(list)
    for g in schedule:
        if g.id not in movable_game_ids:
            continue
        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                movable_games_by_team[tid].append(g)

    for tid, t_games in movable_games_by_team.items():
        if len(t_games) < 2:
            continue
        is_top = tid in top_seed_team_ids
        ordered = sorted(t_games, key=lambda g: g.id)

        # Max games/day (> 2)
        if len(ordered) >= 3:
            for d_idx in range(len(dates)):
                on_day: List[Any] = []
                for g in ordered:
                    b_day = model.NewBoolVar(f"od_{tid}_{g.id}_{d_idx}")
                    model.Add(day_var[g.id] == d_idx).OnlyEnforceIf(b_day)
                    model.Add(day_var[g.id] != d_idx).OnlyEnforceIf(b_day.Not())
                    on_day.append(b_day)
                excess = model.NewIntVar(0, len(ordered), f"ex_{tid}_{d_idx}")
                model.Add(excess >= sum(on_day) - 2)
                objective_terms.append(weights.max_daily_games_penalty * excess)

        # Pairwise same-day / complex / gap penalties
        for i in range(len(ordered)):
            g1 = ordered[i]
            dur1 = max(1, math.ceil(g1.duration_minutes / step))
            for j in range(i + 1, len(ordered)):
                g2 = ordered[j]
                same_day = model.NewBoolVar(f"sd_{tid}_{g1.id}_{g2.id}")
                model.Add(day_var[g1.id] == day_var[g2.id]).OnlyEnforceIf(same_day)
                model.Add(day_var[g1.id] != day_var[g2.id]).OnlyEnforceIf(same_day.Not())

                diff_cmp = model.NewBoolVar(f"dc_{tid}_{g1.id}_{g2.id}")
                model.Add(complex_var[g1.id] != complex_var[g2.id]).OnlyEnforceIf(diff_cmp)
                model.Add(complex_var[g1.id] == complex_var[g2.id]).OnlyEnforceIf(diff_cmp.Not())

                # Same-day complex switch (heavy soft penalty)
                sd_dc = model.NewBoolVar(f"sddc_{tid}_{g1.id}_{g2.id}")
                model.AddBoolAnd([same_day, diff_cmp]).OnlyEnforceIf(sd_dc)
                model.AddBoolOr([same_day.Not(), diff_cmp.Not()]).OnlyEnforceIf(sd_dc.Not())
                objective_terms.append(weights.complex_switch_penalty * sd_dc)

                # Top-seed stickiness across ALL days/games + slight same-field bonus
                if is_top:
                    objective_terms.append(weights.higher_seed_stickiness_penalty * diff_cmp)
                    diff_fld = model.NewBoolVar(f"df_{tid}_{g1.id}_{g2.id}")
                    model.Add(field_idx_var[g1.id] != field_idx_var[g2.id]).OnlyEnforceIf(diff_fld)
                    model.Add(field_idx_var[g1.id] == field_idx_var[g2.id]).OnlyEnforceIf(diff_fld.Not())
                    sd_df = model.NewBoolVar(f"sddf_{tid}_{g1.id}_{g2.id}")
                    model.AddBoolAnd([same_day, diff_fld]).OnlyEnforceIf(sd_df)
                    model.AddBoolOr([same_day.Not(), diff_fld.Not()]).OnlyEnforceIf(sd_df.Not())
                    objective_terms.append(weights.higher_seed_same_field_bonus * sd_df)

                # Dead gap (> 180 min between same-day games)
                dur2 = max(1, math.ceil(g2.duration_minutes / step))
                gap_thresh = 180 // step  # 12 ticks
                g1_before = model.NewBoolVar(f"bef_{tid}_{g1.id}_{g2.id}")
                model.Add(start_tick_var[g1.id] <= start_tick_var[g2.id]).OnlyEnforceIf(g1_before)
                model.Add(start_tick_var[g1.id] > start_tick_var[g2.id]).OnlyEnforceIf(g1_before.Not())

                dead_gap = model.NewBoolVar(f"dg_{tid}_{g1.id}_{g2.id}")
                # If g1 before g2, gap = start2 - (start1 + dur1)
                # If g2 before g1, gap = start1 - (start2 + dur2)
                model.Add(start_tick_var[g2.id] - start_tick_var[g1.id] - dur1 <= gap_thresh).OnlyEnforceIf(
                    [same_day, g1_before, dead_gap.Not()]
                )
                model.Add(start_tick_var[g1.id] - start_tick_var[g2.id] - dur2 <= gap_thresh).OnlyEnforceIf(
                    [same_day, g1_before.Not(), dead_gap.Not()]
                )
                gap_weight = weights.dead_gap_penalty * (2 if is_top else 1)
                objective_terms.append(gap_weight * dead_gap)

    if objective_terms:
        model.Minimize(sum(objective_terms))

    solver = cp_model.CpSolver()
    # Leave a small buffer for Python model build/extraction so wall-clock stays < time_limit_s
    solver.parameters.max_time_in_seconds = max(0.25, float(time_limit_s) - 0.35)
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 42

    status_code = solver.Solve(model)
    elapsed = round(time.perf_counter() - t0, 4)

    status_map = {
        cp_model.OPTIMAL: "OPTIMAL",
        cp_model.FEASIBLE: "FEASIBLE",
        cp_model.INFEASIBLE: "INFEASIBLE",
        cp_model.MODEL_INVALID: "MODEL_INVALID",
        cp_model.UNKNOWN: "INFEASIBLE",
    }
    status_str = status_map.get(status_code, "INFEASIBLE")

    if status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return ScheduleOptimizationResult(
            stage=stage,
            status=status_str,
            solve_seconds=elapsed,
            objective_value=None,
            schedule=schedule,
            diagnostics={"reason": f"CP-SAT solver ended with status {status_str}"},
        )

    for g in schedule:
        if g.id not in movable_game_ids:
            continue
        assigned_tick = solver.Value(start_tick_var[g.id])
        g.start_time = _tick_to_iso(assigned_tick, dates, step)
        for f in compatible_fields[g.id]:
            if solver.Value(present[(g.id, f.id)]) == 1:
                g.field_id = f.id
                break

    soft_warnings = _collect_soft_warnings(
        schedule=schedule,
        field_by_id=field_by_id,
        team_by_id=team_by_id,
        travel_matrix=travel_matrix,
        weights=weights,
        seed_override=seed_override,
    )

    return ScheduleOptimizationResult(
        stage=stage,
        status=status_str,
        solve_seconds=elapsed,
        objective_value=float(solver.ObjectiveValue()),
        schedule=schedule,
        soft_warnings=soft_warnings,
        diagnostics={
            "movable_games": len(movable_game_ids),
            "total_games": len(schedule),
            "num_booleans": solver.NumBooleans(),
            "num_branches": solver.NumBranches(),
        },
    )


def optimize_stage1(
    data: TournamentData,
    weights: Optional[OptimizationWeights] = None,
    time_limit_s: float = 5.0,
) -> ScheduleOptimizationResult:
    """
    Stage 1 (pre-tournament): optimize pool play and pre-allocate prime time slots
    and turf/championship fields for bracket seed paths.
    """
    w = weights or OptimizationWeights()
    schedule = copy.deepcopy(data.schedule)
    movable = {
        g.id
        for g in schedule
        if g.status.strip().lower() in ("scheduled", "delayed")
    }
    return _solve_schedule(
        data=data,
        schedule=schedule,
        movable_game_ids=movable,
        stage="stage1",
        weights=w,
        time_limit_s=time_limit_s,
    )


def optimize_stage2_bracket(
    data: TournamentData,
    bracket: BracketSeedingResult,
    weights: Optional[OptimizationWeights] = None,
    time_limit_s: float = 5.0,
) -> ScheduleOptimizationResult:
    """
    Stage 2 (post-pool live re-solve): lock pool-play games, populate first-round
    bracket matchups from `bracket`, and optimize bracket fields/times using real
    team hotels and strong higher-seed priority (5:1) + bracket-path stickiness.
    """
    w = weights or OptimizationWeights()
    schedule = copy.deepcopy(data.schedule)

    round_one_name = bracket.round_one_matchups[0].round.lower() if bracket.round_one_matchups else "quarterfinal"
    round_one_games = sorted(
        [g for g in schedule if g.round.strip().lower() == round_one_name],
        key=lambda g: g.id,
    )
    for g, matchup in zip(round_one_games, bracket.round_one_matchups):
        g.team1_id = matchup.high_team_id
        g.team1_placeholder = f"#{matchup.high_seed} {matchup.high_team_name}"
        if matchup.is_bye:
            g.team2_id = None
            g.team2_placeholder = "BYE"
            g.status = "bye"
        else:
            g.team2_id = matchup.low_team_id
            g.team2_placeholder = f"#{matchup.low_seed} {matchup.low_team_name}"
            g.status = "scheduled"

    seed_override = {
        st.team_id: (st.overall_seed if st.overall_seed is not None else idx + 1)
        for idx, st in enumerate(bracket.seeded_teams)
    }

    movable = {
        g.id
        for g in schedule
        if g.round.strip().lower() != "pool_play" and g.status.strip().lower() in ("scheduled", "delayed")
    }
    return _solve_schedule(
        data=data,
        schedule=schedule,
        movable_game_ids=movable,
        stage="stage2_bracket",
        weights=w,
        time_limit_s=time_limit_s,
        seed_override=seed_override,
    )
