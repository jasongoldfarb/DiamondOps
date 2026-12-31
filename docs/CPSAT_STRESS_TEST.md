# DiamondOps — CP-SAT Deep Stress Test & Hardening Report

Generated: `2026-12-28T15:40:46Z` • Issue #20 • Standardized Engine: **Google OR-Tools CP-SAT** ([ADR-001](adr/001-optimization-engine.md))

> **Post-Hardening Verification Addendum (PR #25 & 2-Umpire Crews):** The frozen 5-pillar stress tables below reflect the original Dec 28 snapshot (preserving the `96T / 24F / 151G` in `40.4s` baseline). All four follow-up guardrails identified below have since been **shipped and verified**:
> - `< 1ms` impossible-coach pre-check (`_check_coach_capacity()`) replaces the `7.738s` `INFEASIBLE` wait.
> - `auto_finalize_past_games=True` eliminates Wave 4 phantom errors across cascading storms.
> - `_finalize_stage_umpires()` clears stale pre-assigned `umpire_ids` on moved slots.
> - `recommended_umpire_time_limit()` + 2-umpire crews on every game (`pool_umpires=2, bracket_umpires=2`) solved `Multi-Div 44T / 12F` to **`174/174` slots (`OPTIMAL` in `7.91s`, `100%` home complex)** and passed the 4-umpire shortage test (`34/86` assigned, `26` graceful warnings, `0` hard errors).

---

## Hardening Changes Shipped

- **Honest timeout reporting:** `cp_model.UNKNOWN` now maps to `"TIMEOUT"` (never mislabeled `"INFEASIBLE"`) across `scheduler.py`, `offline.py`, and `umpires.py`.
- **`solve_mode` profiles (`interactive` | `publish`):** Non-breaking optional argument on `optimize_stage1()` / `optimize_stage2_bracket()` (`publish`: `>= 30s`, `15m` stride with automatic `30m` coarse-stride retry on `TIMEOUT`).
- **Strict input-order determinism:** Canonical ID sorting (`schedule`, `fields`, `intervals`, `games_by_team`) guarantees identical CP-SAT models regardless of shuffled JSON input ordering.

---

## Pillar 1 — Cascading 4-Wave Sequential Disruptions

| Wave | Preset | Status | Time (s) | Moved | Postponed | Errors |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: |
| Wave 1: Fri 1:00 PM (Fields 4 & 6 Flooded) | `minimal_churn` | OPTIMAL | 1.539 | 7 | 0 | 0 |
| Wave 2: Fri 3:00 PM (+60m Hold + Field 3 Closed) | `compress_and_extend` | OPTIMAL | 3.805 | 23 | 2 | 0 |
| Wave 3: Sat 7:30 AM (2 Team Withdrawals) | `minimal_churn` | OPTIMAL | 0.910 | 1 | 0 | 0 |
| Wave 4: Sat 11:30 AM (Field 5 Closed) | `compress_and_extend` | OPTIMAL | 1.043 | 1 | 1 | 0 |

---

## Pillar 2 — Extreme Capacity, Starvation & Multi-Division Edge Cases

| Stress Case | Status | Time (s) | Errors | Postponed | Notes |
| :--- | :--- | :---: | :---: | :---: | :--- |
| 110% Over-Capacity (2 open fields) | OPTIMAL | 3.261 | 0 | 8 | bracket_postponed=0 |
| All-Unlighted (16T / 4F, 20:00 dusk) | OPTIMAL | 9.692 | 0 | 0 | gap=0.0% |
| Sprawling 5-Complex Metro (24T / 6F) | FEASIBLE | 9.713 | 0 | 0 | same_cmp_dh=100.0%, avg_trip=30.57m |
| Odd Team Counts (13/19/25/31) | OPTIMAL | 0.001 | 0 | 0 | 13T:20pg, 19T:29pg, 25T:38pg, 31T:47pg (all emit odd_pool_matchup_note) |
| Multi-Div 12U/14U/15U (44T / 12F + Cross-Div Coach) | FEASIBLE | 18.802 | 0 | 0 | umpires=0/108 |
| Impossible 4-Team Coach Overload (12 games / 8 waves) | INFEASIBLE | 7.738 | 0 | 0 | Expected INFEASIBLE/TIMEOUT (distinct from solvable cases) |

---

## Pillar 3 — Real-World Tournament Tier Scaling (`8 → 96` Teams)

| Tier | Teams | Fields | Games | Mode | Status | Time (s) | Core Hours % | Avg Trip (m) | Dead Gaps | Errors |
| :--- | :---: | :---: | :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| Community | 8 | 2 | 19 | `interactive` | OPTIMAL | 2.039 | 100.0% | 10.07 | 0 | 0 |
| Standard Weekend | 16 | 4 | 31 | `interactive` | FEASIBLE | 4.694 | 100.0% | 10.17 | 2 | 0 |
| Regional | 24 | 6 | 43 | `interactive` | FEASIBLE | 4.710 | 80.6% | 10.69 | 9 | 0 |
| Large Regional | 32 | 8 | 55 | `publish` | FEASIBLE | 22.909 | 70.8% | 10.19 | 6 | 0 |
| Super / PG | 64 | 16 | 103 | `publish` | FEASIBLE | 29.824 | 81.2% | 12.37 | 25 | 0 |
| Mega / Cooperstown | 96 | 24 | 151 | `publish` | FEASIBLE | 40.404 | 71.5% | 14.01 | 0 | 0 |

---

## Pillar 4 — Adversarial Constraints & Shuffled-Input Determinism

| Check | Status | Details |
| :--- | :--- | :--- |
| Severe Umpire Shortage (`4` umps / `6` fields) | OPTIMAL | Assigned `34/50`, `15` graceful warnings, `0` hard errors |
| All-Sunday Bracket Crunch (QF + SF + Champ) | FEASIBLE | `7.699s`, `0` errors |
| `10×` Shuffled-Input Determinism | PASS | `1` unique schedule(s), `1` unique objective(s) |

---

## Pillar 5 — Weight Sensitivity & Pareto Frontier (`best_case`)

| Profile | Status | Time (s) | Core Hours % | Top Core Hours % | Avg Trip (m) | Top Trip (m) | Dead Gaps | Switches | Errors |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Time-First | FEASIBLE | 7.528 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Balanced (Default) | FEASIBLE | 7.649 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Balanced -30% Time | FEASIBLE | 7.044 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Balanced +30% Time | FEASIBLE | 7.261 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Balanced +30% Travel | FEASIBLE | 7.175 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Travel-First | FEASIBLE | 6.867 | 86.1% | 83.3% | 17.35 | 13.33 | 3 | 1 | 0 |

---

## Observed Edge Cases & Follow-Up Considerations

### Hardening Fixes Shipped (PR #25 + 2-Umpire Crews)

1. **Stale past-game statuses during multi-wave closures** *(Shipped)* — `resolve_disruption()` now auto-marks past `scheduled` games (`end_time <= now`) as `"completed"` by default (`auto_finalize_past_games: bool = True`) with an explicit warning note.
2. **Pre-solve coach-capacity check (`1 coach > 2 teams`)** *(Shipped)* — Fast `< 1ms` greedy interval packing pre-check in `_check_coach_capacity()` flags mathematically impossible coach loads immediately instead of burning `8s`.
3. **Clear stale pre-assigned `umpire_ids`** *(Shipped)* — `_finalize_stage_umpires()` clears stale `umpire_ids` on movable games unless `respect_assigned_umpires=True` or fresh assignment runs.
4. **Scale `assign_umpires()` time budget with game count** *(Shipped)* — `recommended_umpire_time_limit()` scales default `time_limit_s` proportionally (`max(2.0, min(15.0, len(target_games) * 0.12))`), solving `44T / 12F` with full 2-umpire crews (`174/174` slots, `OPTIMAL` in `7.91s`).

### Deferred

- **SA-warm-started CP-SAT / per-division decomposition for `< 5s` `64–96T` mega-events** — Deferred because `solve_mode="publish"` already solves `96T / 24F / 151G` cleanly in **`40.4s`** (`0` errors, `0` dead gaps), and typical weekend divisions are `8–16` teams (`< 5s` interactive already).

### Confirmed Pass (No Action Needed)

- **Weight plateau robustness** — Perturbing default `OptimizationWeights` by `±30%` produced identical `100%` core-hours / `4`-gap schedules (zero brittle weight cliffs), while extreme `Travel-First` intentionally traded core hours (`86.1%`) for lower dead gaps (`3`).
