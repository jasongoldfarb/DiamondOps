from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from diamondops import geocoder
from diamondops.director_proof import simulate_naive_batch_shift
from diamondops.loader import load_tournament
from diamondops.model_benchmark import build_holdout_des_moines_storm_24
from diamondops.models import Field, Game, Hotel, Team, TournamentConfig, TournamentData, Umpire
from diamondops.offline import _build_disruption_candidates, resolve_disruption
from diamondops.scheduler import OptimizationWeights, optimize_stage1
from diamondops.umpires import assign_umpires
from diamondops.validator import validate_tournament
from diamondops.web.server import create_app


class TestAuditRegressions(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(create_app())

    def test_resolve_rejects_timezone_aware_and_invalid_now(self) -> None:
        bad_storms = load_tournament("data/scenarios/bad_storms")
        with self.assertRaises(ValueError):
            resolve_disruption(bad_storms, now="2026-07-17T13:00:00+00:00", preset="minimal_churn")
        with self.assertRaises(ValueError):
            resolve_disruption(bad_storms, now="not-a-timestamp", preset="minimal_churn")

        r_aware = self.client.post(
            "/api/resolve",
            json={"scenario_id": "bad_storms", "now": "2026-07-17T13:00:00+00:00", "preset": "minimal_churn"},
        )
        self.assertEqual(r_aware.status_code, 400)
        self.assertIn("Timezone-aware", r_aware.json()["error"])

        r_bad = self.client.post(
            "/api/resolve",
            json={"scenario_id": "bad_storms", "now": "not-a-date", "preset": "minimal_churn"},
        )
        self.assertEqual(r_bad.status_code, 400)

    def test_resolve_emits_unaffected_count_and_frontend_contract(self) -> None:
        r = self.client.post(
            "/api/resolve",
            json={"scenario_id": "bad_storms", "preset": "minimal_churn", "time_limit_s": 5.0},
        )
        self.assertEqual(r.status_code, 200)
        preset = r.json()["presets"]["minimal_churn"]
        metrics = preset["metrics"]
        self.assertIn("unaffected_count", metrics)
        self.assertGreater(metrics["unaffected_count"], 0)
        total_games = len(preset["updated_schedule"])
        changed = (
            metrics["moved_count"]
            + metrics["postponed_count"]
            + metrics["forfeited_count"]
            + metrics["cancelled_count"]
        )
        self.assertEqual(metrics["unaffected_count"], max(0, total_games - changed))

    def test_overview_fields_override_updates_storm_capacity_and_kpis(self) -> None:
        base = self.client.get("/api/overview", params={"scenario": "bad_storms"}).json()
        expanded = self.client.get("/api/overview", params={"scenario": "bad_storms", "fields_override": 8}).json()
        self.assertEqual(expanded["capacity"]["effective_fields"], 8)
        self.assertGreater(
            expanded["capacity"]["storm_impact"]["after"]["remaining_slots"],
            base["capacity"]["storm_impact"]["after"]["remaining_slots"],
        )
        self.assertLess(expanded["kpis"]["utilization"], base["kpis"]["utilization"])

    def test_api_validation_and_not_found_status_codes(self) -> None:
        r_404 = self.client.get("/api/overview", params={"scenario": "does_not_exist"})
        self.assertEqual(r_404.status_code, 404)
        self.assertIn("Unknown scenario_id", r_404.json()["error"])

        r_422_stage = self.client.post("/api/optimize", json={"scenario_id": "best_case", "stage": 99})
        self.assertEqual(r_422_stage.status_code, 422)

        r_422_delay = self.client.post("/api/resolve", json={"scenario_id": "bad_storms", "delay_minutes": -15})
        self.assertEqual(r_422_delay.status_code, 422)

    def test_compress_and_extend_preserves_timeout_status(self) -> None:
        bad_storms = load_tournament("data/scenarios/bad_storms")
        with mock.patch("diamondops.offline._solve_disruption_model", return_value="TIMEOUT"):
            res = resolve_disruption(
                bad_storms,
                now="2026-07-17T13:00:00",
                preset="compress_and_extend",
                time_limit_s=1.0,
            )
        self.assertEqual(res.status, "TIMEOUT")

    def test_disruption_candidates_never_emit_negative_ticks_when_now_before_dates(self) -> None:
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"]),
            hotels=[Hotel(id=1, name="H1", address="", lat=41.2, lng=-96.1)],
            fields=[Field(id=1, name="F1", complex="A", address="", lat=41.2, lng=-96.1)],
            teams=[Team(id=1, name="T1", seed=1, hotel_id=1), Team(id=2, name="T2", seed=2, hotel_id=1)],
            schedule=[
                Game(id=1, round="pool_play", field_id=1, start_time="2026-07-16T12:00:00", team1_id=1, team2_id=2)
            ],
        )
        cands = _build_disruption_candidates(
            data.schedule[0],
            dates=["2026-07-17"],
            date_to_idx={"2026-07-17": 0},
            work_data=data,
            now_tick=-48,
            delay_ticks=0,
            dur_ticks=7,
            preset="minimal_churn",
        )
        self.assertTrue(cands)
        self.assertTrue(all(t >= 0 for t in cands))

    def test_loader_handles_null_umpire_ids_and_null_dates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tournament_info.json").write_text(
                json.dumps({"name": "Null Test", "dates": None, "divisions": ["15U"]}), encoding="utf-8"
            )
            (root / "hotels.json").write_text(
                json.dumps([{"id": 1, "name": "H1", "address": "", "lat": 41.2, "lng": -96.1}]), encoding="utf-8"
            )
            (root / "fields.json").write_text(
                json.dumps([{"id": 1, "name": "F1", "complex": "A", "address": "", "lat": 41.2, "lng": -96.1}]),
                encoding="utf-8",
            )
            (root / "teams.json").write_text(
                json.dumps(
                    [
                        {"id": 1, "name": "T1", "seed": 1, "hotel_id": 1},
                        {"id": 2, "name": "T2", "seed": 2, "hotel_id": 1},
                    ]
                ),
                encoding="utf-8",
            )
            (root / "schedule.json").write_text(
                json.dumps(
                    [
                        {
                            "id": 1,
                            "round": "pool_play",
                            "field_id": 1,
                            "start_time": "2026-07-17T10:00:00",
                            "team1_id": 1,
                            "team2_id": 2,
                            "umpire_ids": None,
                        }
                    ]
                ),
                encoding="utf-8",
            )
            loaded = load_tournament(str(root))
            self.assertEqual(loaded.config.dates, [])
            self.assertEqual(loaded.schedule[0].umpire_ids, [])

    def test_validator_detects_duplicate_entity_ids(self) -> None:
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"]),
            hotels=[
                Hotel(id=1, name="H1", address="", lat=41.2, lng=-96.1),
                Hotel(id=1, name="H1-dup", address="", lat=41.2, lng=-96.1),
            ],
            fields=[
                Field(id=1, name="F1", complex="A", address="", lat=41.2, lng=-96.1),
                Field(id=1, name="F1-dup", complex="A", address="", lat=41.2, lng=-96.1),
            ],
            teams=[
                Team(id=1, name="T1", seed=1, hotel_id=1),
                Team(id=1, name="T1-dup", seed=2, hotel_id=1),
            ],
            umpires=[
                Umpire(id=1, name="U1"),
                Umpire(id=1, name="U1-dup"),
            ],
            schedule=[
                Game(id=1, round="pool_play", field_id=1, start_time="2026-07-17T10:00:00", team1_id=1, team2_id=1),
                Game(id=1, round="pool_play", field_id=1, start_time="2026-07-17T13:00:00", team1_id=1, team2_id=1),
            ],
        )
        dup_issues = [i for i in validate_tournament(data) if i.code == "DUPLICATE_ID" and i.severity == "error"]
        self.assertEqual(len(dup_issues), 5)

    def test_simulate_naive_batch_shift_one_day_tournament(self) -> None:
        data = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"]),
            hotels=[Hotel(id=1, name="H1", address="", lat=41.2, lng=-96.1)],
            fields=[
                Field(
                    id=1,
                    name="F1",
                    complex="A",
                    address="",
                    lat=41.2,
                    lng=-96.1,
                    active=False,
                    status="closed - flooding",
                ),
                Field(id=2, name="F2", complex="A", address="", lat=41.2, lng=-96.1),
            ],
            teams=[Team(id=1, name="T1", seed=1, hotel_id=1), Team(id=2, name="T2", seed=2, hotel_id=1)],
            schedule=[
                Game(id=1, round="pool_play", field_id=1, start_time="2026-07-17T10:00:00", team1_id=1, team2_id=2)
            ],
        )
        res = simulate_naive_batch_shift(data, now="2026-07-17T09:00:00", delay_minutes=30)
        self.assertEqual(res["validator_error_count"], 0)
        self.assertEqual(res["postponed_count"], 0)

    def test_solver_and_umpire_input_guards(self) -> None:
        best_case = load_tournament("data/scenarios/best_case")
        with self.assertRaises(ValueError):
            optimize_stage1(best_case, time_limit_s=0.0)
        with self.assertRaises(ValueError):
            optimize_stage1(best_case, weights=OptimizationWeights(slot_step_minutes=0))
        with self.assertRaises(ValueError):
            optimize_stage1(best_case, max_deterministic_time=-1.0)
        with self.assertRaises(ValueError):
            resolve_disruption(best_case, now="2026-07-17T13:00:00", time_limit_s=-2.0)
        with self.assertRaises(ValueError):
            assign_umpires(best_case, pool_umpires=-1)
        with self.assertRaises(ValueError):
            assign_umpires(best_case, time_limit_s=0.0)

    def test_empty_schedule_zero_fields_and_zero_umpires_boundaries(self) -> None:
        empty = TournamentData(
            config=TournamentConfig(dates=["2026-07-17"], divisions=["15U"]),
            hotels=[Hotel(id=1, name="H1", address="", lat=41.2, lng=-96.1)],
            fields=[Field(id=1, name="F1", complex="A", address="", lat=41.2, lng=-96.1)],
            teams=[Team(id=1, name="T1", seed=1, hotel_id=1), Team(id=2, name="T2", seed=2, hotel_id=1)],
            umpires=[],
            schedule=[],
        )
        s1 = optimize_stage1(empty, time_limit_s=1.0)
        self.assertEqual(s1.status, "OPTIMAL")
        self.assertEqual(s1.schedule, [])

        u_empty = assign_umpires(empty, time_limit_s=1.0)
        self.assertEqual(u_empty.status, "OPTIMAL")
        self.assertEqual(u_empty.required_slots, 0)

        zero_fields = copy.deepcopy(empty)
        zero_fields.fields[0].active = False
        zero_fields.fields[0].status = "closed - flooding"
        zero_fields.schedule = [
            Game(id=1, round="pool_play", field_id=1, start_time="2026-07-17T12:00:00", team1_id=1, team2_id=2)
        ]
        res = resolve_disruption(zero_fields, now="2026-07-17T10:00:00", preset="minimal_churn", time_limit_s=1.0)
        self.assertEqual(res.status, "OPTIMAL")
        self.assertEqual(res.metrics["postponed_count"], 1)
        self.assertEqual(res.metrics["validator_error_count"], 0)

    def test_geocoder_lazy_init_and_cache_hit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = str(Path(tmp) / "geo.json")
            Path(cache_file).write_text(json.dumps({"Omaha, NE": [41.2565, -95.9345]}), encoding="utf-8")
            lat, lng = geocoder.geocode_address("Omaha, NE", cache_path=cache_file)
            self.assertAlmostEqual(lat, 41.2565)
            self.assertAlmostEqual(lng, -95.9345)

    def test_holdout_des_moines_storm_24_has_zero_hotel_reference_errors(self) -> None:
        dm = build_holdout_des_moines_storm_24()
        unknown_refs = [i for i in validate_tournament(dm) if i.code == "UNKNOWN_REFERENCE"]
        self.assertEqual(unknown_refs, [])
        self.assertEqual(dm.config.dates[0], "2026-07-31")


if __name__ == "__main__":
    unittest.main()
