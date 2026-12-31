from __future__ import annotations

import unittest

from diamondops.loader import load_tournament
from diamondops.models import SeedingPolicy
from diamondops.seeding import audit_pools, compute_standings, generate_snake_pools, seed_bracket


class TestSeeding(unittest.TestCase):
    def test_snake_pools_balanced_and_collision_free(self) -> None:
        data = load_tournament("data/scenarios/best_case")
        pools, warnings = generate_snake_pools(data.teams, num_pools=4, policy=SeedingPolicy())
        self.assertEqual(warnings, [])
        self.assertEqual({k: len(v) for k, v in pools.items()}, {"A": 6, "B": 6, "C": 6, "D": 6})
        for p, members in pools.items():
            for t in members:
                t.pool = p
        audit = audit_pools(data.teams)
        self.assertTrue(audit.is_balanced)
        self.assertEqual(audit.org_collisions, {})
        self.assertEqual(audit.coach_collisions, {})

    def test_audit_pools_flags_legacy_stacked_pools(self) -> None:
        data = load_tournament("baseball-tournment-data/baseline")
        audit = audit_pools(data.teams)
        self.assertFalse(audit.is_balanced)
        self.assertGreater(audit.seed_spread, 50.0)

    def test_confusing_play_pool_a_circle_and_h2h_revert_toggle(self) -> None:
        data = load_tournament("data/scenarios/confusing_play")
        notes = data.extra_reports["scenario_notes"]["pool_a"]
        expected_winner = notes["expected_winner_ra_ip"]
        expected_2nd_revert = notes["expected_second_with_revert"]
        expected_2nd_no_revert = notes["expected_second_without_revert"]

        report_revert = compute_standings(
            data.teams,
            data.schedule,
            policy=SeedingPolicy(revert_to_head_to_head=True),
        )
        pool_a_rev = report_revert.pool_standings["A"]
        self.assertEqual(pool_a_rev[0].team_id, expected_winner)
        self.assertEqual(pool_a_rev[1].team_id, expected_2nd_revert)
        self.assertEqual(pool_a_rev[2].team_id, expected_2nd_no_revert)
        self.assertTrue(any("circular" in n.lower() for n in pool_a_rev[0].tiebreak_notes))
        self.assertTrue(any("reverted" in n.lower() for n in pool_a_rev[1].tiebreak_notes))

        report_no_revert = compute_standings(
            data.teams,
            data.schedule,
            policy=SeedingPolicy(revert_to_head_to_head=False),
        )
        pool_a_no_rev = report_no_revert.pool_standings["A"]
        self.assertEqual(pool_a_no_rev[0].team_id, expected_winner)
        self.assertEqual(pool_a_no_rev[1].team_id, expected_2nd_no_revert)
        self.assertEqual(pool_a_no_rev[2].team_id, expected_2nd_revert)

    def test_confusing_play_pool_b_forfeit_policy_fork(self) -> None:
        data = load_tournament("data/scenarios/confusing_play")
        notes = data.extra_reports["scenario_notes"]["pool_b"]
        forfeit_team = notes["forfeit_contender_id"]
        full_team = notes["full_games_contender_id"]

        wl_only = compute_standings(
            data.teams,
            data.schedule,
            policy=SeedingPolicy(forfeit_policy="forfeit_wl_only"),
        ).pool_standings["B"]
        self.assertEqual(wl_only[0].team_id, full_team)

        full_forfeit = compute_standings(
            data.teams,
            data.schedule,
            policy=SeedingPolicy(forfeit_policy="forfeit_full"),
        ).pool_standings["B"]
        self.assertEqual(full_forfeit[0].team_id, forfeit_team)

        voided = compute_standings(
            data.teams,
            data.schedule,
            policy=SeedingPolicy(forfeit_policy="void_withdrawn"),
        ).pool_standings["B"]
        self.assertEqual(voided[0].team_id, full_team)
        forfeit_standing = next(s for s in voided if s.team_id == forfeit_team)
        self.assertEqual(forfeit_standing.wins, 1)
        self.assertEqual(forfeit_standing.losses, 1)

    def test_confusing_play_pool_c_ties_and_bracket_seeding(self) -> None:
        data = load_tournament("data/scenarios/confusing_play")
        c0, c4 = data.extra_reports["scenario_notes"]["pool_c"]["tied_contenders"]

        for metric in ("win_pct", "points"):
            report = compute_standings(
                data.teams,
                data.schedule,
                policy=SeedingPolicy(ranking_metric=metric),
            )
            pool_c = {s.team_id: s for s in report.pool_standings["C"]}
            self.assertAlmostEqual(pool_c[c0].win_pct, pool_c[c4].win_pct, places=4)
            self.assertEqual(pool_c[c0].points, pool_c[c4].points)
            self.assertEqual(report.pool_standings["C"][0].team_id, c0)
            self.assertTrue(pool_c[c0].tiebreak_notes)

        standings = compute_standings(data.teams, data.schedule, policy=SeedingPolicy())
        bracket = seed_bracket(standings, data.schedule, bracket_size=8)
        self.assertEqual(len(bracket.seeded_teams), 8)
        self.assertEqual(bracket.byes, 0)
        top_four_ranks = [s.pool_rank for s in bracket.seeded_teams[:4]]
        self.assertEqual(top_four_ranks, [1, 1, 1, 1])
        pairings = [(m.high_seed, m.low_seed) for m in bracket.round_one_matchups]
        self.assertEqual(pairings, [(1, 8), (4, 5), (2, 7), (3, 6)])

    def test_regulation_innings_and_void_withdrawn_h2h_consistency(self) -> None:
        from diamondops.models import Game, GameResult, Team

        teams = [
            Team(id=1, name="A", seed=1, pool="A", status="active"),
            Team(id=2, name="B", seed=2, pool="A", status="active"),
            Team(id=3, name="W", seed=3, pool="A", status="withdrawn"),
        ]
        games = [
            # Completed game vs withdrawn team (must be voided in BOTH standings & seed_bracket H2H!)
            Game(
                id=1,
                round="pool_play",
                team1_id=1,
                team2_id=3,
                status="completed",
                result=GameResult(team1_score=8, team2_score=0, innings_played=None, winner_id=1, loser_id=3),
            ),
            # Forfeit win vs withdrawn team
            Game(
                id=2,
                round="pool_play",
                team1_id=2,
                team2_id=3,
                status="forfeit",
                result=GameResult(
                    team1_score=7, team2_score=0, innings_played=0.0, winner_id=2, loser_id=3, is_forfeit=True
                ),
            ),
        ]
        # Under forfeit_full, default regulation_innings = 7.0 -> 7 IP recorded
        ff = compute_standings(teams, games, policy=SeedingPolicy(forfeit_policy="forfeit_full")).pool_standings["A"]
        b_ff = next(s for s in ff if s.team_id == 2)
        self.assertEqual(b_ff.innings_played, 7.0)
        a_ff = next(s for s in ff if s.team_id == 1)
        self.assertEqual(a_ff.innings_played, 7.0)

        # Under void_withdrawn, Team 1's completed game vs withdrawn Team 3 is ignored in standings & bracket
        vw_policy = SeedingPolicy(forfeit_policy="void_withdrawn")
        st_vw = compute_standings(teams, games, policy=vw_policy)
        a_vw = next(s for s in st_vw.pool_standings["A"] if s.team_id == 1)
        self.assertEqual(a_vw.games_played, 0)
        br_vw = seed_bracket(st_vw, games, bracket_size=2, policy=vw_policy)
        self.assertEqual(len(br_vw.seeded_teams), 2)

    def test_snake_pool_validation_and_band_swap_warning(self) -> None:
        from diamondops.models import Game, GameResult, Team

        with self.assertRaises(ValueError):
            generate_snake_pools([], num_pools=0)

        # 3 teams in the same org across 2 pools forces an unresolvable collision warning
        teams = [
            Team(id=1, name="T1", seed=1, organization="SameOrg", head_coach="CoachX"),
            Team(id=2, name="T2", seed=2, organization="SameOrg", head_coach="CoachX"),
            Team(id=3, name="T3", seed=3, organization="SameOrg", head_coach="CoachX"),
            Team(id=4, name="T4", seed=4, organization="Other"),
        ]
        _pools, warnings = generate_snake_pools(teams, num_pools=2)
        self.assertTrue(any("collision" in w.lower() for w in warnings))

        # runs_allowed_per_game tiebreaker + invalid bracket_size guard
        g1 = Game(
            id=1,
            round="pool_play",
            team1_id=1,
            team2_id=2,
            status="completed",
            result=GameResult(team1_score=5, team2_score=2, innings_played=7.0, winner_id=1, loser_id=2),
        )
        st = compute_standings(
            [Team(id=1, name="A", seed=1, pool="A"), Team(id=2, name="B", seed=2, pool="A")],
            [g1],
            policy=SeedingPolicy(tiebreaker_order=("runs_allowed_per_game", "pre_seed")),
        )
        self.assertEqual(st.pool_standings["A"][0].team_id, 1)
        with self.assertRaises(ValueError):
            seed_bracket(st, [g1], bracket_size=3)


if __name__ == "__main__":
    unittest.main()
