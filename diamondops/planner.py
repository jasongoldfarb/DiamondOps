from __future__ import annotations

from datetime import datetime
from math import ceil, floor, log2
from typing import Any, Dict, List, Optional, Sequence, Tuple


def calculate_byes(teams: int, bracket_size: Optional[int] = None) -> int:
    """Calculate required first-round bracket byes."""
    if teams <= 1:
        return 0
    if bracket_size is not None:
        return max(0, int(bracket_size) - int(teams))
    bracket = 2 ** ceil(log2(teams))
    return int(bracket - teams)


def bracket_games(bracket_size: int, teams: Optional[int] = None) -> int:
    """Return number of single-elimination bracket games."""
    participants = int(bracket_size) if teams is None else min(int(bracket_size), int(teams))
    return max(0, participants - 1)


def total_games(
    teams: int,
    guarantee: int,
    bracket_size: Optional[int] = None,
    all_teams_bracket: bool = False,
) -> int:
    """Calculate total tournament games (pool play + optional single-elim bracket)."""
    pool = ceil((teams * guarantee) / 2)
    if all_teams_bracket:
        elim = bracket_games(teams, teams=teams)
    elif bracket_size:
        elim = bracket_games(bracket_size, teams=teams)
    else:
        elim = 0
    return int(pool + elim)


def risk_level(utilization: float) -> str:
    if utilization >= 95:
        return "CRITICAL"
    elif utilization >= 85:
        return "HIGH"
    elif utilization >= 70:
        return "MEDIUM"
    return "LOW"


def _effective_field_end_hour(
    field_obj: Any,
    end_hour: float,
    unlit_curfew_hour: float = 20.5,
) -> float:
    """Return a field's usable end hour honoring both field curfew and unlit dusk limit."""
    curfew = float(getattr(field_obj, "curfew_hour", end_hour))
    eff = min(float(end_hour), curfew)
    if not bool(getattr(field_obj, "has_lights", True)):
        eff = min(eff, float(unlit_curfew_hour))
    return eff


def _field_end_hours(
    fields: int,
    end_hour: float,
    field_configs: Optional[Sequence[Any]] = None,
    unlit_curfew_hour: float = 20.5,
) -> List[float]:
    count = max(0, int(fields))
    if not field_configs:
        return [float(end_hour)] * count
    hours = [
        _effective_field_end_hour(f, end_hour, unlit_curfew_hour=unlit_curfew_hour)
        for f in list(field_configs)[:count]
    ]
    if len(hours) < count:
        hours.extend([float(end_hour)] * (count - len(hours)))
    return hours


def _slots_for_length(
    fields: int,
    days: int,
    start_hour: float,
    end_hour: float,
    game_length: int,
    buffer: int,
    field_configs: Optional[Sequence[Any]] = None,
    unlit_curfew_hour: float = 20.5,
) -> Tuple[int, int]:
    slot_size = max(1, game_length + buffer)
    end_hours = _field_end_hours(
        fields=fields,
        end_hour=end_hour,
        field_configs=field_configs,
        unlit_curfew_hour=unlit_curfew_hour,
    )
    per_field_counts = [
        int(floor(max(0.0, (eh - start_hour) * 60.0) / slot_size))
        for eh in end_hours
    ]
    total_per_day = sum(per_field_counts)
    avg_per_field = per_field_counts[0] if len(set(per_field_counts)) == 1 else (
        max(per_field_counts) if per_field_counts else 0
    )
    return avg_per_field, total_per_day * max(0, days)


def _max_teams_for_slots(
    available_slots: int,
    guarantee: int,
    bracket_size: Optional[int],
    max_utilization: float = 100.0,
    all_teams_bracket: bool = False,
) -> int:
    usable_slots = int(floor(available_slots * (max_utilization / 100.0)))
    if guarantee <= 0:
        return 0
    t = 0
    while (
        total_games(
            t + 1,
            guarantee,
            bracket_size=bracket_size,
            all_teams_bracket=all_teams_bracket,
        )
        <= usable_slots
    ):
        t += 1
        if t > 500:
            break
    return t


def suggest_game_duration(
    teams: int,
    guarantee: int,
    fields: int,
    days: int,
    start_hour: float,
    end_hour: float,
    min_game_length: int = 75,
    max_game_length: int = 105,
    buffer: int = 30,
    bracket_size: Optional[int] = None,
    target_utilization: float = 85.0,
    all_teams_bracket: bool = False,
    field_configs: Optional[Sequence[Any]] = None,
    unlit_curfew_hour: float = 20.5,
) -> Dict[str, Any]:
    """
    Recommend the longest game length in [min_game_length, max_game_length]
    that stays under `target_utilization`, honoring per-field curfews when supplied.
    """
    pool_count = ceil((teams * guarantee) / 2)
    odd_pool_matchup_note: Optional[str] = None
    if (teams * guarantee) % 2 == 1:
        odd_pool_matchup_note = "1 team plays an extra pool game to balance matchups"

    if all_teams_bracket:
        elim_count = bracket_games(teams, teams=teams)
        byes = calculate_byes(teams, bracket_size=None)
        bracket_format = "all_teams"
    elif bracket_size:
        elim_count = bracket_games(bracket_size, teams=teams)
        byes = calculate_byes(teams, bracket_size=bracket_size)
        bracket_format = "top_n"
    else:
        elim_count = 0
        byes = 0
        bracket_format = "none"
    games = pool_count + elim_count

    _, max_len_slots = _slots_for_length(
        fields,
        days,
        start_hour,
        end_hour,
        max_game_length,
        buffer,
        field_configs=field_configs,
        unlit_curfew_hour=unlit_curfew_hour,
    )
    max_len_util = round((games / max(max_len_slots, 1)) * 100, 1)

    candidates: List[int] = list(range(int(max_game_length), int(min_game_length) - 1, -5))
    if not candidates or candidates[-1] != int(min_game_length):
        candidates.append(int(min_game_length))

    chosen_length = int(min_game_length)
    chosen_per_field = 0
    chosen_slots = 0
    chosen_util = 100.0

    for cand in candidates:
        per_field, avail = _slots_for_length(
            fields,
            days,
            start_hour,
            end_hour,
            cand,
            buffer,
            field_configs=field_configs,
            unlit_curfew_hour=unlit_curfew_hour,
        )
        util = round((games / max(avail, 1)) * 100, 1)
        chosen_length = cand
        chosen_per_field = per_field
        chosen_slots = avail
        chosen_util = util
        if util < target_utilization:
            break

    remaining_games = max(0, chosen_slots - games)
    max_supported_teams = _max_teams_for_slots(
        chosen_slots,
        guarantee,
        bracket_size,
        max_utilization=100.0,
        all_teams_bracket=all_teams_bracket,
    )
    recommended_team_cap = _max_teams_for_slots(
        chosen_slots,
        guarantee,
        bracket_size,
        max_utilization=target_utilization - 0.1,
        all_teams_bracket=all_teams_bracket,
    )

    recommendations: List[str] = []
    if odd_pool_matchup_note:
        recommendations.append(odd_pool_matchup_note)
    if chosen_length < max_game_length:
        recommendations.append(
            f"Shortened game length from {max_game_length} to {chosen_length} min "
            f"(max-length utilization was {max_len_util}%)"
        )
    if chosen_util >= target_utilization:
        extra_fields = 1
        while extra_fields <= 10:
            _, test_slots = _slots_for_length(
                fields + extra_fields,
                days,
                start_hour,
                end_hour,
                chosen_length,
                buffer,
                field_configs=field_configs,
                unlit_curfew_hour=unlit_curfew_hour,
            )
            if (games / max(test_slots, 1)) * 100 < target_utilization:
                break
            extra_fields += 1
        recommendations.append(f"Add {extra_fields} field(s) to bring utilization below {target_utilization:.0f}%")
        if recommended_team_cap < teams:
            recommendations.append(
                f"Cap team count at {recommended_team_cap} (currently {teams}) for healthy buffer"
            )
        recommendations.append("Extend daily operating window by 1-2 hours on lighted fields")

    return {
        "teams": teams,
        "games_required": games,
        "pool_games": pool_count,
        "bracket_games": elim_count,
        "bracket_format": bracket_format,
        "byes": byes,
        "odd_pool_matchup_note": odd_pool_matchup_note,
        "game_length": chosen_length,
        "buffer": buffer,
        "slots_per_field_per_day": chosen_per_field,
        "available_slots": chosen_slots,
        "remaining_slots": remaining_games,
        "utilization": chosen_util,
        "max_game_length_utilization": max_len_util,
        "risk": risk_level(chosen_util),
        "max_supported_teams": max_supported_teams,
        "recommended_team_cap": recommended_team_cap,
        "additional_capacity": max_supported_teams - teams,
        "recommendations": recommendations,
        "status": "HEALTHY" if chosen_util < 85 else "AT RISK",
    }


def _partition_field_slots(
    dates: List[str],
    field_end_hours: List[float],
    start_hour: float,
    game_length: int,
    buffer: int,
    now_iso: Optional[str],
    delay_minutes: int,
) -> Tuple[int, int, int]:
    """Partition slots for a list of field end-hours into (remaining, elapsed, delay_lost)."""
    slot_size = max(1, game_length + buffer)
    if not dates or not field_end_hours:
        return 0, 0, 0

    if now_iso:
        try:
            now_dt = datetime.fromisoformat(now_iso)
            now_date_str = now_dt.date().isoformat()
            now_min = float(now_dt.hour * 60 + now_dt.minute)
        except ValueError:
            now_date_str = dates[0]
            now_min = float(start_hour * 60.0)
    else:
        now_date_str = dates[0]
        now_min = float(start_hour * 60.0)

    remaining_slots = 0
    elapsed_slots = 0
    delay_slots_lost = 0

    for d_str in sorted(dates):
        for eh in field_end_hours:
            day_full = int(floor(max(0.0, (eh - start_hour) * 60.0) / slot_size))
            if d_str < now_date_str:
                elapsed_slots += day_full
            elif d_str == now_date_str:
                rem_raw_min = max(0.0, eh * 60.0 - max(start_hour * 60.0, now_min))
                rem_after_delay_min = max(0.0, rem_raw_min - max(0, delay_minutes))
                day_before_delay = int(floor(rem_raw_min / slot_size))
                day_after_delay = int(floor(rem_after_delay_min / slot_size))
                elapsed_slots += max(0, day_full - day_before_delay)
                delay_slots_lost += max(0, day_before_delay - day_after_delay)
                remaining_slots += day_after_delay
            else:
                remaining_slots += day_full

    return remaining_slots, elapsed_slots, delay_slots_lost


def _compute_remaining_slots_for_length(
    dates: List[str],
    open_fields: int,
    start_hour: float,
    end_hour: float,
    game_length: int,
    buffer: int,
    now_iso: Optional[str],
    delay_minutes: int,
    field_configs: Optional[Sequence[Any]] = None,
    unlit_curfew_hour: float = 20.5,
) -> Tuple[int, int, int, int]:
    """Return (remaining_slots, elapsed_slots, delay_slots_lost, max_per_field_per_day)."""
    end_hours = _field_end_hours(
        fields=open_fields,
        end_hour=end_hour,
        field_configs=field_configs,
        unlit_curfew_hour=unlit_curfew_hour,
    )
    slot_size = max(1, game_length + buffer)
    per_field_per_day = max(
        (int(floor(max(0.0, (eh - start_hour) * 60.0) / slot_size)) for eh in end_hours),
        default=int(floor(max(0.0, (end_hour - start_hour) * 60.0) / slot_size)),
    )
    rem, elap, dly = _partition_field_slots(
        dates=dates,
        field_end_hours=end_hours,
        start_hour=start_hour,
        game_length=game_length,
        buffer=buffer,
        now_iso=now_iso,
        delay_minutes=delay_minutes,
    )
    return rem, elap, dly, per_field_per_day


def compute_storm_capacity_impact(
    teams: int,
    guarantee: int,
    total_fields: int,
    open_fields: int,
    dates: List[str],
    start_hour: float,
    end_hour: float,
    min_game_length: int,
    max_game_length: int,
    buffer: int,
    now_iso: Optional[str],
    completed_games: int = 0,
    delay_minutes: int = 0,
    bracket_size: Optional[int] = None,
    all_teams_bracket: bool = False,
    target_utilization: float = 85.0,
    all_fields: Optional[Sequence[Any]] = None,
    open_field_objs: Optional[Sequence[Any]] = None,
    unlit_curfew_hour: float = 20.5,
) -> Dict[str, Any]:
    """Compare pre-storm capacity vs. remaining capacity with exact additive slot accounting."""
    num_days = max(1, len(dates))
    before = suggest_game_duration(
        teams=teams,
        guarantee=guarantee,
        fields=total_fields,
        days=num_days,
        start_hour=start_hour,
        end_hour=end_hour,
        min_game_length=min_game_length,
        max_game_length=max_game_length,
        buffer=buffer,
        bracket_size=bracket_size,
        target_utilization=target_utilization,
        all_teams_bracket=all_teams_bracket,
        field_configs=all_fields,
        unlit_curfew_hour=unlit_curfew_hour,
    )
    before_len = int(before["game_length"])
    original_slots = int(before["available_slots"])
    total_games_req = int(before["games_required"])
    done_games = max(0, int(completed_games))
    remaining_games = max(0, total_games_req - done_games)

    # Disjoint baseline-length partition across ALL fields (open + closed):
    # original_slots == elapsed_all + delay_all + flooded_remaining + base_open_remaining
    all_end_hours = _field_end_hours(
        fields=total_fields,
        end_hour=end_hour,
        field_configs=all_fields,
        unlit_curfew_hour=unlit_curfew_hour,
    )
    if open_field_objs is not None and all_fields is not None:
        open_id_set = {getattr(f, "id", idx) for idx, f in enumerate(open_field_objs)}
        open_end_hours = [
            _effective_field_end_hour(f, end_hour, unlit_curfew_hour=unlit_curfew_hour)
            for f in open_field_objs
        ]
        closed_end_hours = [
            _effective_field_end_hour(f, end_hour, unlit_curfew_hour=unlit_curfew_hour)
            for idx, f in enumerate(all_fields)
            if getattr(f, "id", idx) not in open_id_set
        ]
    else:
        open_end_hours = _field_end_hours(
            fields=open_fields,
            end_hour=end_hour,
            field_configs=open_field_objs,
            unlit_curfew_hour=unlit_curfew_hour,
        )
        closed_count = max(0, int(total_fields) - int(open_fields))
        closed_end_hours = [float(end_hour)] * closed_count

    base_open_rem, open_elap, open_dly = _partition_field_slots(
        dates, open_end_hours, start_hour, before_len, buffer, now_iso, delay_minutes
    )
    base_closed_rem, closed_elap, closed_dly = _partition_field_slots(
        dates, closed_end_hours, start_hour, before_len, buffer, now_iso, delay_minutes
    )
    base_elapsed = open_elap + closed_elap
    base_delay_lost = open_dly + closed_dly
    base_flooded_lost = base_closed_rem

    # Check game-length step-down across open fields to meet target_utilization
    candidates: List[int] = list(range(int(max_game_length), int(min_game_length) - 1, -5))
    if not candidates or candidates[-1] != int(min_game_length):
        candidates.append(int(min_game_length))

    chosen_length = int(min_game_length)
    chosen_remaining = 0
    chosen_util = 100.0

    for cand in candidates:
        rem, _elap, _dly = _partition_field_slots(
            dates=dates,
            field_end_hours=open_end_hours,
            start_hour=start_hour,
            game_length=cand,
            buffer=buffer,
            now_iso=now_iso,
            delay_minutes=delay_minutes,
        )
        util = round((remaining_games / max(rem, 1)) * 100.0, 1) if remaining_games > 0 else 0.0
        chosen_length = cand
        chosen_remaining = rem
        chosen_util = util
        if util < target_utilization:
            break

    gross_slots_lost = base_flooded_lost + base_elapsed + base_delay_lost
    compression_slots_gained = chosen_remaining - base_open_rem
    net_slots_lost = max(0, original_slots - chosen_remaining)
    spare_slots = chosen_remaining - remaining_games

    return {
        "before": {
            "original_slots": original_slots,
            "games_required": total_games_req,
            "spare_slots": before["remaining_slots"],
            "utilization": before["utilization"],
            "risk": before["risk"],
            "game_length": before_len,
        },
        "after": {
            "remaining_slots": chosen_remaining,
            "remaining_games": remaining_games,
            "completed_games": done_games,
            "spare_slots": spare_slots,
            "utilization": chosen_util,
            "risk": risk_level(chosen_util),
            "game_length": chosen_length,
            "status": "HEALTHY" if chosen_util < 85 else "AT RISK",
        },
        "delta": {
            "slots_lost": net_slots_lost,
            "gross_slots_lost": gross_slots_lost,
            "flooded_field_slots_lost": base_flooded_lost,
            "elapsed_slots": base_elapsed,
            "delay_slots_lost": base_delay_lost,
            "compression_slots_gained": compression_slots_gained,
            "utilization_change_pts": round(chosen_util - before["utilization"], 1),
        },
    }


def stress_test(
    teams: int,
    guarantee: int,
    fields: int,
    days: int,
    start_hour: float,
    end_hour: float,
    min_game_length: int = 75,
    max_game_length: int = 105,
    buffer: int = 30,
    step: int = 2,
    bracket_size: Optional[int] = None,
    all_teams_bracket: bool = False,
    field_configs: Optional[Sequence[Any]] = None,
    unlit_curfew_hour: float = 20.5,
) -> List[Dict[str, Any]]:
    """Evaluate capacity and risk across a sweep of team counts centered on `teams`."""
    counts = sorted(
        {
            max(4, teams - 3 * step),
            max(4, teams - 2 * step),
            max(4, teams - step),
            teams,
            teams + step,
            teams + 2 * step,
        }
    )
    rows: List[Dict[str, Any]] = []
    for count in counts:
        report = suggest_game_duration(
            teams=count,
            guarantee=guarantee,
            fields=fields,
            days=days,
            start_hour=start_hour,
            end_hour=end_hour,
            min_game_length=min_game_length,
            max_game_length=max_game_length,
            buffer=buffer,
            bracket_size=bracket_size,
            all_teams_bracket=all_teams_bracket,
            field_configs=field_configs,
            unlit_curfew_hour=unlit_curfew_hour,
        )
        rows.append(
            {
                "teams": count,
                "games_required": report["games_required"],
                "game_length": report["game_length"],
                "available_slots": report["available_slots"],
                "utilization": report["utilization"],
                "risk": report["risk"],
                "status": report["status"],
            }
        )
    return rows
