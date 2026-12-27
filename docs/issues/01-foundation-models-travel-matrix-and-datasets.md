# Issue 01: Foundation — Domain Models, Travel Matrix, Loader/Validator, and 15U Scenarios

**Status:** Implemented (Milestone 1)  
**Labels:** `foundation`, `data-model`, `validation`, `scenarios`

## Summary

Establish the complete v4 domain model, fix unit/offline issues in travel calculations, add a strict tournament loader and validator, and ship 4 deterministic **15U** benchmark scenarios under `data/scenarios/` while keeping `baseball-tournment-data/` untouched as a messy-input regression fixture.

## Why

The initial proof of concept dropped scenario flags (e.g., `status: "withdrawn"`, `status: "closed - flooding"`), computed `haversine()` in kilometers instead of miles, had no `Game`, `Umpire`, `TravelMatrix`, or `SeedingPolicy` models, and lacked realistic clean and messy fixtures to validate seeding and scheduling algorithms.

## Scope & Design

### Exact Files & APIs

- **`diamondops/models.py`** (backwards-compatible with existing constructor signatures):
  - Expanded: `Hotel` (`block_code`, `rooms_blocked`), `Field` (`complex`, `surface`, `status`, `has_lights`, `curfew_hour`, `allowed_divisions`, `is_available`), `Team` (`division`, `pool`, `organization`, `head_coach`, `status`, `withdrawn_at`, `withdrawal_reason`, `is_active`).
  - Added: `Umpire`, `GameResult`, `Game`, `SeedingPolicy`, `TournamentConfig`, `TravelEntry`, `TravelMatrix`, `ValidationIssue`, `TournamentData`.
- **`diamondops/travel.py`**:
  - Fix `travel_miles(hotel, field)` to explicitly use `haversine(..., unit=Unit.MILES)` and raise clear `ValueError` when coordinates are missing.
  - Add `estimate_drive_minutes()`, `build_travel_matrix()`, `save_travel_matrix()`, and `load_travel_matrix()`.
- **`diamondops/geocoder.py`**:
  - Add optional local JSON cache (`cache_path`) to `geocode_address()` so cached lookups never hit the network.
- **`diamondops/loader.py`**:
  - `load_tournament(data_dir: str) -> TournamentData`
  - Handles both v4 `data/scenarios/*` and legacy `baseball-tournment-data/*` layouts (including field `status != "open"`, partial forfeit result dicts, and division inference/preservation).
- **`diamondops/validator.py`**:
  - `validate_tournament(data: TournamentData) -> List[ValidationIssue]`
  - Emits typed errors/warnings: `UNKNOWN_REFERENCE`, `TEAM_DOUBLE_BOOKED`, `FIELD_DOUBLE_BOOKED`, `COACH_DOUBLE_BOOKED`, `CLOSED_FIELD_SCHEDULED`, `WITHDRAWN_TEAM_SCHEDULED`, `DIVISION_MISMATCH`, `CURFEW_VIOLATION`, `STACKED_POOL_IMBALANCE`, `MISSING_COORDINATES`, `POOL_COLLISION`.
- **`diamondops/scenarios.py`** & **`data/scenarios/`**:
  - Deterministic generator producing 4 **15U** Omaha-metro scenarios (24 teams, 4 pools A–D, 8-team single-elim bracket, 6 fields across 2 complexes, 5 hotels, 8 umpires, precomputed `travel_matrix.json`, 43 games):
    1. `best_case`
    2. `bad_storms`
    3. `team_dropouts`
    4. `confusing_play`

## Edge Cases

- Missing `lat`/`lng` on hotels or fields when no `travel_matrix.json` exists.
- Legacy `baseball-tournment-data/` contains stacked pools (Pool A seeds 1–6 vs Pool N seeds 79–84), double-booked Team 45 (Games 4 & 6 at 08:00), mixed 12U/14U bracket placeholders, flooded fields, and withdrawn teams.
- Fields without lights (`has_lights=False`) must enforce earlier curfew checks.
- Legacy demos (`demo.py`, `demo_capacity.py`) must remain backwards compatible.

## Acceptance Criteria

- [x] `travel_miles()` returns miles (verified against known Omaha coordinate pairs) and raises `ValueError` on missing coordinates.
- [x] `TravelMatrix` round-trips cleanly via `save_travel_matrix()` / `load_travel_matrix()`.
- [x] `data/scenarios/best_case` passes `validate_tournament()` with **0 errors and 0 warnings**.
- [x] All 4 scenarios exist and load cleanly via `load_tournament()`.
- [x] Validator catches `TEAM_DOUBLE_BOOKED`, `STACKED_POOL_IMBALANCE`, `DIVISION_MISMATCH`, `CLOSED_FIELD_SCHEDULED`, and `WITHDRAWN_TEAM_SCHEDULED` against untouched `baseball-tournment-data/`.
- [x] `baseball-tournment-data/` has zero modifications.

## Verification Commands

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python demo.py
.venv/bin/python demo_capacity.py
```
