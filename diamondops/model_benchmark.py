from __future__ import annotations

import argparse
import copy
import json
import math
import random
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from diamondops.loader import load_tournament
from diamondops.models import (
    Field,
    Game,
    Hotel,
    Team,
    TournamentConfig,
    TournamentData,
    TravelMatrix,
    Umpire,
)
from diamondops.offline import (
    _apply_disruption_events,
    _build_disruption_candidates,
    _classify_games,
    _effective_curfew_tick,
    resolve_disruption,
)
from diamondops.report import evaluate_schedule_metrics
from diamondops.scheduler import (
    TICKS_PER_DAY,
    OptimizationWeights,
    _candidate_starts_for_game,
    _field_curfew_tick,
    _game_team_weights,
    _iso_to_tick,
    _resolve_dates,
    _tick_to_iso,
    _time_tier_cost,
    optimize_stage1,
)
from diamondops.travel import build_travel_matrix, ensure_travel_matrix, get_team_drive_minutes
from diamondops.validator import validate_tournament

DEFAULT_NOW_BY_SCENARIO = {
    "bad_storms": "2026-07-17T13:00:00",
    "holdout_des_moines_storm_24": "2026-07-31T13:30:00",
}


def _game_compat_fields(data: TournamentData, game: Game) -> List[Field]:
    compat = [f for f in data.fields if f.is_available and (not game.division or game.division in f.allowed_divisions)]
    if game.round.strip().lower() in ("semifinal", "championship"):
        lighted = [f for f in compat if f.has_lights]
        if lighted:
            compat = lighted
    return compat


def score_schedule_objective(
    data: TournamentData,
    schedule: Sequence[Game],
    weights: Optional[OptimizationWeights] = None,
    movable_game_ids: Optional[Set[int]] = None,
) -> int:
    """Compute the exact Stage 1 CP-SAT objective value for any candidate schedule."""
    w = weights or OptimizationWeights()
    step = w.slot_step_minutes
    dates = _resolve_dates(data)
    date_to_idx = {d: i for i, d in enumerate(dates)}
    field_by_id = {f.id: f for f in data.fields}
    team_by_id = {t.id: t for t in data.teams}
    travel_matrix = ensure_travel_matrix(data)
    top_cutoff = max(1, math.ceil(len(data.teams) * w.top_seed_fraction))
    top_ids = {t.id for t in data.teams if t.seed <= top_cutoff}

    movable = (
        movable_game_ids
        if movable_game_ids is not None
        else {g.id for g in schedule if g.status.strip().lower() in ("scheduled", "delayed", "postponed - tbd")}
    )

    total = 0
    games_by_team: Dict[int, List[Tuple[Game, int, int, str]]] = defaultdict(list)

    for g in schedule:
        if g.id not in movable:
            continue
        if g.status.strip().lower() == "postponed - tbd" or not g.start_time or g.field_id is None:
            has_top_seed = any(
                tid in team_by_id and team_by_id[tid].seed <= top_cutoff for tid in (g.team1_id, g.team2_id)
            )
            total += 50000 + (8000 if has_top_seed else 0) + (5000 if g.round != "pool_play" else 0)
            continue
        f_obj = field_by_id.get(g.field_id)
        if f_obj is None:
            continue

        tick = _iso_to_tick(g.start_time, date_to_idx, step)
        day_idx = tick // TICKS_PER_DAY
        hour = ((tick % TICKS_PER_DAY) * step) // 60
        cmp_name = f_obj.complex or f_obj.name

        t_weights = _game_team_weights(g, team_by_id, top_cutoff, None, "stage1")
        game_weight = (
            sum(t_weights.values())
            if t_weights
            else (3 if g.round in ("quarterfinal", "semifinal", "championship") else 1)
        )

        # 1. Time tier cost
        total += _time_tier_cost(hour, data, w) * game_weight

        # 2. Travel + regret cost
        compat = _game_compat_fields(data, g)
        compat_by_id = {f.id: f for f in compat}
        if travel_matrix is not None and t_weights and compat:
            for tid, tw in t_weights.items():
                t_obj = team_by_id[tid]
                mins = get_team_drive_minutes(t_obj, g.field_id, travel_matrix, field_by_id=compat_by_id)
                cand_mins = [
                    m
                    for m in (
                        get_team_drive_minutes(t_obj, f.id, travel_matrix, field_by_id=compat_by_id) for f in compat
                    )
                    if m is not None
                ]
                if mins is not None and cand_mins:
                    best_mins = min(cand_mins)
                    travel_cost = int(round(mins * w.travel_per_minute * tw))
                    regret = max(0.0, mins - best_mins - w.travel_regret_cap_minutes)
                    regret_cost = int(round(regret * w.travel_regret_penalty_per_min))
                    total += travel_cost + regret_cost

        # 3. Grass surface cost
        surface_weight = game_weight
        if g.round in ("semifinal", "championship"):
            surface_weight = max(surface_weight, 6)
        elif g.round == "quarterfinal" and g.team1_id is None:
            ph = g.team1_placeholder or ""
            surface_weight = 4 if ("Seed #1" in ph or "Seed #2" in ph) else 2
        if f_obj.surface.strip().lower() != "turf":
            total += w.grass_field_penalty * surface_weight

        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                games_by_team[tid].append((g, tick, day_idx, cmp_name))

    # 4. Pairwise team penalties & daily load
    gap_thresh = 180 // step
    for tid, items in games_by_team.items():
        if len(items) < 2:
            continue
        is_top = tid in top_ids
        ordered = sorted(items, key=lambda x: x[0].id)

        if len(ordered) >= 3:
            day_counts: Dict[int, int] = defaultdict(int)
            for _g, _tk, d_idx, _c in ordered:
                day_counts[d_idx] += 1
            for cnt in day_counts.values():
                if cnt > 2:
                    total += w.max_daily_games_penalty * (cnt - 2)

        for i in range(len(ordered)):
            g1, t1, d1, c1 = ordered[i]
            dur1 = max(1, math.ceil(g1.duration_minutes / step))
            for j in range(i + 1, len(ordered)):
                g2, t2, d2, c2 = ordered[j]
                dur2 = max(1, math.ceil(g2.duration_minutes / step))
                same_day = d1 == d2
                diff_cmp = c1 != c2

                if same_day and diff_cmp:
                    total += w.complex_switch_penalty
                if is_top:
                    if diff_cmp:
                        total += w.higher_seed_stickiness_penalty
                    if same_day and g1.field_id != g2.field_id:
                        total += w.higher_seed_same_field_bonus
                if same_day:
                    gap = (t2 - t1 - dur1) if t1 <= t2 else (t1 - t2 - dur2)
                    if gap > gap_thresh:
                        total += w.dead_gap_penalty * (2 if is_top else 1)

    return int(total)


def score_disruption_objective(
    orig_data: TournamentData,
    updated_schedule: Sequence[Game],
    now: str,
    preset: str = "minimal_churn",
    delay_minutes: int = 0,
    movable_game_ids: Optional[Set[int]] = None,
) -> int:
    """Compute the exact disruption CP-SAT objective value for any candidate recovery schedule."""
    w = OptimizationWeights()
    step = w.slot_step_minutes
    dates = _resolve_dates(orig_data)
    date_to_idx = {d: i for i, d in enumerate(dates)}
    field_by_id = {f.id: f for f in orig_data.fields}
    team_by_id = {t.id: t for t in orig_data.teams}
    travel_matrix = ensure_travel_matrix(orig_data)
    top_cutoff = max(1, math.ceil(len(orig_data.teams) * w.top_seed_fraction))
    delay_ticks = max(0, math.ceil(int(delay_minutes) / step))
    orig_by_id = {g.id: g for g in orig_data.schedule}

    if movable_game_ids is None:
        mov, _, _, _ = _classify_games(
            copy.deepcopy(orig_data), datetime.fromisoformat(now), int(delay_minutes), preset
        )
    else:
        mov = movable_game_ids

    total = 0
    for g in updated_schedule:
        if g.id not in mov:
            continue
        has_top_seed = any(tid in team_by_id and team_by_id[tid].seed <= top_cutoff for tid in (g.team1_id, g.team2_id))
        if g.status.strip().lower() == "postponed - tbd" or not g.start_time or g.field_id is None:
            total += 50000 + (8000 if has_top_seed else 0) + (5000 if g.round != "pool_play" else 0)
            continue

        og = orig_by_id[g.id]
        orig_tick = (
            _iso_to_tick(og.start_time, date_to_idx, step) if og.start_time else _iso_to_tick(now, date_to_idx, step)
        )
        t = _iso_to_tick(g.start_time, date_to_idx, step)
        tier = _time_tier_cost((t % TICKS_PER_DAY) * step // 60, orig_data, w)
        day_shift = max(0, (t // TICKS_PER_DAY) - (orig_tick // TICKS_PER_DAY))
        tick_shift = abs(t - (orig_tick + delay_ticks))
        if preset == "protect_top_seeds" and has_top_seed:
            total += tier * 6 + day_shift * 900 + tick_shift * 15
        elif preset == "protect_top_seeds":
            total += tier + day_shift * 400 + tick_shift * 4
        elif preset == "compress_and_extend":
            total += tier + day_shift * 2500 + tick_shift * 12
        else:
            total += tier + day_shift * 1200 + tick_shift * 20

        f_obj = field_by_id.get(g.field_id)
        orig_f = field_by_id.get(og.field_id) if og.field_id is not None else None
        if f_obj is not None:
            if travel_matrix is not None:
                for tid in (g.team1_id, g.team2_id):
                    if tid is None or tid not in team_by_id:
                        continue
                    tw = 5 if (preset == "protect_top_seeds" and team_by_id[tid].seed <= top_cutoff) else 1
                    mins = get_team_drive_minutes(team_by_id[tid], f_obj.id, travel_matrix, field_by_id=field_by_id)
                    if mins is not None:
                        total += int(round(mins * w.travel_per_minute * tw))
            if f_obj.surface.strip().lower() != "turf":
                total += 600 if (preset == "protect_top_seeds" and has_top_seed) else 50
            if orig_f is not None and f_obj.id != orig_f.id:
                same_cmp = bool(orig_f.complex and f_obj.complex == orig_f.complex)
                if preset == "minimal_churn":
                    total += 200 if same_cmp else 600
                elif preset == "protect_top_seeds" and has_top_seed:
                    total += 500 if same_cmp else 1800
                elif preset == "protect_top_seeds":
                    total += 10 if same_cmp else 40
                else:
                    total += 150 if same_cmp else 400

    return int(total)


def _overlaps_pad(a_st: int, a_en: int, b_st: int, b_en: int, pad: int) -> bool:
    return a_st < b_en + pad and b_st < a_en + pad


class _ResourceState:
    """Fast tick-interval tracker for greedy & simulated annealing feasibility checks."""

    def __init__(self, team_by_id: Dict[int, Team], buf_ticks: int, rest_ticks: int) -> None:
        self.team_by_id = team_by_id
        self.buf_ticks = buf_ticks
        self.rest_ticks = rest_ticks
        self.field_map: Dict[int, List[Tuple[int, int, int]]] = defaultdict(list)
        self.team_map: Dict[int, List[Tuple[int, int, int]]] = defaultdict(list)
        self.coach_map: Dict[str, List[Tuple[int, int, int]]] = defaultdict(list)
        self.umpire_map: Dict[int, List[Tuple[int, int, int]]] = defaultdict(list)
        self.placements: Dict[int, Tuple[int, int, int]] = {}  # gid -> (start_tick, dur_ticks, field_id)

    def add(self, g: Game, start_tick: int, dur_ticks: int, field_id: int) -> None:
        en = start_tick + dur_ticks
        self.placements[g.id] = (start_tick, dur_ticks, field_id)
        self.field_map[field_id].append((g.id, start_tick, en))
        seen_coaches: Set[str] = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is None or tid not in self.team_by_id:
                continue
            self.team_map[tid].append((g.id, start_tick, en))
            coach = self.team_by_id[tid].head_coach
            if coach and coach not in seen_coaches:
                seen_coaches.add(coach)
                self.coach_map[coach].append((g.id, start_tick, en))
        for uid in set(g.umpire_ids):
            self.umpire_map[uid].append((g.id, start_tick, en))

    def remove(self, g: Game) -> None:
        prev = self.placements.pop(g.id, None)
        if prev is None:
            return
        _st, _dur, fid = prev
        self.field_map[fid] = [x for x in self.field_map[fid] if x[0] != g.id]
        seen_coaches: Set[str] = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is None or tid not in self.team_by_id:
                continue
            self.team_map[tid] = [x for x in self.team_map[tid] if x[0] != g.id]
            coach = self.team_by_id[tid].head_coach
            if coach and coach not in seen_coaches:
                seen_coaches.add(coach)
                self.coach_map[coach] = [x for x in self.coach_map[coach] if x[0] != g.id]
        for uid in set(g.umpire_ids):
            self.umpire_map[uid] = [x for x in self.umpire_map[uid] if x[0] != g.id]

    def can_place(
        self,
        g: Game,
        start_tick: int,
        dur_ticks: int,
        field_id: int,
        game_by_id: Dict[int, Game],
        child_by_feeder: Dict[int, List[Game]],
        ignore_ids: Optional[Set[int]] = None,
    ) -> bool:
        en = start_tick + dur_ticks
        skip = ignore_ids or set()
        for gid, ost, oen in self.field_map[field_id]:
            if gid != g.id and gid not in skip and _overlaps_pad(start_tick, en, ost, oen, self.buf_ticks):
                return False
        seen_coaches: Set[str] = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is None or tid not in self.team_by_id:
                continue
            for gid, ost, oen in self.team_map[tid]:
                if gid != g.id and gid not in skip and _overlaps_pad(start_tick, en, ost, oen, self.rest_ticks):
                    return False
            coach = self.team_by_id[tid].head_coach
            if coach and coach not in seen_coaches:
                seen_coaches.add(coach)
                for gid, ost, oen in self.coach_map[coach]:
                    if gid != g.id and gid not in skip and _overlaps_pad(start_tick, en, ost, oen, self.rest_ticks):
                        return False
        for uid in set(g.umpire_ids):
            for gid, ost, oen in self.umpire_map[uid]:
                if gid != g.id and gid not in skip and _overlaps_pad(start_tick, en, ost, oen, self.buf_ticks):
                    return False
        # Bracket feeder precedence
        for fid in (g.feeder_game1_id, g.feeder_game2_id):
            if fid is not None and fid in self.placements and fid not in skip:
                fst, fdur, _ = self.placements[fid]
                if start_tick < fst + fdur + self.rest_ticks:
                    return False
        for cg in child_by_feeder.get(g.id, []):
            if cg.id in self.placements and cg.id not in skip:
                cst, _cdur, _ = self.placements[cg.id]
                if cst < en + self.rest_ticks:
                    return False
        return True


def _prepare_heuristic_context(
    data: TournamentData,
    mode: str,
    now: Optional[str],
    preset: str,
    delay_minutes: int,
    closed_field_ids: Optional[Sequence[int]],
    withdrawn_team_ids: Optional[Sequence[int]],
    weights: OptimizationWeights,
) -> Tuple[
    TournamentData,
    List[str],
    Dict[int, List[Field]],
    Dict[int, List[int]],
    Set[int],
    Set[int],
    _ResourceState,
    Dict[int, Game],
    Dict[int, List[Game]],
]:
    work = copy.deepcopy(data)
    step = weights.slot_step_minutes
    dates = _resolve_dates(work)
    date_to_idx = {d: i for i, d in enumerate(dates)}
    team_by_id = {t.id: t for t in work.teams}
    buf_ticks = max(0, math.ceil(work.config.buffer_minutes / step))
    rest_ticks = max(0, math.ceil(weights.min_rest_minutes / step))

    if mode == "disruption":
        _apply_disruption_events(work, closed_field_ids, withdrawn_team_ids)
        now_str = now or DEFAULT_NOW_BY_SCENARIO.get("bad_storms", f"{dates[0]}T13:00:00")
        now_dt = datetime.fromisoformat(now_str)
        now_tick = _iso_to_tick(now_str, date_to_idx, step)
        delay_ticks = max(0, math.ceil(int(delay_minutes) / step))
        movable, impacted, _, _ = _classify_games(work, now_dt, int(delay_minutes), preset)
    else:
        movable = {g.id for g in work.schedule if g.status.strip().lower() in ("scheduled", "delayed")}
        impacted = set()
        now_tick = 0
        delay_ticks = 0

    game_by_id = {g.id: g for g in work.schedule}
    child_by_feeder: Dict[int, List[Game]] = defaultdict(list)
    for g in work.schedule:
        for fid in (g.feeder_game1_id, g.feeder_game2_id):
            if fid is not None:
                child_by_feeder[fid].append(g)

    state = _ResourceState(team_by_id, buf_ticks, rest_ticks)
    for g in work.schedule:
        if g.id in movable:
            continue
        if (
            g.status.strip().lower() in ("scheduled", "in_progress", "completed", "delayed")
            and g.start_time
            and g.field_id is not None
        ):
            st = _iso_to_tick(g.start_time, date_to_idx, step)
            dur = max(1, math.ceil(g.duration_minutes / step))
            state.add(g, st, dur, g.field_id)

    compat_map: Dict[int, List[Field]] = {}
    cand_map: Dict[int, List[int]] = {}
    for g in work.schedule:
        if g.id not in movable:
            continue
        compat = _game_compat_fields(work, g)
        dur = max(1, math.ceil(g.duration_minutes / step))
        if mode == "disruption":
            cands = _build_disruption_candidates(
                g, dates, date_to_idx, work, now_tick, delay_ticks, dur, preset, step=step, stride_minutes=30
            )
        else:
            cands = _candidate_starts_for_game(g, dates, work, weights, "stage1")
        if compat:
            max_curfew = max(
                _effective_curfew_tick(f, step, preset, work.config.unlit_curfew_hour)
                if mode == "disruption"
                else _field_curfew_tick(f, step, work.config.unlit_curfew_hour)
                for f in compat
            )
            cands = [t for t in cands if (t % TICKS_PER_DAY) + dur <= max_curfew]
        compat_map[g.id] = compat
        cand_map[g.id] = cands

    return work, dates, compat_map, cand_map, movable, impacted, state, game_by_id, child_by_feeder


def _local_slot_cost(
    data: TournamentData,
    orig_data: TournamentData,
    g: Game,
    start_tick: int,
    f_obj: Field,
    mode: str,
    preset: str,
    now_str: str,
    delay_minutes: int,
    weights: OptimizationWeights,
    date_to_idx: Dict[str, int],
    travel_matrix: Optional[TravelMatrix],
    compat_by_id: Dict[int, Field],
    top_cutoff: int,
) -> int:
    step = weights.slot_step_minutes
    team_by_id = {t.id: t for t in data.teams}
    hour = ((start_tick % TICKS_PER_DAY) * step) // 60

    if mode == "disruption":
        orig_g = next(x for x in orig_data.schedule if x.id == g.id)
        orig_tick = (
            _iso_to_tick(orig_g.start_time, date_to_idx, step)
            if orig_g.start_time
            else _iso_to_tick(now_str, date_to_idx, step)
        )
        delay_ticks = max(0, math.ceil(int(delay_minutes) / step))
        has_top = any(tid in team_by_id and team_by_id[tid].seed <= top_cutoff for tid in (g.team1_id, g.team2_id))
        tier = _time_tier_cost(hour, data, weights)
        day_shift = max(0, (start_tick // TICKS_PER_DAY) - (orig_tick // TICKS_PER_DAY))
        tick_shift = abs(start_tick - (orig_tick + delay_ticks))
        cost = (
            (tier * 6 + day_shift * 900 + tick_shift * 15)
            if (preset == "protect_top_seeds" and has_top)
            else (tier + day_shift * 1200 + tick_shift * 20)
        )
        if travel_matrix is not None:
            for tid in (g.team1_id, g.team2_id):
                if tid in team_by_id:
                    tw = 5 if (preset == "protect_top_seeds" and team_by_id[tid].seed <= top_cutoff) else 1
                    mins = get_team_drive_minutes(team_by_id[tid], f_obj.id, travel_matrix, field_by_id=compat_by_id)
                    if mins is not None:
                        cost += int(round(mins * weights.travel_per_minute * tw))
        if f_obj.surface.strip().lower() != "turf":
            cost += 600 if (preset == "protect_top_seeds" and has_top) else 50
        if orig_g.field_id is not None and f_obj.id != orig_g.field_id:
            orig_f = next((x for x in orig_data.fields if x.id == orig_g.field_id), None)
            same_cmp = bool(orig_f and orig_f.complex and f_obj.complex == orig_f.complex)
            cost += (
                (200 if same_cmp else 600)
                if preset == "minimal_churn"
                else (500 if same_cmp else 1800 if has_top else 40)
            )
        return cost

    t_weights = _game_team_weights(g, team_by_id, top_cutoff, None, "stage1")
    game_weight = (
        sum(t_weights.values()) if t_weights else (3 if g.round in ("quarterfinal", "semifinal", "championship") else 1)
    )
    cost = _time_tier_cost(hour, data, weights) * game_weight
    if travel_matrix is not None and t_weights:
        for tid, tw in t_weights.items():
            mins = get_team_drive_minutes(team_by_id[tid], f_obj.id, travel_matrix, field_by_id=compat_by_id)
            if mins is not None:
                cost += int(round(mins * weights.travel_per_minute * tw))
    if f_obj.surface.strip().lower() != "turf":
        cost += weights.grass_field_penalty * game_weight
    return cost


def solve_greedy(
    data: TournamentData,
    mode: str = "stage1",
    now: Optional[str] = None,
    preset: str = "minimal_churn",
    delay_minutes: int = 0,
    closed_field_ids: Optional[Sequence[int]] = None,
    withdrawn_team_ids: Optional[Sequence[int]] = None,
    weights: Optional[OptimizationWeights] = None,
) -> Dict[str, Any]:
    """Director-style greedy heuristic: places games in priority order into the best valid slot."""
    t0 = time.perf_counter()
    w = weights or OptimizationWeights()
    step = w.slot_step_minutes
    work, dates, compat_map, cand_map, movable, impacted, state, game_by_id, child_by_feeder = (
        _prepare_heuristic_context(data, mode, now, preset, delay_minutes, closed_field_ids, withdrawn_team_ids, w)
    )
    date_to_idx = {d: i for i, d in enumerate(dates)}
    travel_matrix = ensure_travel_matrix(work)
    top_cutoff = max(1, math.ceil(len(work.teams) * w.top_seed_fraction))
    now_str = now or DEFAULT_NOW_BY_SCENARIO.get("bad_storms", f"{dates[0]}T13:00:00")
    round_order = {
        "pool_play": 0,
        "round_of_32": 1,
        "round_of_16": 2,
        "quarterfinal": 3,
        "semifinal": 4,
        "championship": 5,
    }

    team_by_id = {t.id: t for t in work.teams}

    def _priority(g: Game) -> Tuple[int, int, int]:
        seeds = [team_by_id[tid].seed for tid in (g.team1_id, g.team2_id) if tid in team_by_id]
        best_seed = min(seeds) if seeds else 999
        return (round_order.get(g.round.strip().lower(), 1), best_seed, g.id)

    ordered_movable = sorted([game_by_id[gid] for gid in movable], key=_priority)
    postponed_count = 0

    for g in ordered_movable:
        dur = max(1, math.ceil(g.duration_minutes / step))
        compat = compat_map[g.id]
        compat_by_id = {f.id: f for f in compat}
        cands = cand_map[g.id]

        best_choice: Optional[Tuple[int, int, Field]] = None
        for st in cands:
            ind = st % TICKS_PER_DAY
            for f in compat:
                curfew = (
                    _effective_curfew_tick(f, step, preset, work.config.unlit_curfew_hour)
                    if mode == "disruption"
                    else _field_curfew_tick(f, step, work.config.unlit_curfew_hour)
                )
                if ind + dur > curfew:
                    continue
                if not state.can_place(g, st, dur, f.id, game_by_id, child_by_feeder):
                    continue
                slot_cost = _local_slot_cost(
                    work,
                    data,
                    g,
                    st,
                    f,
                    mode,
                    preset,
                    now_str,
                    delay_minutes,
                    w,
                    date_to_idx,
                    travel_matrix,
                    compat_by_id,
                    top_cutoff,
                )
                if best_choice is None or slot_cost < best_choice[0]:
                    best_choice = (slot_cost, st, f)

        if best_choice is not None:
            _, st, f = best_choice
            g.start_time = _tick_to_iso(st, dates, step)
            g.field_id = f.id
            state.add(g, st, dur, f.id)
            if mode == "disruption" and g.status.strip().lower() in ("delayed", "postponed - tbd"):
                g.status = "scheduled"
        else:
            g.status = "postponed - TBD"
            g.start_time = None
            g.field_id = None
            postponed_count += 1

    elapsed = round(time.perf_counter() - t0, 4)
    return {
        "data": work,
        "schedule": work.schedule,
        "solve_seconds": elapsed,
        "status": "FEASIBLE" if postponed_count == 0 else "PARTIAL",
        "movable_ids": movable,
        "impacted_ids": impacted,
        "best_bound": None,
        "gap_pct": None,
    }


def solve_simulated_annealing(
    data: TournamentData,
    mode: str = "stage1",
    now: Optional[str] = None,
    preset: str = "minimal_churn",
    delay_minutes: int = 0,
    closed_field_ids: Optional[Sequence[int]] = None,
    withdrawn_team_ids: Optional[Sequence[int]] = None,
    time_limit_s: float = 5.0,
    seed: int = 13,
    weights: Optional[OptimizationWeights] = None,
) -> Dict[str, Any]:
    """Time-budgeted Simulated Annealing metaheuristic starting from Greedy feasible schedule."""
    t0 = time.perf_counter()
    w = weights or OptimizationWeights()
    rng = random.Random(seed)
    step = w.slot_step_minutes
    now_str = now or DEFAULT_NOW_BY_SCENARIO.get("bad_storms", "2026-07-17T13:00:00")

    greedy = solve_greedy(
        data,
        mode=mode,
        now=now,
        preset=preset,
        delay_minutes=delay_minutes,
        closed_field_ids=closed_field_ids,
        withdrawn_team_ids=withdrawn_team_ids,
        weights=w,
    )
    work: TournamentData = greedy["data"]
    movable: Set[int] = greedy["movable_ids"]
    impacted: Set[int] = greedy["impacted_ids"]

    _, dates, compat_map, cand_map, _, _, _, game_by_id, child_by_feeder = _prepare_heuristic_context(
        data, mode, now, preset, delay_minutes, closed_field_ids, withdrawn_team_ids, w
    )
    # Rebuild state from greedy placements
    date_to_idx = {d: i for i, d in enumerate(dates)}
    team_by_id = {t.id: t for t in work.teams}
    buf_ticks = max(0, math.ceil(work.config.buffer_minutes / step))
    rest_ticks = max(0, math.ceil(w.min_rest_minutes / step))
    state = _ResourceState(team_by_id, buf_ticks, rest_ticks)
    for g in work.schedule:
        if (
            g.start_time
            and g.field_id is not None
            and g.status.strip().lower() in ("scheduled", "in_progress", "completed", "delayed")
        ):
            st = _iso_to_tick(g.start_time, date_to_idx, step)
            dur = max(1, math.ceil(g.duration_minutes / step))
            state.add(g, st, dur, g.field_id)

    def _score(sched: List[Game]) -> int:
        return (
            score_disruption_objective(
                data, sched, now_str, preset=preset, delay_minutes=delay_minutes, movable_game_ids=movable
            )
            if mode == "disruption"
            else score_schedule_objective(work, sched, weights=w, movable_game_ids=movable)
        )

    cur_obj = _score(work.schedule)
    best_obj = cur_obj
    best_sched = copy.deepcopy(work.schedule)
    movable_list = [g for g in work.schedule if g.id in movable]
    deadline = t0 + max(0.2, float(time_limit_s))
    iters = 0
    temp_start = 1200.0
    temp_end = 15.0

    while movable_list and time.perf_counter() < deadline:
        iters += 1
        frac = min(1.0, (time.perf_counter() - t0) / max(0.1, float(time_limit_s)))
        temp = temp_start * ((temp_end / temp_start) ** frac)

        if len(movable_list) >= 2 and rng.random() < 0.3:
            g1, g2 = rng.sample(movable_list, 2)
            p1, p2 = state.placements.get(g1.id), state.placements.get(g2.id)
            if p1 is None or p2 is None:
                continue
            st1, d1, f1_id = p1
            st2, d2, f2_id = p2
            f1_ok = any(f.id == f1_id for f in compat_map[g2.id])
            f2_ok = any(f.id == f2_id for f in compat_map[g1.id])
            if not (f1_ok and f2_ok and st2 in cand_map[g1.id] and st1 in cand_map[g2.id]):
                continue
            f1_obj = next(f for f in compat_map[g2.id] if f.id == f1_id)
            f2_obj = next(f for f in compat_map[g1.id] if f.id == f2_id)
            c1 = (
                _effective_curfew_tick(f1_obj, step, preset, work.config.unlit_curfew_hour)
                if mode == "disruption"
                else _field_curfew_tick(f1_obj, step, work.config.unlit_curfew_hour)
            )
            c2 = (
                _effective_curfew_tick(f2_obj, step, preset, work.config.unlit_curfew_hour)
                if mode == "disruption"
                else _field_curfew_tick(f2_obj, step, work.config.unlit_curfew_hour)
            )
            if (st2 % TICKS_PER_DAY) + d1 > c2 or (st1 % TICKS_PER_DAY) + d2 > c1:
                continue
            skip = {g1.id, g2.id}
            if not (
                state.can_place(g1, st2, d1, f2_id, game_by_id, child_by_feeder, ignore_ids=skip)
                and state.can_place(g2, st1, d2, f1_id, game_by_id, child_by_feeder, ignore_ids=skip)
            ):
                continue
            old_t1, old_f1, old_t2, old_f2 = g1.start_time, g1.field_id, g2.start_time, g2.field_id
            g1.start_time, g1.field_id = _tick_to_iso(st2, dates, step), f2_id
            g2.start_time, g2.field_id = _tick_to_iso(st1, dates, step), f1_id
            new_obj = _score(work.schedule)
            delta = new_obj - cur_obj
            if delta <= 0 or rng.random() < math.exp(-delta / max(temp, 1e-6)):
                state.remove(g1)
                state.remove(g2)
                state.add(g1, st2, d1, f2_id)
                state.add(g2, st1, d2, f1_id)
                cur_obj = new_obj
                if cur_obj < best_obj:
                    best_obj = cur_obj
                    best_sched = copy.deepcopy(work.schedule)
            else:
                g1.start_time, g1.field_id, g2.start_time, g2.field_id = old_t1, old_f1, old_t2, old_f2
        else:
            g = rng.choice(movable_list)
            cands = cand_map[g.id]
            compat = compat_map[g.id]
            if not cands or not compat:
                continue
            new_st = rng.choice(cands)
            new_f = rng.choice(compat)
            dur = max(1, math.ceil(g.duration_minutes / step))
            curfew = (
                _effective_curfew_tick(new_f, step, preset, work.config.unlit_curfew_hour)
                if mode == "disruption"
                else _field_curfew_tick(new_f, step, work.config.unlit_curfew_hour)
            )
            if (new_st % TICKS_PER_DAY) + dur > curfew:
                continue
            if not state.can_place(g, new_st, dur, new_f.id, game_by_id, child_by_feeder):
                continue
            old_pos = state.placements.get(g.id)
            old_t, old_f, old_s = g.start_time, g.field_id, g.status
            g.start_time = _tick_to_iso(new_st, dates, step)
            g.field_id = new_f.id
            if g.status.strip().lower() == "postponed - tbd":
                g.status = "scheduled"
            new_obj = _score(work.schedule)
            delta = new_obj - cur_obj
            if delta <= 0 or rng.random() < math.exp(-delta / max(temp, 1e-6)):
                state.remove(g)
                state.add(g, new_st, dur, new_f.id)
                cur_obj = new_obj
                if cur_obj < best_obj:
                    best_obj = cur_obj
                    best_sched = copy.deepcopy(work.schedule)
            else:
                g.start_time, g.field_id, g.status = old_t, old_f, old_s
                if old_pos is not None and g.id not in state.placements:
                    state.add(g, *old_pos)

    work.schedule = best_sched
    elapsed = round(time.perf_counter() - t0, 4)
    postp = sum(1 for g in best_sched if g.status.strip().lower() == "postponed - tbd")
    return {
        "data": work,
        "schedule": best_sched,
        "solve_seconds": elapsed,
        "status": "FEASIBLE" if postp == 0 else "PARTIAL",
        "movable_ids": movable,
        "impacted_ids": impacted,
        "best_bound": None,
        "gap_pct": None,
        "iterations": iters,
    }


def evaluate_candidate(
    label: str,
    orig_data: TournamentData,
    schedule: Sequence[Game],
    status: str,
    solve_seconds: float,
    mode: str = "stage1",
    now: Optional[str] = None,
    preset: str = "minimal_churn",
    delay_minutes: int = 0,
    movable_ids: Optional[Set[int]] = None,
    impacted_ids: Optional[Set[int]] = None,
    best_bound: Optional[float] = None,
    gap_pct: Optional[float] = None,
    weights: Optional[OptimizationWeights] = None,
) -> Dict[str, Any]:
    """Evaluate any solver output with the exact same independent scorer, validator, and KPIs."""
    w = weights or OptimizationWeights()
    eval_data = copy.deepcopy(orig_data)
    eval_data.schedule = copy.deepcopy(list(schedule))
    issues = validate_tournament(eval_data)
    errors = sum(1 for i in issues if i.severity == "error")
    warnings = sum(1 for i in issues if i.severity == "warning")
    m = evaluate_schedule_metrics(eval_data)

    if mode == "disruption":
        now_str = now or DEFAULT_NOW_BY_SCENARIO.get("bad_storms", "2026-07-17T13:00:00")
        obj = score_disruption_objective(
            orig_data, schedule, now_str, preset=preset, delay_minutes=delay_minutes, movable_game_ids=movable_ids
        )
    else:
        obj = score_schedule_objective(orig_data, schedule, weights=w, movable_game_ids=movable_ids)

    orig_by_id = {g.id: g for g in orig_data.schedule}
    moved = 0
    unaff = 0
    postp = 0
    imp_set = impacted_ids or set()
    for g in schedule:
        og = orig_by_id.get(g.id)
        if g.status.strip().lower() == "postponed - tbd":
            postp += 1
        elif og is not None and (g.start_time != og.start_time or g.field_id != og.field_id):
            moved += 1
            if g.id not in imp_set:
                unaff += 1

    return {
        "solver": label,
        "status": status,
        "solve_seconds": round(float(solve_seconds), 3),
        "objective": int(obj),
        "best_bound": round(float(best_bound), 1) if best_bound is not None else None,
        "gap_pct": round(float(gap_pct), 2) if gap_pct is not None else None,
        "errors": errors,
        "warnings": warnings,
        "postponed": postp,
        "moved": moved,
        "unaffected_moved": unaff,
        "overall_prime_pct": float(m["overall_prime_time_pct"]),
        "top_prime_pct": float(m["top_seed_prime_time_pct"]),
        "avg_trip_drive_min": float(m["overall_avg_travel_min"]),
        "top_trip_drive_min": float(m["top_seed_avg_travel_min"]),
        "dead_gaps": int(m["dead_gap_count"]),
        "complex_switches": int(m["top_seed_complex_switches"]),
        "top_turf_pct": float(m["top_seed_turf_pct"]),
    }


def _pool_matchups_for_size(team_ids: List[int]) -> List[Tuple[int, int]]:
    n = len(team_ids)
    if n == 6:
        idx_pairs = [(0, 1), (2, 3), (4, 5), (0, 2), (1, 4), (3, 5), (0, 3), (1, 5), (2, 4)]
    else:
        # 8-team pool: 3 disjoint rounds of 4 games (12 games total = 3 per team)
        idx_pairs = [
            (0, 1),
            (2, 3),
            (4, 5),
            (6, 7),
            (0, 2),
            (1, 3),
            (4, 6),
            (5, 7),
            (0, 3),
            (1, 2),
            (4, 7),
            (5, 6),
        ]
    return [(team_ids[a], team_ids[b]) for a, b in idx_pairs]


def _build_bracket_games(start_gid: int, field_ids: List[int], dates: List[str]) -> List[Game]:
    games: List[Game] = []
    gid = start_gid
    qf_ids: List[int] = []
    qf_slots = [("Seed #1", "Seed #8"), ("Seed #4", "Seed #5"), ("Seed #2", "Seed #7"), ("Seed #3", "Seed #6")]
    for idx, (ph1, ph2) in enumerate(qf_slots):
        games.append(
            Game(
                id=gid,
                round="quarterfinal",
                division="15U",
                field_id=field_ids[idx % len(field_ids)],
                start_time=f"{dates[1]}T15:00:00",
                duration_minutes=105,
                team1_placeholder=ph1,
                team2_placeholder=ph2,
                status="scheduled",
            )
        )
        qf_ids.append(gid)
        gid += 1
    sf1, sf2 = gid, gid + 1
    games.append(
        Game(
            id=sf1,
            round="semifinal",
            division="15U",
            field_id=field_ids[0],
            start_time=f"{dates[2]}T10:00:00",
            duration_minutes=105,
            team1_placeholder=f"Winner Game {qf_ids[0]}",
            team2_placeholder=f"Winner Game {qf_ids[1]}",
            feeder_game1_id=qf_ids[0],
            feeder_game2_id=qf_ids[1],
            status="scheduled",
        )
    )
    games.append(
        Game(
            id=sf2,
            round="semifinal",
            division="15U",
            field_id=field_ids[min(1, len(field_ids) - 1)],
            start_time=f"{dates[2]}T10:00:00",
            duration_minutes=105,
            team1_placeholder=f"Winner Game {qf_ids[2]}",
            team2_placeholder=f"Winner Game {qf_ids[3]}",
            feeder_game1_id=qf_ids[2],
            feeder_game2_id=qf_ids[3],
            status="scheduled",
        )
    )
    games.append(
        Game(
            id=sf2 + 1,
            round="championship",
            division="15U",
            field_id=field_ids[0],
            start_time=f"{dates[2]}T13:30:00",
            duration_minutes=120,
            team1_placeholder=f"Winner Game {sf1}",
            team2_placeholder=f"Winner Game {sf2}",
            feeder_game1_id=sf1,
            feeder_game2_id=sf2,
            status="scheduled",
        )
    )
    return games


def build_holdout_kc_uneven_32() -> TournamentData:
    """Unseen KC holdout: 32 teams, 8 uneven fields across 3 complexes, 4 local teams, 3 shared coaches."""
    dates = ["2026-07-24", "2026-07-25", "2026-07-26"]
    hotels = [
        Hotel(id=1, name="Overland Park Sheraton", address="OP, KS", lat=38.9265, lng=-94.6562),
        Hotel(id=2, name="Downtown KC Marriott", address="KC, MO", lat=39.0997, lng=-94.5835),
        Hotel(id=3, name="Lee's Summit Hampton", address="LS, MO", lat=38.9108, lng=-94.3822),
        Hotel(id=4, name="Lenexa Holiday Inn", address="Lenexa, KS", lat=38.9536, lng=-94.7336),
        Hotel(id=5, name="Independence Courtyard", address="Indep, MO", lat=39.0911, lng=-94.4155),
        Hotel(id=6, name="Olathe Residence Inn", address="Olathe, KS", lat=38.8814, lng=-94.8191),
    ]
    fields = [
        Field(
            id=1,
            name="Metro Hub - F1",
            complex="Metro Hub",
            address="",
            lat=38.9600,
            lng=-94.7100,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=2,
            name="Metro Hub - F2",
            complex="Metro Hub",
            address="",
            lat=38.9605,
            lng=-94.7090,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=3,
            name="Metro Hub - F3",
            complex="Metro Hub",
            address="",
            lat=38.9610,
            lng=-94.7080,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=4,
            name="Metro Hub - F4",
            complex="Metro Hub",
            address="",
            lat=38.9615,
            lng=-94.7070,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=5,
            name="East Creek - F5",
            complex="East Creek",
            address="",
            lat=38.9400,
            lng=-94.4200,
            surface="grass",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=6,
            name="East Creek - F6",
            complex="East Creek",
            address="",
            lat=38.9406,
            lng=-94.4190,
            surface="grass",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=7,
            name="North Meadow - F7",
            complex="North Meadow",
            address="",
            lat=39.1700,
            lng=-94.5700,
            surface="grass",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
        ),
        Field(
            id=8,
            name="North Meadow - F8",
            complex="North Meadow",
            address="",
            lat=39.1706,
            lng=-94.5690,
            surface="grass",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
        ),
    ]
    # Place shared coaches across non-simultaneous wave groups: (A, C) and (B, D)
    shared_coach_map = {
        1: "Coach Shared 1",
        11: "Coach Shared 1",
        2: "Coach Shared 2",
        12: "Coach Shared 2",
        3: "Coach Shared 3",
        9: "Coach Shared 3",
    }
    pool_labels = ["A", "B", "C", "D"]
    teams: List[Team] = []
    for seed in range(1, 33):
        band = (seed - 1) // 4
        pos = (seed - 1) % 4
        pool = pool_labels[pos if band % 2 == 0 else 3 - pos]
        is_local = seed in (1, 10, 19, 28)
        coach = shared_coach_map.get(seed, f"Coach KC {seed}")
        teams.append(
            Team(
                id=seed,
                name=f"KC Holdout #{seed}",
                seed=seed,
                pool=pool,
                division="15U",
                hotel_id=None if is_local else ((seed - 1) % 6) + 1,
                is_local=is_local,
                home_lat=38.91 + (seed * 0.005) if is_local else None,
                home_lng=-94.64 + (seed * 0.004) if is_local else None,
                home_address="KC Metro" if is_local else None,
                head_coach=coach,
            )
        )
    umpires = [
        Umpire(
            id=i, name=f"KC Ump {i}", home_complex="Metro Hub" if i <= 9 else "East Creek", certified_divisions=["15U"]
        )
        for i in range(1, 19)
    ]

    by_pool: Dict[str, List[int]] = defaultdict(list)
    for t in teams:
        by_pool[t.pool or "A"].append(t.id)
    schedule: List[Game] = []
    gid = 1
    waves = [
        (f"{dates[0]}T08:00:00", ("A", "B"), 0),
        (f"{dates[0]}T10:15:00", ("C", "D"), 0),
        (f"{dates[0]}T13:00:00", ("A", "B"), 1),
        (f"{dates[0]}T15:15:00", ("C", "D"), 1),
        (f"{dates[1]}T08:00:00", ("A", "B"), 2),
        (f"{dates[1]}T10:15:00", ("C", "D"), 2),
    ]
    matchups = {p: _pool_matchups_for_size(by_pool[p]) for p in pool_labels}
    for start_iso, (p1, p2), r_idx in waves:
        wave_m = [(p1, matchups[p1][r_idx * 4 + k]) for k in range(4)] + [
            (p2, matchups[p2][r_idx * 4 + k]) for k in range(4)
        ]
        for f_idx, (pname, (t1, t2)) in enumerate(wave_m, start=1):
            schedule.append(
                Game(
                    id=gid,
                    round="pool_play",
                    division="15U",
                    pool=pname,
                    field_id=f_idx,
                    start_time=start_iso,
                    duration_minutes=105,
                    team1_id=t1,
                    team2_id=t2,
                    status="scheduled",
                )
            )
            gid += 1
    schedule.extend(_build_bracket_games(gid, [1, 2, 3, 4], dates))

    matrix = build_travel_matrix(hotels, fields, teams=teams)
    cfg = TournamentConfig(
        name="KC Uneven 32 Holdout",
        location="Kansas City, MO",
        dates=dates,
        divisions=["15U"],
        buffer_minutes=30,
        start_hour=8.0,
        end_hour=21.0,
        unlit_curfew_hour=20.0,
    )
    return TournamentData(
        config=cfg, hotels=hotels, fields=fields, teams=teams, umpires=umpires, schedule=schedule, travel_matrix=matrix
    )


def build_holdout_des_moines_storm_24() -> TournamentData:
    """Unseen Des Moines storm holdout: 3 complexes, 2 cross-complex flooded fields, +45m delay, 2 withdrawals."""
    dates = ["2026-07-31", "2026-08-01", "2026-08-02"]
    hotels = [
        Hotel(id=1, name="Downtown DSM Hilton", address="DSM, IA", lat=41.5868, lng=-93.6250),
        Hotel(id=2, name="West DSM Marriott", address="WDSM, IA", lat=41.5772, lng=-93.7450),
        Hotel(id=3, name="Ankeny Courtyard", address="Ankeny, IA", lat=41.7318, lng=-93.6001),
        Hotel(id=4, name="Urbandale Hampton", address="Urbandale, IA", lat=41.6267, lng=-93.7122),
    ]
    fields = [
        Field(
            id=1,
            name="Central Turf - F1",
            complex="Central Turf",
            address="",
            lat=41.6000,
            lng=-93.6500,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=2,
            name="Central Turf - F2",
            complex="Central Turf",
            address="",
            lat=41.6005,
            lng=-93.6490,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=3,
            name="North Grass - F3",
            complex="North Grass",
            address="",
            lat=41.7200,
            lng=-93.6100,
            surface="grass",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=4,
            name="North Grass - F4",
            complex="North Grass",
            address="",
            lat=41.7205,
            lng=-93.6090,
            surface="grass",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
            active=False,
            status="closed - flooding",
        ),
        Field(
            id=5,
            name="South Grass - F5",
            complex="South Grass",
            address="",
            lat=41.5200,
            lng=-93.6400,
            surface="grass",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=6,
            name="South Grass - F6",
            complex="South Grass",
            address="",
            lat=41.5205,
            lng=-93.6390,
            surface="grass",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
            active=False,
            status="closed - flooding",
        ),
    ]
    data = build_scalable_tournament(24)
    data.config.name = "Des Moines Storm 24 Holdout"
    data.config.location = "Des Moines, IA"
    data.config.dates = dates
    data.hotels = hotels
    data.fields = fields
    for t in data.teams:
        if t.hotel_id is not None:
            t.hotel_id = ((t.id - 1) % len(hotels)) + 1
    data.travel_matrix = build_travel_matrix(hotels, fields, teams=data.teams)
    for g in data.schedule:
        if g.start_time:
            old_day = g.start_time[:10]
            day_map = {"2026-07-17": dates[0], "2026-07-18": dates[1], "2026-07-19": dates[2]}
            g.start_time = g.start_time.replace(old_day, day_map.get(old_day, old_day))
            if g.start_time.startswith(dates[0]) and int(g.start_time[11:13]) < 11:
                g.status = "completed"
            elif g.start_time.startswith(f"{dates[0]}T13:00"):
                g.status = "in_progress"
    # Mark 2 teams withdrawn to force mixed disruption handling
    for tid in (18, 24):
        for t in data.teams:
            if t.id == tid:
                t.status = "withdrawn"
    return data


def build_scalable_tournament(num_teams: int) -> TournamentData:
    """Build deterministic balanced tournaments for scaling benchmarks (24, 36, 48, 64 teams)."""
    if num_teams not in (24, 36, 48, 64):
        raise ValueError(f"Unsupported num_teams={num_teams}; choose one of (24, 36, 48, 64)")

    dates = ["2026-07-17", "2026-07-18", "2026-07-19"]
    cfg_map = {
        24: (4, 6, 6, 2),
        36: (6, 6, 9, 3),
        48: (8, 6, 12, 3),
        64: (8, 8, 16, 4),
    }
    num_pools, pool_size, num_fields, num_complexes = cfg_map[num_teams]
    pool_labels = [chr(ord("A") + i) for i in range(num_pools)]

    hotels = [
        Hotel(id=i + 1, name=f"Hotel {i + 1}", address="", lat=41.20 + 0.03 * (i % 3), lng=-96.18 + 0.07 * (i // 3))
        for i in range(6)
    ]
    fields: List[Field] = []
    per_cmp = math.ceil(num_fields / num_complexes)
    for idx in range(num_fields):
        c_idx = idx // per_cmp
        is_turf = idx < max(2, num_fields // 3)
        has_lights = idx < num_fields - 1
        fields.append(
            Field(
                id=idx + 1,
                name=f"Complex {c_idx + 1} - F{idx + 1}",
                complex=f"Complex {c_idx + 1}",
                address="",
                lat=41.18 + 0.04 * c_idx + 0.001 * (idx % per_cmp),
                lng=-96.16 + 0.08 * c_idx,
                surface="turf" if is_turf else "grass",
                has_lights=has_lights,
                curfew_hour=22 if is_turf else (21 if has_lights else 20),
                allowed_divisions=["15U"],
            )
        )

    teams: List[Team] = []
    for seed in range(1, num_teams + 1):
        band = (seed - 1) // num_pools
        pos = (seed - 1) % num_pools
        pool = pool_labels[pos if band % 2 == 0 else (num_pools - 1 - pos)]
        teams.append(
            Team(
                id=seed,
                name=f"Team #{seed}",
                seed=seed,
                pool=pool,
                division="15U",
                hotel_id=((seed - 1) % len(hotels)) + 1,
                head_coach=f"Coach {seed}",
            )
        )
    umpires = [
        Umpire(id=i + 1, name=f"Ump {i + 1}", home_complex=fields[i % num_fields].complex, certified_divisions=["15U"])
        for i in range(2 * num_fields + 4)
    ]

    by_pool: Dict[str, List[int]] = defaultdict(list)
    for t in teams:
        by_pool[t.pool or "A"].append(t.id)
    matchups = {p: _pool_matchups_for_size(by_pool[p]) for p in pool_labels}
    games_per_round = pool_size // 2
    half = num_pools // 2
    pairings = [(pool_labels[i], pool_labels[i + half]) for i in range(half)]
    group_a = [p for pair in pairings for p in pair[:1]]
    group_b = [p for pair in pairings for p in pair[1:]]

    waves = [
        (f"{dates[0]}T08:00:00", group_a, 0),
        (f"{dates[0]}T10:15:00", group_b, 0),
        (f"{dates[0]}T13:00:00", group_a, 1),
        (f"{dates[0]}T15:15:00", group_b, 1),
        (f"{dates[1]}T08:00:00", group_a, 2),
        (f"{dates[1]}T10:15:00", group_b, 2),
    ]
    schedule: List[Game] = []
    gid = 1
    for start_iso, p_group, r_idx in waves:
        wave_m = []
        for pname in p_group:
            for k in range(games_per_round):
                wave_m.append((pname, matchups[pname][r_idx * games_per_round + k]))
        for f_idx, (pname, (t1, t2)) in enumerate(wave_m):
            schedule.append(
                Game(
                    id=gid,
                    round="pool_play",
                    division="15U",
                    pool=pname,
                    field_id=(f_idx % num_fields) + 1,
                    start_time=start_iso,
                    duration_minutes=105,
                    team1_id=t1,
                    team2_id=t2,
                    status="scheduled",
                )
            )
            gid += 1
    schedule.extend(_build_bracket_games(gid, [f.id for f in fields[:4]], dates))

    matrix = build_travel_matrix(hotels, fields, teams=teams)
    cfg = TournamentConfig(
        name=f"Scale {num_teams}T / {num_fields}F",
        location="Omaha, NE",
        dates=dates,
        divisions=["15U"],
        buffer_minutes=30,
        start_hour=8.0,
        end_hour=21.0,
        unlit_curfew_hour=20.5,
    )
    return TournamentData(
        config=cfg, hotels=hotels, fields=fields, teams=teams, umpires=umpires, schedule=schedule, travel_matrix=matrix
    )


def _run_solver_suite(
    data: TournamentData,
    mode: str,
    solvers: List[Tuple[str, str, float]],
    now: Optional[str] = None,
    preset: str = "minimal_churn",
    delay_minutes: int = 0,
    withdrawn_team_ids: Optional[Sequence[int]] = None,
    stride_minutes: int = 30,
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    w = OptimizationWeights(start_stride_minutes=stride_minutes)
    now_str = now or DEFAULT_NOW_BY_SCENARIO.get("bad_storms", "2026-07-17T13:00:00")

    for label, kind, tlim in solvers:
        if kind == "greedy":
            res = solve_greedy(
                data,
                mode=mode,
                now=now_str,
                preset=preset,
                delay_minutes=delay_minutes,
                withdrawn_team_ids=withdrawn_team_ids,
                weights=w,
            )
            rows.append(
                evaluate_candidate(
                    label,
                    data,
                    res["schedule"],
                    res["status"],
                    res["solve_seconds"],
                    mode=mode,
                    now=now_str,
                    preset=preset,
                    delay_minutes=delay_minutes,
                    movable_ids=res["movable_ids"],
                    impacted_ids=res["impacted_ids"],
                    weights=w,
                )
            )
        elif kind == "sa":
            res = solve_simulated_annealing(
                data,
                mode=mode,
                now=now_str,
                preset=preset,
                delay_minutes=delay_minutes,
                withdrawn_team_ids=withdrawn_team_ids,
                time_limit_s=tlim,
                weights=w,
            )
            rows.append(
                evaluate_candidate(
                    label,
                    data,
                    res["schedule"],
                    res["status"],
                    res["solve_seconds"],
                    mode=mode,
                    now=now_str,
                    preset=preset,
                    delay_minutes=delay_minutes,
                    movable_ids=res["movable_ids"],
                    impacted_ids=res["impacted_ids"],
                    weights=w,
                )
            )
        elif kind == "cpsat_warm":
            greedy = solve_greedy(
                data,
                mode=mode,
                now=now_str,
                preset=preset,
                delay_minutes=delay_minutes,
                withdrawn_team_ids=withdrawn_team_ids,
                weights=w,
            )
            r = optimize_stage1(greedy["data"], weights=w, time_limit_s=tlim, respect_assigned_umpires=True)
            rows.append(
                evaluate_candidate(
                    label,
                    data,
                    r.schedule,
                    r.status,
                    r.solve_seconds + greedy["solve_seconds"],
                    mode=mode,
                    best_bound=r.diagnostics.get("best_objective_bound"),
                    gap_pct=r.diagnostics.get("optimality_gap_pct"),
                    weights=w,
                )
            )
        else:
            if mode == "disruption":
                r = resolve_disruption(
                    data,
                    now=now_str,
                    preset=preset,
                    delay_minutes=delay_minutes,
                    withdrawn_team_ids=withdrawn_team_ids,
                    time_limit_s=tlim,
                )
                work_orig = copy.deepcopy(data)
                _apply_disruption_events(work_orig, None, withdrawn_team_ids)
                mov, imp, _, _ = _classify_games(work_orig, datetime.fromisoformat(now_str), delay_minutes, preset)
                rows.append(
                    evaluate_candidate(
                        label,
                        data,
                        r.updated_schedule,
                        r.status,
                        r.solve_seconds,
                        mode=mode,
                        now=now_str,
                        preset=preset,
                        delay_minutes=delay_minutes,
                        movable_ids=mov,
                        impacted_ids=imp,
                        weights=w,
                    )
                )
            else:
                r = optimize_stage1(data, weights=w, time_limit_s=tlim, respect_assigned_umpires=True)
                rows.append(
                    evaluate_candidate(
                        label,
                        data,
                        r.schedule,
                        r.status,
                        r.solve_seconds,
                        mode=mode,
                        best_bound=r.diagnostics.get("best_objective_bound"),
                        gap_pct=r.diagnostics.get("optimality_gap_pct"),
                        weights=w,
                    )
                )
    return rows


def run_all_benchmarks(quick: bool = False) -> Dict[str, Any]:
    """Execute all 4 empirical benchmark pillars and return a JSON-serializable payload."""
    best_case = load_tournament("data/scenarios/best_case")
    bad_storms = load_tournament("data/scenarios/bad_storms")
    kc_holdout = build_holdout_kc_uneven_32()
    dm_holdout = build_holdout_des_moines_storm_24()

    h2h_solvers = (
        [("Greedy", "greedy", 0.0), ("SA 0.5s", "sa", 0.5), ("CP-SAT 2s", "cpsat", 2.0)]
        if quick
        else [
            ("Greedy", "greedy", 0.0),
            ("SA 5s", "sa", 5.0),
            ("SA 30s", "sa", 30.0),
            ("CP-SAT 5s", "cpsat", 5.0),
            ("CP-SAT 60s", "cpsat", 60.0),
        ]
    )

    pillar1 = {
        "best_case_stage1": _run_solver_suite(best_case, "stage1", h2h_solvers),
        "bad_storms_minimal_churn": _run_solver_suite(
            bad_storms, "disruption", h2h_solvers, now="2026-07-17T13:00:00", preset="minimal_churn"
        ),
        "bad_storms_protect_top_seeds": _run_solver_suite(
            bad_storms, "disruption", h2h_solvers, now="2026-07-17T13:00:00", preset="protect_top_seeds"
        ),
    }

    pillar2 = {
        "holdout_kc_uneven_32": _run_solver_suite(kc_holdout, "stage1", h2h_solvers),
        "holdout_des_moines_storm_24": _run_solver_suite(
            dm_holdout, "disruption", h2h_solvers, now="2026-07-31T13:30:00", preset="minimal_churn", delay_minutes=45
        ),
    }

    scale_teams = (24, 36) if quick else (24, 36, 48, 64)
    pillar3: List[Dict[str, Any]] = []
    for n in scale_teams:
        ds = build_scalable_tournament(n)
        s_list = (
            [("Greedy", "greedy", 0.0), ("SA 0.5s", "sa", 0.5), ("CP-SAT 2s", "cpsat", 2.0)]
            if quick
            else (
                [
                    ("Greedy", "greedy", 0.0),
                    ("SA 5s", "sa", 5.0),
                    ("CP-SAT 5s", "cpsat", 5.0),
                    ("CP-SAT 30s", "cpsat", 30.0),
                ]
                + ([("Greedy+CP-SAT 5s", "cpsat_warm", 5.0)] if n >= 48 else [])
            )
        )
        pillar3.append(
            {
                "teams": n,
                "fields": len(ds.fields),
                "games": len(ds.schedule),
                "results": _run_solver_suite(ds, "stage1", s_list),
            }
        )

    gap_budgets = (2.0,) if quick else (5.0, 30.0, 60.0, 120.0)
    pillar4: List[Dict[str, Any]] = []
    for stride in (30, 15):
        for tlim in gap_budgets:
            w = OptimizationWeights(start_stride_minutes=stride)
            r = optimize_stage1(best_case, weights=w, time_limit_s=tlim)
            row = evaluate_candidate(
                f"CP-SAT {int(tlim)}s ({stride}m)",
                best_case,
                r.schedule,
                r.status,
                r.solve_seconds,
                mode="stage1",
                best_bound=r.diagnostics.get("best_objective_bound"),
                gap_pct=r.diagnostics.get("optimality_gap_pct"),
                weights=w,
            )
            row["stride_minutes"] = stride
            row["time_budget_s"] = tlim
            pillar4.append(row)

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "quick": quick,
        "pillar_1_head_to_head": pillar1,
        "pillar_2_holdouts": pillar2,
        "pillar_3_scaling": pillar3,
        "pillar_4_optimality_gap": pillar4,
    }


def _fmt_table(rows: List[Dict[str, Any]], include_gap: bool = False, include_disruption: bool = False) -> str:
    if include_gap:
        lines = [
            "| Solver | Status | Time (s) | Objective | Best Bound | Gap % | Prime % | Top Prime % | Avg Trip (m) | Dead Gaps | Errors |",
            "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for r in rows:
            bb = f"{r['best_bound']:,.1f}" if r["best_bound"] is not None else "—"
            gp = f"{r['gap_pct']:.2f}%" if r["gap_pct"] is not None else "—"
            lines.append(
                f"| {r['solver']} | {r['status']} | {r['solve_seconds']:.3f} | {r['objective']:,} | {bb} | {gp} | "
                f"{r['overall_prime_pct']:.1f}% | {r['top_prime_pct']:.1f}% | {r['avg_trip_drive_min']:.2f} | {r['dead_gaps']} | {r['errors']} |"
            )
        return "\n".join(lines)

    if include_disruption:
        lines = [
            "| Solver | Status | Time (s) | Objective | Moved | Unaff. | Postponed | Errors | Top Turf % |",
            "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for r in rows:
            lines.append(
                f"| {r['solver']} | {r['status']} | {r['solve_seconds']:.3f} | {r['objective']:,} | "
                f"{r['moved']} | {r['unaffected_moved']} | {r['postponed']} | {r['errors']} | {r['top_turf_pct']:.1f}% |"
            )
        return "\n".join(lines)

    lines = [
        "| Solver | Status | Time (s) | Objective | Prime % | Top Prime % | Avg Trip (m) | Dead Gaps | Switches | Errors |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in rows:
        lines.append(
            f"| {r['solver']} | {r['status']} | {r['solve_seconds']:.3f} | {r['objective']:,} | "
            f"{r['overall_prime_pct']:.1f}% | {r['top_prime_pct']:.1f}% | {r['avg_trip_drive_min']:.2f} | {r['dead_gaps']} | {r['complex_switches']} | {r['errors']} |"
        )
    return "\n".join(lines)


def render_markdown_report(payload: Dict[str, Any]) -> str:
    """Render the full 4-pillar empirical benchmark payload into a readable Markdown report."""
    p1 = payload["pillar_1_head_to_head"]
    p2 = payload["pillar_2_holdouts"]
    p3 = payload["pillar_3_scaling"]
    p4 = payload["pillar_4_optimality_gap"]

    parts = [
        "# DiamondOps — Empirical Model Benchmark Report",
        "",
        f"Generated: `{payload['generated_at']}` • Issue #18 • Zero new ML dependencies",
        "",
        "All solvers are scored by the **exact same independent objective function** (`OptimizationWeights`), `validate_tournament()`, and trip-based KPIs (`report.py`).",
        "",
        "---",
        "",
        "## Pillar 1 — Head-to-Head: Greedy vs. Simulated Annealing vs. CP-SAT",
        "",
        "### Omaha 15U `best_case` (Pre-Tournament Stage 1)",
        _fmt_table(p1["best_case_stage1"]),
        "",
        "### Omaha 15U `bad_storms` — `minimal_churn` (Storm Recovery)",
        _fmt_table(p1["bad_storms_minimal_churn"], include_disruption=True),
        "",
        "### Omaha 15U `bad_storms` — `protect_top_seeds` (Storm Recovery)",
        _fmt_table(p1["bad_storms_protect_top_seeds"], include_disruption=True),
        "",
        "---",
        "",
        "## Pillar 2 — Unseen Out-of-Sample Holdout Scenarios",
        "",
        "### Holdout A: `holdout_kc_uneven_32` (32 teams, 8 uneven fields across 3 complexes, 4 local teams, 3 shared coaches)",
        _fmt_table(p2["holdout_kc_uneven_32"]),
        "",
        "### Holdout B: `holdout_des_moines_storm_24` (3 complexes, 2 cross-complex flooded fields, +45m delay, 2 withdrawals)",
        _fmt_table(p2["holdout_des_moines_storm_24"], include_disruption=True),
        "",
        "---",
        "",
        "## Pillar 3 — Tournament Scaling Stress Test (`24 → 64` Teams)",
        "",
    ]
    for entry in p3:
        parts.extend(
            [
                f"### {entry['teams']} Teams • {entry['fields']} Fields • {entry['games']} Games",
                _fmt_table(entry["results"]),
                "",
            ]
        )

    parts.extend(
        [
            "---",
            "",
            "## Pillar 4 — Deep-Solve Optimality Gap & Stride Curve (`best_case` Stage 1)",
            "",
            _fmt_table(p4, include_gap=True),
            "",
            "---",
            "",
            "## Key Takeaways",
            "",
            "- **Interactive default (`5s`, `30m` stride):** Best tradeoff for live tournament directors clicking *Build AI Schedule* or *Generate 3 Recovery Options*.",
            "- **Deep pre-tournament solve (`60–120s`, `15m` stride):** Worth running once before publishing the final weekend schedule if it closes the optimality gap and removes remaining dead gaps.",
            "- **Zero-conflict guarantee:** Unlike heuristics that leave unplaced/partial games under tight constraints, CP-SAT enforces hard invariants mathematically across every layout and storm.",
            "",
        ]
    )
    return "\n".join(parts)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run DiamondOps 4-pillar empirical model benchmark")
    parser.add_argument("--quick", action="store_true", help="Run fast smoke benchmark budgets")
    parser.add_argument("--output-md", default="docs/MODEL_BENCHMARK.md")
    parser.add_argument("--output-json", default="docs/model_benchmark_results.json")
    args = parser.parse_args(argv)

    payload = run_all_benchmarks(quick=args.quick)
    md = render_markdown_report(payload)

    md_path = Path(args.output_md)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(md, encoding="utf-8")

    json_path = Path(args.output_json)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(payload, indent=2, allow_nan=False), encoding="utf-8")

    print(f"Wrote Markdown report: {md_path}")
    print(f"Wrote JSON results:    {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
