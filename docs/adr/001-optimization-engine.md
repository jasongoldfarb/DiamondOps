# ADR-001: Optimization Engine Selection — Google OR-Tools CP-SAT

- **Status:** Accepted
- **Date:** 2026-12-28
- **Decision Drivers:** Hard-constraint safety, mid-tournament storm recovery, multi-complex scaling, coach/director explainability, zero proprietary licensing cost
- **Empirical Evidence:** [`docs/MODEL_BENCHMARK.md`](../MODEL_BENCHMARK.md) (Issue #18 / PR #19)
- **Math Reference:** [`docs/MATH_AND_MODELS.md`](../MATH_AND_MODELS.md)
- **Follow-up Hardening:** [`docs/CPSAT_STRESS_TEST.md`](../CPSAT_STRESS_TEST.md) (Issue #20 — CP-SAT Deep Stress Test & Production Hardening)

---

## Executive Summary (Plain English)

DiamondOps standardizes on **Google OR-Tools CP-SAT** as its sole core scheduling engine for pre-tournament schedules, mid-tournament storm recovery, and umpire crew assignments.

**Why this matters to a tournament director:**
- **Zero impossible schedules:** Unlike spreadsheets, ad-hoc heuristics, or AI chatbots, CP-SAT treats field buffers (`30m`), team rest (`30m`), unlighted dusk curfews, freeze horizons, lighted finals, and bracket feeder order as *unbreakable rules*.
- **Fast, optimal storm fixes:** When fields flood mid-tournament, CP-SAT untangles multi-game chain reactions simultaneously — proving the single best recovery plan (`0` postponed) in **`1.073 seconds`**, while Greedy and Simulated Annealing both got stuck postponing 2 games even after 30 seconds.
- **Scales cleanly:** On an unseen `64`-team / `16`-field / `103`-game tournament, CP-SAT delivered **`100%` core-hours games, `0` dead gaps, and `0` complex switches in `29.8s`**.
- **Defensible to coaches and parents:** Every rule and weight (`Time > Travel > Turf + Stickiness`) is explicit, deterministic, and mathematically auditable — no black-box guesswork.

---

## Context & Problem Requirements

Youth travel baseball tournaments (e.g., 15U weekend events with `24–64` teams across `2–4` complexes) combine tight resource scheduling with real-world operational friction:

1. **Unbreakable hard invariants:**
   - Zero overlapping games for fields (`+30m` turnaround, `15m` emergency drop-dead), teams (`+30m` rest), linked coaches, and certified umpires.
   - Division-to-field compatibility and per-field dusk/lighting curfews (`unlit_curfew_hour`).
   - Bracket feeder precedence and lighted full-length finals (`semifinal` / `championship`).
   - Live freeze horizons (`freeze_horizon_minutes = 60m`) protecting imminent and in-progress games during storms.
2. **Calibrated multi-objective priority:** `Time > Travel > Turf + Complex Stickiness`, audited in [`docs/MATH_AND_MODELS.md`](../MATH_AND_MODELS.md).
3. **Unplanned mid-tournament disruptions:** Lightning holds, flooded grass fields, and mid-pool withdrawals require re-solving *without* cascading postponements or unnecessary churn to unaffected teams.
4. **Accountability:** Tournament directors answer directly to frustrated coaches and traveling families; decisions must be transparent, reproducible, and verifiable.
5. **Engineering constraints:** Open-source Python 3.9+ stack, zero proprietary solver licenses, and zero new heavy ML dependencies.

---

## Decision & How CP-SAT Works (Plain English)

We adopt **Google OR-Tools CP-SAT** (`ortools.sat.python.cp_model`) across:
- [`diamondops/scheduler.py`](../../diamondops/scheduler.py) — Pre-tournament Stage 1 & post-pool Stage 2 bracket
- [`diamondops/offline.py`](../../diamondops/offline.py) — Mid-tournament Storm & Dropout Recovery
- [`diamondops/umpires.py`](../../diamondops/umpires.py) — Umpire crew assignment

**CP-SAT** stands for **Constraint Programming – Boolean Satisfiability**. Instead of predicting schedules from past examples (like ML) or placing games one at a time (like Greedy), it reasons over the entire tournament mathematically:

1. **Interval Modeling (`IntervalVar` + `AddNoOverlap`):** Every game is modeled as a flexible time block on candidate fields. `AddNoOverlap` guarantees natively that no field, team, shared coach, or umpire can ever occupy two overlapping blocks (including buffers).
2. **SAT Conflict Learning:** Whenever a tentative placement hits a dead end (e.g., moving Game #22 bumps a curfew on Field 5), the solver records that exact conflict pattern as a learned clause so it never wastes time retrying the same broken combination elsewhere.
3. **Mathematical Lower Bounds (`BestObjectiveBound`):** Alongside its best schedule found so far, CP-SAT maintains a proven theoretical minimum score. Comparing the two gives an exact **optimality gap %** — proving mathematically whether a better schedule could even exist (`OPTIMAL` = `0.00%` gap).
4. **Multi-Core Large Neighborhood Search (LNS):** Across 4 parallel search workers (`random_seed = 13`), CP-SAT periodically freezes most of the schedule and re-optimizes targeted clusters of games together — untangling chain reactions that 1- or 2-game local swaps cannot escape.

---

## Why We Chose CP-SAT (Empirical Evidence)

Full data lives in [`docs/MODEL_BENCHMARK.md`](../MODEL_BENCHMARK.md) and [`docs/model_benchmark_results.json`](../model_benchmark_results.json). Every solver was scored by the **exact same independent objective function** (`OptimizationWeights`), `validate_tournament()`, and trip-based KPIs.

| Benchmark Pillar | Key Measured Result |
| :--- | :--- |
| **Storm Recovery (`bad_storms`, `minimal_churn`)** | CP-SAT proved global **`OPTIMAL` in `1.073s`** (`0` postponed, `5,363`). Greedy, SA `5s`, and SA `30s` all postponed **2 games** (`111,638`, `PARTIAL` — **20× worse**). |
| **Storm Recovery (`bad_storms`, `protect_top_seeds`)** | SA `5s`/`30s` (`17,247`/`17,204`, `0` postponed) edged `CP-SAT 5s` (`19,835`, `0` postponed) once unaffected games opened up slack; **`CP-SAT 60s` proved global `OPTIMAL` (`16,995` in `22.1s`)**. |
| **Unseen Holdout (`holdout_kc_uneven_32`)** | 32 teams, 8 uneven fields across 3 complexes, 3 shared coaches, 4 local teams: CP-SAT `60s` hit **`38,801` (`66.8%` better than `5s` `116,919`)**, **`100%` core hours, `0` dead gaps, `0` switches** — beating `SA 30s` (`43,754`, `6` gaps). |
| **Scaling (`64` teams / `16` fields / `103` games)** | CP-SAT `30s` (`29.8s`) hit **`69,087`**, **`100%` core hours, `0` dead gaps, `0` switches** — beating SA `5s` (`140,808`, `PARTIAL`, `21` dead gaps, `8` switches) and leaving zero unplaced games. |
| **Optimality Gap (`best_case`, `15m` stride, `120s`)** | Objective **`23,405`** vs. proven bound **`17,598`** (**`24.81%` gap**, `97.2%` overall / `100.0%` top-seed core hours, `0` dead gaps). |

---

## Alternatives Considered

We evaluated six alternatives seriously before standardizing on CP-SAT — two empirically head-to-head and four analytically:

### 1. Director-Style Greedy Heuristic *(Empirically Benchmarked)*
- **Why considered:** Mirrors how an experienced human director builds a schedule (highest priority games first into the best open slot). Runs in milliseconds (`0.005–0.260s`), zero dependencies, trivial to narrate step-by-step.
- **Why not chosen:** Myopic — it cannot look ahead or undo earlier placements, so it routinely paints itself into corners. On `bad_storms` (`minimal_churn`) it postponed **2 games** that actually fit; on `best_case`, `kc_uneven_32`, and `64` teams it returned `PARTIAL` schedules with unplaced games.

### 2. Simulated Annealing Metaheuristic (`5s` & `30s`) *(Empirically Benchmarked)*
- **Why considered:** Simple stochastic local search (single-game moves + two-game swaps under exponential cooling) that often performs surprisingly well on large combinatorial landscapes without needing a heavy modeling layer.
- **Real strengths observed:** On raw **`5s` pre-tournament Stage 1**, SA legitimately **edged `CP-SAT 5s`** on `best_case` (`32,367` vs. `33,001`, both `FEASIBLE` with `0` games dropped).
- **Why not chosen:**
  - Cannot escape coupled multi-game rescues during tight storms (still postponed **2 games** on `bad_storms` `minimal_churn` even after `30s`, vs. CP-SAT's `1.073s` global `OPTIMAL`).
  - Returned `PARTIAL` schedules under tight layouts (`kc_uneven_32` at `5s`, `64T` at `5s`).
  - No optimality bound and poor coach explainability (final placements depend on thousands of random swaps).
  - *Follow-up:* Evaluated in [`docs/CPSAT_STRESS_TEST.md`](../CPSAT_STRESS_TEST.md); SA-warm-started CP-SAT was deferred because `solve_mode="publish"` already solves `96T / 24F / 151G` cleanly in `40.4s` (`0` errors, `0` dead gaps).

### 3. Classical MILP — CBC / HiGHS / Gurobi *(Analytically Evaluated)*
- **Why considered:** Mature, exact mathematical optimization with proven optimality bounds and strong linear relaxation performance (OR-Tools ships CBC/SCIP/GLOP bridges alongside CP-SAT).
- **Real strengths:** Excels on continuous/flow/budgeting formulations; commercial solvers like Gurobi lead on pure linear integer programs.
- **Why not chosen:** Interval no-overlap constraints (`AddNoOverlap`), disjunctions, and `AddElement` lookup constraints are dramatically more natural and compact in CP-SAT than big-M linearizations in MILP, which bloat LP relaxations and slow branching. Commercial MILP solvers also introduce licensing costs incompatible with an open-source tool.

### 4. Pure Supervised ML / LLMs *(Analytically Evaluated)*
- **Why considered:** Could learn scheduling patterns directly from historical published tournaments or generate human-readable schedules via prompts.
- **Real strengths:** Fast inference once trained; LLMs are excellent for drafting coach/umpire communications from structured solver diffs.
- **Why not chosen:** **Zero mathematical guarantee of feasibility.** Neural nets and LLMs can hallucinate overlapping games, missed dusk curfews, or broken feeder chains — unacceptable for a live weekend event — and generalize poorly to unseen field layouts or sudden storm closures. Output decisions are also opaque black boxes to coaches.

### 5. Reinforcement Learning (RL) *(Analytically Evaluated)*
- **Why considered:** Sequential decision-making framing fits assigning games or reacting dynamically to rolling weather updates.
- **Real strengths:** Effective when operating over millions of simulated episodes on a *fixed* environment topology (e.g., data-center job queues).
- **Why not chosen:** Travel baseball venues change field counts, curfews, divisions, and team counts every single weekend. Training requires heavy compute, action masking is brittle against complex coupled constraints (coaches + umpires + bracket precedence), and trained policies offer weak explainability and no optimality proof.

### 6. Hybrid ML → CP-SAT *(Adopted as Future Upstream Roadmap)*
- **Why considered:** Industry gold standard used by airlines, parcel routing, and pro-sports leagues — pair ML's strength at **predicting uncertain inputs** with CP-SAT's strength at **enforcing hard constraints**.
- **Decision:** Keep ML strictly **upstream** of CP-SAT as future enhancements (anti-sandbagging Elo/Bradley-Terry ratings, rainfall/field-drying & 15U game-duration prediction, time-of-day traffic models, inverse optimization for `OptimizationWeights`) — **never** replacing CP-SAT for schedule construction.
- **Data-readiness timeline:** Staged rollout as real data becomes available — **Day 1** traffic/routing APIs → **2–3 complex events** for duration/drying logs → **GameChanger/external score feeds or repeat-year teams** for anti-sandbagging Elo/Bradley-Terry ratings → **mature multi-tournament override history** for inverse optimization of `OptimizationWeights` (details in [`docs/MATH_AND_MODELS.md`](../MATH_AND_MODELS.md#data-readiness-timeline)).

---

## Known Limitations, Observed Failure Modes & Mitigations

We are documenting CP-SAT's real weaknesses observed during testing, not just its wins:

| Limitation / Observed Issue | Evidence | Current Mitigation & Follow-Up |
| :--- | :--- | :--- |
| **`64`-team `5s` timeout (`TIMEOUT` status)** | Pillar 3: `64T / 16F / 103G` returned `TIMEOUT` at `5s`, then solved cleanly at `30s` (`29.8s`, `100%` core hours, `0` gaps, `0` switches). | Use `solve_mode="publish"` (`30–60s`) for pre-tournament publishing; verified up to `96T / 24F / 151G` (`40.4s`) in [`docs/CPSAT_STRESS_TEST.md`](../CPSAT_STRESS_TEST.md). |
| **Finer `15m` stride stalls inside `5s`** | Pillar 4: at `5s`, `15m` stride stalled at `69,901` (`74.83%` gap) vs. `30m` stride `33,001` (`46.69%` gap); at `120s`, `15m` won (`23,405`, `24.81%` gap, `0` dead gaps). | Keep `30m` stride as the `< 5s` interactive default and `15m` stride for `30–120s` pre-tournament publish solves. |
| **Linear travel surrogate vs. trip-based reporting** | CP-SAT sums drive time per game appearance while `report.py` measures true daily trips (excluding same-complex doubleheader double-counts). | Intentional speed tradeoff (avoids quadratic pairwise trip-cost binaries); still strongly encourages closer doubleheader complexes. |
| **Deterministic inputs only** | CP-SAT trusts configured seed strength, `105m` durations, and static drive speeds — it cannot anticipate rain drying rates or sandbagged seeds. | Future Hybrid ML input models upstream of CP-SAT; simulated local-director proof tests completed in [`docs/DIRECTOR_PROOF_TEST.md`](../DIRECTOR_PROOF_TEST.md) (Issue #9). |

---

## Operating Policy & Re-Evaluation Triggers

### Operating Policy
- **Interactive previews & live storm recovery:** `5s` budget, `30m` start stride (`~1–2s` typical proven `OPTIMAL` recovery).
- **Pre-tournament schedule publishing (`24–64+` teams):** `30–60s` budget, `15m` start stride, followed by fresh `assign_umpires()`.
- **Determinism:** Keep `random_seed = 13` for reproducible audit trails.

### When We Would Revisit This Decision
Re-open ADR-001 if any of the following triggers occur:
1. **Mega-tournament scale (`200+` teams / `50+` fields):** If CP-SAT fails to find feasible, high-quality solutions within our `2–3 minute` publish ceiling even with decomposition or SA warm-starting.
2. **Real-time continuous streaming:** If multi-venue operations ever demand sub-100ms rolling re-optimization across thousands of concurrent events.
3. **Rich historical dataset availability:** If we progress through the data-readiness stages (Day-1 traffic APIs → 2–3 complex events for duration/drying → GameChanger/external scores or repeat-year teams for Elo ratings → multi-tournament override history for learned `OptimizationWeights`) and empirically validate an upstream ML input model — which would *augment*, not replace, CP-SAT.
4. **External real-world failure (Issue #9 / Issue #20):** If adversarial stress testing or a real 15U tournament replay uncovers a structural constraint CP-SAT cannot model efficiently.
