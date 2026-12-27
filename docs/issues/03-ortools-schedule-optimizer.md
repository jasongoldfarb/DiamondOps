# Issue 03: Two-Stage OR-Tools CP-SAT Schedule Optimizer & Impact Reports

**Status:** Implemented  
**Labels:** `optimizer`, `ortools`, `cp-sat`, `reporting`

## Summary

Replace the stubbed `diamondops/scheduler.py` with a two-stage **Google OR-Tools (`CP-SAT`)** schedule optimizer using interval variables (`NewOptionalIntervalVar` + `AddNoOverlap`) that enforces physical hard constraints and optimizes the calibrated `Time > Travel > Other` objective hierarchy, paired with quantitative Time & Travel Impact Reports in `diamondops/report.py`.

## Why

Current `assign_fields()` zips sorted teams to alphabetically sorted fields 1-to-1 and ignores matchups, time slots, hotels, surfaces, curfews, and rest rules. A real tournament optimizer must assign 2-team games across fields and timeslots in `< 5 seconds` while rewarding earned seeds without creating brittle infeasibility.

## Scope & Design

### Environment Prerequisite

- Verify and pin a Python 3.9+ `arm64`-compatible `ortools` wheel in `requirements.txt` (or document upgrading `.venv` to Python 3.10–3.12 if recent `ortools` wheels drop Python 3.9 on `arm64`).

### CP-SAT Formulation (`diamondops/scheduler.py`)

- **Discrete time ticks** (e.g., 15-minute increments) with **optional interval variables**:
  - For each game `g` and compatible field `f`, create `present[g, f]` boolean and `NewOptionalIntervalVar(start[g], duration[g] + buffer, end[g], present[g, f])`.
  - Enforce `AddExactlyOne(present[g, f] for f in compatible_fields[g])`.
  - Enforce `AddNoOverlap` per field (field conflict prevention) and per team (team conflict + min rest turnaround).
- **Hard constraints**:
  - Zero field, team, linked-coach, or assigned-umpire double-booking.
  - Division-to-field compatibility (`game.division in field.allowed_divisions`).
  - Field lighting & curfew (`end[g] <= field_curfew_tick[f]`).
  - Bracket feeder precedence (`start[g] >= end[feeder] + min_rest_ticks`).
  - Active/open fields only.
- **Heavy soft constraints (tracked & reported as warnings if violated)**:
  - Same-complex doubleheaders for a team on the same day.
  - Max games per day per team (`> 2` penalized heavily).
  - Relative travel-regret fairness cap for lower seeds (prevents extreme outlier drives).
- **Calibrated objective (`Time > Travel > Other`)**:
  - **Time**: Bucketed tiers (`Prime` / `Shoulder` / `Early-or-Late`) + dead-gap penalty (`> 3h` between same-day games), calibrated so a full time-tier upgrade outweighs ~15–20 minutes of travel.
  - **Travel**: Uses batch-precomputed `TravelMatrix.get_minutes(hotel_id, field_id)`. Pool play weights both teams; bracket play heavily weights the higher seed.
  - **Other & Stickiness**: Turf/premier field bonus + strong complex/field stickiness keeping higher-seeded teams at the same complex (and ideally same field) across consecutive games and bracket rounds.

### Two-Stage Workflow

- **`optimize_stage1(data: TournamentData, weights=None, time_limit_s=5.0)`**: Schedules all pool-play games and pre-allocates prime time slots + turf/championship fields to bracket seed paths.
- **`optimize_stage2_bracket(data: TournamentData, seeded_bracket: BracketSeedingResult, weights=None, time_limit_s=5.0)`**: Once pool play finishes and actual bracket team hotels are known, re-optimizes bracket field/time assignments for `Time > Travel > Other` and higher-seed stickiness.

### Reporting (`diamondops/report.py`)

- `build_impact_report(baseline_data, optimized_data) -> Dict[str, Any]` and `print_impact_report(...)`:
  - Average & p90 travel minutes (overall and top-25% seeds).
  - Prime-time slot share for top seeds vs. overall.
  - Dead-gap count (`> 3h`) and same-complex doubleheader rate.
  - Turf/premier field share for top seeds and complex-change count.
  - Soft-constraint warnings and solve time in seconds.

## Edge Cases

- Infeasible inputs (e.g., too few open fields/slots) return structured diagnostics rather than crashing silently.
- Bracket placeholder games without resolved teams skip hotel travel scoring in Stage 1.
- Teams sharing a hotel or fields sharing a complex.
- Zero-margin tie-breaking deterministically reproducible via fixed solver random seed.

## Acceptance Criteria

- [x] `ortools` version verified and pinned in `requirements.txt` for local `arm64`.
- [x] `optimize_stage1()` solves `data/scenarios/best_case` in `< 5s` with **0 validator errors**.
- [x] Optimized `best_case` schedule outperforms naive baseline on top-seed prime-time %, travel minutes, and complex stickiness.
- [x] `optimize_stage2_bracket()` resolves `confusing_play` seeded bracket teams with real hotel proximity gains in `< 2s`.
- [x] Impact report cleanly summarizes Time, Travel, Surface/Stickiness deltas and soft-constraint warnings.

## Verification Commands

```bash
.venv/bin/python -m unittest tests/test_scheduler.py -v
```
