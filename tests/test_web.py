from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from diamondops.cli import build_parser
from diamondops.web import (
    app,
    get_overview,
    list_scenarios,
    run_optimize,
    run_resolve,
    run_seeding,
)
from diamondops.web.api import resolve_scenario_path


class TestWebAPI(unittest.TestCase):
    def test_list_and_resolve_all_scenarios(self) -> None:
        scenarios = list_scenarios()
        ids = [s["id"] for s in scenarios]
        self.assertEqual(
            ids,
            [
                "best_case",
                "bad_storms",
                "team_dropouts",
                "confusing_play",
                "heartland_classic",
                "heartland_classic_storm",
                "river_valley_bash",
                "river_valley_bash_storm",
                "legacy_messy_baseline",
            ],
        )
        for s in scenarios:
            self.assertTrue(s["available"], f"Scenario missing: {s['id']}")
            self.assertTrue(resolve_scenario_path(s["id"]).exists())

        with self.assertRaises(KeyError):
            resolve_scenario_path("does_not_exist")

    def test_overview_across_all_scenarios_is_json_safe(self) -> None:
        for sid in (
            "best_case",
            "bad_storms",
            "team_dropouts",
            "confusing_play",
            "heartland_classic",
            "heartland_classic_storm",
            "river_valley_bash",
            "river_valley_bash_storm",
            "legacy_messy_baseline",
        ):
            payload = get_overview(sid)
            encoded = json.dumps(payload, allow_nan=False)
            self.assertTrue(len(encoded) > 100)
            self.assertEqual(payload["scenario"]["id"], sid)
            self.assertIn("capacity", payload)
            self.assertIn("pool_audit", payload)
            self.assertIn("schedule", payload)

        legacy = get_overview("legacy_messy_baseline")
        self.assertGreater(legacy["validation"]["error_count"], 0)
        self.assertFalse(legacy["pool_audit"]["is_balanced"])
        self.assertIn("TEAM_DOUBLE_BOOKED", legacy["validation"]["code_counts"])
        self.assertIn("STACKED_POOL_IMBALANCE", legacy["validation"]["code_counts"])
        self.assertIn("DIVISION_MISMATCH", legacy["validation"]["code_counts"])

        custom_cap = get_overview("best_case", guarantee=4, bracket_size=16)
        self.assertEqual(custom_cap["capacity"]["effective_guarantee"], 4)
        self.assertEqual(custom_cap["capacity"]["effective_bracket_size"], 16)
        self.assertEqual(custom_cap["capacity"]["effective_bracket_format"], "top_n")

        default_best = get_overview("best_case")
        self.assertEqual(default_best["capacity"]["effective_bracket_format"], "all_teams")
        self.assertEqual(default_best["capacity"]["health_report"]["pool_games"], 36)
        self.assertEqual(default_best["capacity"]["health_report"]["bracket_games"], 23)
        self.assertEqual(default_best["capacity"]["health_report"]["games_required"], 59)
        self.assertEqual(default_best["kpis"]["local_teams"], 2)
        self.assertEqual(default_best["kpis"]["hotel_teams"], 22)
        self.assertGreaterEqual(default_best["capacity"]["room_to_expand_safe"], 0)
        expanded = get_overview("best_case", fields_override=8, extra_hours=1)
        self.assertGreater(
            expanded["capacity"]["health_report"]["available_slots"],
            default_best["capacity"]["health_report"]["available_slots"],
        )
        self.assertGreater(
            expanded["capacity"]["health_report"]["recommended_team_cap"],
            default_best["capacity"]["health_report"]["recommended_team_cap"],
        )

        storms = get_overview("bad_storms")
        self.assertIsNotNone(storms["capacity"]["storm_impact"])
        si = storms["capacity"]["storm_impact"]
        self.assertEqual(si["before"]["original_slots"], 90)
        self.assertLess(si["after"]["remaining_slots"], 90)
        self.assertEqual(
            si["before"]["original_slots"]
            - si["delta"]["flooded_field_slots_lost"]
            - si["delta"]["elapsed_slots"]
            - si["delta"]["delay_slots_lost"]
            + si["delta"]["compression_slots_gained"],
            si["after"]["remaining_slots"],
        )
        inc = storms["incident_summary"]
        self.assertEqual(inc["type"], "weather")
        self.assertEqual(inc["affected_games"], 7)
        self.assertEqual(inc["affected_teams"], 9)
        # Field 4 has 2 umpires ([4, 10]) + Field 6 has 2 umpires ([6, 12]) = 4 affected umpires
        self.assertEqual(inc["affected_umpire_crews"], 4)
        groups = storms["validation"]["field_groups"]
        error_groups = [g for g in groups if g["severity"] == "error"]
        self.assertEqual(len(error_groups), 2)
        g4 = next(g for g in error_groups if g["field_id"] == 4)
        g6 = next(g for g in error_groups if g["field_id"] == 6)
        self.assertEqual(g4["game_ids"], [22, 28, 34, 40])
        self.assertEqual(g4["field_status_label"], "Closed (Flooded)")
        self.assertEqual(g6["game_ids"], [24, 30, 36])
        self.assertTrue(g4["reroutable"] and g6["reroutable"])
        self.assertEqual(
            len([g for g in groups if g["code"] == "FIELD_TURNAROUND_BUFFER"]),
            6,
        )

        dropouts = get_overview("team_dropouts")
        self.assertEqual(dropouts["incident_summary"]["type"], "dropout")

        with self.assertRaises(ValueError):
            get_overview("best_case", guarantee=0)
        with self.assertRaises(ValueError):
            get_overview("best_case", bracket_size=-1)
        with self.assertRaises(ValueError):
            get_overview("best_case", bracket_format="bogus")

    def test_run_seeding_live_policy_flips(self) -> None:
        wl_only = run_seeding("confusing_play", forfeit_policy="forfeit_wl_only", revert_to_head_to_head=True)
        no_revert = run_seeding("confusing_play", forfeit_policy="forfeit_wl_only", revert_to_head_to_head=False)
        void_wd = run_seeding("confusing_play", forfeit_policy="void_withdrawn", ranking_metric="points")

        pool_a_with = [r["team_id"] for r in wl_only["pool_standings"]["A"][:3]]
        pool_a_without = [r["team_id"] for r in no_revert["pool_standings"]["A"][:3]]
        self.assertNotEqual(pool_a_with, pool_a_without)

        pool_b_wl = [r["team_id"] for r in wl_only["pool_standings"]["B"][:4]]
        pool_b_void = [r["team_id"] for r in void_wd["pool_standings"]["B"][:4]]
        self.assertEqual(wl_only["bracket"]["bracket_size"], 8)
        self.assertTrue(len(pool_b_wl) >= 4 and len(pool_b_void) >= 4)

        with self.assertRaises(ValueError):
            run_seeding("confusing_play", forfeit_policy="bogus")
        with self.assertRaises(ValueError):
            run_seeding("confusing_play", ranking_metric="elo")
        with self.assertRaises(ValueError):
            run_seeding("confusing_play", run_diff_cap=0)
        with self.assertRaises(ValueError):
            run_seeding("confusing_play", bracket_size=1)

    def test_run_optimize_stage1_and_stage2(self) -> None:
        res1 = run_optimize("best_case", stage=1, assign_umpires=True, time_limit_s=5.0)
        self.assertIn(res1["status"], ("OPTIMAL", "FEASIBLE"))
        self.assertIn("umpire_assignment", res1["diagnostics"])
        self.assertIn("warning_groups", res1)
        if any("Travel regret" in w for w in res1["soft_warnings"]):
            self.assertTrue(any(g["title"] == "Longer Commutes" for g in res1["warning_groups"]))
        self.assertEqual(len(res1["optimized_schedule"]), len(res1["baseline_schedule"]))
        json.dumps(res1, allow_nan=False)

        res2 = run_optimize("confusing_play", stage=2, assign_umpires=True, time_limit_s=5.0)
        self.assertIn(res2["status"], ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(res2["stage_number"], 2)
        json.dumps(res2, allow_nan=False)

        with self.assertRaises(ValueError):
            run_optimize("best_case", stage=3)
        with self.assertRaises(ValueError):
            run_optimize("best_case", time_limit_s=0.1)

    def test_run_resolve_all_and_single_preset(self) -> None:
        all_res = run_resolve("bad_storms", preset="all", time_limit_s=5.0)
        self.assertEqual(
            set(all_res["presets"].keys()),
            {"minimal_churn", "compress_and_extend", "protect_top_seeds"},
        )
        self.assertEqual(all_res["locked_summary"]["completed_count"], 12)
        self.assertEqual(all_res["locked_summary"]["in_progress_count"], 6)
        self.assertEqual(all_res["locked_summary"]["freeze_horizon_minutes"], 60)
        rec = all_res["recommendation"]
        self.assertEqual(rec["preset"], "minimal_churn")
        self.assertTrue(len(rec["reason"]) > 10)
        for pkey in ("minimal_churn", "compress_and_extend", "protect_top_seeds"):
            self.assertIn("pro", rec["pros_cons"][pkey])
            self.assertIn("con", rec["pros_cons"][pkey])
        for p in all_res["presets"].values():
            self.assertIn(p["status"], ("OPTIMAL", "FEASIBLE"))
            self.assertEqual(p["metrics"]["validator_error_count"], 0)
            for d in p["diffs"]:
                self.assertIn("same_complex", d)
                self.assertIn("old_complex", d)
                self.assertIn("new_complex", d)
        json.dumps(all_res, allow_nan=False)

        # Heavy disruption where minimal_churn postpones more than compress_and_extend -> flips recommendation
        heavy = run_resolve("bad_storms", preset="all", closed_field_ids=[3], delay_minutes=120, time_limit_s=5.0)
        mc_postp = heavy["presets"]["minimal_churn"]["metrics"]["postponed_count"]
        ce_postp = heavy["presets"]["compress_and_extend"]["metrics"]["postponed_count"]
        if ce_postp < mc_postp:
            self.assertEqual(heavy["recommendation"]["preset"], "compress_and_extend")

        single = run_resolve(
            "team_dropouts",
            preset="minimal_churn",
            delay_minutes=15,
            time_limit_s=5.0,
        )
        self.assertEqual(list(single["presets"].keys()), ["minimal_churn"])

        with self.assertRaises(ValueError):
            run_resolve("bad_storms", preset="invalid")
        with self.assertRaises(ValueError):
            run_resolve("bad_storms", delay_minutes=-10)
        with self.assertRaises(ValueError):
            run_resolve("bad_storms", time_limit_s=99.0)


class TestFastAPIServer(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_static_and_docs_routes(self) -> None:
        r_index = self.client.get("/")
        self.assertEqual(r_index.status_code, 200)
        self.assertIn("DiamondOps", r_index.text)
        self.assertIn("Build AI Schedule", r_index.text)
        self.assertIn("Storm Warning", r_index.text)
        self.assertIn("Copy Coach Update", r_index.text)
        self.assertIn("Copy Umpire Update", r_index.text)
        self.assertIn("Optimize Sunday Finals", r_index.text)
        self.assertIn("/classic", r_index.text)
        self.assertIn("wizardTournamentSelect", r_index.text)
        self.assertNotIn('id="delayPills"', r_index.text)
        self.assertNotIn("Extra Delay", r_index.text)

        r_wt = self.client.get("/api/wizard-tournaments")
        self.assertEqual(r_wt.status_code, 200)
        wt_ids = [t["id"] for t in r_wt.json()["tournaments"]]
        self.assertEqual(wt_ids, ["omaha_classic", "heartland_classic", "river_valley_bash"])

        r_simple_css = self.client.get("/static/simple.css")
        self.assertEqual(r_simple_css.status_code, 200)

        r_simple_js = self.client.get("/static/simple.js")
        self.assertEqual(r_simple_js.status_code, 200)
        self.assertIn("Ordinary Approach", r_simple_js.text)
        self.assertIn("Weighting Seeding", r_simple_js.text)
        self.assertIn("Compress & Extend", r_simple_js.text)
        self.assertIn("Top-Seed Core Hours", r_simple_js.text)
        self.assertNotIn("Top-Seed Prime Time", r_simple_js.text)

        r_app_js = self.client.get("/static/app.js")
        self.assertEqual(r_app_js.status_code, 200)
        self.assertIn("Top-Seed Core Hours", r_app_js.text)
        self.assertNotIn("Top-Seed Prime Time", r_app_js.text)

        r_classic = self.client.get("/classic")
        self.assertEqual(r_classic.status_code, 200)
        self.assertIn("Welcome to DiamondOps", r_classic.text)
        self.assertIn("Tournament Overview", r_classic.text)
        self.assertIn("Schedule Conflicts &amp; Action Items", r_classic.text)
        self.assertIn("Must Fix", r_classic.text)
        self.assertNotIn("Validator Alerts", r_classic.text)
        self.assertNotIn("quickScenarioPills", r_classic.text)
        self.assertNotIn('id="scenarioSelect"', r_classic.text)
        self.assertNotIn("optTimeLimit", r_classic.text)

        r_css = self.client.get("/static/styles.css")
        self.assertEqual(r_css.status_code, 200)

        r_js = self.client.get("/static/app.js")
        self.assertEqual(r_js.status_code, 200)

        r_docs = self.client.get("/docs")
        self.assertEqual(r_docs.status_code, 200)

    def test_api_endpoints_and_error_handling(self) -> None:
        r_health = self.client.get("/api/health")
        self.assertEqual(r_health.status_code, 200)
        self.assertEqual(r_health.json()["status"], "ok")

        r_scenarios = self.client.get("/api/scenarios")
        self.assertEqual(r_scenarios.status_code, 200)
        self.assertEqual(len(r_scenarios.json()["scenarios"]), 9)

        r_ov = self.client.get("/api/overview?scenario=best_case")
        self.assertEqual(r_ov.status_code, 200)
        self.assertEqual(r_ov.json()["kpis"]["error_count"], 0)

        r_ov_topn = self.client.get("/api/overview?scenario=best_case&guarantee=2&bracket_format=top_n&bracket_size=8")
        self.assertEqual(r_ov_topn.status_code, 200)
        self.assertEqual(r_ov_topn.json()["capacity"]["health_report"]["games_required"], 31)

        r_ov_bad_fmt = self.client.get("/api/overview?scenario=best_case&bracket_format=bogus")
        self.assertEqual(r_ov_bad_fmt.status_code, 400)

        r_ov_expand = self.client.get("/api/overview?scenario=best_case&fields_override=8&extra_hours=1")
        self.assertEqual(r_ov_expand.status_code, 200)
        self.assertEqual(r_ov_expand.json()["capacity"]["effective_fields"], 8)
        self.assertEqual(r_ov_expand.json()["capacity"]["effective_extra_hours"], 1)

        r_404 = self.client.get("/api/overview?scenario=missing_id")
        self.assertEqual(r_404.status_code, 404)

        r_seed = self.client.post(
            "/api/seed",
            json={
                "scenario_id": "confusing_play",
                "forfeit_policy": "forfeit_full",
                "ranking_metric": "points",
                "revert_to_head_to_head": True,
                "pool_winners_seed_first": True,
                "run_diff_cap": 8,
            },
        )
        self.assertEqual(r_seed.status_code, 200)
        self.assertEqual(r_seed.json()["policy"]["forfeit_policy"], "forfeit_full")

        r_seed_bad = self.client.post("/api/seed", json={"scenario_id": "confusing_play", "forfeit_policy": "bad"})
        self.assertEqual(r_seed_bad.status_code, 400)

        r_opt = self.client.post(
            "/api/optimize",
            json={"scenario_id": "confusing_play", "stage": 2, "assign_umpires": True, "time_limit_s": 5.0},
        )
        self.assertEqual(r_opt.status_code, 200)
        self.assertIn(r_opt.json()["status"], ("OPTIMAL", "FEASIBLE"))

        r_res = self.client.post(
            "/api/resolve",
            json={"scenario_id": "bad_storms", "preset": "minimal_churn", "delay_minutes": 0, "time_limit_s": 5.0},
        )
        self.assertEqual(r_res.status_code, 200)
        self.assertIn("minimal_churn", r_res.json()["presets"])

        r_res_bad = self.client.post("/api/resolve", json={"scenario_id": "bad_storms", "preset": "nope"})
        self.assertEqual(r_res_bad.status_code, 400)

        # Verify both simulated local-director tournaments resolve cleanly via API
        r_hc = self.client.post(
            "/api/resolve",
            json={"scenario_id": "heartland_classic_storm", "preset": "all", "delay_minutes": 45, "time_limit_s": 5.0},
        )
        self.assertEqual(r_hc.status_code, 200)
        self.assertEqual(r_hc.json()["recommendation"]["preset"], "compress_and_extend")

        r_rv = self.client.post(
            "/api/resolve",
            json={
                "scenario_id": "river_valley_bash_storm",
                "preset": "minimal_churn",
                "delay_minutes": 60,
                "withdrawn_team_ids": [27],
                "time_limit_s": 5.0,
            },
        )
        self.assertEqual(r_rv.status_code, 200)
        self.assertEqual(r_rv.json()["presets"]["minimal_churn"]["metrics"]["validator_error_count"], 0)

    def test_cli_serve_command_dispatch(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["serve", "--host", "127.0.0.1", "--port", "9090"])
        with patch("diamondops.web.server.serve_dashboard") as mock_serve:
            rc = args.func(args)
        self.assertEqual(rc, 0)
        mock_serve.assert_called_once_with(host="127.0.0.1", port=9090, open_browser=False)


if __name__ == "__main__":
    unittest.main()
