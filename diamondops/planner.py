
from math import ceil, log2

def calculate_byes(teams):
    bracket = 2 ** ceil(log2(teams))
    return bracket - teams

def total_games(teams, guarantee):
    return ceil((teams * guarantee) / 2)

def risk_level(utilization):
    if utilization >= 95:
        return "CRITICAL"
    elif utilization >= 85:
        return "HIGH"
    elif utilization >= 70:
        return "MEDIUM"
    return "LOW"

def suggest_game_duration(
    teams,
    guarantee,
    fields,
    days,
    start_hour,
    end_hour,
    min_game_length=75,
    max_game_length=105,
    buffer=10,
):
    games = total_games(teams, guarantee)

    game_length = max_game_length
    slot_size = game_length + buffer

    available_minutes = fields * days * (end_hour - start_hour) * 60
    available_slots = int(available_minutes // slot_size)

    utilization = round((games / max(available_slots, 1)) * 100, 1)

    remaining_games = max(0, available_slots - games)

    max_supported_teams = int((available_slots * 2) / max(guarantee, 1))

    return {
        "teams": teams,
        "games_required": games,
        "byes": calculate_byes(teams),
        "game_length": game_length,
        "buffer": buffer,
        "available_slots": available_slots,
        "remaining_slots": remaining_games,
        "utilization": utilization,
        "risk": risk_level(utilization),
        "max_supported_teams": max_supported_teams,
        "additional_capacity": max_supported_teams - teams,
        "status": "HEALTHY" if utilization < 85 else "AT RISK"
    }
