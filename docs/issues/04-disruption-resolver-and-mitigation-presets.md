# Issue 04: Targeted Disruption Re-Solver & Common-Sense Mitigation Presets

**Status:** Implemented  
**Labels:** `disruption`, `re-solve`, `operations`, `ortools`

## Summary

Replace the stubbed `diamondops/offline.py` with a targeted CP-SAT disruption re-solver for storms, field flooding, game overruns, and team withdrawals—honoring completed/in-progress games and a live freeze horizon—and outputting side-by-side common-sense mitigation presets (`minimal_churn`, `compress_and_extend`, `protect_top_seeds`) with exact game diffs.

## Why

Taking a field offline today only flips `field.active = False` without touching affected games. During real tournaments like `bad_storms` or `team_dropouts`, directors need fast, calm options that do not blow up unaffected games or move teams already warming up on deck.

## Scope & Design

### Exact Files & APIs

- **`diamondops/offline.py`**:
  - `resolve_disruption(data: TournamentData, now: str, preset: str = "minimal_churn", closed_field_ids=None, delay_minutes=0, withdrawn_team_ids=None, time_limit_s=5.0) -> ResolutionResult`
  - `compare_presets(data: TournamentData, now: str, ...) -> Dict[str, ResolutionResult]`
  - `take_field_offline(fields, field_name)` preserved for backwards compatibility.
  - `ResolutionResult`: `preset`, `updated_schedule`, `moved_games`, `postponed_games`, `game_diffs`, `soft_warnings`, `plain_english_summary`, `metrics`, `solve_seconds`, `status`.

### Freeze Horizon & Lock Rules

- Games with `status in ("completed", "in_progress", "cancelled", "forfeit")` are strictly immutable.
- Games starting within `[now, now + freeze_horizon_minutes]` (default 60 min) are **locked** unless their assigned field is closed (in which case only those games become movable, with an urgent warning flag).
- Completed/locked games still occupy their field, team, coach, and umpire intervals in CP-SAT.

### Common-Sense Mitigation Presets

1. **`minimal_churn`**: Heavy move penalty on unaffected games; reassign only impacted games into open slots; postpone overflow games (`status = "postponed - TBD"`) if capacity cannot absorb them.
2. **`compress_and_extend`**: Allows shrinking remaining game duration down toward `config.min_game_length` (with optional curfew/window extension only on lighted fields) to fit as many games as possible on the original day.
3. **`protect_top_seeds`**: Protects top-25% seeds / higher bracket seeds from field moves, early-morning/late-night downgrades, and cross-complex travel whenever open turf/prime capacity exists.

### Diff & Impact Output

- Per-game diff entries showing: `game_id`, `old_field` → `new_field`, `old_start` → `new_start`, `duration_change`, `teams_affected`, `reason`.
- Plain-English summary bullets suitable for pasting straight into a director update or team notification.

## Edge Cases

- Combined storm + flooding + dropout scenarios.
- Unlighted field (`Field 6`, `has_lights=False`) must never be pushed past sunset/curfew even under `compress_and_extend`.
- Overflow when open field capacity genuinely cannot hold all remaining games (must cleanly postpone lowest-impact games rather than returning `INFEASIBLE`).
- Preserving `original_start_time` on every moved/delayed game for parent-facing clarity.

## Acceptance Criteria

- [x] `bad_storms` re-solves cleanly under all 3 presets in `< 5s` with **0 validator errors** (zero closed-field bookings, zero curfew violations, zero double-bookings).
- [x] Frozen/completed games are never silently moved (unless on a flooded field, flagged explicitly).
- [x] `minimal_churn` moves strictly fewer unaffected games than `protect_top_seeds` when trade-offs exist.
- [x] `team_dropouts` resolves Pool B cleanly with consistent forfeit/void handling matching `SeedingPolicy`.
- [x] Side-by-side preset comparison prints actionable diffs and plain-English trade-offs.

## Verification Commands

```bash
.venv/bin/python -m unittest tests/test_offline.py -v
```
