# Issue 02: Seeding Engine, Pool Generator/Auditor, Capacity Planner & Stress Test

**Status:** Implemented (Milestone 1)  
**Labels:** `seeding`, `tiebreakers`, `planner`, `capacity`

## Summary

Implement configurable snake-draft pool construction and auditing, a travel-baseball standings/tiebreaker/bracket-seeding engine with full audit trails, and fix `diamondops/planner.py` to solve dynamic game lengths, account for bracket games and per-field slot rounding, and expose the missing `stress_test()` API.

## Why

Stacked pools, rain-shortened games, blowout run-differential distortions, forfeit inflation, and unclear multi-way tiebreak cascades are the core fairness complaints in travel baseball. At the same time, `planner.py` hardcoded `max_game_length`, omitted bracket games, pooled leftover minutes across fields, and crashed `diamondops/demo_capacity.py` due to a missing `stress_test()` function.

## Scope & Design

### Exact Files & APIs

- **`diamondops/seeding.py`**:
  - `PoolAuditResult`, `TeamStanding`, `StandingsReport`, `BracketMatchup`, `BracketSeedingResult`
  - `generate_snake_pools(teams, num_pools, policy=None) -> Tuple[Dict[str, List[Team]], List[str]]` — snake-drafts by pre-seed while swapping within/across adjacent bands to avoid same-org and same-coach collisions.
  - `audit_pools(teams) -> PoolAuditResult` — reports pool counts, mean seeds, spread, org/coach collisions, and balance status.
  - `compute_standings(teams, games, policy=None) -> StandingsReport` — supports configurable:
    - `ranking_metric`: `"win_pct"` or `"points"`
    - `forfeit_policy`: `"forfeit_wl_only"` (default), `"void_withdrawn"`, `"forfeit_full"`
    - `tiebreaker_order`: default `("points_or_win_pct", "head_to_head", "runs_allowed_per_inning", "capped_run_diff", "runs_scored_per_game", "pre_seed")`
    - `revert_to_head_to_head`: `True` (default) vs `False`
    - `run_diff_cap`: `8` (default)
  - `seed_bracket(standings, games, bracket_size=8, policy=None) -> BracketSeedingResult` — pool winners first (configurable), cross-pool wildcard tiebreaks, and recursive standard power-of-2 bracket matchup ordering (`1v8, 4v5, 2v7, 3v6`, etc.).
- **`diamondops/planner.py`**:
  - `calculate_byes(teams, bracket_size=None) -> int`
  - `bracket_games(bracket_size, teams=None) -> int`
  - `total_games(teams, guarantee, bracket_size=None) -> int`
  - `suggest_game_duration(..., bracket_size=None, target_utilization=85.0) -> Dict[str, Any]` — steps down in 5-min increments from `max_game_length` to `min_game_length`, uses per-field daily slot flooring, computes `recommended_team_cap`, and emits plain-English `recommendations`.
  - `stress_test(...) -> List[Dict[str, Any]]` — sweeps team counts around the target count and returns compact risk rows (unbreaks `diamondops/demo_capacity.py`).

## Edge Cases

- 3-way circular head-to-head ties (`T1 > T2 > T3 > T1`) where H2H must log the circle and fall through.
- Rain-shortened games creating uneven `innings_played` (testing `RA/Inning` vs `RA/Game`).
- Blowout scores (`17-1`) capped at `±run_diff_cap`.
- Multi-way tie narrowing to 2 teams with `revert_to_head_to_head=True` vs `False`.
- Mid-tournament forfeit policies producing visibly different rankings when a contender gets a `7-0` forfeit win.
- Partial H2H graph inside a multi-way tie (only apply H2H when every pair played at least one non-voided game).
- Zero-game teams and zero-inning teams without division-by-zero errors.

## Acceptance Criteria

- [x] `generate_snake_pools()` produces balanced pools with zero org/coach collisions on the 15U team roster.
- [x] `audit_pools()` flags Pool A vs Pool N imbalance in `baseball-tournment-data/baseline/teams.json`.
- [x] On `confusing_play`, Pool A resolves 3-way circular H2H via `RA/Inning`, respects the blowout cap, and flips #2/#3 based on `revert_to_head_to_head`.
- [x] On `confusing_play`, Pool B flips rankings as expected across `forfeit_wl_only`, `forfeit_full`, and `void_withdrawn`.
- [x] Pool C (`points` vs `win_pct`) and Pool D (cross-pool wildcard) produce clear non-empty `tiebreak_notes`.
- [x] `suggest_game_duration()` shortens game length under load, rounds slots per field per day, includes bracket games when given, and provides recommendations.
- [x] `diamondops/demo_capacity.py` runs cleanly with `stress_test()` implemented.

## Verification Commands

```bash
.venv/bin/python -m unittest tests/test_seeding.py tests/test_planner.py -v
PYTHONPATH=. .venv/bin/python diamondops/demo_capacity.py
```
