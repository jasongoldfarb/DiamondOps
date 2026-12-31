# DiamondOps — Math, Optimization Weights & Architecture Reference

This document explains every formula, threshold, constraint, and optimization weight across DiamondOps—plus worked examples from the default **Omaha 15U Summer Classic** (`24` teams: `22` host hotel + `2` local, `6` fields across `2` complexes, `14` umpires with 2-umpire crews on every game, `3` days).

> **Note:** DiamondOps intentionally keeps the Simple 3-Step Director Wizard (`/`) focused on operations. All underlying math and worked examples live here.

---

## Table of Contents

1. [Domain 1 — Capacity, Utilization & Storm Delta (`planner.py`)](#1-capacity-utilization--storm-delta)
2. [Domain 2 — Travel Distance, Drive Time & Trip Metrics (`travel.py`, `report.py`)](#2-travel-distance-drive-time--trip-metrics)
3. [Domain 3 — Pool Balance, Seeding & Tiebreakers (`seeding.py`, `validator.py`)](#3-pool-balance-seeding--tiebreakers)
4. [Domain 4 — CP-SAT Schedule Optimizer & Hard Constraints (`scheduler.py`)](#4-cp-sat-schedule-optimizer--hard-constraints)
5. [Domain 5 — Mid-Tournament Storm Re-Solver & Recommendations (`offline.py`, `web/api.py`)](#5-mid-tournament-storm-re-solver--recommendations)
6. [Domain 6 — Umpire Assignment Math (`umpires.py`)](#6-umpire-assignment-math)
7. [Domain 7 — Optimization Architecture: CP-SAT vs. ML / RL / Metaheuristics](#7-optimization-architecture-cp-sat-vs-ml--rl--metaheuristics)

---

## 1. Capacity, Utilization & Storm Delta

Source: [`diamondops/planner.py`](../diamondops/planner.py), [`diamondops/models.py`](../diamondops/models.py)

### Required Games (`total_games`)

```math
\text{Pool Games} = \left\lceil \frac{\text{Teams} \times \text{Guarantee}}{2} \right\rceil
```

- **All-team single-elimination bracket:** $\text{Bracket Games} = \text{Teams} - 1$
- **Top-$N$ single-elimination bracket:** $\text{Bracket Games} = \min(N, \text{Teams}) - 1$
- **First-round byes:** $2^{\lceil \log_2(\text{Teams}) \rceil} - \text{Teams}$ (for power-of-2 bracket sizing)
- **Odd matchup check:** Whenever $(\text{Teams} \times \text{Guarantee}) \bmod 2 = 1$, `suggest_game_duration()` attaches an explicit `odd_pool_matchup_note` (`"1 team plays an extra pool game to balance matchups"`).

### Per-Field Usable Window & Slot Count (`_slots_for_length`)

Every field uses its own effective closing hour instead of one optimistic tournament-wide window:

```math
\text{Effective End}_f = \begin{cases} \min(\text{End Hour},\ \text{Curfew Hour}_f) & \text{if } f \text{ has lights} \\ \min(\text{End Hour},\ \text{Curfew Hour}_f,\ \text{Unlit Curfew}) & \text{if } f \text{ has no lights} \end{cases}
```

Both `start_hour` (e.g., `7.0` or `8.0` for summer mornings) and `unlit_curfew_hour` (default `20.5` = `8:30 PM` summer dusk) are organizer-configurable in `tournament_info.json`.

```math
\text{Slots}_{f,\text{day}} = \left\lfloor \frac{\max\bigl(0,\ (\text{Effective End}_f - \text{Start Hour}) \times 60\bigr)}{\text{Game Length} + \text{Buffer}} \right\rfloor
```

- **Default same-field turnaround `buffer_minutes`:** **`30m`** (covers finishing the last inning on a no-new-inning clock + dugout clear + dragging/chalking the infield).
- **Default team rest `min_rest_minutes`:** **`30m`** (tracked independently).

### Utilization, Risk Tiers & Auto-Shortening

```math
\text{Utilization (\%)} = \frac{\text{Games Required}}{\text{Available Slots}} \times 100
```

| Utilization | Risk Tier | Status |
| :--- | :--- | :--- |
| `< 70%` | `LOW` | `HEALTHY` |
| `70.0% – 84.9%` | `MEDIUM` | `HEALTHY` |
| `85.0% – 94.9%` | `HIGH` | `AT RISK` |
| `≥ 95.0%` | `CRITICAL` | `AT RISK` |

When utilization at `max_game_length` (`105m`) is `≥ 85%`, `suggest_game_duration()` steps game length down in `5m` increments (`105m → 100m → … → 75m`) until utilization drops below `85%`.

### Exact Additive Storm Slot Delta (`compute_storm_capacity_impact`)

At the baseline game length (`before_len`), DiamondOps partitions all pre-storm slots into **disjoint buckets**:

```math
\text{Original Slots} = \text{Elapsed}_{\text{all}} + \text{Delay Lost}_{\text{all}} + \text{Flooded Remaining}_{\text{closed}} + \text{Base Open Remaining}
```

If open-field remaining utilization exceeds `85%`, it steps game length down and records `compression_slots_gained = remaining_slots - base_open_remaining`, guaranteeing the exact identity:

```math
\text{Original} - \text{Flooded} - \text{Elapsed} - \text{Delay Lost} + \text{Compression Gain} = \text{Remaining Slots}
```

### Worked Omaha 15U Example

- **Pre-storm (`best_case`):**
  - `24` teams, `3` pool games, all-team single-elim bracket → `36 + 23 = 59` games (`8` byes).
  - `8:00 AM – 9:00 PM` (`780 min/day`), `105m + 30m = 135m` wave → `floor(780 / 135) = 5` slots/field/day (unlighted Field 6 ends at `8:00 PM` = `720 min` → `floor(720 / 135) = 5` slots/day too).
  - `5 × 6 fields × 3 days = 90` total slots → **`59 / 90 = 65.6%`** (`31` spare slots, **`LOW`** risk).
- **Friday 1:00 PM Storm (`bad_storms` — Fields 4 & 6 flooded, `30m` lightning hold, `12` games completed):**
  - `flooded_field_slots_lost = 25`, `elapsed_slots = 12`, `delay_slots_lost = 1` → `gross_slots_lost = 38`.
  - Baseline open remaining = `90 - 38 = 52` slots (`47 / 52 = 90.4%` util — triggers auto-step to `100m`).
  - Stepping to `100m` recovers **`+8` slots** (`compression_slots_gained = 8`) → **`60` remaining slots**.
  - Check: `90 - 25 - 12 - 1 + 8 = 60` (`47 / 60 = 78.3%`, **`MEDIUM`** risk, `13` spare slots).

---

## 2. Travel Distance, Drive Time & Trip Metrics

Source: [`diamondops/travel.py`](../diamondops/travel.py), [`diamondops/report.py`](../diamondops/report.py)

### Estimated Road Miles & Drive Time

```math
\text{Road Miles} = \text{Haversine Miles} \times \text{Road Circuity} \qquad (\text{default Road Circuity} = 1.25)
```

```math
\text{Drive Minutes} = \text{Urban Overhead} + \left(\frac{\text{Road Miles}}{\text{Avg Road MPH}}\right) \times 60 \qquad (\text{defaults: } 5.0\text{m},\ 45.0\text{ mph})
```

Splitting the difference between city arterials and 55–70 mph highways (`45 mph` average road speed + `5m` parking/stoplight overhead) matches real Omaha metro travel times within ~1–2 minutes:

| Origin → Field | Est. Road Miles | Est. Drive Time |
| :--- | :---: | :---: |
| Hilton Downtown → Championship Complex (Field 1) | `15.58 mi` | **`25.8 min`** |
| Holiday Inn West Omaha → Championship Complex (Field 1) | `3.36 mi` | **`9.5 min`** |
| Hilton Downtown → Riverfront Complex (Field 5) | `0.54 mi` | **`5.7 min`** |
| Local: West Omaha / Elkhorn → Championship Complex (Field 1) | `5.52 mi` | **`12.4 min`** |
| Local: West Omaha / Elkhorn → Riverfront Complex (Field 5) | `18.00 mi` | **`29.0 min`** |

Local teams (`is_local = true`) use negative matrix origin keys `(-team.id, field.id)` so they commute from their home area rather than a fake host hotel.

### Trip-Based `Avg Drive` (No Doubleheader Double-Counting)

`evaluate_schedule_metrics()` computes **actual parent trips** per team per day:
1. **First game of the day:** origin (hotel or local home) → field.
2. **Next game, same complex, gap `≤ 180m`:** **`0` new trip** (families stay on site).
3. **Next game, different complex, gap `≤ 180m`:** complex-to-complex hop (`estimate_complex_drive_minutes`).
4. **Next game, gap `> 180m` (dead gap):** return trip from origin → field.

The legacy `per_game_avg_travel_min` field is also returned for reference, while `overall_avg_travel_min`, `top_seed_avg_travel_min`, and `p90_travel_min` reflect real trips. On `best_case`: **`overall_avg_travel_min = 16.09m`**, **`top_seed_avg_travel_min = 13.23m`**, **`p90_travel_min = 25.8m`**.

> **Design tradeoff:** Inside the CP-SAT solver, travel cost remains **linear per game appearance** (fast to solve, and naturally prefers placing a doubleheader at the team's *closer* complex), while `report.py` reports exact trip-based drive averages.

---

## 3. Pool Balance, Seeding & Tiebreakers

Source: [`diamondops/seeding.py`](../diamondops/seeding.py), [`diamondops/validator.py`](../diamondops/validator.py)

### Snake Draft & Pool Balance Threshold

Teams are sorted by pre-seed and snake-drafted (`A → D`, `D → A`), swapping within the same snake band to eliminate same-organization and same-coach pool collisions. Both `audit_pools()` and `validate_tournament()` flag stacked pools when:

```math
\max(\bar{s}_{\text{pool}}) - \min(\bar{s}_{\text{pool}}) > \max\bigl(2.5,\ 0.12 \times \text{Total Teams}\bigr)
```

For `24` teams, the threshold is **`2.88`** (down from `4.0`). A clean 4-pool snake draft sits at `0.0` spread (`avg seed = 12.5` per pool).

### Default Tiebreaker Cascade (`SeedingPolicy`)

1. **`points_or_win_pct`** — `Win%` (default) or `Points` (`W=2, T=1, L=0`)
2. **`head_to_head`** — Complete round-robin sub-graph only; circular 3-way ties fall through
3. **`runs_allowed_per_inning` (`RA/IP`)** — Falls back to `RA/Game` if any tied team lacks innings
4. **`capped_run_diff`** — Per-game diff capped at `±8`; compares per-game average if games played differ
5. **`runs_scored_per_game` (`RS/G`)**
6. **`pre_seed`** — Final deterministic tiebreaker

- **`revert_to_head_to_head = True`:** When a `3+` way tie partially splits down to a smaller tied subgroup, the engine reverts to head-to-head among the remaining tied teams.
- **`regulation_innings = 7.0` (configurable):** Used for `forfeit_full` (`7-0` over `7.0` IP = `1.00 RA/IP`) and missing-innings fallbacks (set to `6.0` for `8U–12U`).
- **Forfeit policies:** `forfeit_wl_only` *(default)*, `void_withdrawn` (consistently excluded from *both* `compute_standings()` and `seed_bracket()` cross-pool H2H), and `forfeit_full`.
- **Standard bracket pairing:** Recursive power-of-2 fold (`(1, 8), (4, 5), (2, 7), (3, 6)`).

---

## 4. CP-SAT Schedule Optimizer & Hard Constraints

Source: [`diamondops/scheduler.py`](../diamondops/scheduler.py), [`diamondops/validator.py`](../diamondops/validator.py)

### Hard Constraints (Zero Violations Allowed)

- Discretization: `15m` ticks (`96` ticks/day), **`30m` default start stride** (packs `105m + 30m` into `2h 30m` waves inside `< 5s`: `100%` core hours, `4` dead gaps vs. `24` baseline). Passing `start_stride_minutes=15` with a `10s` solve budget hits **`0` dead gaps** in `~8.2s` (while `15m` at `5s` stalls at the warm-start hint).
- Zero overlap on **fields** (`+ buffer_minutes = 30m`), **teams** (`+ 30m` rest), **shared coaches** (`+ 30m` transit), and **umpires**.
- Field curfews honoring `has_lights`, `curfew_hour`, and `config.unlit_curfew_hour` (`20.5` default).
- **Finals protection (`semifinal` / `championship`):** Always full game length, restricted to **lighted fields** when available, and permitted to run late up to each lighted field's `curfew_hour` (`22:00`).
- **Bracket feeder precedence:** Child game cannot start until both feeder games finish + `30m` team rest.
- **Validator turnaround warning:** Consecutive same-day games on the same field with `< buffer_minutes` gap emit a `FIELD_TURNAROUND_BUFFER` **warning** (not a hard error, so emergency `15m` storm compression stays valid).

### Calibrated Objective Weights (`OptimizationWeights`)

Hierarchy: **`Time > Travel > Surface + Stickiness`**

| Weight | Value | Purpose |
| :--- | :---: | :--- |
| `time_prime_penalty` (`10 AM–6 PM`) | `0` | Core hours window (ideal game window) |
| `time_shoulder_penalty` (`9 AM`, `6 PM`) | `300 × w` | Mild off-peak penalty |
| `time_undesirable_penalty` (`8 AM`, `7 PM+`) | `750 × w` | Strong early/late penalty |
| `travel_per_minute` | `8 × w` | Drive-minute cost per team |
| `travel_regret_cap_minutes` | `20.0m` | Fairness cap above closest free field |
| `travel_regret_penalty_per_min` | `20` | Excess drive penalty beyond `20m` |
| `grass_field_penalty` | `80 × w` | Turf preference (min `w=6` for SF/Champ) |
| `complex_switch_penalty` | `1,800` | Same-day complex jump penalty |
| `higher_seed_stickiness_penalty` | `400` | Cross-day complex loyalty for top seeds |
| `higher_seed_same_field_bonus` | `25` | Mild same-field preference |
| `max_daily_games_penalty` | `600` | Penalty per game above `2/day` |
| `dead_gap_penalty` (`> 180m`) | `180` (`×2` top) | Avoids >3h idle waits between games |

**Why `Time` now strictly beats `Travel` (dominance check for a top seed, `w = 4`):**
- Moving from **Core Hours → 8:00 AM** costs `750 × 4 = 3,000`.
- Saving a **20-minute drive** saves only `20 × 8 × 4 = 640` (even saving `25m` with `5m` regret saves `800 + 100 = 900`).
- Moving from **Core Hours → Shoulder (9 AM / 6 PM)** costs `300 × 4 = 1,200`, still strictly larger than a `20m` drive (`640`).
- And avoidable **Travel Regret** warnings in `_collect_soft_warnings()` only fire when a closer compatible field was actually **free** during that wave (eliminating false alarms when a 2-field complex is full).

---

## 5. Mid-Tournament Storm Re-Solver & Recommendations

Source: [`diamondops/offline.py`](../diamondops/offline.py), [`diamondops/web/api.py`](../diamondops/web/api.py)

### Freeze Horizon & Immutability

- Completed, in-progress, past, cancelled, forfeit, and bye games are **immutable**.
- Upcoming games within `freeze_horizon_minutes` (default **`60m`**, configurable) stay locked unless forced off a closed field, past curfew, or by a site-wide delay.
- Saturday pool cutoff: **`14:30`** (`2:30 PM`), feeding Saturday Quarterfinals starting at **`15:00`** (`3:00 PM`).

### Recovery Presets

| Preset | Scope | Same-Field Buffer | Key Tradeoff |
| :--- | :--- | :---: | :--- |
| **`minimal_churn`** (*Ordinary Approach*) | Disrupted games only | `30m` | Zero unaffected moves; full `105m` games |
| **`protect_top_seeds`** (*Weighting Seeding*) | Disrupted + future non-frozen | `30m` | `5×` travel weight & `6×` time-tier weight for top seeds; turf priority |
| **`compress_and_extend`** (*Compress & Extend*) | Disrupted + future non-frozen **pool play** | **`15m`** (emergency) | Auto-steps pool play `90m → 75m → 60m` drop-dead + `+1h` lighted curfew; bracket games stay full length & team rest stays `30m` |

*Why `15m` turnaround under emergency compression:* drop-dead games end on the horn (no finishing inning), letting crews clear dugouts and drag immediately while keeping full `30m` rest between a team's own games.

### "Simpler is Better" Recommendation Ranking

`_build_preset_recommendation()` sorts presets lexicographically by:
1. Feasible status (`OPTIMAL` / `FEASIBLE` first)
2. `0` validator errors
3. Fewest postponed games
4. Uncompressed full lengths preferred over shortened pool games
5. Fewest unaffected games moved
6. Fewest total games moved

---

## 6. Umpire Assignment Math

Source: [`diamondops/umpires.py`](../diamondops/umpires.py)

- **Staffing:** **`2` umpires** required for **every game** (all pool play and bracket games: quarterfinals, semifinals, championship).
- **Hard constraints:** Division certification, no overlap, same-complex turnaround (`buffer_minutes`), and **`30m` cross-complex transit buffer**.
- **Soft penalty hierarchy:**

| Penalty | Weight | Meaning |
| :--- | :---: | :--- |
| Unfilled umpire slot (`shortfall`) | `50,000` | Avoids leaving any game short-handed |
| Daily load `> 4` games | `400` | Protects crews from heat/fatigue |
| Same-day complex switch | `200` | Keeps umpires at one complex per day |
| Non-home complex | `80` | Prefers each umpire's home complex |
| Peak weekend total (`max_total`) | `30` | Balances workload fairly across the crew |

---

## 7. Optimization Architecture: CP-SAT vs. ML / RL / Metaheuristics

> **Decision Recorded (2026-12-28):** See [ADR-001: Optimization Engine Selection](adr/001-optimization-engine.md) for the full decision record (how CP-SAT works, why every alternative was considered, known limitations, and re-evaluation triggers) backed by [docs/MODEL_BENCHMARK.md](MODEL_BENCHMARK.md).

### Why CP-SAT Is the Right Core Scheduler

| Approach | Hard Constraints (Zero Overlaps / Curfews) | Mid-Storm Re-Solve | Optimality Proof | Solve Speed (vs. Hours Manual) | Explainability to Coaches |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **OR-Tools CP-SAT** *(DiamondOps)* | **100% guaranteed** mathematically | Instant — re-solves any closure/delay from scratch | **Yes** (or exact gap bound) | **`0.1–4.5s`** interactive | **High** (explicit rules & weights) |
| **MILP (CBC / HiGHS / Gurobi)** | 100% guaranteed | Good | Yes | Fast for linear models; weaker on `AddNoOverlap` intervals | High |
| **Metaheuristics (GA / Simulated Annealing)** | Soft penalties or custom repair only | Flexible | No | Fast; can stall in local minima | Medium |
| **Pure Supervised ML / LLMs** | **No guarantee** (can hallucinate overlaps/curfews) | Brittle on unseen layouts | No | Fast, but requires repair solver | Low (black box) |
| **Reinforcement Learning (RL)** | Difficult without action masking | Poor generalization to new field counts/storms | No | Slow training per venue | Low |
| **Hybrid: ML Predicts → CP-SAT Optimizes** | **100% guaranteed** | **Best of both worlds** | **Yes** | **`0.1–4.5s`** interactive | **High** |

### Speed vs. Quality Budget (Empirically Validated in Issue #18)

See [docs/MODEL_BENCHMARK.md](MODEL_BENCHMARK.md) for the full 4-pillar empirical benchmark comparing **Greedy**, **Simulated Annealing** (`5s` & `30s`), and **OR-Tools CP-SAT** (`5s`–`120s`) across Omaha 15U, 2 unseen holdout scenarios (`KC 32T`, `Des Moines 24T`), and `24 → 64` team scaling:

- **Storm Recovery (live):** **CP-SAT is non-negotiable** (`bad_storms` `minimal_churn`: global **`OPTIMAL` in `1.073s`, `0` postponed**, vs. Greedy/SA `5s`/SA `30s` all postponing `2` games).
- **Interactive UI default:** `< 5.0s` for instant feedback while exploring.
- **Pre-tournament publish solve (`30–60s`, `15m` stride + fresh `assign_umpires()`):** Strongly recommended before publishing the final weekend schedule — cuts objective `14–67%` over `5s` (`66.8%` on unseen `KC 32T`), closes the `120s` optimality gap to `24.8%` (`0` dead gaps), and scales cleanly to **`64` teams / `16` fields / `103` games** (`100%` core hours, `0` dead gaps, `0` switches in **`29.8s`**).

### Hybrid ML Roadmap (Zero New ML Dependencies Today)

Just like airline, delivery, and pro-sports schedulers, ML delivers the biggest real-world lift **upstream** of CP-SAT by estimating uncertain inputs rather than replacing the constraint solver:

1. **Anti-Sandbagging Team Ratings (Elo / Bradley-Terry):** Estimate true team strength from historical scores to seed pools fairly when coaches misreport division strength.
2. **Game-Duration & Field-Drying Prediction:** Predict actual 15U game lengths (e.g., bracket pitching duels vs. pool run-rules) and grass drying times from rainfall + drainage data before feeding durations/reopen times to CP-SAT.
3. **Time-of-Day Drive Time Prediction:** Replace static road speed with Friday rush-hour vs. Saturday 8:00 AM traffic profiles.
4. **Inverse Optimization for `OptimizationWeights`:** Learn real director/coach preferences (e.g., exact tradeoff between an `8:00 AM` start and a `20m` cross-town drive) from historical manual overrides and post-tournament surveys.

#### Data-Readiness Timeline

Each upstream ML input depends on a different level of historical data or external feed availability:

| Upstream Model | Data Needed | When Available | Cold-Start Fallback |
| :--- | :--- | :--- | :--- |
| **Time-of-Day Drive Time Prediction** | External traffic/routing APIs (Google Routes, Mapbox, or TomTom) | **Day 1** (zero tournament history needed) | Static Haversine × road circuity (`45 mph` + `5m` overhead) |
| **Game-Duration & Field-Drying Prediction** | Complex-level rainfall + drying logs and division game-length logs | **After 2–3 events at the same complex** (works even for brand-new visiting teams) | Configured `105m` game length and director-entered reopen times |
| **Anti-Sandbagging Team Ratings (Elo / Bradley-Terry)** | Current-season external game scores (e.g., GameChanger, USSSA, Perfect Game feeds) **or** multi-year repeat tournament participation | **Once external feeds are integrated or teams return across seasons** | Coach-reported division and pre-seed |
| **Inverse Optimization for `OptimizationWeights`** | Logged director manual schedule overrides + post-tournament director/coach surveys | **Mature multi-tournament history** (several completed weekends) | Calibrated defaults (`Time > Travel > Turf`) |
