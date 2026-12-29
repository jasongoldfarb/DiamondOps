# DiamondOps — Simulated Local-Director Co-Pilot Proof Test

Generated: `2026-12-29T20:15:44Z` • Issue #9 • Engine: **Google OR-Tools CP-SAT** ([ADR-001](adr/001-optimization-engine.md))

> **Scope Note:** Both tournaments are native simulated local-director scenarios (zero scraping, zero Terms-of-Use risk). To avoid straw-man baseline inflation, Part 2 reports a **3-way ladder**: the intentionally messy manual spreadsheet fixture, a competent **Rule-of-Thumb (Greedy)** heuristic (`0.02s–0.06s`), and **OR-Tools CP-SAT**.

## Explicitly Labeled Assumptions

| Category | Assumption |
| :--- | :--- |
| **Venues & Field Specs** | KC Metro (2 complexes / 6 fields) and Des Moines Metro (3 complexes / 9 fields) modeled with realistic park coordinates, surface mix (turf vs. grass), lighting, and dusk curfews. |
| **Hotels & Local Teams** | Simulated host hotel clusters plus local team home locations (not scraped from public portals). |
| **Shared Coaches & Umpires** | 2–3 shared head coaches and 14–20 certified umpires (2-umpire crews required on every pool and bracket game) modeled with 30m turnaround and cross-complex transit buffers. |
| **Game Lengths & Storms** | 105m full games (stepping pool play down to 90/75/60m drop-dead only under Compress & Extend); bracket games kept full length. |

---

## Heartland Turf & Park Classic (KC 15U)

**Overland Park / Shawnee, KS** • `20` teams • `2` complexes / `6` fields • `27` games

### Part 1 — Messy Spreadsheet Fixture Audit & Seeding Replay

- **Validator:** `0` error(s), `0` warning(s)
- **Pool Balance:** balanced=`True`, spread=`0.5`, org/coach collisions=`0`
- **Logistics Flaws Found:** `5` dead gaps (`> 3h`), `2` top-seed complex switches, `70.0%` top-seed Core Hours
- **Seeding Replay #1 Seed:** `Blue Valley Storm`

### Part 2 — Stage 1 & Stage 2 Comparison (3-Way Ladder)

| Metric | Messy Spreadsheet (Fixture) | Rule-of-Thumb (Greedy) | OR-Tools CP-SAT |
| :--- | :---: | :---: | :---: |
| Games Scheduled | 27/27 | 27/27 | 27/27 |
| Overall Avg Trip Drive (min) | 18.09 | 16.56 | 17.03 |
| Top-Seed Avg Trip Drive (min) | 16.73 | 12.18 | 14.44 |
| Top-Seed Core Hours (%) | 70.0% | 100.0% | 100.0% |
| Top-Seed Turf Share (%) | 40.0% | 100.0% | 100.0% |
| Dead Gaps (`> 3h`) | 5 | 2 | 0 |
| Top-Seed Complex Switches | 2 | 0 | 0 |
| Same-Complex DH Rate (%) | 37.5% | 75.0% | 100.0% |
| Validator Errors | 0 | 0 | 0 |

- **Solve Times:** Rule-of-Thumb Greedy `FEASIBLE` in **`0.035s`** • CP-SAT Stage 1 `FEASIBLE` in **`4.687s`** • Stage 2 Bracket `OPTIMAL` in **`0.043s`** (`0` errors)
- **Umpires Assigned:** `54/54`

### Part 3 — Live Crisis Proof (Naive Batch-Shift vs. DiamondOps Co-Pilot)

Crisis at `2026-06-20T11:30:00` (`+45m` lightning hold)

| Approach | Status | Time (s) | Moved | Unaff. Moved | Postponed | Errors |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Naive Manual Batch-Shift** | PARTIAL | — | 10 | 0 | 1 | 0 |
| `minimal_churn` | OPTIMAL | 1.062 | 10 | 0 | 1 | 0 |
| `protect_top_seeds` | OPTIMAL | 1.049 | 10 | 0 | 1 | 0 |
| `compress_and_extend` | OPTIMAL | 1.498 | 11 | 0 | 0 | 0 |

**Recommended Plan:** `compress_and_extend` — Best fit for this delay: keeps the most games on the schedule (0 postponed) using Tier 3 — Severe (1h drop-dead pool) while keeping bracket games full length.

---

## River Valley Summer Bash (Des Moines 15U)

**Des Moines / Ankeny, IA** • `28` teams • `3` complexes / `9` fields • `49` games

### Part 1 — Messy Spreadsheet Fixture Audit & Seeding Replay

- **Validator:** `0` error(s), `27` warning(s) (COACH_TRANSIT_BUFFER, FIELD_TURNAROUND_BUFFER, POOL_COLLISION, STACKED_POOL_IMBALANCE)
- **Pool Balance:** balanced=`False`, spread=`7.0`, org/coach collisions=`7`
- **Logistics Flaws Found:** `21` dead gaps (`> 3h`), `7` top-seed complex switches, `38.1%` top-seed Core Hours
- **Seeding Replay #1 Seed:** `Cedar Rapids Reds 15U`

### Part 2 — Stage 1 & Stage 2 Comparison (3-Way Ladder)

| Metric | Messy Spreadsheet (Fixture) | Rule-of-Thumb (Greedy) | OR-Tools CP-SAT |
| :--- | :---: | :---: | :---: |
| Games Scheduled | 49/49 | 48/49 (1 dropped) | 49/49 |
| Overall Avg Trip Drive (min) | 18.78 | 17.17 | 17.00 |
| Top-Seed Avg Trip Drive (min) | 20.59 | 14.55 | 14.41 |
| Top-Seed Core Hours (%) | 38.1% | 100.0% | 100.0% |
| Top-Seed Turf Share (%) | 33.3% | 47.6% | 57.1% |
| Dead Gaps (`> 3h`) | 21 | 8 | 6 |
| Top-Seed Complex Switches | 7 | 4 | 0 |
| Same-Complex DH Rate (%) | 35.7% | 52.6% | 100.0% |
| Validator Errors | 0 | 0 | 0 |

- **Solve Times:** Rule-of-Thumb Greedy `PARTIAL` in **`0.063s`** • CP-SAT Stage 1 `FEASIBLE` in **`25.579s`** • Stage 2 Bracket `OPTIMAL` in **`0.070s`** (`0` errors)
- **Umpires Assigned:** `98/98`

### Part 3 — Live Crisis Proof (Naive Batch-Shift vs. DiamondOps Co-Pilot)

Crisis at `2026-07-24T14:00:00` (`+60m` lightning hold, withdrawn teams: `[27]`)

| Approach | Status | Time (s) | Moved | Unaff. Moved | Postponed | Errors |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Naive Manual Batch-Shift** | FEASIBLE | — | 26 | 0 | 0 | 0 |
| `minimal_churn` | OPTIMAL | 4.542 | 26 | 0 | 0 | 0 |
| `protect_top_seeds` | OPTIMAL | 4.106 | 26 | 0 | 0 | 0 |
| `compress_and_extend` | OPTIMAL | 1.917 | 26 | 0 | 0 | 0 |

**Recommended Plan:** `minimal_churn` — Simplest fix: moves only 26 disrupted game(s), keeps full game lengths, and leaves all other teams untouched.
