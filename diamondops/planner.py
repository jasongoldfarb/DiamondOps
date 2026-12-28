from __future__ import annotations

from datetime import datetime
from math import ceil, floor, log2
from typing import Any, Dict, List, Optional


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


def _slots_for_length(
    fields: int,
    days: int,
    start_hour: float,
    end_hour: float,
    game_length: int,
    buffer: int,
) -> Tuple_Slots:
    daily_minutes = max(0.0, (end_hour - start_hour) * 60.0)
    slot_size = max(1, game_length + buffer)
    per_field_per_day = int(floor(daily_minutes / slot_size))
    return per_field_per_day, per_field_per_day * max(0, fields) * max(0, days)


Tuple_Slots = tuple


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
    buffer: int = 10,
    bracket_size: Optional[int] = None,
    target_utilization: float = 85.0,
    all_teams_bracket: bool = False,
) -> Dict[str, Any]:
    """
    Recommend the longest game length in [min_game_length, max_game_length]
    that stays under `target_utilization`, using accurate per-field daily slot rounding.
    """
    pool_count = ceil((teams * guarantee) / 2)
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

    # Check utilization at max_game_length first
    _, max_len_slots = _slots_for_length(fields, days, start_hour, end_hour, max_game_length, buffer)
    max_len_util = round((games / max(max_len_slots, 1)) * 100, 1)

    candidates: List[int] = list(range(int(max_game_length), int(min_game_length) - 1, -5))
    if not candidates or candidates[-1] != int(min_game_length):
        candidates.append(int(min_game_length))

    chosen_length = int(min_game_length)
    chosen_per_field = 0
    chosen_slots = 0
    chosen_util = 100.0

    for cand in candidates:
        per_field, avail = _slots_for_length(fields, days, start_hour, end_hour, cand, buffer)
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
    if chosen_length < max_game_length:
        recommendations.append(
            f"Shortened game length from {max_game_length} to {chosen_length} min "
            f"(max-length utilization was {max_len_util}%)"
        )
    if chosen_util >= target_utilization:
        extra_fields = 1
        while extra_fields <= 10:
            _, test_slots = _slots_for_length(
                fields + extra_fields, days, start_hour, end_hour, chosen_length, buffer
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


def _compute_remaining_slots_for_length(
    dates: List[str],
    open_fields: int,
    start_hour: float,
    end_hour: float,
    game_length: int,
    buffer: int,
    now_iso: Optional[str],
    delay_minutes: int,
) -> tuple:
    """Return (remaining_slots, elapsed_slots, delay_slots_lost, per_field_per_day)."""
    slot_size = max(1, game_length + buffer)
    daily_minutes = max(0.0, (end_hour - start_hour) * 60.0)
    per_field_per_day = int(floor(daily_minutes / slot_size))

    if not dates:
        return 0, 0, 0, per_field_per_day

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

    ordered_dates = sorted(dates)
    remaining_slots = 0
    elapsed_slots = 0
    delay_slots_lost = 0

    for d_str in ordered_dates:
        if d_str < now_date_str:
            elapsed_slots += per_field_per_day * max(0, open_fields)
        elif d_str == now_date_str:
            remaining_raw_min = max(0.0, end_hour * 60.0 - max(start_hour * 60.0, now_min))
            remaining_after_delay_min = max(0.0, remaining_raw_min - max(0, delay_minutes))
            day_open_before_delay = int(floor(remaining_raw_min / slot_size)) * max(0, open_fields)
            day_open_after_delay = int(floor(remaining_after_delay_min / slot_size)) * max(0, open_fields)
            elapsed_slots += max(0, per_field_per_day * max(0, open_fields) - day_open_before_delay)
            delay_slots_lost += max(0, day_open_before_delay - day_open_after_delay)
            remaining_slots += day_open_after_delay
        else:
            remaining_slots += per_field_per_day * max(0, open_fields)

    return remaining_slots, elapsed_slots, delay_slots_lost, per_field_per_day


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
) -> Dict[str, Any]:
    """Compare pre-storm full-tournament capacity vs. remaining capacity after closures/delays."""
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
    )
    original_slots = before["available_slots"]
    total_games_req = before["games_required"]
    done_games = max(0, int(completed_games))
    remaining_games = max(0, total_games_req - done_games)

    candidates: List[int] = list(range(int(max_game_length), int(min_game_length) - 1, -5))
    if not candidates or candidates[-1] != int(min_game_length):
        candidates.append(int(min_game_length))

    chosen_length = int(min_game_length)
    chosen_remaining = 0
    chosen_elapsed = 0
    chosen_delay_lost = 0
    chosen_per_field = 0
    chosen_util = 100.0

    for cand in candidates:
        rem, elap, dly, pfd = _compute_remaining_slots_for_length(
            dates=dates,
            open_fields=open_fields,
            start_hour=start_hour,
            end_hour=end_hour,
            game_length=cand,
            buffer=buffer,
            now_iso=now_iso,
            delay_minutes=delay_minutes,
        )
        util = round((remaining_games / max(rem, 1)) * 100.0, 1) if remaining_games > 0 else 0.0
        chosen_length = cand
        chosen_remaining = rem
        chosen_elapsed = elap
        chosen_delay_lost = dly
        chosen_per_field = pfd
        chosen_util = util
        if util < target_utilization:
            break

    flooded_field_slots_lost = max(0, total_fields - open_fields) * chosen_per_field * num_days
    total_slots_lost = max(0, original_slots - chosen_remaining)
    spare_slots = chosen_remaining - remaining_games

    return {
        "before": {
            "original_slots": original_slots,
            "games_required": total_games_req,
            "spare_slots": before["remaining_slots"],
            "utilization": before["utilization"],
            "risk": before["risk"],
            "game_length": before["game_length"],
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
            "slots_lost": total_slots_lost,
            "flooded_field_slots_lost": flooded_field_slots_lost,
            "elapsed_slots": chosen_elapsed,
            "delay_slots_lost": chosen_delay_lost,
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
    buffer: int = 10,
    step: int = 2,
    bracket_size: Optional[int] = None,
    all_teams_bracket: bool = False,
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
