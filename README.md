# DiamondOps

> Earn your seed. Earn your schedule. Minimize the chaos.

## Why DiamondOps Exists

Travel baseball has a seeding and logistics problem that every family feels by Saturday night.

After years around competitive **15U** travel baseball weekends, the pattern is hard to miss. Week after week, teams drive hours, pay for host hotels, and battle through pool play—only to run into the same avoidable breakdowns:

- **Stacked pools** where top teams get grouped unevenly before a single pitch is thrown.
- **Opaque, distorted tiebreakers** when 3-way circular head-to-head ties collide with rain-shortened games, 17–1 blowouts, or 7–0 forfeit wins.
- **Backwards logistics** where an earned #1 seed gets stuck with an 8:00 AM first pitch on a grass field 25 minutes from its hotel while lower seeds draw mid-day turf slots next door.
- **Mid-tournament chaos** when morning lightning delays hit, grass fields flood, or teams drop out—and directors scramble with manual spreadsheets that create double-bookings and cascading delays.

**DiamondOps** is an open-source, optimization-driven youth baseball tournament scheduling and storm-recovery Co-Pilot powered by **Google OR-Tools CP-SAT**.

> **Project Status:** Reference implementation and Operations Research case study (local-first, MIT licensed, no active SaaS feature roadmap).

### Key Empirical Highlights

| Benchmark / Proof Test | Result |
| :--- | :--- |
| **Live Storm Recovery (`bad_storms`, `minimal_churn`)** | CP-SAT proved global **`OPTIMAL` in `1.073s`** (`0` postponed, `5,363` cost) — **20× lower cost** than Greedy, SA `5s`, and SA `30s` (all postponed `2` games, `111,638` cost). |
| **Tier Scaling Stress Test (`8 → 96` Teams)** | Solved **`64T / 16F / 103G`** in `29.8s` (`0` errors; `0` dead gaps in `MODEL_BENCHMARK.md`, `25` gaps in `CPSAT_STRESS_TEST.md`) and **`96T / 24F / 151G`** in `40.4s` (`0` errors, `0` dead gaps). |
| **Director 1 — Heartland Classic (`20T` KC, 3-Way Ladder + Storm)** | Greedy (`0.04s`) already hits `100%` Core Hours & Turf; CP-SAT closes the coupled gap: Same-Complex DH `38% → 75% → 100%`, Dead Gaps `5 → 2 → 0`, `54/54` 2-umpire crews. Sat storm: Naive `1` postp vs. CP-SAT **`0` postp in `1.50s`**. |
| **Director 2 — River Valley Bash (`28T` IA, 3-Way Ladder + Storm)** | Greedy (`0.06s`) drops 1 game (`48/49`, `53%` DH, `8` gaps); CP-SAT (`publish`, `25.6s`) schedules **`49/49`**, `100%` Core Hours, **`100%` Same-Complex DH**, `0` top-seed switches, `6` gaps, `98/98` 2-umpire crews. |
| **Verification** | `96` automated tests (`pytest` / `unittest`), 2-umpire crews on every game, deterministic `random_seed = 13`, `< 5.0s` scenario benchmark pass, and clean `ruff` lint/format gates. |

---

## Core Architecture

DiamondOps is a clean Python 3.9+ library with JSON-serializable models, a unified CLI, and a zero-build FastAPI **3-Step Director Wizard** (`/`) plus a preserved classic operations dashboard (`/classic`).

### 1. Two-Stage Pool → Bracket Workflow

- **Stage 1 (Pre-Tournament)**: Schedules pool play and pre-allocates Core Hours (`10 AM–6 PM`) and turf/championship fields to bracket seed paths.
- **Stage 2 (Post-Pool Live Re-Solve)**: Once pool play ends and actual bracket teams (and their hotels/local addresses) are known, runs a fast targeted bracket optimization for `Time → Travel → Other`.

### 2. Logistics Priority Hierarchy (`Time > Travel > Other`)

Every scheduling and re-solving decision optimizes a calibrated hierarchy:

1. **Time** — Tiered time buckets (`Core Hours 10 AM–6 PM` / `Shoulder` / `Early-8AM-or-Late`) plus dead-gap penalties (`> 3h` turnaround), calibrated so a full time-tier upgrade outweighs ~15–20 minutes of travel.
2. **Travel** — Pool play minimizes weighted travel across both teams (from host hotels or local home areas); bracket play heavily weights the higher seed subject to a relative travel-regret fairness cap so lower seeds are not excessively penalized.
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
- **Common-sense disruption presets** (powered by OR-Tools CP-SAT): `minimal_churn` (*Ordinary Approach*), `protect_top_seeds` (*Weighting Seeding*), and `compress_and_extend` (*Compress & Extend*, auto-stepping pool play `90m → 75m → 60m` drop-dead while keeping bracket games full length) with game-by-game diff reports and a *"simpler is better"* recommendation ranker.

---

## Simulated 15U Benchmark & Local-Director Scenarios

DiamondOps includes **4 Omaha-metro 15U benchmark scenarios** plus **2 simulated local-director tournaments** (baseline + live storm snapshots) under `data/scenarios/`:

| Scenario | Path | What It Tests |
| :--- | :--- | :--- |
| **Best Case** | `data/scenarios/best_case/` | Balanced snake-drafted 24-team 15U Omaha pools, 6 fields across 2 complexes, clean 43-game schedule (`0` errors, `0` warnings). |
| **Bad Storms** | `data/scenarios/bad_storms/` | Friday lightning delay, flooded grass fields (`Field 4` & `Field 6`), completed morning games, and freeze-horizon games in progress. |
| **Team Dropouts** | `data/scenarios/team_dropouts/` | 4 Friday-evening withdrawals (including 2 in Pool B leaving an asymmetric 4-team pool), forfeits, and a double-withdrawal cancellation. |
| **Confusing Play** | `data/scenarios/confusing_play/` | 3-way circular H2H ties, rain-shortened innings, `17-1` blowout cap, H2H revert toggle, forfeit policy fork, ties (`points` vs `win_pct`), and cross-pool wildcard tiebreaks. |
| **Director 1 — Heartland Classic** | `data/scenarios/heartland_classic/` (+ `_storm/`) | Simulated 20-team KC suburban tournament (2 complexes / 6 fields, 3-game guarantee) + Saturday patchwork flooding & 2 departing umpires. |
| **Director 2 — River Valley Bash** | `data/scenarios/river_valley_bash/` (+ `_storm/`) | Simulated 28-team Des Moines regional tournament (3 complexes / 9 fields, 4-game guarantee) + Friday multi-site storm & Team `#27` withdrawal. |

The legacy `baseball-tournment-data/` folder is intentionally kept untouched as a messy external-input regression fixture (catching stacked pools, Team 45's double-booking, mixed 12U/14U bracket placeholders, flooded fields, and withdrawn teams).

---

## Architecture Docs & Feature Roadmap

- [ADR-001: Optimization Engine Selection (OR-Tools CP-SAT)](docs/adr/001-optimization-engine.md)
- [Math, Weights & Hybrid ML Data-Readiness Reference](docs/MATH_AND_MODELS.md)
- [4-Pillar Empirical Solver Benchmark (Greedy vs. SA vs. CP-SAT)](docs/MODEL_BENCHMARK.md)
- [5-Pillar CP-SAT Deep Stress Test (`8 → 96` Teams)](docs/CPSAT_STRESS_TEST.md)
- [Simulated Local-Director Co-Pilot Proof Test](docs/DIRECTOR_PROOF_TEST.md)

| # | Issue Spec | Status |
| :---: | :--- | :--- |
| 01 | [Foundation: Models, Travel Matrix, Validator & 15U Scenarios](docs/issues/01-foundation-models-travel-matrix-and-datasets.md) | Implemented |
| 02 | [Seeding Engine, Pool Generator, Capacity Planner & Stress Test](docs/issues/02-seeding-pools-capacity-and-stress-test.md) | Implemented |
| 03 | [Two-Stage OR-Tools CP-SAT Schedule Optimizer](docs/issues/03-ortools-schedule-optimizer.md) | Implemented |
| 04 | [Disruption Re-Solver & Common-Sense Mitigation Presets](docs/issues/04-disruption-resolver-and-mitigation-presets.md) | Implemented |
| 05 | [Linked Entities, Umpire Triads, Unified CLI & Benchmarks](docs/issues/05-linked-entities-umpires-and-cli.md) | Implemented |
| 06 | [Director Dashboard Front End & 3-Step Wizard](docs/issues/06-toy-director-dashboard.md) | Implemented |
| 07 | [Simulated Local-Director Tournaments & Co-Pilot Proof Test](docs/DIRECTOR_PROOF_TEST.md) | Implemented |

---

## Quick Start

Create a virtual environment and install dependencies (Python 3.9+):

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
# or runtime-only: pip install -r requirements.txt
```

Run the automated test suite and linters:

```bash
pytest -v
ruff check .
ruff format --check .
```

Regenerate the 4 deterministic 15U benchmark scenarios:

```bash
python -m diamondops.scenarios
```

Run the unified CLI (`diamondops` or `python -m diamondops`):

```bash
diamondops validate --data data/scenarios/best_case
diamondops plan --data data/scenarios/best_case
diamondops seed --data data/scenarios/confusing_play
diamondops optimize --data data/scenarios/best_case --stage 1 --assign-umpires
diamondops resolve --data data/scenarios/bad_storms --preset all
diamondops benchmark --all
diamondops proof-test --tournament all
```

### Interactive Director Dashboard (FastAPI + Zero-Build UI)

Launch the offline web showcase and interactive OpenAPI documentation:

```bash
diamondops serve --host 127.0.0.1 --port 8080 --open
```

- **Simple 3-Step Director Wizard**: `http://127.0.0.1:8080/` — switch between **Omaha 15U Summer Classic**, **Director 1: Heartland Classic (20T)**, and **Director 2: River Valley Bash (28T)** across *1. Schedule Games → 2. Storm Recovery with 3 options → 3. Final Changes, Coach/Umpire Updates & Sunday Finals*, plus `Grid | List` phone view and **My Team** filter.
- **Classic Full Dashboard (preserved v1)**: `http://127.0.0.1:8080/classic` (also frozen at git tag `v0-full-dashboard`).
- **Interactive API Docs (Swagger / OpenAPI)**: `http://127.0.0.1:8080/docs`

---

## License

Released under the [MIT License](LICENSE).
