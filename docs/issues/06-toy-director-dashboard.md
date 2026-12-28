# Issue 06: Toy Director Dashboard Front End (Interactive Demo UI)

**Status:** Implemented  
**Labels:** `dashboard`, `fastapi`, `showcase`, `ui`

## Summary

Add a single-service **FastAPI + Uvicorn** backend (`diamondops/web/`) serving a sleek, zero-build, 100% offline **Director Command Center** web UI and automatic OpenAPI docs (`/docs`), launched via `python -m diamondops serve`.

## Why

Tournament directors, coaches, and baseball parents shouldn't need a terminal or JSON dumps to understand why DiamondOps matters. A visual, interactive showcase turns the CLI and CP-SAT engines into a 10-second story: catch chaos in raw data, untangle confusing ties live, reward earned seeds with better schedules, and recover from storms side-by-side.

## Architecture

- **`diamondops/web/api.py`** — Pure, socket-free orchestration layer wrapping existing DiamondOps modules with zero duplicated math and strict JSON safety (`allow_nan=False`).
  - Scenario registry: `best_case`, `bad_storms`, `team_dropouts`, `confusing_play`, and read-only `legacy_messy_baseline` (`baseball-tournment-data/baseline`).
  - Functions: `list_scenarios`, `resolve_scenario_path`, `get_overview`, `run_seeding`, `run_optimize`, `run_resolve`.
- **`diamondops/web/server.py`** — FastAPI application (`create_app()`, module-level `app`, `serve_dashboard()`), Pydantic request models, clean `400`/`404` JSON handlers, `StrictJSONResponse`, static mount at `/static`, and `/docs` Swagger UI.
- **`diamondops/web/static/`** — Zero-build vanilla `index.html`, `styles.css`, and `app.js` (no external CDNs or fonts).
- **`diamondops/cli.py`** — Added `serve --host --port --open` subcommand.

## Interactive Features

1. **Hero Guided Story Bar ("Watch It Fix Chaos")**:
   - **Catch Hidden Chaos** (`legacy_messy_baseline` → Overview)
   - **Untangle Confusing Ties** (`confusing_play` → Seeding Lab)
   - **Optimize 15U Schedule** (`best_case` → Optimizer Impact, auto-runs Stage 1 + umpires)
   - **Survive Friday Storm** (`bad_storms` → Re-Solver, auto-runs Compare All 3 Presets)
2. **Overview & Health Tab**: KPI strip, filterable validator alerts with code chips, pool balance bars & collisions, and interactive capacity health + stress test recalculation.
3. **Seeding & Tiebreaker Lab Tab**: Live `SeedingPolicy` toggles (`forfeit_policy`, `ranking_metric`, `revert_to_head_to_head`, `pool_winners_seed_first`, `run_diff_cap`), rank-shift indicators, `tiebreak_notes` pills, and visual elimination bracket tree.
4. **Schedule Optimizer Impact Tab**: Stage 1/2 + umpire triad controls, Before vs. After KPI delta strip, and Complex × Field × Time schedule grid with Before/After toggle, day filters, surface/lights badges, top-seed highlights, and umpire pills.
5. **Storm / Dropout Re-Solver Tab**: Field closure checkboxes, rain-delay slider (`0–180m`), team withdrawal filter/checkboxes, side-by-side 3-preset comparison cards, and filterable game-by-game diff table.

## Verification Commands

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m diamondops benchmark --all
.venv/bin/python -m diamondops serve --host 127.0.0.1 --port 8080 --open
```
