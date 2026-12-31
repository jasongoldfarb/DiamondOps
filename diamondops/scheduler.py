from __future__ import annotations

import copy
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from diamondops.models import Field, Game, Team, TournamentData, TravelMatrix
from diamondops.seeding import BracketSeedingResult
from diamondops.travel import ensure_travel_matrix, get_team_drive_minutes

TICKS_PER_DAY = 96  # 15-minute increments


def assign_fields(teams: List[Team], fields: List[Field]) -> List[Dict[str, Any]]:
    """Legacy demo helper preserved for backwards compatibility."""
    ranked = sorted(teams, key=lambda t: t.seed)
    active = sorted([f for f in fields if f.active], key=lambda f: f.name)
    return [{"team": team.name, "seed": team.seed, "field": f.name} for team, f in zip(ranked, active)]


@dataclass
class OptimizationWeights:
    """Calibrated weights implementing Time > Travel > Other (surface + stickiness)."""

    time_prime_penalty: int = 0
    time_shoulder_penalty: int = 300
    time_undesirable_penalty: int = 750
    dead_gap_penalty: int = 180
    travel_per_minute: int = 8
    grass_field_penalty: int = 80
    complex_switch_penalty: int = 1800
    higher_seed_stickiness_penalty: int = 400
    higher_seed_same_field_bonus: int = 25
    max_daily_games_penalty: int = 600
    travel_regret_cap_minutes: float = 20.0
    travel_regret_penalty_per_min: int = 20
    top_seed_fraction: float = 0.25
    min_rest_minutes: int = 30
    coach_transit_buffer_minutes: int = 30
    slot_step_minutes: int = 15
    start_stride_minutes: int = 30


@dataclass
class ScheduleOptimizationResult:
    stage: str
    status: str  # "OPTIMAL", "FEASIBLE", "INFEASIBLE", "TIMEOUT", "MODEL_INVALID"
    solve_seconds: float
    objective_value: Optional[float]
    schedule: List[Game]
    soft_warnings: List[str] = field(default_factory=list)
    diagnostics: Dict[str, Any] = field(default_factory=dict)


@dataclass
class _FixedWindows:
    fields: Dict[int, List[Tuple[int, int]]]
    teams: Dict[int, List[Tuple[int, int]]]
    coaches: Dict[str, List[Tuple[int, int]]]
    umpires: Dict[int, List[Tuple[int, int]]]


@dataclass
class _ModelVars:
    start_tick: Dict[int, Any]
    day: Dict[int, Any]
    complex: Dict[int, Any]
    field_id: Dict[int, Any]
    present: Dict[Tuple[int, int], Any]
    field_intervals: Dict[int, List[Any]]
    team_intervals: Dict[int, List[Any]]
    coach_intervals: Dict[str, List[Any]]
    umpire_intervals: Dict[int, List[Any]]
    objective_terms: List[Any]


def _resolve_dates(data: TournamentData) -> List[str]:
    if data.config.dates:
        return list(data.config.dates)
    dates = sorted({datetime.fromisoformat(g.start_time).date().isoformat() for g in data.schedule if g.start_time})
    return dates if dates else ["2026-07-17", "2026-07-18", "2026-07-19"]


def _iso_to_tick(iso_str: str, date_to_idx: Dict[str, int], step: int) -> int:
    dt = datetime.fromisoformat(iso_str)
    day_key = dt.date().isoformat()
    if day_key in date_to_idx:
        day_idx = date_to_idx[day_key]
    else:
        first_date = datetime.fromisoformat(sorted(date_to_idx, key=lambda d: date_to_idx[d])[0]).date()
        day_idx = (dt.date() - first_date).days
    return day_idx * TICKS_PER_DAY + ((dt.hour * 60 + dt.minute) // step)


def _tick_to_iso(tick: int, dates: List[str], step: int) -> str:
    day_idx = tick // TICKS_PER_DAY
    minutes = (tick % TICKS_PER_DAY) * step
    base_date = datetime.fromisoformat(dates[0]).date() + timedelta(days=day_idx)
    return datetime(base_date.year, base_date.month, base_date.day, minutes // 60, minutes % 60).isoformat()


def _field_curfew_tick(f: Field, step: int, unlit_curfew_hour: float = 20.5) -> int:
    curfew_min = int(round(float(f.curfew_hour) * 60))
    if not f.has_lights:
        unlit_min = int(round(float(unlit_curfew_hour) * 60))
        curfew_min = min(curfew_min, unlit_min)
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
    start_tick_day = int(round(float(data.config.start_hour) * 60)) // step
    end_tick_day = int(round(float(data.config.end_hour) * 60)) // step

    rname = game.round.strip().lower()
    is_final = rname in ("semifinal", "championship")
    if is_final:
        lighted = [
            f
            for f in data.fields
            if f.is_available and f.has_lights and (not game.division or game.division in f.allowed_divisions)
        ]
        if lighted:
            end_tick_day = max(
                end_tick_day, max(_field_curfew_tick(f, step, data.config.unlit_curfew_hour) for f in lighted)
            )
    windows: List[Tuple[int, int, int]] = []
    if num_days >= 3:
        if rname == "pool_play":
            windows.extend([(0, start_tick_day, end_tick_day), (1, start_tick_day, (14 * 60 + 30) // step)])
        elif rname in ("quarterfinal", "round_of_16", "round_of_32"):
            windows.append((1, (15 * 60) // step, end_tick_day))
        elif rname == "semifinal":
            windows.append((2, start_tick_day, (16 * 60) // step))
        elif rname == "championship":
            windows.append((2, (12 * 60) // step, end_tick_day))
        else:
            windows.extend((d, start_tick_day, end_tick_day) for d in range(num_days))
    elif num_days == 2:
        windows.append((0 if rname == "pool_play" else 1, start_tick_day, end_tick_day))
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
    """Return {team_id: weight}; Stage 2 bracket weights the higher seed 5:1."""
    tids = [tid for tid in (game.team1_id, game.team2_id) if tid is not None and tid in team_by_id]
    if not tids:
        return {}

    def eff_seed(tid: int) -> int:
        return seed_override[tid] if (seed_override and tid in seed_override) else team_by_id[tid].seed

    if stage == "stage2_bracket" and len(tids) == 2:
        s1, s2 = eff_seed(tids[0]), eff_seed(tids[1])
        return {tids[0]: 5, tids[1]: 1} if s1 <= s2 else {tids[1]: 5, tids[0]: 1}

    result: Dict[int, int] = {}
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
) -> List[str]:
    warnings: List[str] = []
    team_games_by_day: Dict[Tuple[int, str], List[Tuple[datetime, datetime, Game]]] = defaultdict(list)
    field_busy: Dict[int, List[Tuple[datetime, datetime, int]]] = defaultdict(list)
    for g in schedule:
        if not g.start_time or g.field_id is None:
            continue
        if g.status.strip().lower() in ("cancelled", "forfeit", "bye", "postponed - tbd"):
            continue
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=g.duration_minutes)
        field_busy[g.field_id].append((st, en, g.id))

    for g in schedule:
        if not g.start_time or g.field_id is None:
            continue
        if g.status.strip().lower() in ("cancelled", "forfeit", "bye", "postponed - tbd"):
            continue
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=g.duration_minutes)
        day_str = st.date().isoformat()
        compat = [
            f for f in field_by_id.values() if f.is_available and (not g.division or g.division in f.allowed_divisions)
        ]
        for tid in (g.team1_id, g.team2_id):
            if tid is None or tid not in team_by_id:
                continue
            t_obj = team_by_id[tid]
            team_games_by_day[(tid, day_str)].append((st, en, g))
            if travel_matrix is not None and compat:
                mins = get_team_drive_minutes(t_obj, g.field_id, travel_matrix, field_by_id=field_by_id)
                cand_pairs = []
                for f in compat:
                    m = get_team_drive_minutes(t_obj, f.id, travel_matrix, field_by_id=field_by_id)
                    if m is None:
                        continue
                    is_free = f.id == g.field_id or all(
                        en <= b_st or st >= b_en for b_st, b_en, b_gid in field_busy.get(f.id, []) if b_gid != g.id
                    )
                    if is_free:
                        cand_pairs.append(m)
                if mins is not None and cand_pairs:
                    best = min(cand_pairs)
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
                warnings.append(f"Complex switch: Team '{t_name}' moves {f1.complex} -> {f2.complex} on {day_str}")

    return warnings


def _check_coach_capacity(
    schedule: List[Game],
    movable_game_ids: Set[int],
    valid_starts_map: Dict[int, List[int]],
    team_by_id: Dict[int, Team],
    weights: OptimizationWeights,
) -> Optional[str]:
    """Fast mathematical upper-bound check catching coaches with more games than available waves."""
    step = weights.slot_step_minutes
    rest_ticks = max(0, math.ceil(weights.min_rest_minutes / step))
    coach_rest_ticks = max(rest_ticks, math.ceil(weights.coach_transit_buffer_minutes / step))

    coach_all_games: Dict[str, List[Game]] = defaultdict(list)
    coach_pool_games: Dict[str, List[Game]] = defaultdict(list)
    coach_teams: Dict[str, Set[int]] = defaultdict(set)

    for g in sorted(schedule, key=lambda x: x.id):
        if g.id not in movable_game_ids or g.id not in valid_starts_map:
            continue
        seen_coaches: Set[str] = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is None or tid not in team_by_id:
                continue
            coach = team_by_id[tid].head_coach
            if not coach:
                continue
            coach_teams[coach].add(tid)
            if coach not in seen_coaches:
                seen_coaches.add(coach)
                coach_all_games[coach].append(g)
                if g.round.strip().lower() == "pool_play":
                    coach_pool_games[coach].append(g)

    def _max_non_overlapping_waves(games: List[Game]) -> int:
        all_ticks = sorted({t for g in games for t in valid_starts_map[g.id]})
        if not all_ticks:
            return 0
        min_block = min(max(1, math.ceil(g.duration_minutes / step)) + coach_rest_ticks for g in games)
        waves = 0
        next_free = -(10**9)
        for tick in all_ticks:
            if tick >= next_free:
                waves += 1
                next_free = tick + min_block
        return waves

    for coach in sorted(coach_all_games):
        pool_games = coach_pool_games.get(coach, [])
        if len(pool_games) > 1:
            max_waves = _max_non_overlapping_waves(pool_games)
            if len(pool_games) > max_waves:
                return (
                    f"Coach '{coach}' has {len(pool_games)} pool_play game(s) across "
                    f"{len(coach_teams[coach])} team(s), exceeding the maximum {max_waves} "
                    "non-overlapping wave(s) available"
                )
        all_games = coach_all_games[coach]
        if len(all_games) > 1:
            max_waves = _max_non_overlapping_waves(all_games)
            if len(all_games) > max_waves:
                return (
                    f"Coach '{coach}' has {len(all_games)} scheduled game(s) across "
                    f"{len(coach_teams[coach])} team(s), exceeding the maximum {max_waves} "
                    "non-overlapping wave(s) available"
                )
    return None


def _prepare_game_domains(
    data: TournamentData,
    schedule: List[Game],
    movable_game_ids: Set[int],
    dates: List[str],
    weights: OptimizationWeights,
    stage: str,
) -> Tuple[Dict[int, List[Field]], Dict[int, List[int]], Optional[str]]:
    step = weights.slot_step_minutes
    compatible_fields: Dict[int, List[Field]] = {}
    valid_starts_map: Dict[int, List[int]] = {}

    for g in sorted(schedule, key=lambda x: x.id):
        if g.id not in movable_game_ids:
            continue
        compat = sorted(
            [f for f in data.fields if f.is_available and (not g.division or g.division in f.allowed_divisions)],
            key=lambda f: f.id,
        )
        if g.round.strip().lower() in ("semifinal", "championship"):
            lighted = [f for f in compat if f.has_lights]
            if lighted:
                compat = lighted
        if not compat:
            return {}, {}, f"Game {g.id} ({g.division}) has no compatible open fields"
        candidates = _candidate_starts_for_game(g, dates, data, weights, stage)
        dur_ticks = max(1, math.ceil(g.duration_minutes / step))
        max_curfew = max(_field_curfew_tick(f, step, data.config.unlit_curfew_hour) for f in compat)
        candidates = [st for st in candidates if (st % TICKS_PER_DAY) + dur_ticks <= max_curfew]
        if not candidates:
            return {}, {}, f"Game {g.id} ({g.round}) has no valid time slots before curfew"
        compatible_fields[g.id] = compat
        valid_starts_map[g.id] = candidates

    team_by_id = {t.id: t for t in data.teams}
    coach_err = _check_coach_capacity(schedule, movable_game_ids, valid_starts_map, team_by_id, weights)
    if coach_err is not None:
        return {}, {}, coach_err

    return compatible_fields, valid_starts_map, None


def _extract_fixed_windows(
    schedule: List[Game],
    movable_game_ids: Set[int],
    team_by_id: Dict[int, Team],
    date_to_idx: Dict[str, int],
    step: int,
    respect_assigned_umpires: bool,
) -> _FixedWindows:
    """Collect locked game windows so historical games never falsely conflict with each other."""
    fw = _FixedWindows(
        fields=defaultdict(list),
        teams=defaultdict(list),
        coaches=defaultdict(list),
        umpires=defaultdict(list),
    )
    for g in schedule:
        if g.id in movable_game_ids:
            continue
        if g.status.strip().lower() not in ("scheduled", "in_progress", "completed", "delayed"):
            continue
        if not g.start_time or g.field_id is None:
            continue
        st = _iso_to_tick(g.start_time, date_to_idx, step)
        dur = max(1, math.ceil(g.duration_minutes / step))
        fw.fields[g.field_id].append((st, st + dur))
        seen_coaches: Set[str] = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                fw.teams[tid].append((st, st + dur))
                coach = team_by_id[tid].head_coach
                if coach and coach not in seen_coaches:
                    seen_coaches.add(coach)
                    fw.coaches[coach].append((st, st + dur))
        if respect_assigned_umpires:
            for uid in set(g.umpire_ids):
                fw.umpires[uid].append((st, st + dur))
    return fw


def _add_disjunctive_fixed(
    model: Any,
    s_tick: Any,
    dur: int,
    pad: int,
    windows: List[Tuple[int, int]],
    prefix: str,
    guard: Optional[Any] = None,
) -> None:
    for idx, (f_st, f_en) in enumerate(windows):
        after = model.NewBoolVar(f"{prefix}_{idx}")
        cond_after = [guard, after] if guard is not None else [after]
        cond_before = [guard, after.Not()] if guard is not None else [after.Not()]
        model.Add(s_tick >= f_en + pad).OnlyEnforceIf(cond_after)
        model.Add(s_tick + dur + pad <= f_st).OnlyEnforceIf(cond_before)


def _add_game_vars_and_hard_constraints(
    model: Any,
    cp_model: Any,
    data: TournamentData,
    schedule: List[Game],
    movable_game_ids: Set[int],
    compatible_fields: Dict[int, List[Field]],
    valid_starts_map: Dict[int, List[int]],
    fixed: _FixedWindows,
    date_to_idx: Dict[str, int],
    travel_matrix: Optional[TravelMatrix],
    weights: OptimizationWeights,
    stage: str,
    seed_override: Optional[Dict[int, int]],
    respect_assigned_umpires: bool,
    max_horizon_tick: int,
) -> _ModelVars:
    step = weights.slot_step_minutes
    buf_ticks = max(0, math.ceil(data.config.buffer_minutes / step))
    rest_ticks = max(0, math.ceil(weights.min_rest_minutes / step))
    coach_rest_ticks = max(rest_ticks, math.ceil(weights.coach_transit_buffer_minutes / step))
    team_by_id = {t.id: t for t in data.teams}
    complex_names = sorted({f.complex or f.name for f in data.fields})
    complex_idx = {name: i for i, name in enumerate(complex_names)}
    top_seed_cutoff = max(1, math.ceil(len(data.teams) * weights.top_seed_fraction))

    mv = _ModelVars(
        start_tick={},
        day={},
        complex={},
        field_id={},
        present={},
        field_intervals=defaultdict(list),
        team_intervals=defaultdict(list),
        coach_intervals=defaultdict(list),
        umpire_intervals=defaultdict(list),
        objective_terms=[],
    )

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

        mv.start_tick[g.id] = s_tick
        mv.day[g.id] = d_var

        # Warm-start hint from existing valid assignment (speeds up Stage 1 significantly)
        if g.start_time:
            cur_tick = _iso_to_tick(g.start_time, date_to_idx, step)
            if cur_tick in candidates:
                model.AddHint(s_tick, cur_tick)
                model.AddHint(s_idx, candidates.index(cur_tick))

        # Field assignment + curfew + field no-overlap
        compat = compatible_fields[g.id]
        f_bools, c_terms, fi_terms = [], [], []
        for f in compat:
            b = model.NewBoolVar(f"p_{g.id}_{f.id}")
            mv.present[(g.id, f.id)] = b
            f_bools.append(b)
            c_terms.append(complex_idx[f.complex or f.name] * b)
            fi_terms.append(f.id * b)
            if g.field_id == f.id:
                model.AddHint(b, 1)

            model.Add(ind_var + dur <= _field_curfew_tick(f, step, data.config.unlit_curfew_hour)).OnlyEnforceIf(b)
            end_buf = model.NewIntVar(0, max_horizon_tick, f"eb_{g.id}_{f.id}")
            mv.field_intervals[f.id].append(
                model.NewOptionalIntervalVar(s_tick, dur + buf_ticks, end_buf, b, f"iv_f_{g.id}_{f.id}")
            )
            _add_disjunctive_fixed(
                model, s_tick, dur, buf_ticks, fixed.fields.get(f.id, []), f"af_{g.id}_{f.id}", guard=b
            )

        model.AddExactlyOne(f_bools)

        c_var = model.NewIntVar(0, max(0, len(complex_names) - 1), f"cmp_{g.id}")
        model.Add(c_var == sum(c_terms))
        mv.complex[g.id] = c_var

        fi_var = model.NewIntVar(min(f.id for f in compat), max(f.id for f in compat), f"fid_{g.id}")
        model.Add(fi_var == sum(fi_terms))
        mv.field_id[g.id] = fi_var

        # Team & linked-coach no-overlap intervals
        seen_coaches: Set[str] = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                end_rest = model.NewIntVar(0, max_horizon_tick, f"er_{g.id}_{tid}")
                mv.team_intervals[tid].append(
                    model.NewIntervalVar(s_tick, dur + rest_ticks, end_rest, f"iv_t_{g.id}_{tid}")
                )
                _add_disjunctive_fixed(model, s_tick, dur, rest_ticks, fixed.teams.get(tid, []), f"at_{g.id}_{tid}")
                coach = team_by_id[tid].head_coach
                if coach and coach not in seen_coaches:
                    seen_coaches.add(coach)
                    end_crest = model.NewIntVar(0, max_horizon_tick, f"ec_{g.id}_{coach}")
                    mv.coach_intervals[coach].append(
                        model.NewIntervalVar(s_tick, dur + coach_rest_ticks, end_crest, f"iv_c_{g.id}_{coach}")
                    )
                    _add_disjunctive_fixed(
                        model, s_tick, dur, coach_rest_ticks, fixed.coaches.get(coach, []), f"ac_{g.id}_{coach}"
                    )

        # Opt-in assigned umpire no-overlap (deferred full dynamic assignment to Issue #5)
        if respect_assigned_umpires:
            for uid in set(g.umpire_ids):
                end_urest = model.NewIntVar(0, max_horizon_tick, f"eu_{g.id}_{uid}")
                mv.umpire_intervals[uid].append(
                    model.NewIntervalVar(s_tick, dur + buf_ticks, end_urest, f"iv_u_{g.id}_{uid}")
                )
                _add_disjunctive_fixed(model, s_tick, dur, buf_ticks, fixed.umpires.get(uid, []), f"au_{g.id}_{uid}")

        # --- Per-game objective terms: Time > Travel > Other ---
        t_weights = _game_team_weights(g, team_by_id, top_seed_cutoff, seed_override, stage)
        game_weight = (
            sum(t_weights.values())
            if t_weights
            else (3 if g.round in ("quarterfinal", "semifinal", "championship") else 1)
        )

        tier_costs = [
            _time_tier_cost((t % TICKS_PER_DAY) * step // 60, data, weights) * game_weight for t in candidates
        ]
        tc_var = model.NewIntVar(0, max(tier_costs) if tier_costs else 0, f"tc_{g.id}")
        model.AddElement(s_idx, tier_costs, tc_var)
        mv.objective_terms.append(tc_var)

        if travel_matrix is not None and t_weights:
            compat_by_id = {f.id: f for f in compat}
            for tid, tw in t_weights.items():
                t_obj = team_by_id[tid]
                field_mins = {
                    f.id: get_team_drive_minutes(t_obj, f.id, travel_matrix, field_by_id=compat_by_id) for f in compat
                }
                valid_mins = [m for m in field_mins.values() if m is not None]
                if not valid_mins:
                    continue
                best_mins = min(valid_mins)
                for f in compat:
                    mins = field_mins[f.id]
                    if mins is None:
                        continue
                    travel_cost = int(round(mins * weights.travel_per_minute * tw))
                    regret = max(0.0, mins - best_mins - weights.travel_regret_cap_minutes)
                    regret_cost = int(round(regret * weights.travel_regret_penalty_per_min))
                    if travel_cost + regret_cost > 0:
                        mv.objective_terms.append((travel_cost + regret_cost) * mv.present[(g.id, f.id)])

        surface_weight = game_weight
        if g.round in ("semifinal", "championship"):
            surface_weight = max(surface_weight, 6)
        elif g.round == "quarterfinal" and g.team1_id is None:
            ph = g.team1_placeholder or ""
            surface_weight = 4 if ("Seed #1" in ph or "Seed #2" in ph) else 2
        for f in compat:
            if f.surface.strip().lower() != "turf":
                mv.objective_terms.append(weights.grass_field_penalty * surface_weight * mv.present[(g.id, f.id)])

    for iv_map in (mv.field_intervals, mv.team_intervals, mv.coach_intervals, mv.umpire_intervals):
        for _k, ivs in sorted(iv_map.items(), key=lambda kv: str(kv[0])):
            if len(ivs) > 1:
                model.AddNoOverlap(ivs)

    return mv


def _add_bracket_precedence(
    model: Any,
    schedule: List[Game],
    movable_game_ids: Set[int],
    mv: _ModelVars,
    date_to_idx: Dict[str, int],
    weights: OptimizationWeights,
    stage: str,
) -> None:
    step = weights.slot_step_minutes
    rest_ticks = max(0, math.ceil(weights.min_rest_minutes / step))
    game_by_id = {g.id: g for g in schedule}

    for g in schedule:
        if g.id not in movable_game_ids:
            continue
        for feeder_id in (g.feeder_game1_id, g.feeder_game2_id):
            if feeder_id is None or feeder_id not in game_by_id:
                continue
            fg = game_by_id[feeder_id]
            fg_dur = max(1, math.ceil(fg.duration_minutes / step))
            if feeder_id in mv.start_tick:
                model.Add(mv.start_tick[g.id] >= mv.start_tick[feeder_id] + fg_dur + rest_ticks)
            elif fg.start_time:
                fg_start = _iso_to_tick(fg.start_time, date_to_idx, step)
                model.Add(mv.start_tick[g.id] >= fg_start + fg_dur + rest_ticks)

            if stage == "stage2_bracket" and feeder_id in mv.complex and g.id in mv.complex:
                same_c = model.NewBoolVar(f"bsame_{feeder_id}_{g.id}")
                model.Add(mv.complex[g.id] == mv.complex[feeder_id]).OnlyEnforceIf(same_c)
                model.Add(mv.complex[g.id] != mv.complex[feeder_id]).OnlyEnforceIf(same_c.Not())
                mv.objective_terms.append(weights.higher_seed_stickiness_penalty * 2 * same_c.Not())


def _add_team_pairwise_penalties(
    model: Any,
    schedule: List[Game],
    movable_game_ids: Set[int],
    team_by_id: Dict[int, Team],
    top_seed_team_ids: Set[int],
    num_days: int,
    mv: _ModelVars,
    weights: OptimizationWeights,
) -> None:
    step = weights.slot_step_minutes
    gap_thresh = 180 // step
    games_by_team: Dict[int, List[Game]] = defaultdict(list)
    for g in schedule:
        if g.id not in movable_game_ids:
            continue
        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                games_by_team[tid].append(g)

    for tid, t_games in sorted(games_by_team.items()):
        if len(t_games) < 2:
            continue
        is_top = tid in top_seed_team_ids
        ordered = sorted(t_games, key=lambda g: g.id)

        if len(ordered) >= 3:
            for d_idx in range(num_days):
                on_day = []
                for g in ordered:
                    b_day = model.NewBoolVar(f"od_{tid}_{g.id}_{d_idx}")
                    model.Add(mv.day[g.id] == d_idx).OnlyEnforceIf(b_day)
                    model.Add(mv.day[g.id] != d_idx).OnlyEnforceIf(b_day.Not())
                    on_day.append(b_day)
                excess = model.NewIntVar(0, len(ordered), f"ex_{tid}_{d_idx}")
                model.Add(excess >= sum(on_day) - 2)
                mv.objective_terms.append(weights.max_daily_games_penalty * excess)

        for i in range(len(ordered)):
            g1 = ordered[i]
            dur1 = max(1, math.ceil(g1.duration_minutes / step))
            for j in range(i + 1, len(ordered)):
                g2 = ordered[j]
                dur2 = max(1, math.ceil(g2.duration_minutes / step))

                same_day = model.NewBoolVar(f"sd_{tid}_{g1.id}_{g2.id}")
                model.Add(mv.day[g1.id] == mv.day[g2.id]).OnlyEnforceIf(same_day)
                model.Add(mv.day[g1.id] != mv.day[g2.id]).OnlyEnforceIf(same_day.Not())

                diff_cmp = model.NewBoolVar(f"dc_{tid}_{g1.id}_{g2.id}")
                model.Add(mv.complex[g1.id] != mv.complex[g2.id]).OnlyEnforceIf(diff_cmp)
                model.Add(mv.complex[g1.id] == mv.complex[g2.id]).OnlyEnforceIf(diff_cmp.Not())

                sd_dc = model.NewBoolVar(f"sddc_{tid}_{g1.id}_{g2.id}")
                model.AddBoolAnd([same_day, diff_cmp]).OnlyEnforceIf(sd_dc)
                model.AddBoolOr([same_day.Not(), diff_cmp.Not()]).OnlyEnforceIf(sd_dc.Not())
                mv.objective_terms.append(weights.complex_switch_penalty * sd_dc)

                if is_top:
                    mv.objective_terms.append(weights.higher_seed_stickiness_penalty * diff_cmp)
                    diff_fld = model.NewBoolVar(f"df_{tid}_{g1.id}_{g2.id}")
                    model.Add(mv.field_id[g1.id] != mv.field_id[g2.id]).OnlyEnforceIf(diff_fld)
                    model.Add(mv.field_id[g1.id] == mv.field_id[g2.id]).OnlyEnforceIf(diff_fld.Not())
                    sd_df = model.NewBoolVar(f"sddf_{tid}_{g1.id}_{g2.id}")
                    model.AddBoolAnd([same_day, diff_fld]).OnlyEnforceIf(sd_df)
                    model.AddBoolOr([same_day.Not(), diff_fld.Not()]).OnlyEnforceIf(sd_df.Not())
                    mv.objective_terms.append(weights.higher_seed_same_field_bonus * sd_df)

                g1_before = model.NewBoolVar(f"bef_{tid}_{g1.id}_{g2.id}")
                model.Add(mv.start_tick[g1.id] <= mv.start_tick[g2.id]).OnlyEnforceIf(g1_before)
                model.Add(mv.start_tick[g1.id] > mv.start_tick[g2.id]).OnlyEnforceIf(g1_before.Not())

                dead_gap = model.NewBoolVar(f"dg_{tid}_{g1.id}_{g2.id}")
                model.Add(mv.start_tick[g2.id] - mv.start_tick[g1.id] - dur1 <= gap_thresh).OnlyEnforceIf(
                    [same_day, g1_before, dead_gap.Not()]
                )
                model.Add(mv.start_tick[g1.id] - mv.start_tick[g2.id] - dur2 <= gap_thresh).OnlyEnforceIf(
                    [same_day, g1_before.Not(), dead_gap.Not()]
                )
                mv.objective_terms.append(weights.dead_gap_penalty * (2 if is_top else 1) * dead_gap)


def _extract_solution(
    solver: Any,
    cp_model: Any,
    status_code: int,
    elapsed: float,
    stage: str,
    schedule: List[Game],
    movable_game_ids: Set[int],
    compatible_fields: Dict[int, List[Field]],
    mv: _ModelVars,
    dates: List[str],
    data: TournamentData,
    travel_matrix: Optional[TravelMatrix],
    weights: OptimizationWeights,
) -> ScheduleOptimizationResult:
    status_map = {
        cp_model.OPTIMAL: "OPTIMAL",
        cp_model.FEASIBLE: "FEASIBLE",
        cp_model.INFEASIBLE: "INFEASIBLE",
        cp_model.MODEL_INVALID: "MODEL_INVALID",
        cp_model.UNKNOWN: "TIMEOUT",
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
        g.start_time = _tick_to_iso(solver.Value(mv.start_tick[g.id]), dates, weights.slot_step_minutes)
        for f in compatible_fields[g.id]:
            if solver.Value(mv.present[(g.id, f.id)]) == 1:
                g.field_id = f.id
                break

    warnings = _collect_soft_warnings(
        schedule=schedule,
        field_by_id={f.id: f for f in data.fields},
        team_by_id={t.id: t for t in data.teams},
        travel_matrix=travel_matrix,
        weights=weights,
    )
    obj_val = float(solver.ObjectiveValue())
    best_bound = float(solver.BestObjectiveBound())
    gap_pct = 0.0 if obj_val <= 0.0 else round(max(0.0, (obj_val - best_bound) / max(abs(obj_val), 1e-9)) * 100.0, 2)
    return ScheduleOptimizationResult(
        stage=stage,
        status=status_str,
        solve_seconds=elapsed,
        objective_value=obj_val,
        schedule=schedule,
        soft_warnings=warnings,
        diagnostics={
            "movable_games": len(movable_game_ids),
            "total_games": len(schedule),
            "num_booleans": solver.NumBooleans(),
            "num_branches": solver.NumBranches(),
            "best_objective_bound": round(best_bound, 2),
            "optimality_gap_pct": gap_pct,
        },
    )


def _solve_schedule(
    data: TournamentData,
    schedule: List[Game],
    movable_game_ids: Set[int],
    stage: str,
    weights: OptimizationWeights,
    time_limit_s: float,
    seed_override: Optional[Dict[int, int]] = None,
    respect_assigned_umpires: bool = False,
    max_deterministic_time: Optional[float] = None,
) -> ScheduleOptimizationResult:
    from ortools.sat.python import cp_model

    if weights.slot_step_minutes <= 0:
        raise ValueError(f"slot_step_minutes must be > 0, got {weights.slot_step_minutes}")
    if float(time_limit_s) <= 0:
        raise ValueError(f"time_limit_s must be > 0, got {time_limit_s}")
    if max_deterministic_time is not None and float(max_deterministic_time) <= 0:
        raise ValueError(f"max_deterministic_time must be > 0, got {max_deterministic_time}")

    t0 = time.perf_counter()
    dates = _resolve_dates(data)
    date_to_idx = {d: i for i, d in enumerate(dates)}
    team_by_id = {t.id: t for t in data.teams}
    travel_matrix = ensure_travel_matrix(data)

    compatible_fields, valid_starts_map, err = _prepare_game_domains(
        data, schedule, movable_game_ids, dates, weights, stage
    )
    if err is not None:
        return ScheduleOptimizationResult(
            stage=stage,
            status="INFEASIBLE",
            solve_seconds=round(time.perf_counter() - t0, 4),
            objective_value=None,
            schedule=schedule,
            diagnostics={"reason": err},
        )

    top_seed_cutoff = max(1, math.ceil(len(data.teams) * weights.top_seed_fraction))
    top_seed_team_ids = (
        {tid for tid, s in seed_override.items() if s <= max(4, top_seed_cutoff)}
        if seed_override
        else {t.id for t in data.teams if t.seed <= top_seed_cutoff}
    )

    model = cp_model.CpModel()
    fixed = _extract_fixed_windows(
        schedule, movable_game_ids, team_by_id, date_to_idx, weights.slot_step_minutes, respect_assigned_umpires
    )
    mv = _add_game_vars_and_hard_constraints(
        model=model,
        cp_model=cp_model,
        data=data,
        schedule=schedule,
        movable_game_ids=movable_game_ids,
        compatible_fields=compatible_fields,
        valid_starts_map=valid_starts_map,
        fixed=fixed,
        date_to_idx=date_to_idx,
        travel_matrix=travel_matrix,
        weights=weights,
        stage=stage,
        seed_override=seed_override,
        respect_assigned_umpires=respect_assigned_umpires,
        max_horizon_tick=(len(dates) + 1) * TICKS_PER_DAY,
    )
    _add_bracket_precedence(model, schedule, movable_game_ids, mv, date_to_idx, weights, stage)
    _add_team_pairwise_penalties(
        model, schedule, movable_game_ids, team_by_id, top_seed_team_ids, len(dates), mv, weights
    )

    if mv.objective_terms:
        model.Minimize(sum(mv.objective_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.25, float(time_limit_s) - 0.35)
    if max_deterministic_time is not None:
        solver.parameters.max_deterministic_time = float(max_deterministic_time)
    solver.parameters.num_search_workers = 4
    solver.parameters.interleave_search = True
    solver.parameters.random_seed = 13

    status_code = solver.Solve(model)
    elapsed = round(time.perf_counter() - t0, 4)
    return _extract_solution(
        solver,
        cp_model,
        status_code,
        elapsed,
        stage,
        schedule,
        movable_game_ids,
        compatible_fields,
        mv,
        dates,
        data,
        travel_matrix,
        weights,
    )


def _resolve_solve_profile(
    solve_mode: Optional[str],
    weights: Optional[OptimizationWeights],
    time_limit_s: float,
) -> Tuple[OptimizationWeights, float]:
    """Resolve optional `solve_mode` ('interactive' | 'publish') without breaking callers."""
    if solve_mode == "publish":
        w = weights or OptimizationWeights(start_stride_minutes=15)
        return w, max(float(time_limit_s), 30.0)
    if solve_mode == "interactive":
        w = weights or OptimizationWeights(start_stride_minutes=30)
        return w, min(float(time_limit_s), 5.0)
    if solve_mode is not None:
        raise ValueError(f"Unknown solve_mode '{solve_mode}'. Expected 'interactive', 'publish', or None")
    return weights or OptimizationWeights(), float(time_limit_s)


def _finalize_stage_umpires(
    data: TournamentData,
    result: ScheduleOptimizationResult,
    movable: Set[int],
    w: OptimizationWeights,
    respect_assigned_umpires: bool,
    assign_umpire_triads: bool,
) -> None:
    """Reassign umpires when requested, or clear stale pre-assigned IDs on moved slots."""
    if result.status not in ("OPTIMAL", "FEASIBLE"):
        return
    if assign_umpire_triads and data.umpires:
        from diamondops.umpires import assign_umpires

        ump_res = assign_umpires(data, schedule=result.schedule, transit_buffer_minutes=w.coach_transit_buffer_minutes)
        result.diagnostics["umpire_assignment"] = {
            "status": ump_res.status,
            "assigned_slots": ump_res.assigned_slots,
            "required_slots": ump_res.required_slots,
            "unassigned_slots": ump_res.unassigned_slots,
            "home_complex_rate": ump_res.home_complex_rate,
            "max_daily_load": ump_res.max_daily_load,
            "solve_seconds": ump_res.solve_seconds,
        }
        if ump_res.status in ("OPTIMAL", "FEASIBLE"):
            result.schedule = ump_res.schedule
            result.soft_warnings.extend(ump_res.warnings)
        elif not respect_assigned_umpires:
            for g in result.schedule:
                if g.id in movable:
                    g.umpire_ids = []
            result.soft_warnings.append(
                f"Umpire assignment did not converge ({ump_res.status}); cleared stale umpire_ids on movable games"
            )
    elif not respect_assigned_umpires:
        for g in result.schedule:
            if g.id in movable:
                g.umpire_ids = []


def optimize_stage1(
    data: TournamentData,
    weights: Optional[OptimizationWeights] = None,
    time_limit_s: float = 5.0,
    respect_assigned_umpires: bool = False,
    assign_umpire_triads: bool = False,
    solve_mode: Optional[str] = None,
    max_deterministic_time: Optional[float] = None,
) -> ScheduleOptimizationResult:
    """Stage 1 (pre-tournament): optimize pool play and pre-allocate bracket seed paths."""
    w, eff_limit = _resolve_solve_profile(solve_mode, weights, time_limit_s)
    schedule = sorted(copy.deepcopy(data.schedule), key=lambda g: g.id)
    movable = {g.id for g in schedule if g.status.strip().lower() in ("scheduled", "delayed")}
    result = _solve_schedule(
        data=data,
        schedule=schedule,
        movable_game_ids=movable,
        stage="stage1",
        weights=w,
        time_limit_s=eff_limit,
        respect_assigned_umpires=respect_assigned_umpires,
        max_deterministic_time=max_deterministic_time,
    )
    if result.status == "TIMEOUT" and w.start_stride_minutes < 30:
        coarse_w = copy.deepcopy(w)
        coarse_w.start_stride_minutes = 30
        retry = _solve_schedule(
            data=data,
            schedule=sorted(copy.deepcopy(data.schedule), key=lambda g: g.id),
            movable_game_ids=movable,
            stage="stage1",
            weights=coarse_w,
            time_limit_s=max(5.0, eff_limit),
            respect_assigned_umpires=respect_assigned_umpires,
            max_deterministic_time=max_deterministic_time,
        )
        retry.diagnostics["retried_coarse_stride"] = True
        result = retry
    _finalize_stage_umpires(data, result, movable, w, respect_assigned_umpires, assign_umpire_triads)
    return result


def optimize_stage2_bracket(
    data: TournamentData,
    bracket: BracketSeedingResult,
    weights: Optional[OptimizationWeights] = None,
    time_limit_s: float = 5.0,
    respect_assigned_umpires: bool = False,
    assign_umpire_triads: bool = False,
    solve_mode: Optional[str] = None,
) -> ScheduleOptimizationResult:
    """Stage 2 (post-pool live re-solve): lock pool play and optimize seeded bracket games."""
    w, eff_limit = _resolve_solve_profile(solve_mode, weights, time_limit_s)
    schedule = sorted(copy.deepcopy(data.schedule), key=lambda g: g.id)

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
    result = _solve_schedule(
        data=data,
        schedule=schedule,
        movable_game_ids=movable,
        stage="stage2_bracket",
        weights=w,
        time_limit_s=eff_limit,
        seed_override=seed_override,
        respect_assigned_umpires=respect_assigned_umpires,
    )
    _finalize_stage_umpires(data, result, movable, w, respect_assigned_umpires, assign_umpire_triads)
    return result
