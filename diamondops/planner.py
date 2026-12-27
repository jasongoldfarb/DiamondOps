from __future__ import annotations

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


def total_games(teams: int, guarantee: int, bracket_size: Optional[int] = None) -> int:
    """Calculate total tournament games (pool play + optional single-elim bracket)."""
    pool = ceil((teams * guarantee) / 2)
    elim = bracket_games(bracket_size, teams=teams) if bracket_size else 0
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
) -> int:
    usable_slots = int(floor(available_slots * (max_utilization / 100.0)))
    if guarantee <= 0:
        return 0
    t = 0
    while total_games(t + 1, guarantee, bracket_size=bracket_size) <= usable_slots:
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
) -> Dict[str, Any]:
    """
    Recommend the longest game length in [min_game_length, max_game_length]
    that stays under `target_utilization`, using accurate per-field daily slot rounding.
    """
    pool_count = ceil((teams * guarantee) / 2)
    elim_count = bracket_games(bracket_size, teams=teams) if bracket_size else 0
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
    max_supported_teams = _max_teams_for_slots(chosen_slots, guarantee, bracket_size, max_utilization=100.0)
    recommended_team_cap = _max_teams_for_slots(
        chosen_slots, guarantee, bracket_size, max_utilization=target_utilization - 0.1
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
        "byes": calculate_byes(teams, bracket_size=bracket_size),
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
