# DiamondOps

> Earn your seed. Earn your schedule. Minimize the chaos.

## Why DiamondOps Exists

Travel baseball has a seeding and logistics problem that every family feels by Saturday night.

After years around competitive **15U** travel baseball weekends, the pattern is hard to miss. Week after week, teams drive hours, pay for host hotels, and battle through pool play—only to run into the same avoidable breakdowns:

- **Stacked pools** where top teams get grouped unevenly before a single pitch is thrown.
- **Opaque, distorted tiebreakers** when 3-way circular head-to-head ties collide with rain-shortened games, 17–1 blowouts, or 7–0 forfeit wins.
- **Backwards logistics** where an earned #1 seed gets stuck with an 8:00 AM first pitch on a grass field 25 minutes from its hotel while lower seeds draw mid-day turf slots next door.
- **Mid-tournament chaos** when morning lightning delays hit, grass fields flood, or teams drop out—and directors scramble with manual spreadsheets that create double-bookings and cascading delays.

**DiamondOps** is an open, optimization-driven tournament seeding, capacity, and logistics engine built to fix both sides of the problem: **fair, auditable seeding** and **rewarding earned seeds with better tournament logistics**.

---

## Core Architecture

DiamondOps is designed as a clean Python 3.9+ library with JSON-serializable models and CLI/API boundaries so a web dashboard can sit on top later.

### 1. Two-Stage Pool → Bracket Workflow

- **Stage 1 (Pre-Tournament)**: Schedules pool play and pre-allocates prime time slots and turf/championship fields to bracket seed paths.
- **Stage 2 (Post-Pool Live Re-Solve)**: Once pool play ends and actual bracket teams (and their hotels) are known, runs a fast targeted bracket optimization for `Time → Travel → Other`.

### 2. Logistics Priority Hierarchy (`Time > Travel > Other`)

Every scheduling and re-solving decision optimizes a calibrated hierarchy:

1. **Time** — Tiered time buckets (Prime / Shoulder / Early-8AM-or-Late) plus dead-gap penalties (> 3h turnaround), calibrated so a full time-tier upgrade outweighs ~15–20 minutes of travel.
2. **Travel** — Pool play minimizes weighted travel across both teams; bracket play heavily weights the higher seed subject to a relative travel-regret fairness cap so lower seeds are not excessively penalized.
3. **Other & Stickiness** — Turf/premier field preference plus strong stickiness keeping higher-seeded teams at the same complex (and ideally the same field) across consecutive games and bracket rounds.

### 3. Configurable Seeding & Tiebreaker Engine (`SeedingPolicy`)

Organizers can tune rules without rewriting code:

- **Pool construction**: Snake-draft by pre-seed avoiding same-organization and same-coach collisions (plus an auditor for externally supplied pools).
- **Default tiebreaker cascade** (configurable):
  `Points/Win% → Head-to-Head (revert to H2H when a multi-way tie narrows to 2) → RA/Inning (fallback to RA/Game) → Capped Run Diff (±8) → Runs Scored/Game → Pre-Seed`
- **Withdrawal / forfeit policy** (configurable):
  - `forfeit_wl_only` *(default)*: Counts forfeits in W–L / Win% / Points only; excludes them from RA, RD, and innings so a `7-0` forfeit does not distort tiebreakers.
  - `void_withdrawn`: Ignores games involving withdrawn teams.
  - `forfeit_full`: Applies full `7-0` score and innings to all stats.
- **Bracket seeding**: Option for pool winners to seed ahead of runners-up and at-large wildcards, with full human-readable `tiebreak_notes` on every placement.

### 4. Batch-Precomputed Travel Matrix

Because host hotels and complexes are known ahead of time, DiamondOps precomputes an offline hotel × field distance (miles) and drive-time matrix (`travel_matrix.json`). Optimization runs deterministically in milliseconds with zero live geocoding or routing calls.

### 5. Resilient Hard vs. Soft Constraints & Disruption Presets

To avoid brittle `INFEASIBLE` failures during storms:

- **Hard constraints**: Zero team/field/coach/umpire double-booking, division-to-field compatibility, field lighting/curfew (`has_lights`, `curfew_hour`), bracket feeder precedence, and a live freeze horizon (`freeze_horizon_minutes`, default 60 min).
- **Heavy soft constraints (with explicit warnings under disruption)**: Same-complex doubleheaders, max games/day (> 2), relative travel-regret fairness cap, and inter-complex transit buffers.
- **Common-sense disruption presets** (OR-Tools CP-SAT planned in Issues 03–04): `minimal_churn`, `compress_and_extend`, and `protect_top_seeds` with game-by-game diff reports.

---

## Simulated 15U Benchmark Scenarios

DiamondOps includes 4 deterministic **15U Omaha-metro** scenarios (24 teams, 4 pools A–D, 8-team single-elimination bracket, 6 fields across 2 complexes, 5 hotels, 8 umpires, precomputed `travel_matrix.json`) under `data/scenarios/`:

| Scenario | Path | What It Tests |
| :--- | :--- | :--- |
| **Best Case** | `data/scenarios/best_case/` | Balanced snake-drafted pools, zero org/coach collisions, full field availability, clean 43-game schedule (`0` errors, `0` warnings). |
| **Bad Storms** | `data/scenarios/bad_storms/` | Morning lightning delay (+2h), flooded grass fields (`Field 4` & `Field 6`), completed morning games, and freeze-horizon games in progress. |
| **Team Dropouts** | `data/scenarios/team_dropouts/` | 4 Friday-evening withdrawals (including 2 in Pool B leaving an asymmetric 4-team pool), forfeits, and a double-withdrawal cancellation. |
| **Confusing Play** | `data/scenarios/confusing_play/` | 3-way circular H2H ties, rain-shortened innings, `17-1` blowout cap, H2H revert toggle, forfeit policy fork, ties (`points` vs `win_pct`), and cross-pool wildcard tiebreaks. |

The legacy `baseball-tournment-data/` folder is intentionally kept untouched as a messy external-input regression fixture (catching stacked pools, Team 45's double-booking, mixed 12U/14U bracket placeholders, flooded fields, and withdrawn teams).

---

## Feature Roadmap (`docs/issues/`)

See [docs/MATH_AND_MODELS.md](docs/MATH_AND_MODELS.md) for the complete mathematical audit, worked Omaha 15U examples, calibrated CP-SAT weights, and CP-SAT vs. ML architecture comparison.

> **Solver Choice:** DiamondOps standardizes on **Google OR-Tools CP-SAT** (over Greedy, Simulated Annealing, and pure ML/RL) based on our empirical 4-pillar benchmark and 5-pillar stress test — see [ADR-001: Optimization Engine Selection](docs/adr/001-optimization-engine.md), [docs/MODEL_BENCHMARK.md](docs/MODEL_BENCHMARK.md), and [docs/CPSAT_STRESS_TEST.md](docs/CPSAT_STRESS_TEST.md).

| # | Issue Spec | Status |
| :---: | :--- | :--- |
| 01 | [Foundation: Models, Travel Matrix, Validator & 15U Scenarios](docs/issues/01-foundation-models-travel-matrix-and-datasets.md) | Implemented (Milestone 1) |
| 02 | [Seeding Engine, Pool Generator, Capacity Planner & Stress Test](docs/issues/02-seeding-pools-capacity-and-stress-test.md) | Implemented (Milestone 1) |
| 03 | [Two-Stage OR-Tools CP-SAT Schedule Optimizer](docs/issues/03-ortools-schedule-optimizer.md) | Implemented |
| 04 | [Disruption Re-Solver & Common-Sense Mitigation Presets](docs/issues/04-disruption-resolver-and-mitigation-presets.md) | Implemented |
| 05 | [Linked Entities, Umpire Triads, Unified CLI & Benchmarks](docs/issues/05-linked-entities-umpires-and-cli.md) | Implemented |
| 06 | [Toy Director Dashboard Front End (Interactive Demo UI)](docs/issues/06-toy-director-dashboard.md) | Implemented |

---

## Quick Start

Install dependencies (Python 3.9+):

```bash
pip install -r requirements.txt
```

Run the automated test suite:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Regenerate the 4 deterministic 15U benchmark scenarios:

```bash
.venv/bin/python -m diamondops.scenarios
```

Run the unified CLI:

```bash
.venv/bin/python -m diamondops validate --data data/scenarios/best_case
.venv/bin/python -m diamondops plan --data data/scenarios/best_case
.venv/bin/python -m diamondops seed --data data/scenarios/confusing_play
.venv/bin/python -m diamondops optimize --data data/scenarios/best_case --stage 1 --assign-umpires
.venv/bin/python -m diamondops resolve --data data/scenarios/bad_storms --preset all
.venv/bin/python -m diamondops benchmark --all
```

### Interactive Director Dashboard (FastAPI + Zero-Build UI)

Launch the offline web showcase and interactive OpenAPI documentation:

```bash
.venv/bin/python -m diamondops serve --host 127.0.0.1 --port 8080 --open
```

- **Simple 3-Step Director Wizard**: `http://127.0.0.1:8080/` — clean linear flow (*1. Schedule Games → 2. Storm Recovery with 3 options → 3. Final Changes, Coach/Umpire Updates & Sunday Finals*), plus `Grid | List` phone view and **My Team** filter.
- **Classic Full Dashboard (preserved v1)**: `http://127.0.0.1:8080/classic` (also frozen at git tag `v0-full-dashboard`).
- **Interactive API Docs (Swagger / OpenAPI)**: `http://127.0.0.1:8080/docs`

Run the modernized console demos:

```bash
.venv/bin/python demo.py
.venv/bin/python demo_capacity.py
.venv/bin/python demo_offline.py
```
