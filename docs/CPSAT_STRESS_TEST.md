# DiamondOps — CP-SAT Deep Stress Test & Hardening Report

Generated: `2026-12-28T15:40:46Z` • Issue #20 • Standardized Engine: **Google OR-Tools CP-SAT** ([ADR-001](adr/001-optimization-engine.md))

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

| Tier | Teams | Fields | Games | Mode | Status | Time (s) | Prime % | Avg Trip (m) | Dead Gaps | Errors |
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

| Profile | Status | Time (s) | Prime % | Top Prime % | Avg Trip (m) | Top Trip (m) | Dead Gaps | Switches | Errors |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Time-First | FEASIBLE | 7.528 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Balanced (Default) | FEASIBLE | 7.649 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Balanced -30% Time | FEASIBLE | 7.044 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Balanced +30% Time | FEASIBLE | 7.261 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Balanced +30% Travel | FEASIBLE | 7.175 | 100.0% | 100.0% | 16.04 | 13.34 | 4 | 1 | 0 |
| Travel-First | FEASIBLE | 6.867 | 86.1% | 83.3% | 17.35 | 13.33 | 3 | 1 | 0 |

---

## Observed Edge Cases & Follow-Up Considerations

1. **Stale past-game statuses during multi-wave closures:** In our first cascading run, Wave 4 reported `4` `CLOSED_FIELD_SCHEDULED` errors on already-completed games whose status was still `"scheduled"`. Adding a tournament clock advance (`scheduled` ending `<= now` → `completed`) eliminated them cleanly. **Follow-up:** consider auto-finalizing past games (or warning directors) in `resolve_disruption()` / the web API when multiple sequential announcements occur.
2. **Mathematical coach-capacity limits (`1 coach > 2 teams`):** When one coach managed 4 teams (`12` pool games across `8` available waves), no feasible schedule can exist mathematically. **Follow-up:** add a fast pre-solve coach-feasibility warning ("Coach X has 12 pool games but only 8 waves") before invoking CP-SAT so directors get an instant explanation.
3. **Large-scale multi-division & `64–96` team interactive budgets:** `solve_mode="publish"` (`30–45s`) solved up to **96 teams / 24 fields / 151 games** cleanly (`40.4s`, `0` errors, `0` dead gaps), whereas `5s` interactive budgets can still hit `TIMEOUT` above ~40 teams or on tightly coupled multi-division pools. **Follow-up:** evaluate SA-warm-started CP-SAT or per-division decomposition for mega-events.
4. **Weight plateau robustness:** Perturbing default `OptimizationWeights` by `±30%` produced identical `100%` prime-time / `4`-gap schedules (zero brittle weight cliffs), while extreme `Travel-First` intentionally traded prime time (`86.1%`) for lower dead gaps (`3`).
5. **Stale pre-assigned `umpire_ids`:** Anytime Stage 1 is re-optimized with `respect_assigned_umpires=False` (e.g., weight sweeps or publish re-runs), callers must pass `assign_umpire_triads=True` (or clear stale `umpire_ids`) so old baseline umpire IDs don't collide on moved slots.
6. **Multi-division umpire time budget:** On `44T / 12F` multi-division (`108` required umpire slots across `12U/14U/15U`), `assign_umpires()` hit its default `2.0s` budget (`umpires=0/108`). **Follow-up:** scale `assign_umpires(time_limit_s=...)` proportionally with game count (e.g., `5–10s` for `40+` games).
