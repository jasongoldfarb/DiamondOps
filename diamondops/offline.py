from __future__ import annotations

import copy
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from diamondops.models import Field, Game, GameResult, Team, TournamentData
from diamondops.report import evaluate_schedule_metrics
from diamondops.scheduler import (
    TICKS_PER_DAY,
    OptimizationWeights,
    _add_disjunctive_fixed,
    _extract_fixed_windows,
    _field_curfew_tick,
    _iso_to_tick,
    _resolve_dates,
    _tick_to_iso,
    _time_tier_cost,
)
from diamondops.travel import ensure_travel_matrix, get_team_drive_minutes
from diamondops.validator import validate_tournament

VALID_PRESETS = ("minimal_churn", "compress_and_extend", "protect_top_seeds")
IMMUTABLE_STATUSES = {"completed", "in_progress", "cancelled", "forfeit", "bye"}
MIN_POOL_DROP_DEAD_MINUTES = 60
COMPRESSION_TIERS: Tuple[Tuple[int, str], ...] = (
    (90, "Tier 1 — Mild (1h 30m pool)"),
    (75, "Tier 2 — Moderate (1h 15m pool)"),
    (60, "Tier 3 — Severe (1h drop-dead pool)"),
)


def take_field_offline(fields: List[Field], field_name: str) -> Optional[Field]:
    """Legacy helper preserved for backwards compatibility; marks a field offline."""
    for f in fields:
        if f.name == field_name:
            f.active = False
            f.status = "closed - offline"
            return f
    return None


@dataclass
class GameDiff:
    game_id: int
    round: str
    old_field_id: Optional[int]
    new_field_id: Optional[int]
    old_field_name: Optional[str]
    new_field_name: Optional[str]
    old_start: Optional[str]
    new_start: Optional[str]
    duration_change: int
    teams_affected: List[str]
    old_status: str
    new_status: str
    reason: str
    old_duration: int = 105
    new_duration: int = 105


@dataclass
class ResolutionResult:
    preset: str
    status: str  # "OPTIMAL", "FEASIBLE", "INFEASIBLE", "TIMEOUT", "MODEL_INVALID"
    updated_schedule: List[Game]
    moved_games: List[int] = field(default_factory=list)
    postponed_games: List[int] = field(default_factory=list)
    forfeited_games: List[int] = field(default_factory=list)
    cancelled_games: List[int] = field(default_factory=list)
    game_diffs: List[GameDiff] = field(default_factory=list)
    soft_warnings: List[str] = field(default_factory=list)
    plain_english_summary: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    solve_seconds: float = 0.0


def _parse_naive_iso(iso_str: str, label: str = "now") -> datetime:
    """Parse an ISO-8601 local timestamp, rejecting timezone-aware offsets cleanly."""
    try:
        dt = datetime.fromisoformat(iso_str)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO timestamp for '{label}': '{iso_str}'") from exc
    if dt.tzinfo is not None:
        raise ValueError(
            f"Timezone-aware timestamp not supported for '{label}' ('{iso_str}'); "
            "use local tournament time without an offset (e.g. '2026-07-17T13:00:00')."
        )
    return dt


def _auto_finalize_past_games(work_data: TournamentData, now_dt: datetime) -> List[int]:
    """Mark past scheduled games ending on or before `now_dt` as completed."""
    finalized_ids: List[int] = []
    for g in sorted(work_data.schedule, key=lambda x: x.id):
        if g.status.strip().lower() != "scheduled" or not g.start_time:
            continue
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=int(g.duration_minutes))
        if en <= now_dt:
            g.status = "completed"
            finalized_ids.append(g.id)
    return finalized_ids


def _apply_disruption_events(
    work_data: TournamentData,
    closed_field_ids: Optional[Sequence[int]],
    withdrawn_team_ids: Optional[Sequence[int]],
) -> Tuple[List[int], List[int]]:
    """Apply field closures and team withdrawals, converting impacted games to forfeit/cancelled."""
    closed_set = {int(fid) for fid in (closed_field_ids or [])}
    for f in work_data.fields:
        if f.id in closed_set:
            f.active = False
            f.status = "closed - offline"

    withdrawn_set = {int(tid) for tid in (withdrawn_team_ids or [])}
    for t in work_data.teams:
        if t.id in withdrawn_set:
            t.status = "withdrawn"

    all_withdrawn = {t.id for t in work_data.teams if not t.is_active}
    policy = work_data.config.seeding_policy
    forfeited: List[int] = []
    cancelled: List[int] = []

    for g in work_data.schedule:
        if g.status.strip().lower() in IMMUTABLE_STATUSES:
            continue
        t1_out = g.team1_id is not None and g.team1_id in all_withdrawn
        t2_out = g.team2_id is not None and g.team2_id in all_withdrawn
        if t1_out and t2_out:
            g.status = "cancelled"
            g.result = None
            cancelled.append(g.id)
        elif t1_out or t2_out:
            winner_id = g.team2_id if t1_out else g.team1_id
            loser_id = g.team1_id if t1_out else g.team2_id
            g.status = "forfeit"
            g.result = GameResult(
                team1_score=policy.forfeit_loss_score if t1_out else policy.forfeit_win_score,
                team2_score=policy.forfeit_win_score if t1_out else policy.forfeit_loss_score,
                innings_played=0.0,
                winner_id=winner_id,
                loser_id=loser_id,
                is_forfeit=True,
                is_tie=False,
                rain_shortened=False,
            )
            forfeited.append(g.id)

    return forfeited, cancelled


def _effective_curfew_tick(f: Field, step: int, preset: str, unlit_curfew_hour: float = 20.5) -> int:
    """Allow +1h curfew extension ONLY on lighted fields under `compress_and_extend`."""
    curfew_hour = float(f.curfew_hour)
    if preset == "compress_and_extend" and f.has_lights:
        curfew_hour = min(23.0, curfew_hour + 1.0)
    unlit_min = int(round(float(unlit_curfew_hour) * 60))
    curfew_min = int(round(curfew_hour * 60)) if f.has_lights else min(int(round(curfew_hour * 60)), unlit_min)
    return curfew_min // step


def _classify_games(
    work_data: TournamentData,
    now_dt: datetime,
    delay_minutes: int,
    preset: str,
) -> Tuple[Set[int], Set[int], List[str], Dict[int, str]]:
    """
    Two-pass classification into (movable_ids, impacted_ids, urgent_warnings, reasons).
    Completed/in-progress/past games are immutable; freeze-horizon games stay locked
    unless on a closed field or shifted by `delay_minutes`. Under `compress_and_extend`,
    only games on affected days (or pool play) are eligible—protecting Sunday Finals.
    """
    field_by_id = {f.id: f for f in work_data.fields}
    freeze_end = now_dt + timedelta(minutes=int(work_data.config.freeze_horizon_minutes))

    impacted: Set[int] = set()
    movable: Set[int] = set()
    warnings: List[str] = []
    reasons: Dict[int, str] = {}
    future_non_frozen: List[Tuple[Game, datetime]] = []

    # Pass 1: directly impacted games + affected dates
    for g in work_data.schedule:
        status_norm = g.status.strip().lower()
        if status_norm in IMMUTABLE_STATUSES:
            continue
        if not g.start_time:
            impacted.add(g.id)
            movable.add(g.id)
            reasons[g.id] = "Unscheduled game"
            continue

        st = datetime.fromisoformat(g.start_time)
        if st < now_dt:
            continue

        in_freeze = now_dt <= st < freeze_end
        f_obj = field_by_id.get(g.field_id) if g.field_id is not None else None
        on_closed = f_obj is not None and not f_obj.is_available
        end_dt = st + timedelta(minutes=g.duration_minutes)
        past_curfew = False
        if f_obj is not None:
            curfew_tick = _field_curfew_tick(f_obj, 15, work_data.config.unlit_curfew_hour)
            past_curfew = end_dt.date() > st.date() or (end_dt.hour * 60 + end_dt.minute) > curfew_tick * 15

        is_impacted = on_closed or delay_minutes > 0 or past_curfew or status_norm in ("delayed", "postponed - tbd")
        if is_impacted:
            impacted.add(g.id)
            movable.add(g.id)
            parts = []
            if on_closed and f_obj is not None:
                parts.append(f"Field '{f_obj.name}' closed")
            if delay_minutes > 0:
                parts.append(f"Weather delay +{delay_minutes}m")
            if past_curfew:
                parts.append("Curfew conflict")
            if status_norm in ("delayed", "postponed - tbd") and not parts:
                parts.append("Previously delayed")
            reasons[g.id] = "; ".join(parts)

            if in_freeze:
                warnings.append(
                    f"URGENT freeze-horizon override: Game {g.id} ({st.strftime('%H:%M')}) "
                    f"forced to move ({reasons[g.id]})"
                )
        elif not in_freeze:
            future_non_frozen.append((g, st))

    # Pass 2: preset-scoped unaffected movable games
    for g, st in future_non_frozen:
        if preset == "protect_top_seeds":
            movable.add(g.id)
            reasons[g.id] = "Rebalanced to protect higher seed"
        elif preset == "compress_and_extend":
            if g.round.strip().lower() == "pool_play":
                movable.add(g.id)
                reasons[g.id] = "Adjusted under compress_and_extend"

    return movable, impacted, warnings, reasons


def _build_disruption_candidates(
    game: Game,
    dates: List[str],
    date_to_idx: Dict[str, int],
    work_data: TournamentData,
    now_tick: int,
    delay_ticks: int,
    dur_ticks: int,
    preset: str,
    step: int = 15,
    stride_minutes: int = 30,
) -> List[int]:
    stride_ticks = max(1, stride_minutes // step)
    num_days = len(dates)
    start_day_tick = int(round(float(work_data.config.start_hour) * 60)) // step
    end_hour = min(23.0, float(work_data.config.end_hour) + (1.0 if preset == "compress_and_extend" else 0.0))
    rname = game.round.strip().lower()
    if rname in ("semifinal", "championship"):
        lighted = [
            f
            for f in work_data.fields
            if f.is_available and f.has_lights and (not game.division or game.division in f.allowed_divisions)
        ]
        if lighted:
            end_hour = max(
                end_hour,
                max(
                    min(23.0, float(f.curfew_hour) + (1.0 if preset == "compress_and_extend" else 0.0)) for f in lighted
                ),
            )
    end_day_tick = int(round(end_hour * 60)) // step

    orig_tick = _iso_to_tick(game.start_time, date_to_idx, step) if game.start_time else now_tick
    min_tick = max(now_tick, orig_tick + delay_ticks)
    orig_day = orig_tick // TICKS_PER_DAY
    candidates: Set[int] = set()

    if 0 <= orig_day < num_days and (min_tick // TICKS_PER_DAY) == orig_day:
        if (min_tick % TICKS_PER_DAY) + dur_ticks <= end_day_tick:
            candidates.add(min_tick)

    for d_idx in range(max(0, orig_day), num_days):
        lo = max(start_day_tick, min_tick % TICKS_PER_DAY) if d_idx == min_tick // TICKS_PER_DAY else start_day_tick
        hi = end_day_tick
        if num_days >= 3 and rname == "pool_play" and d_idx == 1:
            hi = min(hi, (14 * 60 + 30) // step)
        elif num_days >= 3 and rname == "pool_play" and d_idx >= 2:
            continue
        t = lo
        while t + dur_ticks <= hi:
            candidates.add(d_idx * TICKS_PER_DAY + t)
            t += stride_ticks

    return sorted(candidates)


def _build_diffs_and_summary(
    preset: str,
    orig_by_id: Dict[int, Game],
    updated_schedule: List[Game],
    field_by_id: Dict[int, Field],
    team_by_id: Dict[int, Team],
    impacted_ids: Set[int],
    forfeited_ids: List[int],
    cancelled_ids: List[int],
    reasons: Dict[int, str],
    compression_tier: Optional[str] = None,
) -> Tuple[List[GameDiff], List[int], List[int], List[str], int, int]:
    diffs: List[GameDiff] = []
    moved_ids: List[int] = []
    postponed_ids: List[int] = []
    unaffected_moved = 0
    compressed_count = 0
    min_compressed_dur: Optional[int] = None

    for g in sorted(updated_schedule, key=lambda x: x.id):
        og = orig_by_id[g.id]
        field_changed = g.field_id != og.field_id
        time_changed = g.start_time != og.start_time
        dur_change = g.duration_minutes - og.duration_minutes
        status_changed = g.status != og.status
        if not (field_changed or time_changed or dur_change != 0 or status_changed):
            continue

        if dur_change < 0:
            compressed_count += 1
            if min_compressed_dur is None or g.duration_minutes < min_compressed_dur:
                min_compressed_dur = g.duration_minutes
        if g.status == "postponed - TBD":
            postponed_ids.append(g.id)
        elif field_changed or time_changed:
            moved_ids.append(g.id)
            if g.id not in impacted_ids:
                unaffected_moved += 1

        teams_affected = [
            team_by_id[tid].name for tid in (g.team1_id, g.team2_id) if tid is not None and tid in team_by_id
        ]
        if g.id in forfeited_ids:
            reason = "Team withdrawal (forfeit)"
        elif g.id in cancelled_ids:
            reason = "Both teams withdrawn (cancelled)"
        elif g.status == "postponed - TBD":
            reason = "Overflow capacity: postponed TBD"
        else:
            reason = reasons.get(g.id, "Schedule adjustment")

        old_f = field_by_id.get(og.field_id) if og.field_id is not None else None
        new_f = field_by_id.get(g.field_id) if g.field_id is not None else None
        diffs.append(
            GameDiff(
                game_id=g.id,
                round=g.round,
                old_field_id=og.field_id,
                new_field_id=g.field_id,
                old_field_name=old_f.name if old_f else None,
                new_field_name=new_f.name if new_f else None,
                old_start=og.start_time,
                new_start=g.start_time,
                duration_change=dur_change,
                teams_affected=teams_affected,
                old_status=og.status,
                new_status=g.status,
                reason=reason,
                old_duration=og.duration_minutes,
                new_duration=g.duration_minutes,
            )
        )

    if postponed_ids:
        summary = [
            f"Preset '{preset}': {len(moved_ids)} game(s) reassigned ({unaffected_moved} unaffected), "
            f"{len(postponed_ids)} postponed TBD."
        ]
    else:
        summary = [
            f"Preset '{preset}': {len(moved_ids)} game(s) reassigned ({unaffected_moved} unaffected). "
            "All games kept on the schedule (0 postponed)."
        ]
    if compressed_count and min_compressed_dur is not None:
        if compression_tier:
            summary.append(
                f"Applied {compression_tier}: shortened {compressed_count} pool-play game(s) to "
                f"{min_compressed_dur}m; all bracket games kept full length."
            )
        else:
            drop_dead_suffix = " (1h drop-dead)" if min_compressed_dur <= MIN_POOL_DROP_DEAD_MINUTES else ""
            summary.append(
                f"Shortened {compressed_count} pool-play game(s) to {min_compressed_dur}m{drop_dead_suffix}; "
                "all bracket games kept full length."
            )
    if forfeited_ids:
        summary.append(f"Recorded {len(forfeited_ids)} forfeit(s) due to team withdrawals.")
    if cancelled_ids:
        summary.append(f"Cancelled {len(cancelled_ids)} game(s) where both teams withdrew.")
    if not diffs:
        summary.append("No schedule changes required.")

    return diffs, moved_ids, postponed_ids, summary, unaffected_moved, compressed_count


def _build_resolution_result(
    preset: str,
    status_str: str,
    elapsed: float,
    work_data: TournamentData,
    orig_by_id: Dict[int, Game],
    impacted_ids: Set[int],
    forfeited_ids: List[int],
    cancelled_ids: List[int],
    urgent_warnings: List[str],
    reasons: Dict[int, str],
    compression_tier: Optional[str] = None,
    pool_game_length_minutes: Optional[int] = None,
    auto_finalized_count: int = 0,
) -> ResolutionResult:
    field_by_id = {f.id: f for f in work_data.fields}
    team_by_id = {t.id: t for t in work_data.teams}
    diffs, moved_ids, postponed_ids, summary, unaff, comp = _build_diffs_and_summary(
        preset,
        orig_by_id,
        work_data.schedule,
        field_by_id,
        team_by_id,
        impacted_ids,
        forfeited_ids,
        cancelled_ids,
        reasons,
        compression_tier=compression_tier,
    )
    m = evaluate_schedule_metrics(work_data)
    error_count = sum(1 for i in validate_tournament(work_data) if i.severity == "error")

    changed_ids = set(moved_ids) | set(postponed_ids) | set(forfeited_ids) | set(cancelled_ids)
    unaffected_count = max(0, len(work_data.schedule) - len(changed_ids))

    metrics: Dict[str, Any] = {
        "moved_count": len(moved_ids),
        "unaffected_count": unaffected_count,
        "unaffected_moved_count": unaff,
        "postponed_count": len(postponed_ids),
        "forfeited_count": len(forfeited_ids),
        "cancelled_count": len(cancelled_ids),
        "duration_compressed_count": comp,
        "validator_error_count": error_count,
        "top_seed_avg_travel_min": m["top_seed_avg_travel_min"],
        "top_seed_turf_pct": m["top_seed_turf_pct"],
        "solve_seconds": elapsed,
        "auto_finalized_count": auto_finalized_count,
    }
    if compression_tier is not None:
        metrics["compression_tier"] = compression_tier
    if pool_game_length_minutes is not None:
        metrics["pool_game_length_minutes"] = pool_game_length_minutes

    return ResolutionResult(
        preset=preset,
        status=status_str,
        updated_schedule=work_data.schedule,
        moved_games=moved_ids,
        postponed_games=postponed_ids,
        forfeited_games=forfeited_ids,
        cancelled_games=cancelled_ids,
        game_diffs=diffs,
        soft_warnings=urgent_warnings,
        plain_english_summary=summary,
        metrics=metrics,
        solve_seconds=elapsed,
    )


def _solve_disruption_model(
    work_data: TournamentData,
    movable_ids: Set[int],
    now: str,
    delay_minutes: int,
    preset: str,
    time_limit_s: float,
    respect_assigned_umpires: bool,
    pool_target_duration: Optional[int] = None,
) -> str:
    """Build and solve the targeted CP-SAT model, updating `work_data.schedule` in place."""
    from ortools.sat.python import cp_model

    weights = OptimizationWeights()
    step = weights.slot_step_minutes
    field_by_id = {f.id: f for f in work_data.fields}
    team_by_id = {t.id: t for t in work_data.teams}
    travel_matrix = ensure_travel_matrix(work_data)

    dates = _resolve_dates(work_data)
    date_to_idx = {d: i for i, d in enumerate(dates)}
    now_tick = _iso_to_tick(now, date_to_idx, step)
    delay_ticks = max(0, math.ceil(int(delay_minutes) / step))
    eff_buffer = (
        min(work_data.config.buffer_minutes, 15) if preset == "compress_and_extend" else work_data.config.buffer_minutes
    )
    buf_ticks = max(0, math.ceil(eff_buffer / step))
    rest_ticks = max(0, math.ceil(weights.min_rest_minutes / step))
    top_cutoff = max(1, math.ceil(len(work_data.teams) * weights.top_seed_fraction))
    max_horizon_tick = (len(dates) + 1) * TICKS_PER_DAY

    min_pool_len = (
        int(pool_target_duration)
        if pool_target_duration is not None
        else max(MIN_POOL_DROP_DEAD_MINUTES, int(work_data.config.min_game_length))
    )
    target_dur = {
        g.id: (
            min(g.duration_minutes, min_pool_len)
            if (preset == "compress_and_extend" and g.round.strip().lower() == "pool_play")
            else g.duration_minutes
        )
        for g in work_data.schedule
        if g.id in movable_ids
    }
    fixed = _extract_fixed_windows(
        work_data.schedule, movable_ids, team_by_id, date_to_idx, step, respect_assigned_umpires
    )

    model = cp_model.CpModel()
    start_tick_var: Dict[int, Any] = {}
    postponed_var: Dict[int, Any] = {}
    present: Dict[Tuple[int, int], Any] = {}
    compatible_fields: Dict[int, List[Field]] = {}
    field_intervals: Dict[int, List[Any]] = defaultdict(list)
    team_intervals: Dict[int, List[Any]] = defaultdict(list)
    coach_intervals: Dict[str, List[Any]] = defaultdict(list)
    umpire_intervals: Dict[int, List[Any]] = defaultdict(list)
    objective_terms: List[Any] = []

    for g in sorted(work_data.schedule, key=lambda x: x.id):
        if g.id not in movable_ids:
            continue
        dur_ticks = max(1, math.ceil(target_dur[g.id] / step))
        compat = sorted(
            [f for f in work_data.fields if f.is_available and (not g.division or g.division in f.allowed_divisions)],
            key=lambda f: f.id,
        )
        if g.round.strip().lower() in ("semifinal", "championship"):
            lighted = [f for f in compat if f.has_lights]
            if lighted:
                compat = lighted
        compatible_fields[g.id] = compat
        stride_min = 15
        candidates = _build_disruption_candidates(
            g,
            dates,
            date_to_idx,
            work_data,
            now_tick,
            delay_ticks,
            dur_ticks,
            preset,
            step=step,
            stride_minutes=stride_min,
        )

        p_var = model.NewBoolVar(f"post_{g.id}")
        postponed_var[g.id] = p_var
        is_sched = p_var.Not()

        has_top_seed = any(tid in team_by_id and team_by_id[tid].seed <= top_cutoff for tid in (g.team1_id, g.team2_id))
        postpone_cost = 50000 + (8000 if has_top_seed else 0) + (5000 if g.round != "pool_play" else 0)
        objective_terms.append(postpone_cost * p_var)

        if not compat or not candidates:
            model.Add(p_var == 1)
            continue

        orig_tick = _iso_to_tick(g.start_time, date_to_idx, step) if g.start_time else candidates[0]
        s_idx = model.NewIntVar(0, len(candidates) - 1, f"dsidx_{g.id}")
        s_tick = model.NewIntVarFromDomain(cp_model.Domain.FromValues(candidates), f"dst_{g.id}")
        model.AddElement(s_idx, candidates, s_tick)
        start_tick_var[g.id] = s_tick

        # Hoist start-in-day element constraint ONCE per game (reused across all fields)
        ind_vals = [t % TICKS_PER_DAY for t in candidates]
        ind_var = model.NewIntVar(min(ind_vals), max(ind_vals), f"dind_{g.id}")
        model.AddElement(s_idx, ind_vals, ind_var)

        # Warm-start hints from current slot when valid
        hint_tick = orig_tick + delay_ticks
        if hint_tick in candidates:
            model.AddHint(s_tick, hint_tick)
            model.AddHint(s_idx, candidates.index(hint_tick))
            model.AddHint(p_var, 0)

        f_bools = []
        for f in compat:
            b = model.NewBoolVar(f"dp_{g.id}_{f.id}")
            present[(g.id, f.id)] = b
            f_bools.append(b)
            if g.field_id == f.id:
                model.AddHint(b, 1)

            model.Add(
                ind_var + dur_ticks <= _effective_curfew_tick(f, step, preset, work_data.config.unlit_curfew_hour)
            ).OnlyEnforceIf(b)
            end_buf = model.NewIntVar(0, max_horizon_tick, f"deb_{g.id}_{f.id}")
            field_intervals[f.id].append(
                model.NewOptionalIntervalVar(s_tick, dur_ticks + buf_ticks, end_buf, b, f"div_f_{g.id}_{f.id}")
            )
            _add_disjunctive_fixed(
                model, s_tick, dur_ticks, buf_ticks, fixed.fields.get(f.id, []), f"daf_{g.id}_{f.id}", guard=b
            )

        model.AddExactlyOne([p_var] + f_bools)

        seen_coaches: Set[str] = set()
        for tid in (g.team1_id, g.team2_id):
            if tid is not None and tid in team_by_id:
                end_rest = model.NewIntVar(0, max_horizon_tick, f"der_{g.id}_{tid}")
                team_intervals[tid].append(
                    model.NewOptionalIntervalVar(
                        s_tick, dur_ticks + rest_ticks, end_rest, is_sched, f"div_t_{g.id}_{tid}"
                    )
                )
                _add_disjunctive_fixed(
                    model, s_tick, dur_ticks, rest_ticks, fixed.teams.get(tid, []), f"dat_{g.id}_{tid}", guard=is_sched
                )
                coach = team_by_id[tid].head_coach
                if coach and coach not in seen_coaches:
                    seen_coaches.add(coach)
                    end_crest = model.NewIntVar(0, max_horizon_tick, f"dec_{g.id}_{coach}")
                    coach_intervals[coach].append(
                        model.NewOptionalIntervalVar(
                            s_tick, dur_ticks + rest_ticks, end_crest, is_sched, f"div_c_{g.id}_{coach}"
                        )
                    )
                    _add_disjunctive_fixed(
                        model,
                        s_tick,
                        dur_ticks,
                        rest_ticks,
                        fixed.coaches.get(coach, []),
                        f"dac_{g.id}_{coach}",
                        guard=is_sched,
                    )

        if respect_assigned_umpires:
            for uid in set(g.umpire_ids):
                end_urest = model.NewIntVar(0, max_horizon_tick, f"deu_{g.id}_{uid}")
                umpire_intervals[uid].append(
                    model.NewOptionalIntervalVar(
                        s_tick, dur_ticks + buf_ticks, end_urest, is_sched, f"div_u_{g.id}_{uid}"
                    )
                )
                _add_disjunctive_fixed(
                    model, s_tick, dur_ticks, buf_ticks, fixed.umpires.get(uid, []), f"dau_{g.id}_{uid}", guard=is_sched
                )

        time_costs = []
        for t in candidates:
            tier = _time_tier_cost((t % TICKS_PER_DAY) * step // 60, work_data, weights)
            day_shift = max(0, (t // TICKS_PER_DAY) - (orig_tick // TICKS_PER_DAY))
            tick_shift = abs(t - (orig_tick + delay_ticks))
            if preset == "protect_top_seeds" and has_top_seed:
                time_costs.append(tier * 6 + day_shift * 900 + tick_shift * 15)
            elif preset == "protect_top_seeds":
                time_costs.append(tier + day_shift * 400 + tick_shift * 4)
            elif preset == "compress_and_extend":
                time_costs.append(tier + day_shift * 2500 + tick_shift * 12)
            else:
                time_costs.append(tier + day_shift * 1200 + tick_shift * 20)

        tc_var = model.NewIntVar(0, max(time_costs) if time_costs else 0, f"dtc_{g.id}")
        model.AddElement(s_idx, time_costs, tc_var)
        objective_terms.append(tc_var)

        orig_f = field_by_id.get(g.field_id) if g.field_id is not None else None
        for f in compat:
            f_cost = 0
            if travel_matrix is not None:
                for tid in (g.team1_id, g.team2_id):
                    if tid is None or tid not in team_by_id:
                        continue
                    tw = 5 if (preset == "protect_top_seeds" and team_by_id[tid].seed <= top_cutoff) else 1
                    mins = get_team_drive_minutes(team_by_id[tid], f.id, travel_matrix, field_by_id=field_by_id)
                    if mins is not None:
                        f_cost += int(round(mins * weights.travel_per_minute * tw))
            if f.surface.strip().lower() != "turf":
                f_cost += 600 if (preset == "protect_top_seeds" and has_top_seed) else 50
            if orig_f is not None and f.id != orig_f.id:
                same_cmp = bool(orig_f.complex and f.complex == orig_f.complex)
                if preset == "minimal_churn":
                    f_cost += 200 if same_cmp else 600
                elif preset == "protect_top_seeds" and has_top_seed:
                    f_cost += 500 if same_cmp else 1800
                elif preset == "protect_top_seeds":
                    f_cost += 10 if same_cmp else 40
                else:
                    f_cost += 150 if same_cmp else 400
            if f_cost > 0:
                objective_terms.append(f_cost * present[(g.id, f.id)])

    for iv_map in (field_intervals, team_intervals, coach_intervals, umpire_intervals):
        for ivs in iv_map.values():
            if len(ivs) > 1:
                model.AddNoOverlap(ivs)

    game_by_id = {g.id: g for g in work_data.schedule}
    for g in work_data.schedule:
        if g.id not in movable_ids or g.id not in start_tick_var:
            continue
        for fid in (g.feeder_game1_id, g.feeder_game2_id):
            if fid is None or fid not in game_by_id:
                continue
            fg = game_by_id[fid]
            fg_dur = max(1, math.ceil(target_dur.get(fid, fg.duration_minutes) / step))
            if fid in start_tick_var:
                model.AddImplication(postponed_var[fid], postponed_var[g.id])
                model.Add(start_tick_var[g.id] >= start_tick_var[fid] + fg_dur + rest_ticks).OnlyEnforceIf(
                    [postponed_var[g.id].Not(), postponed_var[fid].Not()]
                )
            elif fg.start_time and fg.status.strip().lower() != "postponed - tbd":
                fg_start = _iso_to_tick(fg.start_time, date_to_idx, step)
                model.Add(start_tick_var[g.id] >= fg_start + fg_dur + rest_ticks).OnlyEnforceIf(
                    postponed_var[g.id].Not()
                )

    model.Minimize(sum(objective_terms))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(
        0.25, float(time_limit_s) - (1.45 if (work_data.umpires and not respect_assigned_umpires) else 0.55)
    )
    solver.parameters.num_search_workers = 4
    solver.parameters.interleave_search = True
    solver.parameters.random_seed = 13

    code = solver.Solve(model)
    status_map = {
        cp_model.OPTIMAL: "OPTIMAL",
        cp_model.FEASIBLE: "FEASIBLE",
        cp_model.INFEASIBLE: "INFEASIBLE",
        cp_model.MODEL_INVALID: "MODEL_INVALID",
        cp_model.UNKNOWN: "TIMEOUT",
    }
    status_str = status_map.get(code, "INFEASIBLE")

    if code in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for g in work_data.schedule:
            if g.id not in movable_ids:
                continue
            if solver.Value(postponed_var[g.id]) == 1:
                if g.original_start_time is None and g.start_time is not None:
                    g.original_start_time = g.start_time
                g.status = "postponed - TBD"
                g.field_id = None
                g.start_time = None
                continue
            new_start = _tick_to_iso(solver.Value(start_tick_var[g.id]), dates, step)
            new_fid = next(f.id for f in compatible_fields[g.id] if solver.Value(present[(g.id, f.id)]) == 1)
            if (
                (new_start != g.start_time or new_fid != g.field_id)
                and g.original_start_time is None
                and g.start_time is not None
            ):
                g.original_start_time = g.start_time
            g.start_time = new_start
            g.field_id = new_fid
            g.duration_minutes = target_dur[g.id]
            if g.status.strip().lower() in ("delayed", "postponed - tbd"):
                g.status = "scheduled"

    return status_str


def resolve_disruption(
    data: TournamentData,
    now: str,
    preset: str = "minimal_churn",
    closed_field_ids: Optional[Sequence[int]] = None,
    delay_minutes: int = 0,
    withdrawn_team_ids: Optional[Sequence[int]] = None,
    time_limit_s: float = 5.0,
    respect_assigned_umpires: bool = False,
    auto_finalize_past_games: bool = True,
) -> ResolutionResult:
    """
    Targeted CP-SAT disruption re-solver honoring completed/in-progress games,
    freeze horizons, field lighting/curfews, and graceful overflow postponement.
    """
    if preset not in VALID_PRESETS:
        raise ValueError(f"Unknown preset '{preset}'. Expected one of {VALID_PRESETS}")
    if float(time_limit_s) <= 0:
        raise ValueError(f"time_limit_s must be > 0, got {time_limit_s}")

    t0 = time.perf_counter()
    work_data = copy.deepcopy(data)
    now_dt = _parse_naive_iso(now, label="now")
    auto_finalized_ids = _auto_finalize_past_games(work_data, now_dt) if auto_finalize_past_games else []
    orig_by_id = {g.id: copy.deepcopy(g) for g in work_data.schedule}

    forfeited_ids, cancelled_ids = _apply_disruption_events(work_data, closed_field_ids, withdrawn_team_ids)
    movable_ids, impacted_ids, urgent_warnings, reasons = _classify_games(work_data, now_dt, int(delay_minutes), preset)
    if auto_finalized_ids:
        urgent_warnings.insert(
            0,
            f"Auto-finalized {len(auto_finalized_ids)} past scheduled game(s) ending on or before "
            f"{now} as completed (pass auto_finalize_past_games=False to disable).",
        )

    compression_tier: Optional[str] = None
    pool_game_length_minutes: Optional[int] = None

    if not movable_ids:
        status_str = "OPTIMAL"
    elif preset == "compress_and_extend":
        ump_reserve = 0.65 if (not respect_assigned_umpires and work_data.umpires) else 0.0
        solve_budget = max(1.0, float(time_limit_s) - ump_reserve)
        tier_shares = (0.55, 0.30, 1.0)
        tier_floors = (0.8, 0.6, 0.25)

        best_tuple: Optional[Tuple[int, int, str, TournamentData, str, int]] = None
        last_nonfeasible_status: Optional[str] = None
        for idx, (tier_min, tier_label) in enumerate(COMPRESSION_TIERS):
            elapsed_so_far = time.perf_counter() - t0
            remaining_budget = solve_budget - elapsed_so_far
            if idx > 0 and remaining_budget <= 0.25:
                break
            tier_limit = (
                remaining_budget
                if idx == len(COMPRESSION_TIERS) - 1
                else min(remaining_budget, max(tier_floors[idx], solve_budget * tier_shares[idx]))
            )
            candidate_data = copy.deepcopy(work_data)
            cand_status = _solve_disruption_model(
                candidate_data,
                movable_ids,
                now,
                int(delay_minutes),
                preset,
                max(0.25, tier_limit),
                respect_assigned_umpires,
                pool_target_duration=tier_min,
            )
            if cand_status in ("OPTIMAL", "FEASIBLE"):
                postp_cnt = sum(1 for g in candidate_data.schedule if g.status == "postponed - TBD")
                # Lower postponed count wins; tie-break prefers longer (lighter-cut) games.
                score_key = (postp_cnt, -tier_min)
                if best_tuple is None or score_key < (best_tuple[0], best_tuple[1]):
                    best_tuple = (postp_cnt, -tier_min, cand_status, candidate_data, tier_label, tier_min)
                if postp_cnt == 0:
                    break
            else:
                last_nonfeasible_status = cand_status

        if best_tuple is not None:
            _, _, status_str, work_data, compression_tier, pool_game_length_minutes = best_tuple
        else:
            status_str = last_nonfeasible_status or "INFEASIBLE"
    else:
        status_str = _solve_disruption_model(
            work_data, movable_ids, now, int(delay_minutes), preset, time_limit_s, respect_assigned_umpires
        )

    if movable_ids and status_str in ("OPTIMAL", "FEASIBLE") and not respect_assigned_umpires and work_data.umpires:
        from diamondops.umpires import assign_umpires

        ump_budget = max(0.6, min(1.2, float(time_limit_s) - (time.perf_counter() - t0) - 0.1))
        ump_res = assign_umpires(work_data, schedule=work_data.schedule, time_limit_s=ump_budget)
        if ump_res.status in ("OPTIMAL", "FEASIBLE"):
            work_data.schedule = ump_res.schedule
            urgent_warnings.extend(ump_res.warnings)
        else:
            for g in work_data.schedule:
                if g.id in movable_ids:
                    g.umpire_ids = []
            urgent_warnings.append(
                f"Umpire crew reassignment did not converge ({ump_res.status}); cleared umpire_ids on moved games"
            )

    elapsed = round(time.perf_counter() - t0, 4)
    return _build_resolution_result(
        preset,
        status_str,
        elapsed,
        work_data,
        orig_by_id,
        impacted_ids,
        forfeited_ids,
        cancelled_ids,
        urgent_warnings,
        reasons,
        compression_tier=compression_tier,
        pool_game_length_minutes=pool_game_length_minutes,
        auto_finalized_count=len(auto_finalized_ids),
    )


def compare_presets(
    data: TournamentData,
    now: str,
    presets: Tuple[str, ...] = VALID_PRESETS,
    closed_field_ids: Optional[Sequence[int]] = None,
    delay_minutes: int = 0,
    withdrawn_team_ids: Optional[Sequence[int]] = None,
    time_limit_s: float = 5.0,
    respect_assigned_umpires: bool = False,
    auto_finalize_past_games: bool = True,
) -> Dict[str, ResolutionResult]:
    """Run multiple mitigation presets side-by-side for director comparison."""
    return {
        p: resolve_disruption(
            data=data,
            now=now,
            preset=p,
            closed_field_ids=closed_field_ids,
            delay_minutes=delay_minutes,
            withdrawn_team_ids=withdrawn_team_ids,
            time_limit_s=time_limit_s,
            respect_assigned_umpires=respect_assigned_umpires,
            auto_finalize_past_games=auto_finalize_past_games,
        )
        for p in presets
    }


def print_preset_comparison(results: Dict[str, ResolutionResult]) -> None:
    print("\nDIAMONDOPS DISRUPTION MITIGATION PRESETS")
    print("=" * 72)
    print(f"{'Preset':<22} {'Moved':>6} {'Unaff':>6} {'Postp':>6} {'Comp':>6} {'Err':>4} {'Time':>7}")
    print("-" * 72)
    for name, res in results.items():
        m = res.metrics
        print(
            f"{name:<22} {m.get('moved_count', 0):>6d} {m.get('unaffected_moved_count', 0):>6d} "
            f"{m.get('postponed_count', 0):>6d} {m.get('duration_compressed_count', 0):>6d} "
            f"{m.get('validator_error_count', 0):>4d} {res.solve_seconds:>6.3f}s"
        )
    print("-" * 72)
    for name, res in results.items():
        print(f"[{name}] {res.plain_english_summary[0]}")
