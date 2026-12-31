from __future__ import annotations

import contextlib
import copy
import io
import json
import unittest
from datetime import datetime, timedelta

from diamondops.loader import load_tournament
from diamondops.models import Field, Game, Hotel, SeedingPolicy, Team, TournamentConfig, TournamentData
from diamondops.offline import (
    compare_presets,
    print_preset_comparison,
    resolve_disruption,
    take_field_offline,
)
from diamondops.seeding import compute_standings
from diamondops.validator import validate_tournament


class TestOfflineDisruptionResolver(unittest.TestCase):
    def test_legacy_take_field_offline(self) -> None:
        fields = [
            Field(id=1, name="Championship Complex - Field 1", address=""),
            Field(id=2, name="West Complex - Field 1", address=""),
        ]
        hit = take_field_offline(fields, "Championship Complex - Field 1")
        self.assertIsNotNone(hit)
        self.assertFalse(fields[0].active)
        self.assertFalse(fields[0].is_available)
        self.assertTrue(fields[1].is_available)
        self.assertIsNone(take_field_offline(fields, "Missing Field"))

    def test_unknown_preset_raises(self) -> None:
        data = load_tournament("data/scenarios/bad_storms")
        with self.assertRaises(ValueError):
            resolve_disruption(data, now="2026-07-17T13:00:00", preset="invalid_preset")

    def test_bad_storms_all_presets_valid_and_fast(self) -> None:
        data = load_tournament("data/scenarios/bad_storms")
        immutable = {
            g.id: (g.field_id, g.start_time, g.status)
            for g in data.schedule
            if g.status in ("completed", "in_progress")
        }
        results = compare_presets(data, now="2026-07-17T13:00:00", time_limit_s=5.0)
        self.assertEqual(set(results.keys()), {"minimal_churn", "compress_and_extend", "protect_top_seeds"})

        for preset, res in results.items():
            self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"), f"{preset} failed: {res.status}")
            self.assertLess(res.solve_seconds, 5.0)
            self.assertEqual(res.metrics["validator_error_count"], 0, f"{preset} had validator errors")
            self.assertEqual(
                res.metrics["postponed_count"], 0, f"{preset} unnecessarily postponed games: {res.postponed_games}"
            )
            self.assertTrue(json.dumps(res.metrics, allow_nan=False))
            self.assertTrue(res.plain_english_summary)

            # Completed & in-progress games stay immutable
            for g in res.updated_schedule:
                if g.id in immutable:
                    self.assertEqual((g.field_id, g.start_time, g.status), immutable[g.id])

            # Moved games preserve original_start_time
            orig_by_id = {g.id: g for g in data.schedule}
            for gid in res.moved_games:
                ug = next(g for g in res.updated_schedule if g.id == gid)
                if ug.start_time != orig_by_id[gid].start_time or ug.field_id != orig_by_id[gid].field_id:
                    self.assertIsNotNone(ug.original_start_time)

            # Re-verify directly via validator
            check = copy.deepcopy(data)
            check.schedule = res.updated_schedule
            errors = [i for i in validate_tournament(check) if i.severity == "error"]
            self.assertEqual(errors, [], f"{preset} errors: {errors}")

        self.assertEqual(results["minimal_churn"].metrics["unaffected_moved_count"], 0)
        self.assertGreater(results["compress_and_extend"].metrics["duration_compressed_count"], 0)
        self.assertTrue(
            str(results["compress_and_extend"].metrics.get("compression_tier", "")).startswith("Tier 1"),
            f"Expected Tier 1 for bad_storms, got {results['compress_and_extend'].metrics}",
        )
        self.assertEqual(results["compress_and_extend"].metrics.get("pool_game_length_minutes"), 90)
        # Under compress_and_extend, only pool-play games may compress (>= 60m drop-dead floor);
        # ALL bracket games (QF, SF, Championship) must retain full original length.
        orig_dur_by_id = {g.id: g.duration_minutes for g in data.schedule}
        for g in results["compress_and_extend"].updated_schedule:
            if g.round.strip().lower() != "pool_play":
                self.assertEqual(
                    g.duration_minutes,
                    orig_dur_by_id[g.id],
                    f"Bracket game {g.id} ({g.round}) should stay full length",
                )
            else:
                self.assertGreaterEqual(g.duration_minutes, 60)
        for diff in results["compress_and_extend"].game_diffs:
            if diff.duration_change < 0:
                self.assertEqual(diff.round, "pool_play")
                self.assertEqual(diff.old_duration, orig_dur_by_id[diff.game_id])
                self.assertEqual(diff.new_duration, orig_dur_by_id[diff.game_id] + diff.duration_change)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            print_preset_comparison(results)
        out = buf.getvalue()
        self.assertIn("DIAMONDOPS DISRUPTION MITIGATION PRESETS", out)
        self.assertIn("minimal_churn", out)

    def test_freeze_horizon_locks_open_game_and_flags_closed_override(self) -> None:
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [
            Field(id=1, name="F1", complex="A", address="", lat=41.2045, lng=-96.1568, surface="turf"),
            Field(id=2, name="F2", complex="A", address="", lat=41.2048, lng=-96.1558, surface="grass"),
            Field(id=3, name="F3", complex="A", address="", lat=41.2050, lng=-96.1550, surface="grass"),
        ]
        teams = [Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 5)]
        games = [
            Game(id=1, round="pool_play", field_id=1, start_time="2026-07-17T13:30:00", team1_id=1, team2_id=2),
            Game(id=2, round="pool_play", field_id=2, start_time="2026-07-17T13:30:00", team1_id=3, team2_id=4),
        ]
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], freeze_horizon_minutes=60),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        res = resolve_disruption(data, now="2026-07-17T13:00:00", closed_field_ids=[1], preset="minimal_churn")
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        by_id = {g.id: g for g in res.updated_schedule}
        # Game 2 (open field, inside freeze horizon) stayed locked
        self.assertEqual((by_id[2].field_id, by_id[2].start_time), (2, "2026-07-17T13:30:00"))
        # Game 1 (closed field, inside freeze horizon) forced to move with URGENT warning
        self.assertNotEqual(by_id[1].field_id, 1)
        self.assertTrue(any("URGENT freeze-horizon" in w for w in res.soft_warnings))

    def test_minimal_churn_vs_protect_top_seeds(self) -> None:
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [
            Field(id=1, name="Turf 1", complex="A", address="", lat=41.2045, lng=-96.1568, surface="turf"),
            Field(id=2, name="Turf 2", complex="A", address="", lat=41.2048, lng=-96.1558, surface="turf"),
            Field(id=3, name="Grass 3", complex="A", address="", lat=41.2050, lng=-96.1550, surface="grass"),
        ]
        teams = [
            Team(id=1, name="Seed 1", seed=1, hotel_id=1),
            Team(id=2, name="Seed 2", seed=2, hotel_id=1),
            Team(id=23, name="Seed 23", seed=23, hotel_id=1),
            Team(id=24, name="Seed 24", seed=24, hotel_id=1),
        ]
        games = [
            # Top seed on Turf 1 (about to flood)
            Game(id=1, round="pool_play", field_id=1, start_time="2026-07-17T15:00:00", team1_id=1, team2_id=2),
            # Low seeds sitting on Turf 2 (unaffected)
            Game(id=2, round="pool_play", field_id=2, start_time="2026-07-17T15:00:00", team1_id=23, team2_id=24),
        ]
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], freeze_horizon_minutes=60),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        mc = resolve_disruption(data, now="2026-07-17T12:00:00", closed_field_ids=[1], preset="minimal_churn")
        pt = resolve_disruption(data, now="2026-07-17T12:00:00", closed_field_ids=[1], preset="protect_top_seeds")

        self.assertEqual(mc.metrics["unaffected_moved_count"], 0)
        self.assertGreater(pt.metrics["unaffected_moved_count"], mc.metrics["unaffected_moved_count"])
        pt_g1 = next(g for g in pt.updated_schedule if g.id == 1)
        self.assertEqual(pt_g1.field_id, 2)  # #1 seed gets the remaining prime turf field!

    def test_overflow_postpones_gracefully_and_compress_respects_unlit_curfew(self) -> None:
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [
            Field(
                id=1,
                name="Flooded",
                complex="A",
                address="",
                lat=41.2045,
                lng=-96.1568,
                active=False,
                status="closed - flooding",
            ),
            Field(
                id=2, name="Unlit", complex="A", address="", lat=41.2048, lng=-96.1558, has_lights=False, curfew_hour=20
            ),
        ]
        teams = [Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 9)]
        # 4 games at 14:00 across a flooded field: 105m+15m fits 3 in 14:00..20:00, 75m+15m fits all 4!
        games = [
            Game(
                id=1,
                round="pool_play",
                field_id=1,
                start_time="2026-07-17T14:00:00",
                duration_minutes=105,
                team1_id=1,
                team2_id=2,
            ),
            Game(
                id=2,
                round="pool_play",
                field_id=1,
                start_time="2026-07-17T14:00:00",
                duration_minutes=105,
                team1_id=3,
                team2_id=4,
            ),
            Game(
                id=3,
                round="pool_play",
                field_id=1,
                start_time="2026-07-17T14:00:00",
                duration_minutes=105,
                team1_id=5,
                team2_id=6,
            ),
            Game(
                id=4,
                round="pool_play",
                field_id=1,
                start_time="2026-07-17T14:00:00",
                duration_minutes=105,
                team1_id=7,
                team2_id=8,
            ),
        ]
        data = TournamentData(
            config=TournamentConfig(
                dates=["2026-07-17"],
                start_hour=14,
                end_hour=20,
                min_game_length=75,
                max_game_length=105,
                buffer_minutes=15,
            ),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        mc = resolve_disruption(data, now="2026-07-17T13:00:00", preset="minimal_churn")
        ce = resolve_disruption(data, now="2026-07-17T13:00:00", preset="compress_and_extend")

        self.assertIn(mc.status, ("OPTIMAL", "FEASIBLE"))
        self.assertGreater(len(mc.postponed_games), 0)
        for gid in mc.postponed_games:
            pg = next(g for g in mc.updated_schedule if g.id == gid)
            self.assertEqual(pg.status, "postponed - TBD")

        self.assertLess(len(ce.postponed_games), len(mc.postponed_games))
        for g in ce.updated_schedule:
            if g.status == "scheduled" and g.field_id == 2 and g.start_time:
                end_dt = datetime.fromisoformat(g.start_time) + timedelta(minutes=g.duration_minutes)
                self.assertLessEqual(end_dt.hour * 60 + end_dt.minute, 20 * 60)

    def test_team_dropouts_forfeits_and_seeding_compatibility(self) -> None:
        data = load_tournament("data/scenarios/team_dropouts")
        active_team_ids = sorted(t.id for t in data.teams if t.is_active)
        extra_out = active_team_ids[-1]
        res = resolve_disruption(
            data,
            now="2026-07-17T19:00:00",
            withdrawn_team_ids=[extra_out],
            preset="minimal_churn",
        )
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(res.metrics["validator_error_count"], 0)
        self.assertGreater(len(res.forfeited_games), 0)

        teams_copy = copy.deepcopy(data.teams)
        for t in teams_copy:
            if t.id == extra_out:
                t.status = "withdrawn"
        for fpolicy in ("forfeit_wl_only", "void_withdrawn"):
            rep = compute_standings(teams_copy, res.updated_schedule, policy=SeedingPolicy(forfeit_policy=fpolicy))
            self.assertIn("B", rep.pool_standings)

    def test_weather_delay_minutes_shifts_games_and_keeps_original_time(self) -> None:
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [Field(id=1, name="F1", complex="A", address="", lat=41.2045, lng=-96.1568)]
        teams = [Team(id=1, name="T1", seed=1, hotel_id=1), Team(id=2, name="T2", seed=2, hotel_id=1)]
        games = [Game(id=1, round="pool_play", field_id=1, start_time="2026-07-17T10:00:00", team1_id=1, team2_id=2)]
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"]),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        res = resolve_disruption(data, now="2026-07-17T08:00:00", delay_minutes=90, preset="minimal_churn")
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        g1 = res.updated_schedule[0]
        self.assertEqual(g1.original_start_time, "2026-07-17T10:00:00")
        self.assertGreaterEqual(datetime.fromisoformat(g1.start_time), datetime.fromisoformat("2026-07-17T11:30:00"))

    def test_compress_steps_down_to_tier3_drop_dead_pool_only(self) -> None:
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [
            Field(
                id=1,
                name="Flooded",
                complex="A",
                address="",
                lat=41.2045,
                lng=-96.1568,
                active=False,
                status="closed - flooding",
            ),
            Field(
                id=2,
                name="Turf",
                complex="A",
                address="",
                lat=41.2048,
                lng=-96.1558,
                surface="turf",
                has_lights=True,
                curfew_hour=21,
            ),
        ]
        teams = [Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 13)]
        # 5 pool games in Fri 14:00..20:00 (360m window, 10m buffer, unlit curfew=20):
        # 90+10=100 fits 3, 75+10=85 fits 4, 60+10=70 fits all 5 (Tier 3 ONLY!).
        # With 3 dates and start_hour=14, Sat pool play (<=14:00) and Sun pool play have 0 slots.
        fields[1].has_lights = False
        fields[1].curfew_hour = 20
        games = [
            Game(
                id=i,
                round="pool_play",
                field_id=1,
                start_time="2026-07-17T14:00:00",
                duration_minutes=105,
                team1_id=2 * i - 1,
                team2_id=2 * i,
            )
            for i in range(1, 6)
        ]
        games.append(
            Game(
                id=6,
                round="championship",
                field_id=2,
                start_time="2026-07-19T14:00:00",
                duration_minutes=105,
                team1_id=1,
                team2_id=2,
            )
        )
        data = TournamentData(
            config=TournamentConfig(
                dates=["2026-07-17", "2026-07-18", "2026-07-19"],
                start_hour=14,
                end_hour=20,
                min_game_length=60,
                max_game_length=105,
                buffer_minutes=10,
            ),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        res = resolve_disruption(data, now="2026-07-17T13:00:00", preset="compress_and_extend", time_limit_s=5.0)
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(res.metrics["postponed_count"], 0)
        self.assertEqual(res.metrics["compression_tier"], "Tier 3 — Severe (1h drop-dead pool)")
        self.assertEqual(res.metrics["pool_game_length_minutes"], 60)
        by_id = {g.id: g for g in res.updated_schedule}
        for i in range(1, 6):
            self.assertEqual(by_id[i].duration_minutes, 60)
        self.assertEqual(by_id[6].duration_minutes, 105)

    def test_no_movable_games_returns_optimal_no_op(self) -> None:
        data = load_tournament("data/scenarios/best_case")
        res = resolve_disruption(data, now="2026-07-20T00:00:00", preset="minimal_churn")
        self.assertEqual(res.status, "OPTIMAL")
        self.assertEqual(res.moved_games, [])
        self.assertEqual(res.postponed_games, [])
        self.assertTrue(any("No schedule changes" in s for s in res.plain_english_summary))

    def test_auto_finalize_past_games_default_and_opt_out(self) -> None:
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [
            Field(id=1, name="F1", complex="A", address="", lat=41.2045, lng=-96.1568, surface="turf"),
            Field(id=2, name="F2", complex="A", address="", lat=41.2048, lng=-96.1558, surface="grass"),
        ]
        teams = [Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 5)]
        games = [
            Game(
                id=1,
                round="pool_play",
                field_id=1,
                start_time="2026-07-17T08:00:00",
                duration_minutes=105,
                team1_id=1,
                team2_id=2,
            ),
            Game(
                id=2,
                round="pool_play",
                field_id=1,
                start_time="2026-07-17T14:00:00",
                duration_minutes=105,
                team1_id=3,
                team2_id=4,
            ),
        ]
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], freeze_horizon_minutes=60),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )

        res = resolve_disruption(
            data,
            now="2026-07-17T12:00:00",
            closed_field_ids=[1],
            preset="minimal_churn",
        )
        by_id = {g.id: g for g in res.updated_schedule}
        self.assertEqual(by_id[1].status, "completed")
        self.assertEqual(res.metrics["auto_finalized_count"], 1)
        self.assertEqual(res.metrics["validator_error_count"], 0)
        self.assertTrue(any("Auto-finalized" in w for w in res.soft_warnings))
        self.assertNotIn(1, res.moved_games)
        self.assertTrue(all(d.game_id != 1 for d in res.game_diffs))

        # Withdrawing a team must NOT retroactively turn an already-completed past game into a forfeit
        res_wd = resolve_disruption(
            data,
            now="2026-07-17T12:00:00",
            withdrawn_team_ids=[1],
            preset="minimal_churn",
        )
        by_id_wd = {g.id: g for g in res_wd.updated_schedule}
        self.assertEqual(by_id_wd[1].status, "completed")
        self.assertNotIn(1, res_wd.forfeited_games)

        # Opt-out preserves stale "scheduled" status
        res_off = resolve_disruption(
            data,
            now="2026-07-17T12:00:00",
            closed_field_ids=[1],
            preset="minimal_churn",
            auto_finalize_past_games=False,
        )
        by_id_off = {g.id: g for g in res_off.updated_schedule}
        self.assertEqual(by_id_off[1].status, "scheduled")
        self.assertEqual(res_off.metrics["auto_finalized_count"], 0)


if __name__ == "__main__":
    unittest.main()
