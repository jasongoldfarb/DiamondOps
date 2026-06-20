# Midwest Summer Classic (Legacy Fixture) — Test Dataset

Synthetic but internally-consistent tournament data for stress-testing
scheduling/ops software. 84 teams, 14 pools, 10 fields across 2 complexes,
6 hotels, 157 games (126 pool play + 31-game single-elim bracket).

## Folders

### `baseline/`
The "everything goes right" version of the tournament.
- `fields.json` — 10 fields, 2 complexes (Championship Complex, West Complex)
- `hotels.json` — 6 host hotels with room blocks
- `teams.json` — 84 teams, seeded 1-84, grouped into pools A-N, assigned to hotels
- `schedule.json` — full schedule: pool play (Fri 7/17 - Sat 7/18 AM) then a
  32-slot single-elim bracket (Sat PM - Sun) seeded by pool finish placeholders
  (e.g. `"Pool A - 1st Place"`) since pool results aren't known in advance
- `tournament_info.json` — summary metadata

### `scenario_1_bad_weather_morning/`
A storm cell rolls through Friday morning (6:00-10:30am).
- Every Day-1 game originally before 11:00am is delayed **+2h30m**
- Every later Day-1 game is nudged **+30m** to absorb the cascade
- `weather_advisory.json` documents the decision and the lightning-hold policy
- Each affected game keeps `original_start_time` so you can diff against baseline
- 110 of 157 games touched

### `scenario_2_field_flooding/`
3 grass-infield fields (low-lying / near drainage) flood and close at 1:00pm Friday.
- `fields.json` — fields 4, 6, 9 marked `"status": "closed - flooding"`
- The scheduler tries to slide affected games onto an open field at the same
  time, then the same field-family 90 minutes later, then gives up and marks
  the game `"postponed - TBD"` if nothing fits
- `flooding_report.json` — incident report with reassigned/postponed game IDs
- Result: 5 reassigned, 29 postponed — a deliberately tight squeeze (7 of 10
  fields open, late in a packed schedule) to stress-test overflow handling

### `scenario_3_team_dropouts/`
10 teams withdraw Friday evening for a mix of real-world reasons (travel,
injury, illness, eligibility, etc).
- `teams.json` — withdrawn teams flagged `"status": "withdrawn"` with reason/timestamp
- `schedule.json` — any remaining game involving a withdrawn team becomes a
  `"forfeit"` (with `result.winner_id`/`loser_id`) or `"cancelled - both teams
  withdrawn"` if both sides dropped
- `hotels.json` — room blocks adjusted down for released rooms
- `dropout_report.json` — full incident log, including which pools (8 of 14)
  now need director review for skewed standings/tiebreakers

## Suggested stress tests
- Re-render the public schedule grid against each scenario and confirm no
  field/time double-bookings appear (scenario 2 is the hard case)
- Confirm bracket placeholders still resolve sensibly when some pools have
  withdrawals (scenario 3)
- Confirm parent-facing "your team's next game" views correctly reflect
  delayed times (scenario 1) without silently dropping the original time
- Combine scenarios (e.g. flooding + dropouts) for a worst-case run
