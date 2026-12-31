from __future__ import annotations

from diamondops.loader import load_tournament
from diamondops.planner import stress_test, suggest_game_duration

DATA_DIR = "data/scenarios/best_case"

if __name__ == "__main__":
    data = load_tournament(DATA_DIR)
    open_fields = sum(1 for f in data.fields if f.is_available)
    active_teams = sum(1 for t in data.teams if t.is_active)
    days = max(1, len(data.config.dates))

    report = suggest_game_duration(
        teams=active_teams,
        guarantee=data.config.pool_games_guarantee,
        fields=open_fields,
        days=days,
        start_hour=data.config.start_hour,
        end_hour=data.config.end_hour,
        min_game_length=data.config.min_game_length,
        max_game_length=data.config.max_game_length,
        buffer=data.config.buffer_minutes,
        bracket_size=data.config.bracket_size,
    )

    print("=" * 60)
    print(f"DIAMONDOPS TOURNAMENT HEALTH REPORT — {data.config.name}")
    print("=" * 60)
    print(f"Teams:                 {report['teams']}")
    print(
        f"Games Required:        {report['games_required']} (pool={report['pool_games']}, bracket={report['bracket_games']})"
    )
    print(f"Bracket Byes:          {report['byes']}")
    print(f"Game Length:           {report['game_length']} min (+{report['buffer']}m buffer)")
    print(f"Available Slots:       {report['available_slots']} ({report['slots_per_field_per_day']}/field/day)")
    print(f"Utilization:           {report['utilization']}% | Risk: {report['risk']}")
    print(f"Max Supported Teams:   {report['max_supported_teams']} (cap={report['recommended_team_cap']})")
    print(f"Tournament Status:     {report['status']}")
    print("=" * 60)

    print("\nTeam Count Stress Test:")
    for row in stress_test(
        teams=active_teams,
        guarantee=data.config.pool_games_guarantee,
        fields=open_fields,
        days=days,
        start_hour=data.config.start_hour,
        end_hour=data.config.end_hour,
        min_game_length=data.config.min_game_length,
        max_game_length=data.config.max_game_length,
        buffer=data.config.buffer_minutes,
        bracket_size=data.config.bracket_size,
    ):
        print(
            f"  {row['teams']:>2d} teams -> {row['games_required']:>2d} games | {row['game_length']}m | {row['utilization']:>5.1f}% | {row['risk']}"
        )
