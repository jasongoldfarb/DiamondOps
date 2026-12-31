from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from diamondops import cli
from diamondops.director_proof import (
    generate_local_director_scenarios,
    render_proof_markdown,
    run_director_proof_test,
    simulate_naive_batch_shift,
)
from diamondops.director_proof import main as proof_main
from diamondops.loader import load_tournament
from diamondops.validator import validate_tournament


class TestDirectorProof(unittest.TestCase):
    def test_generate_and_round_trip_scenarios(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = generate_local_director_scenarios(root=tmp)
            self.assertEqual(
                set(paths.keys()),
                {
                    "heartland_classic",
                    "heartland_classic_storm",
                    "river_valley_bash",
                    "river_valley_bash_storm",
                },
            )
            for name, path in paths.items():
                data = load_tournament(str(path))
                self.assertGreater(len(data.schedule), 20, name)
                self.assertIsNotNone(data.travel_matrix, name)
                errs = [i for i in validate_tournament(data) if i.severity == "error"]
                if not name.endswith("_storm"):
                    self.assertEqual(errs, [], f"{name} baseline had hard errors: {errs}")

    def test_naive_batch_shift_on_both_storms(self) -> None:
        hcs = load_tournament("data/scenarios/heartland_classic_storm")
        hc_naive = simulate_naive_batch_shift(hcs, now="2026-06-20T11:30:00", delay_minutes=45)
        self.assertGreaterEqual(hc_naive["postponed_count"], 1)
        self.assertEqual(hc_naive["status"], "PARTIAL")

        rvs = load_tournament("data/scenarios/river_valley_bash_storm")
        rv_naive = simulate_naive_batch_shift(rvs, now="2026-07-24T14:00:00", delay_minutes=60, withdrawn_team_ids=[27])
        self.assertGreaterEqual(rv_naive["forfeited_count"], 1)
        self.assertEqual(rv_naive["validator_error_count"], 0)

    def test_proof_runner_markdown_and_cli(self) -> None:
        payload = run_director_proof_test(tournament_keys=["heartland_classic"], time_limit_s=5.0)
        encoded = json.dumps(payload, allow_nan=False)
        self.assertIn("heartland_classic", encoded)
        t = payload["tournaments"][0]
        self.assertEqual(t["part2_stage1_stage2"]["stage1_errors"], 0)
        self.assertEqual(t["part2_stage1_stage2"]["stage2_errors"], 0)
        self.assertIn("greedy_baseline", t["part2_stage1_stage2"])
        self.assertEqual(t["part2_stage1_stage2"]["greedy_baseline"]["scheduled_games"], 27)
        self.assertEqual(t["part3_storm_recovery"]["recommendation"]["preset"], "compress_and_extend")
        self.assertEqual(
            t["part3_storm_recovery"]["presets"]["compress_and_extend"]["metrics"]["postponed_count"],
            0,
        )

        md = render_proof_markdown(payload)
        self.assertIn("Explicitly Labeled Assumptions", md)
        self.assertIn("Rule-of-Thumb (Greedy)", md)
        self.assertIn("Heartland Turf & Park Classic", md)
        self.assertIn("Core Hours", md)
        self.assertNotIn("Prime Time", md)

        with tempfile.TemporaryDirectory() as tmp:
            md_out = Path(tmp) / "proof.md"
            json_out = Path(tmp) / "proof.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(
                    [
                        "proof-test",
                        "--tournament",
                        "heartland_classic",
                        "--output-md",
                        str(md_out),
                        "--output-json",
                        str(json_out),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("Heartland Turf & Park Classic", buf.getvalue())
            self.assertTrue(md_out.exists() and json_out.exists())

            rc_json = cli.main(["proof-test", "--tournament", "heartland_classic", "--json"])
            self.assertEqual(rc_json, 0)

            rc_main = proof_main(
                [
                    "--tournament",
                    "heartland_classic",
                    "--output-md",
                    str(Path(tmp) / "m.md"),
                    "--output-json",
                    str(Path(tmp) / "m.json"),
                ]
            )
            self.assertEqual(rc_main, 0)


if __name__ == "__main__":
    unittest.main()
