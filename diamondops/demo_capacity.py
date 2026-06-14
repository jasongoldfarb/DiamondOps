
from diamondops.planner import suggest_game_duration, stress_test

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
print("DIAMONDOPS TOURNAMENT STRESS TEST")
print("=" * 60)
for k, v in report.items():
    print(f"{k}: {v}")

print("\nTeam Count Analysis")
print("-" * 60)
for row in stress_test(18, 4, 4, 2, 8, 20):
    print(row)
