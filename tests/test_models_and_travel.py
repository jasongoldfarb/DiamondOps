from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from diamondops.models import Field, Hotel, Team, TournamentConfig, TournamentData
from diamondops.travel import (
    build_travel_matrix,
    estimate_drive_minutes,
    get_team_drive_minutes,
    load_travel_matrix,
    save_travel_matrix,
    travel_miles,
)
from diamondops.validator import validate_tournament


class TestModelsAndTravel(unittest.TestCase):
    def test_backwards_compatible_constructors(self) -> None:
        h = Hotel(id=1, name="Hilton", address="1001 Cass St")
        f = Field(id=1, name="Field 1", address="123 Main St")
        t = Team(id=1, name="Omaha 15U", seed=1, hotel_id=1)
        self.assertTrue(f.is_available)
        self.assertTrue(t.is_active)
        self.assertEqual(t.division, "15U")
        self.assertIsNone(h.lat)

    def test_field_is_available_respects_active_and_status(self) -> None:
        f_closed = Field(id=2, name="F2", address="", active=True, status="closed - flooding")
        f_inactive = Field(id=3, name="F3", address="", active=False, status="open")
        self.assertFalse(f_closed.is_available)
        self.assertFalse(f_inactive.is_available)

    def test_travel_miles_uses_miles_not_km(self) -> None:
        hilton = Hotel(id=1, name="Hilton Omaha Downtown", address="", lat=41.2636, lng=-95.9301)
        champ = Field(id=1, name="Championship Complex - Field 1", address="", lat=41.2045, lng=-96.1568)
        dist = travel_miles(hilton, champ)
        # ~12.46 miles (~20.05 km)
        self.assertGreater(dist, 11.5)
        self.assertLess(dist, 13.5)

    def test_travel_miles_raises_on_missing_coordinates(self) -> None:
        h = Hotel(id=1, name="NoCoords", address="", lat=None, lng=-95.9)
        f = Field(id=1, name="Field 1", address="", lat=41.2, lng=-96.1)
        with self.assertRaises(ValueError):
            travel_miles(h, f)

    def test_travel_matrix_build_and_round_trip(self) -> None:
        hotels = [
            Hotel(id=1, name="H1", address="", lat=41.2636, lng=-95.9301),
            Hotel(id=2, name="H2", address="", lat=41.2335, lng=-96.1912),
        ]
        fields = [
            Field(id=1, name="F1", address="", lat=41.2045, lng=-96.1568),
            Field(id=2, name="F2", address="", lat=41.2682, lng=-95.9245),
        ]
        matrix = build_travel_matrix(hotels, fields)
        self.assertEqual(len(matrix), 4)
        self.assertGreater(matrix.get_minutes(1, 1), matrix.get_minutes(1, 2))
        self.assertEqual(matrix.get_minutes(1, 1), estimate_drive_minutes(matrix.get_miles(1, 1)))

        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "travel_matrix.json")
            save_travel_matrix(matrix, path)
            loaded = load_travel_matrix(path)
            self.assertEqual(len(loaded), 4)
            self.assertEqual(loaded.get_miles(2, 1), matrix.get_miles(2, 1))
            self.assertEqual(loaded.get_minutes(2, 2), matrix.get_minutes(2, 2))

    def test_local_team_origin_travel_and_validation(self) -> None:
        hotels = [Hotel(id=1, name="Downtown Hotel", address="", lat=41.2636, lng=-95.9301)]
        fields = [
            Field(id=1, name="West Turf", address="", lat=41.2045, lng=-96.1568),
            Field(id=2, name="East Grass", address="", lat=41.2682, lng=-95.9245),
        ]
        local_team = Team(
            id=1,
            name="Omaha Local 15U",
            seed=1,
            hotel_id=None,
            is_local=True,
            home_address="West Omaha / Elkhorn, NE",
            home_lat=41.2588,
            home_lng=-96.2015,
        )
        hotel_team = Team(id=2, name="Visitor 15U", seed=2, hotel_id=1)
        matrix = build_travel_matrix(hotels, fields, teams=[local_team, hotel_team])
        local_west = get_team_drive_minutes(local_team, 1, matrix)
        local_east = get_team_drive_minutes(local_team, 2, matrix)
        visitor_west = get_team_drive_minutes(hotel_team, 1, matrix)
        self.assertIsNotNone(local_west)
        self.assertIsNotNone(local_east)
        self.assertIsNotNone(visitor_west)
        # Local West Omaha team is closer to West Turf than to East Grass
        self.assertLess(local_west, local_east)
        # Fallback direct calculation without precomputed matrix entry
        direct = get_team_drive_minutes(local_team, 1, None, field_by_id={f.id: f for f in fields})
        self.assertEqual(direct, local_west)

        data = TournamentData(
            config=TournamentConfig(name="Local Test"),
            hotels=hotels,
            fields=fields,
            teams=[local_team, hotel_team],
            travel_matrix=matrix,
        )
        issues = validate_tournament(data)
        self.assertEqual([i for i in issues if i.severity == "error"], [])


if __name__ == "__main__":
    unittest.main()
