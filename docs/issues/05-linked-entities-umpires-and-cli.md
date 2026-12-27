# Issue 05: Linked Entities, Umpire Triads, Unified CLI & Scenario Benchmark Suite

**Status:** Implemented  
**Labels:** `umpires`, `linked-entities`, `cli`, `benchmarks`

## Summary

Extend the scheduling and validation engines to cover **linked multi-team coaches** and the **umpire resource triad (`Team A + Team B + Umpire`)** with inter-complex transit buffers, expose a unified `python -m diamondops` CLI, modernize the root demo scripts, and add an end-to-end `< 5s` benchmark suite across all 4 **15U** scenarios.

## Why

In real travel baseball, coaches manage multiple teams, umpires work across complexes, and tournaments need one clean entry point (`validate`, `seed`, `plan`, `optimize`, `resolve`, `benchmark`) that produces reproducible JSON and console reports ready for a future web dashboard.

## Scope & Design

### Linked Entities & Umpire Triads

- **Multi-team coaches**: Hard no-overlap constraint across all teams sharing `head_coach`, plus a configurable inter-complex transit buffer (default 30 min) between consecutive games at different complexes.
- **Umpire assignments**:
  - Add optional umpire assignment variables to CP-SAT (`diamondops/scheduler.py`) ensuring each scheduled game receives required certified umpire(s) (`game.division in umpire.certified_divisions`).
  - Hard no-overlap per umpire + inter-complex transit buffer + soft preference to keep umpires at their `home_complex` and cap daily games per umpire.
- **Validator updates (`diamondops/validator.py`)**:
  - Add `UMPIRE_DOUBLE_BOOKED`, `UMPIRE_TRANSIT_BUFFER`, and `COACH_TRANSIT_BUFFER` checks.

### Unified CLI (`diamondops/__main__.py` / `diamondops/cli.py`)

Subcommands supporting `--data <dir>`, `--json` output, and `--policy` overrides:

- `python -m diamondops validate --data data/scenarios/best_case`
- `python -m diamondops plan --data data/scenarios/best_case`
- `python -m diamondops seed --data data/scenarios/confusing_play --forfeit-policy forfeit_wl_only`
- `python -m diamondops optimize --data data/scenarios/best_case --stage 1`
- `python -m diamondops resolve --data data/scenarios/bad_storms --preset minimal_churn`
- `python -m diamondops benchmark --all` (runs all 4 scenarios, asserts `< 5s` solve targets and prints summary table)

### Demo Script Modernization

- Update `demo.py`, `demo_capacity.py`, and `demo_offline.py` to point at `data/scenarios/*` (eliminating the broken `data/fields.json` path in `demo_offline.py`) and showcase real DiamondOps outputs end-to-end.

## Edge Cases

- Insufficient certified umpires for a peak timeslot (must emit clear soft warning / unassigned-umpire alert rather than returning `INFEASIBLE`).
- Coach switching between Championship Complex and Riverfront Sports Complex mid-day.
- JSON output must be schema-stable and free of `NaN`/`Infinity` values for future web UI consumption.

## Acceptance Criteria

- [x] Multi-team coach double-bookings and tight cross-complex transitions are prevented/flagged.
- [x] Umpire triad assignment succeeds across `data/scenarios/best_case` with zero overlaps and respects `certified_divisions`.
- [x] All 6 CLI subcommands work cleanly and support `--json`.
- [x] `demo.py`, `demo_capacity.py`, and `demo_offline.py` all run cleanly from the repo root.
- [x] `python -m diamondops benchmark --all` completes all 4 scenarios with every optimization/re-solve under `< 5s`.

## Verification Commands

```bash
.venv/bin/python -m diamondops benchmark --all
.venv/bin/python demo.py
.venv/bin/python demo_capacity.py
.venv/bin/python demo_offline.py
```
