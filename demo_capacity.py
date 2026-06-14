
from diamondops.planner import suggest_game_duration

report = suggest_game_duration(
    teams=18,
    guarantee=4,
    fields=4,
    days=2,
    start_hour=8,
    end_hour=20,
    min_game_length=75,
    max_game_length=105,
    buffer=10,
)

print("=" * 60)
print("DIAMONDOPS TOURNAMENT HEALTH REPORT")
print("=" * 60)

print(f"Teams:                 {report['teams']}")
print(f"Games Required:        {report['games_required']}")
print(f"Bracket Byes:          {report['byes']}")
print()
print(f"Game Length:           {report['game_length']} min")
print(f"Buffer:                {report['buffer']} min")
print()
print(f"Available Slots:       {report['available_slots']}")
print(f"Remaining Slots:       {report['remaining_slots']}")
print(f"Utilization:           {report['utilization']}%")
print(f"Risk Level:            {report['risk']}")
print()
print(f"Max Supported Teams:   {report['max_supported_teams']}")
print(f"Additional Capacity:   +{report['additional_capacity']}")
print()
print(f"Tournament Status:     {report['status']}")
print("=" * 60)
