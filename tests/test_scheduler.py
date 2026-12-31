from __future__ import annotations

import copy
import json
import unittest
from datetime import datetime, timedelta

from diamondops.loader import load_tournament
from diamondops.models import Field, Game, Hotel, SeedingPolicy, Team, TournamentConfig, TournamentData
from diamondops.report import build_impact_report
from diamondops.scheduler import (
    OptimizationWeights,
    _candidate_starts_for_game,
    _resolve_dates,
    assign_fields,
    optimize_stage1,
    optimize_stage2_bracket,
)
from diamondops.seeding import BracketMatchup, BracketSeedingResult, compute_standings, seed_bracket
from diamondops.validator import validate_tournament


class TestScheduler(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.baseline = load_tournament("data/scenarios/best_case")
        cls.stage1_result = optimize_stage1(cls.baseline, time_limit_s=5.0)
        cls.stage1_optimized = copy.deepcopy(cls.baseline)
        cls.stage1_optimized.schedule = cls.stage1_result.schedule
        cls.stage1_report = build_impact_report(
            cls.baseline,
            cls.stage1_optimized,
            solve_seconds=cls.stage1_result.solve_seconds,
        )

    def test_stage1_best_case_valid_fast_and_improves_logistics(self) -> None:
        result = self.stage1_result
        self.assertIn(
            result.status, ("OPTIMAL", "FEASIBLE"), f"Unexpected status: {result.status} ({result.diagnostics})"
        )
        self.assertLess(result.solve_seconds, 5.0)

        issues = validate_tournament(self.stage1_optimized)
        errors = [i for i in issues if i.severity == "error"]
        self.assertEqual(errors, [], f"Expected 0 errors from Stage 1 schedule, got: {errors}")

        # Must be strictly JSON-serializable without NaN/Infinity
        self.assertTrue(json.dumps(self.stage1_report, allow_nan=False))

        base_m = self.stage1_report["baseline"]
        opt_m = self.stage1_report["optimized"]
        self.assertGreaterEqual(opt_m["top_seed_prime_time_pct"], base_m["top_seed_prime_time_pct"])
        self.assertLessEqual(opt_m["top_seed_early_or_late_games"], base_m["top_seed_early_or_late_games"])
        # Under Time > Travel weights, top seeds may trade < 1m drive to jump to 100% prime time & slash dead gaps
        self.assertLessEqual(opt_m["top_seed_avg_travel_min"], base_m["top_seed_avg_travel_min"] + 1.0)
        self.assertGreaterEqual(opt_m["top_seed_turf_pct"], base_m["top_seed_turf_pct"])
        self.assertLessEqual(opt_m["top_seed_complex_switches"], base_m["top_seed_complex_switches"])
        self.assertGreaterEqual(opt_m["same_complex_doubleheader_rate"], base_m["same_complex_doubleheader_rate"])
        self.assertLess(opt_m["dead_gap_count"], base_m["dead_gap_count"])

    def test_unlit_field_curfew_and_coach_no_overlap(self) -> None:
        result = self.stage1_result
        self.assertIn(result.status, ("OPTIMAL", "FEASIBLE"))

        field_by_id = {f.id: f for f in self.baseline.fields}
        for g in result.schedule:
            if g.field_id == 6 and g.start_time:
                f6 = field_by_id[6]
                self.assertFalse(f6.has_lights)
                end_dt = datetime.fromisoformat(g.start_time) + timedelta(minutes=g.duration_minutes)
                self.assertLessEqual(end_dt.hour * 60 + end_dt.minute, f6.curfew_hour * 60)

        team_by_id = {t.id: t for t in self.baseline.teams}
        coach_windows = []
        for g in result.schedule:
            if not g.start_time:
                continue
            st = datetime.fromisoformat(g.start_time)
            en = st + timedelta(minutes=g.duration_minutes)
            for tid in (g.team1_id, g.team2_id):
                if tid in team_by_id and team_by_id[tid].head_coach == "Coach Miller":
                    coach_windows.append((g.id, tid, st, en))
        coach_windows.sort(key=lambda x: x[2])
        for i in range(len(coach_windows) - 1):
            _, _, _, end1 = coach_windows[i]
            _, _, start2, _ = coach_windows[i + 1]
            self.assertLessEqual(end1, start2, f"Coach Miller overlap: {coach_windows[i]} vs {coach_windows[i + 1]}")

    def test_stage2_bracket_on_confusing_play_and_determinism(self) -> None:
        data = load_tournament("data/scenarios/confusing_play")
        orig_pool = {g.id: (g.field_id, g.start_time) for g in data.schedule if g.round == "pool_play"}

        standings = compute_standings(data.teams, data.schedule, policy=SeedingPolicy())
        bracket = seed_bracket(standings, data.schedule, bracket_size=8)

        result = optimize_stage2_bracket(data, bracket, time_limit_s=5.0)
        result_repeat = optimize_stage2_bracket(data, bracket, time_limit_s=5.0)
        self.assertIn(
            result.status, ("OPTIMAL", "FEASIBLE"), f"Unexpected status: {result.status} ({result.diagnostics})"
        )
        self.assertLess(result.solve_seconds, 2.0)

        # Determinism check
        sig1 = [(g.id, g.field_id, g.start_time) for g in result.schedule]
        sig2 = [(g.id, g.field_id, g.start_time) for g in result_repeat.schedule]
        self.assertEqual(sig1, sig2)

        # Pool play untouched
        for g in result.schedule:
            if g.round == "pool_play":
                self.assertEqual((g.field_id, g.start_time), orig_pool[g.id])

        by_id = {g.id: g for g in result.schedule}
        qfs = [g for g in result.schedule if g.round == "quarterfinal"]
        self.assertEqual(len(qfs), 4)
        for qf in qfs:
            self.assertIsNotNone(qf.team1_id)
            self.assertIsNotNone(qf.team2_id)

        # Bracket feeder precedence
        for g in result.schedule:
            if g.round in ("semifinal", "championship"):
                g_start = datetime.fromisoformat(g.start_time)
                for fid in (g.feeder_game1_id, g.feeder_game2_id):
                    if fid is not None:
                        fg = by_id[fid]
                        fg_end = datetime.fromisoformat(fg.start_time) + timedelta(minutes=fg.duration_minutes)
                        self.assertGreaterEqual((g_start - fg_end).total_seconds() / 60.0, 30.0)

        # Top seed (#1) QF should be in prime time on a turf field
        seed1_id = bracket.seeded_teams[0].team_id
        seed1_qf = next(g for g in qfs if seed1_id in (g.team1_id, g.team2_id))
        seed1_start = datetime.fromisoformat(seed1_qf.start_time)
        self.assertGreaterEqual(seed1_start.hour, data.config.prime_start_hour)
        self.assertLess(seed1_start.hour, data.config.prime_end_hour)
        field_by_id = {f.id: f for f in data.fields}
        self.assertEqual(field_by_id[seed1_qf.field_id].surface, "turf")

        opt_data = copy.deepcopy(data)
        opt_data.schedule = result.schedule
        bracket_errors = [i for i in validate_tournament(opt_data) if i.severity == "error"]
        self.assertEqual(bracket_errors, [], f"Expected 0 bracket errors, got: {bracket_errors}")

    def test_stage2_bracket_with_byes(self) -> None:
        data = load_tournament("data/scenarios/confusing_play")
        standings = compute_standings(data.teams, data.schedule, policy=SeedingPolicy())
        full_bracket = seed_bracket(standings, data.schedule, bracket_size=8)
        top6 = full_bracket.seeded_teams[:6]
        bye_matchups = [
            BracketMatchup(1, "quarterfinal", 1, None, top6[0].team_id, top6[0].team_name, None, None, is_bye=True),
            BracketMatchup(
                2,
                "quarterfinal",
                4,
                5,
                top6[3].team_id,
                top6[3].team_name,
                top6[4].team_id,
                top6[4].team_name,
                is_bye=False,
            ),
            BracketMatchup(3, "quarterfinal", 2, None, top6[1].team_id, top6[1].team_name, None, None, is_bye=True),
            BracketMatchup(
                4,
                "quarterfinal",
                3,
                6,
                top6[2].team_id,
                top6[2].team_name,
                top6[5].team_id,
                top6[5].team_name,
                is_bye=False,
            ),
        ]
        bye_bracket = BracketSeedingResult(
            bracket_size=8,
            byes=2,
            seeded_teams=top6,
            round_one_matchups=bye_matchups,
        )
        result = optimize_stage2_bracket(data, bye_bracket, time_limit_s=5.0)
        self.assertIn(result.status, ("OPTIMAL", "FEASIBLE"))
        bye_games = [g for g in result.schedule if g.status == "bye"]
        self.assertEqual(len(bye_games), 2)
        for bg in bye_games:
            self.assertEqual(bg.team2_placeholder, "BYE")
            self.assertIsNone(bg.team2_id)

    def test_division_field_compatibility_enforced(self) -> None:
        hotels = [
            Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568),
            Hotel(id=2, name="H2", address="", lat=41.2682, lng=-95.9245),
        ]
        fields = [
            Field(
                id=1,
                name="12U Turf",
                complex="A",
                address="",
                lat=41.2045,
                lng=-96.1568,
                surface="turf",
                allowed_divisions=["12U"],
            ),
            Field(
                id=2,
                name="15U Grass",
                complex="B",
                address="",
                lat=41.2682,
                lng=-95.9245,
                surface="grass",
                allowed_divisions=["15U"],
            ),
        ]
        teams = [
            Team(id=1, name="T1", seed=1, hotel_id=1, division="15U"),
            Team(id=2, name="T2", seed=2, hotel_id=1, division="15U"),
        ]
        games = [Game(id=1, round="pool_play", division="15U", team1_id=1, team2_id=2, duration_minutes=90)]
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"]),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        result = optimize_stage1(data, time_limit_s=3.0)
        self.assertIn(result.status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(result.schedule[0].field_id, 2)

    def test_respect_assigned_umpires_prevents_overlap(self) -> None:
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [
            Field(id=1, name="F1", complex="A", address="", lat=41.2045, lng=-96.1568),
            Field(id=2, name="F2", complex="A", address="", lat=41.2048, lng=-96.1558),
        ]
        teams = [Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 5)]
        games = [
            Game(id=1, round="pool_play", team1_id=1, team2_id=2, umpire_ids=[99], duration_minutes=90),
            Game(id=2, round="pool_play", team1_id=3, team2_id=4, umpire_ids=[99], duration_minutes=90),
            Game(
                id=3,
                round="pool_play",
                team1_id=1,
                team2_id=3,
                umpire_ids=[100],
                duration_minutes=90,
                status="completed",
                start_time="2026-07-17T08:00:00",
                field_id=1,
            ),
            Game(id=4, round="pool_play", team1_id=2, team2_id=4, umpire_ids=[100], duration_minutes=90),
        ]
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], buffer_minutes=15),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        result = optimize_stage1(data, time_limit_s=3.0, respect_assigned_umpires=True)
        self.assertIn(result.status, ("OPTIMAL", "FEASIBLE"))

        by_id = {g.id: g for g in result.schedule}
        for u1, u2 in ((1, 2), (3, 4)):
            s1 = datetime.fromisoformat(by_id[u1].start_time)
            e1 = s1 + timedelta(minutes=by_id[u1].duration_minutes)
            s2 = datetime.fromisoformat(by_id[u2].start_time)
            e2 = s2 + timedelta(minutes=by_id[u2].duration_minutes)
            self.assertTrue(e1 <= s2 or e2 <= s1, f"Umpire overlap between games {u1} and {u2}")

    def test_soft_warnings_emitted_under_tight_regret_cap(self) -> None:
        hotels = [
            Hotel(id=1, name="West", address="", lat=41.2045, lng=-96.1568),
            Hotel(id=2, name="East", address="", lat=41.2682, lng=-95.9245),
        ]
        fields = [
            Field(id=1, name="West F1", complex="West", address="", lat=41.2045, lng=-96.1568),
            Field(id=2, name="East F2", complex="East", address="", lat=41.2682, lng=-95.9245),
        ]
        teams = [
            Team(id=1, name="West Team", seed=1, hotel_id=1),
            Team(id=2, name="East Team", seed=2, hotel_id=2),
            Team(id=3, name="West Team B", seed=3, hotel_id=1),
        ]
        games = [
            Game(id=1, round="pool_play", team1_id=1, team2_id=2, duration_minutes=90),
            Game(id=2, round="pool_play", team1_id=1, team2_id=3, duration_minutes=90),
            Game(id=3, round="pool_play", team1_id=2, team2_id=3, duration_minutes=90),
        ]
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], start_hour=8, end_hour=21),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        result = optimize_stage1(
            data,
            weights=OptimizationWeights(travel_regret_cap_minutes=0.5),
            time_limit_s=3.0,
        )
        self.assertIn(result.status, ("OPTIMAL", "FEASIBLE"))
        self.assertTrue(
            any("Travel regret" in w for w in result.soft_warnings), f"Got warnings: {result.soft_warnings}"
        )

    def test_short_tournament_windows_and_legacy_assign(self) -> None:
        hotels = [Hotel(id=1, name="H", address="")]
        fields = [Field(id=1, name="F1", address=""), Field(id=2, name="F2", address="")]
        teams = [Team(id=1, name="A", seed=1, hotel_id=1), Team(id=2, name="B", seed=2, hotel_id=1)]
        self.assertEqual(len(assign_fields(teams, fields)), 2)

        g_pool = Game(id=1, round="pool_play", duration_minutes=90, start_time="2026-07-17T08:00:00")
        g_other = Game(id=2, round="consolation", duration_minutes=90)
        data_2d = TournamentData(
            config=TournamentConfig(dates=[]),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=[g_pool, g_other],
        )
        self.assertEqual(_resolve_dates(data_2d), ["2026-07-17"])
        w = OptimizationWeights()
        self.assertTrue(_candidate_starts_for_game(g_pool, ["2026-07-17"], data_2d, w, "stage1"))
        self.assertTrue(_candidate_starts_for_game(g_pool, ["2026-07-17", "2026-07-18"], data_2d, w, "stage1"))
        self.assertTrue(
            _candidate_starts_for_game(g_other, ["2026-07-17", "2026-07-18", "2026-07-19"], data_2d, w, "stage1")
        )

        data_no_dates = TournamentData(
            config=TournamentConfig(dates=[]),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=[],
        )
        self.assertEqual(len(_resolve_dates(data_no_dates)), 3)

    def test_infeasible_returns_diagnostics_gracefully(self) -> None:
        data = load_tournament("data/scenarios/best_case")
        for f in data.fields:
            f.active = False
            f.status = "closed - maintenance"

        result = optimize_stage1(data, time_limit_s=2.0)
        self.assertEqual(result.status, "INFEASIBLE")
        self.assertTrue(result.diagnostics.get("reason"))

    def test_finals_restricted_to_lighted_fields_and_late_curfew(self) -> None:
        field_by_id = {f.id: f for f in self.baseline.fields}
        for g in self.stage1_result.schedule:
            if g.round in ("semifinal", "championship") and g.field_id is not None:
                self.assertTrue(field_by_id[g.field_id].has_lights)

        champ = next(g for g in self.baseline.schedule if g.round == "championship")
        cands = _candidate_starts_for_game(
            champ, _resolve_dates(self.baseline), self.baseline, OptimizationWeights(), "stage1"
        )
        # Lighted turf fields allow curfew 22:00 -> 2h championship can start at 20:00 (tick 80 on day 2)
        self.assertTrue(any((t % 96) >= 76 for t in cands))

    def test_coach_overload_precheck_fails_fast_with_reason(self) -> None:
        from diamondops.cpsat_stress import build_multidivision_44

        md_bad = build_multidivision_44(overload_coach=True)
        res = optimize_stage1(md_bad, time_limit_s=5.0)
        self.assertEqual(res.status, "INFEASIBLE")
        self.assertLess(res.solve_seconds, 0.5)
        reason = res.diagnostics.get("reason", "")
        self.assertIn("Coach MegaOrg", reason)
        self.assertIn("wave", reason)

        # Synthetic non-pool single-day overall coach overload covers the all-games check branch
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [
            Field(
                id=1, name="F1", complex="A", address="", lat=41.2045, lng=-96.1568, has_lights=False, curfew_hour=12
            ),
            Field(
                id=2, name="F2", complex="A", address="", lat=41.2048, lng=-96.1558, has_lights=False, curfew_hour=12
            ),
            Field(
                id=3, name="F3", complex="A", address="", lat=41.2050, lng=-96.1550, has_lights=False, curfew_hour=12
            ),
        ]
        teams = [Team(id=i, name=f"T{i}", seed=i, hotel_id=1, head_coach="Overloaded") for i in range(1, 7)]
        games = [
            Game(id=1, round="consolation", team1_id=1, team2_id=2, duration_minutes=105),
            Game(id=2, round="consolation", team1_id=3, team2_id=4, duration_minutes=105),
            Game(id=3, round="consolation", team1_id=5, team2_id=6, duration_minutes=105),
        ]
        small = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], start_hour=8, end_hour=12, unlit_curfew_hour=12.0),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        res_all = optimize_stage1(small, time_limit_s=3.0)
        self.assertEqual(res_all.status, "INFEASIBLE")
        self.assertLess(res_all.solve_seconds, 0.5)
        self.assertIn("Overloaded", res_all.diagnostics.get("reason", ""))
        self.assertIn("wave", res_all.diagnostics.get("reason", ""))

    def test_stage1_and_stage2_clear_stale_umpire_ids_unless_respected(self) -> None:
        hotels = [Hotel(id=1, name="H1", address="", lat=41.2045, lng=-96.1568)]
        fields = [
            Field(id=1, name="F1", complex="A", address="", lat=41.2045, lng=-96.1568, surface="turf"),
            Field(id=2, name="F2", complex="A", address="", lat=41.2048, lng=-96.1558, surface="grass"),
        ]
        teams = [Team(id=i, name=f"T{i}", seed=i, hotel_id=1) for i in range(1, 5)]
        games = [
            Game(id=1, round="pool_play", team1_id=1, team2_id=2, umpire_ids=[99], duration_minutes=90),
            Game(id=2, round="pool_play", team1_id=3, team2_id=4, umpire_ids=[99], duration_minutes=90),
        ]
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], buffer_minutes=15),
            hotels=hotels,
            fields=fields,
            teams=teams,
            schedule=games,
        )
        res1 = optimize_stage1(data, time_limit_s=3.0, respect_assigned_umpires=False, assign_umpire_triads=False)
        self.assertIn(res1.status, ("OPTIMAL", "FEASIBLE"))
        self.assertTrue(all(g.umpire_ids == [] for g in res1.schedule))
        chk = copy.deepcopy(data)
        chk.schedule = res1.schedule
        self.assertEqual([i for i in validate_tournament(chk) if i.severity == "error"], [])

        # Stage 2 clears stale umpire_ids on movable bracket games while keeping pool_play intact
        cp = load_tournament("data/scenarios/confusing_play")
        for g in cp.schedule:
            g.umpire_ids = [77]
        standings = compute_standings(cp.teams, cp.schedule, policy=SeedingPolicy())
        bracket = seed_bracket(standings, cp.schedule, bracket_size=8)
        res2 = optimize_stage2_bracket(
            cp, bracket, time_limit_s=5.0, respect_assigned_umpires=False, assign_umpire_triads=False
        )
        self.assertIn(res2.status, ("OPTIMAL", "FEASIBLE"))
        for g in res2.schedule:
            if g.round == "pool_play":
                self.assertEqual(g.umpire_ids, [77])
            elif g.status in ("scheduled", "delayed"):
                self.assertEqual(g.umpire_ids, [])


if __name__ == "__main__":
    unittest.main()
