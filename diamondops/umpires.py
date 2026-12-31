from __future__ import annotations

import copy
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from diamondops.models import Field, Game, TournamentData, Umpire

ACTIVE_ASSIGN_STATUSES = {"scheduled", "in_progress", "completed", "delayed"}


@dataclass
class UmpireAssignmentResult:
    status: str  # "OPTIMAL", "FEASIBLE", "INFEASIBLE", "TIMEOUT", "MODEL_INVALID"
    schedule: List[Game]
    assigned_slots: int
    required_slots: int
    unassigned_slots: int
    home_complex_rate: float
    max_daily_load: int
    warnings: List[str] = field(default_factory=list)
    solve_seconds: float = 0.0


def _games_conflict_for_umpire(
    g1: Game,
    w1: Tuple[datetime, datetime],
    g2: Game,
    w2: Tuple[datetime, datetime],
    field_by_id: Dict[int, Field],
    same_complex_buffer_min: int,
    transit_buffer_min: int,
) -> bool:
    """Return True if one umpire cannot work both games (overlap or tight cross-complex jump)."""
    if w1[0] > w2[0]:
        g1, w1, g2, w2 = g2, w2, g1, w1
    gap_min = (w2[0] - w1[1]).total_seconds() / 60.0
    if gap_min < 0:
        return True
    if w1[0].date() != w2[0].date():
        return False
    f1 = field_by_id.get(g1.field_id) if g1.field_id is not None else None
    f2 = field_by_id.get(g2.field_id) if g2.field_id is not None else None
    cross_complex = bool(f1 and f2 and f1.complex and f2.complex and f1.complex != f2.complex)
    required_gap = max(same_complex_buffer_min, transit_buffer_min) if cross_complex else same_complex_buffer_min
    return gap_min < required_gap


def recommended_umpire_time_limit(num_games: int) -> float:
    """Auto-scale umpire CP-SAT time limit proportionally with game count."""
    if num_games <= 45:
        return 2.0
    return round(max(2.0, min(15.0, num_games * 0.12)), 2)


def assign_umpires(
    data: TournamentData,
    schedule: Optional[List[Game]] = None,
    transit_buffer_minutes: int = 30,
    max_daily_games: int = 4,
    bracket_umpires: int = 2,
    pool_umpires: int = 2,
    time_limit_s: Optional[float] = None,
) -> UmpireAssignmentResult:
    """
    Assign certified umpires across games using OR-Tools CP-SAT.
    Every active game (pool play and bracket) requires 2 certified umpires by default.
    Enforces hard no-overlap + inter-complex transit buffers, keeps umpires at their
    home complex when possible, balances daily/total workload, and emits soft warnings
    instead of returning INFEASIBLE if a peak timeslot is under-staffed.
    """
    from ortools.sat.python import cp_model

    if int(pool_umpires) < 0 or int(bracket_umpires) < 0:
        raise ValueError(
            f"pool_umpires and bracket_umpires must be >= 0, got pool={pool_umpires}, bracket={bracket_umpires}"
        )
    if time_limit_s is not None and float(time_limit_s) <= 0:
        raise ValueError(f"time_limit_s must be > 0, got {time_limit_s}")

    t0 = time.perf_counter()
    work_schedule = copy.deepcopy(schedule if schedule is not None else data.schedule)
    field_by_id = {f.id: f for f in data.fields}
    available_umpires: List[Umpire] = sorted([u for u in data.umpires if u.available], key=lambda u: u.id)

    target_games: List[Tuple[Game, Tuple[datetime, datetime], int]] = []
    for g in sorted(work_schedule, key=lambda x: (x.start_time or "", x.id)):
        if g.status.strip().lower() not in ACTIVE_ASSIGN_STATUSES:
            continue
        if not g.start_time or g.field_id is None:
            continue
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=int(g.duration_minutes))
        req = bracket_umpires if g.round.strip().lower() != "pool_play" else pool_umpires
        target_games.append((g, (st, en), req))

    if not target_games:
        return UmpireAssignmentResult(
            status="OPTIMAL",
            schedule=work_schedule,
            assigned_slots=0,
            required_slots=0,
            unassigned_slots=0,
            home_complex_rate=100.0,
            max_daily_load=0,
            warnings=[],
            solve_seconds=round(time.perf_counter() - t0, 4),
        )

    model = cp_model.CpModel()
    x: Dict[Tuple[int, int], Any] = {}
    shortfall: Dict[int, Any] = {}
    objective_terms: List[Any] = []
    eligible_by_game: Dict[int, List[Umpire]] = {}
    total_required = 0

    for g, _, req in target_games:
        total_required += req
        elig = [
            u
            for u in available_umpires
            if (not g.division or not u.certified_divisions or g.division in u.certified_divisions)
        ]
        eligible_by_game[g.id] = elig
        f_obj = field_by_id.get(g.field_id) if g.field_id is not None else None
        g_complex = f_obj.complex if f_obj else ""

        row_vars = []
        for u in elig:
            b = model.NewBoolVar(f"u_{g.id}_{u.id}")
            x[(g.id, u.id)] = b
            row_vars.append(b)
            if u.home_complex and g_complex and u.home_complex != g_complex:
                objective_terms.append(80 * b)

        sf = model.NewIntVar(0, req, f"usf_{g.id}")
        shortfall[g.id] = sf
        model.Add(sum(row_vars) + sf == req)
        objective_terms.append(50000 * sf)

    # Hard conflict constraints (overlap + cross-complex transit buffer) + same-day switch preference
    same_buf = int(data.config.buffer_minutes)
    for i in range(len(target_games)):
        g1, w1, _ = target_games[i]
        f1 = field_by_id.get(g1.field_id) if g1.field_id is not None else None
        c1 = f1.complex if f1 else ""
        elig1 = {u.id for u in eligible_by_game[g1.id]}
        for j in range(i + 1, len(target_games)):
            g2, w2, _ = target_games[j]
            f2 = field_by_id.get(g2.field_id) if g2.field_id is not None else None
            c2 = f2.complex if f2 else ""
            shared = elig1 & {u.id for u in eligible_by_game[g2.id]}
            if not shared:
                continue
            if _games_conflict_for_umpire(g1, w1, g2, w2, field_by_id, same_buf, transit_buffer_minutes):
                for uid in shared:
                    model.Add(x[(g1.id, uid)] + x[(g2.id, uid)] <= 1)
            elif w1[0].date() == w2[0].date() and c1 and c2 and c1 != c2:
                for uid in shared:
                    both = model.NewBoolVar(f"usw_{g1.id}_{g2.id}_{uid}")
                    model.AddBoolAnd([x[(g1.id, uid)], x[(g2.id, uid)]]).OnlyEnforceIf(both)
                    model.AddBoolOr([x[(g1.id, uid)].Not(), x[(g2.id, uid)].Not()]).OnlyEnforceIf(both.Not())
                    objective_terms.append(200 * both)

    # Daily load cap and total workload balance
    games_by_day: Dict[str, List[Game]] = defaultdict(list)
    for g, (st, _), _ in target_games:
        games_by_day[st.date().isoformat()].append(g)

    max_total = model.NewIntVar(0, len(target_games), "u_max_total")
    for u in available_umpires:
        u_all = [x[(g.id, u.id)] for g, _, _ in target_games if (g.id, u.id) in x]
        if not u_all:
            continue
        model.Add(max_total >= sum(u_all))
        for day_str, day_games in games_by_day.items():
            u_day = [x[(g.id, u.id)] for g in day_games if (g.id, u.id) in x]
            if len(u_day) > max_daily_games:
                excess = model.NewIntVar(0, len(u_day), f"uex_{u.id}_{day_str}")
                model.Add(excess >= sum(u_day) - max_daily_games)
                objective_terms.append(400 * excess)
    objective_terms.append(30 * max_total)

    model.Minimize(sum(objective_terms))
    solver = cp_model.CpSolver()
    eff_time_limit = recommended_umpire_time_limit(len(target_games)) if time_limit_s is None else float(time_limit_s)
    solver.parameters.max_time_in_seconds = max(0.25, eff_time_limit - 0.35)
    solver.parameters.num_search_workers = 4
    solver.parameters.interleave_search = True
    solver.parameters.random_seed = 13

    code = solver.Solve(model)
    elapsed = round(time.perf_counter() - t0, 4)
    status_map = {
        cp_model.OPTIMAL: "OPTIMAL",
        cp_model.FEASIBLE: "FEASIBLE",
        cp_model.INFEASIBLE: "INFEASIBLE",
        cp_model.MODEL_INVALID: "MODEL_INVALID",
        cp_model.UNKNOWN: "TIMEOUT",
    }
    status_str = status_map.get(code, "INFEASIBLE")

    warnings: List[str] = []
    assigned_slots = 0
    home_hits = 0
    ump_daily: Dict[Tuple[int, str], int] = defaultdict(int)
    ump_by_id = {u.id: u for u in available_umpires}

    if code in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for g, (st, _), req in target_games:
            chosen = [u.id for u in eligible_by_game[g.id] if solver.Value(x[(g.id, u.id)]) == 1]
            g.umpire_ids = chosen
            assigned_slots += len(chosen)
            f_obj = field_by_id.get(g.field_id) if g.field_id is not None else None
            g_complex = f_obj.complex if f_obj else ""
            day_str = st.date().isoformat()
            for uid in chosen:
                ump_daily[(uid, day_str)] += 1
                u_obj = ump_by_id[uid]
                if not u_obj.home_complex or u_obj.home_complex == g_complex:
                    home_hits += 1
            if len(chosen) < req:
                warnings.append(
                    f"Under-staffed: Game {g.id} ({g.start_time}) assigned {len(chosen)}/{req} certified umpire(s)"
                )

    unassigned = max(0, total_required - assigned_slots)
    home_rate = round((home_hits / assigned_slots) * 100.0, 1) if assigned_slots else 0.0
    max_load = max(ump_daily.values()) if ump_daily else 0

    return UmpireAssignmentResult(
        status=status_str,
        schedule=work_schedule,
        assigned_slots=assigned_slots,
        required_slots=total_required,
        unassigned_slots=unassigned,
        home_complex_rate=home_rate,
        max_daily_load=max_load,
        warnings=warnings,
        solve_seconds=elapsed,
    )
