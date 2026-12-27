from __future__ import annotations

from diamondops.loader import load_tournament
from diamondops.offline import compare_presets, print_preset_comparison

DATA_DIR = "data/scenarios/bad_storms"

if __name__ == "__main__":
    data = load_tournament(DATA_DIR)
    now = data.extra_reports["flooding_report"]["reported_at"]
    results = compare_presets(data, now=now, time_limit_s=5.0)
    print_preset_comparison(results)

    print("\nSample Diffs (minimal_churn):")
    for diff in results["minimal_churn"].game_diffs[:5]:
        print(
            f"  Game {diff.game_id}: {diff.old_field_name} -> {diff.new_field_name} | "
            f"{diff.old_start} -> {diff.new_start} | {diff.new_status} ({diff.reason})"
        )
