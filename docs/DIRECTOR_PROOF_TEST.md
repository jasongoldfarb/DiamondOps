# DiamondOps — Simulated Local-Director Co-Pilot Proof Test

Generated: `2026-12-29T18:29:56Z` • Issue #9 • Engine: **Google OR-Tools CP-SAT** ([ADR-001](adr/001-optimization-engine.md))

> **Scope Note:** Both tournaments are native simulated local-director scenarios (zero scraping, zero Terms-of-Use risk). Tourney Machine CSV import/export is deferred until a real director shares an admin export.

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

### Part 1 — Published Baseline Audit & Seeding Replay

- **Validator:** `0` error(s), `0` warning(s)
- **Pool Balance:** balanced=`True`, spread=`0.5`, org/coach collisions=`0`
- **Logistics Flaws Found:** `5` dead gaps (`> 3h`), `2` top-seed complex switches, `70.0%` top-seed Core Hours
- **Seeding Replay #1 Seed:** `Blue Valley Storm`

### Part 2 — Stage 1 & Stage 2 Comparison (Published Baseline vs. DiamondOps)

| Metric | Published Baseline | DiamondOps Optimized |
| :--- | :---: | :---: |
| Overall Avg Trip Drive (min) | 18.09 | 16.53 |
| Top-Seed Avg Trip Drive (min) | 16.73 | 12.30 |
| Top-Seed Core Hours (%) | 70.0% | 100.0% |
| Top-Seed Turf Share (%) | 40.0% | 100.0% |
| Dead Gaps (`> 3h`) | 5 | 0 |
| Top-Seed Complex Switches | 2 | 0 |
| Same-Complex DH Rate (%) | 37.5% | 100.0% |
| Validator Errors | 0 | 0 |

- **Solve Times:** Stage 1 `FEASIBLE` in **`4.677s`** • Stage 2 Bracket `OPTIMAL` in **`0.043s`** (`0` errors)
- **Umpires Assigned:** `54/54`

### Part 3 — Live Crisis Proof (Naive Batch-Shift vs. DiamondOps Co-Pilot)

Crisis at `2026-06-20T11:30:00` (`+45m` lightning hold)

| Approach | Status | Time (s) | Moved | Unaff. Moved | Postponed | Errors |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Naive Manual Batch-Shift** | PARTIAL | — | 10 | 0 | 1 | 0 |
| `minimal_churn` | OPTIMAL | 1.041 | 10 | 0 | 1 | 0 |
| `protect_top_seeds` | OPTIMAL | 1.053 | 10 | 0 | 1 | 0 |
| `compress_and_extend` | OPTIMAL | 1.523 | 11 | 0 | 0 | 0 |

**Recommended Plan:** `compress_and_extend` — Best fit for this delay: keeps the most games on the schedule (0 postponed) using Tier 3 — Severe (1h drop-dead pool) while keeping bracket games full length.

---

## River Valley Summer Bash (Des Moines 15U)

**Des Moines / Ankeny, IA** • `28` teams • `3` complexes / `9` fields • `49` games

### Part 1 — Published Baseline Audit & Seeding Replay

- **Validator:** `0` error(s), `27` warning(s) (COACH_TRANSIT_BUFFER, FIELD_TURNAROUND_BUFFER, POOL_COLLISION, STACKED_POOL_IMBALANCE)
- **Pool Balance:** balanced=`False`, spread=`7.0`, org/coach collisions=`7`
- **Logistics Flaws Found:** `21` dead gaps (`> 3h`), `7` top-seed complex switches, `38.1%` top-seed Core Hours
- **Seeding Replay #1 Seed:** `Cedar Rapids Reds 15U`

### Part 2 — Stage 1 & Stage 2 Comparison (Published Baseline vs. DiamondOps)

| Metric | Published Baseline | DiamondOps Optimized |
| :--- | :---: | :---: |
| Overall Avg Trip Drive (min) | 18.78 | 18.21 |
| Top-Seed Avg Trip Drive (min) | 20.59 | 16.26 |
| Top-Seed Core Hours (%) | 38.1% | 90.5% |
| Top-Seed Turf Share (%) | 33.3% | 42.9% |
| Dead Gaps (`> 3h`) | 21 | 4 |
| Top-Seed Complex Switches | 7 | 4 |
| Same-Complex DH Rate (%) | 35.7% | 76.7% |
| Validator Errors | 0 | 0 |

- **Solve Times:** Stage 1 `FEASIBLE` in **`9.711s`** • Stage 2 Bracket `OPTIMAL` in **`0.065s`** (`0` errors)
- **Umpires Assigned:** `98/98`

### Part 3 — Live Crisis Proof (Naive Batch-Shift vs. DiamondOps Co-Pilot)

Crisis at `2026-07-24T14:00:00` (`+60m` lightning hold, withdrawn teams: `[27]`)

| Approach | Status | Time (s) | Moved | Unaff. Moved | Postponed | Errors |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Naive Manual Batch-Shift** | FEASIBLE | — | 26 | 0 | 0 | 0 |
| `minimal_churn` | OPTIMAL | 4.543 | 26 | 0 | 0 | 0 |
| `protect_top_seeds` | OPTIMAL | 4.058 | 26 | 0 | 0 | 0 |
| `compress_and_extend` | FEASIBLE | 1.784 | 26 | 0 | 0 | 0 |

**Recommended Plan:** `minimal_churn` — Simplest fix: moves only 26 disrupted game(s), keeps full game lengths, and leaves all other teams untouched.
