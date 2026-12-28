from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from haversine import Unit, haversine

from diamondops.models import Field, Hotel, Team, TournamentData, TravelEntry, TravelMatrix

DEFAULT_ROAD_CIRCUITY = 1.25
DEFAULT_AVG_ROAD_MPH = 45.0
DEFAULT_URBAN_OVERHEAD_MIN = 5.0


def _road_miles_between(
    lat1: float,
    lng1: float,
    lat2: float,
    lng2: float,
    road_circuity: float = DEFAULT_ROAD_CIRCUITY,
) -> float:
    if road_circuity <= 0:
        raise ValueError("road_circuity must be positive")
    straight = float(haversine((lat1, lng1), (lat2, lng2), unit=Unit.MILES))
    return round(straight * road_circuity, 2)


def travel_miles(
    hotel: Hotel,
    field: Field,
    road_circuity: float = DEFAULT_ROAD_CIRCUITY,
) -> float:
    """Compute estimated road distance in miles between a hotel and a field."""
    if hotel.lat is None or hotel.lng is None:
        raise ValueError(f"Hotel '{hotel.name}' (id={hotel.id}) is missing lat/lng coordinates")
    if field.lat is None or field.lng is None:
        raise ValueError(f"Field '{field.name}' (id={field.id}) is missing lat/lng coordinates")
    return _road_miles_between(hotel.lat, hotel.lng, field.lat, field.lng, road_circuity=road_circuity)


def estimate_drive_minutes(
    distance_miles: float,
    avg_mph: float = DEFAULT_AVG_ROAD_MPH,
    urban_overhead_min: float = DEFAULT_URBAN_OVERHEAD_MIN,
) -> float:
    """Estimate metro drive time in minutes from estimated road miles."""
    if avg_mph <= 0:
        raise ValueError("avg_mph must be positive")
    return round(urban_overhead_min + (distance_miles / avg_mph) * 60.0, 1)


def estimate_complex_drive_minutes(
    field1: Field,
    field2: Field,
    road_circuity: float = DEFAULT_ROAD_CIRCUITY,
    avg_mph: float = DEFAULT_AVG_ROAD_MPH,
    urban_overhead_min: float = DEFAULT_URBAN_OVERHEAD_MIN,
) -> Optional[float]:
    """Estimate drive minutes between two fields (0.0 if same complex)."""
    if (field1.complex or field1.name) == (field2.complex or field2.name):
        return 0.0
    if field1.lat is None or field1.lng is None or field2.lat is None or field2.lng is None:
        return None
    dist = _road_miles_between(field1.lat, field1.lng, field2.lat, field2.lng, road_circuity=road_circuity)
    return estimate_drive_minutes(dist, avg_mph=avg_mph, urban_overhead_min=urban_overhead_min)


def _populate_local_team_entries(
    matrix: TravelMatrix,
    teams: List[Team],
    fields: List[Field],
    avg_mph: float = DEFAULT_AVG_ROAD_MPH,
    urban_overhead_min: float = DEFAULT_URBAN_OVERHEAD_MIN,
    road_circuity: float = DEFAULT_ROAD_CIRCUITY,
) -> None:
    """Add offline commute entries for local teams keyed by (-team.id, field.id)."""
    for team in teams:
        if not team.is_local or team.home_lat is None or team.home_lng is None:
            continue
        origin_key = -int(team.id)
        for field in fields:
            if field.lat is None or field.lng is None:
                continue
            dist_miles = _road_miles_between(
                team.home_lat,
                team.home_lng,
                field.lat,
                field.lng,
                road_circuity=road_circuity,
            )
            drive_min = estimate_drive_minutes(
                dist_miles,
                avg_mph=avg_mph,
                urban_overhead_min=urban_overhead_min,
            )
            matrix.set(
                TravelEntry(
                    hotel_id=origin_key,
                    field_id=field.id,
                    distance_miles=dist_miles,
                    drive_minutes=drive_min,
                )
            )


def build_travel_matrix(
    hotels: List[Hotel],
    fields: List[Field],
    avg_mph: float = DEFAULT_AVG_ROAD_MPH,
    urban_overhead_min: float = DEFAULT_URBAN_OVERHEAD_MIN,
    overrides: Optional[Dict[Tuple[int, int], Tuple[float, float]]] = None,
    teams: Optional[List[Team]] = None,
    road_circuity: float = DEFAULT_ROAD_CIRCUITY,
) -> TravelMatrix:
    """Batch-build an offline hotel (and optional local-team origin) x field travel matrix."""
    matrix = TravelMatrix()
    override_map = overrides or {}
    for hotel in hotels:
        for field in fields:
            key = (hotel.id, field.id)
            if key in override_map:
                dist_miles, drive_min = override_map[key]
                matrix.set(
                    TravelEntry(
                        hotel_id=hotel.id,
                        field_id=field.id,
                        distance_miles=round(float(dist_miles), 2),
                        drive_minutes=round(float(drive_min), 1),
                    )
                )
            else:
                dist_miles = travel_miles(hotel, field, road_circuity=road_circuity)
                drive_min = estimate_drive_minutes(
                    dist_miles,
                    avg_mph=avg_mph,
                    urban_overhead_min=urban_overhead_min,
                )
                matrix.set(
                    TravelEntry(
                        hotel_id=hotel.id,
                        field_id=field.id,
                        distance_miles=dist_miles,
                        drive_minutes=drive_min,
                    )
                )
    if teams:
        _populate_local_team_entries(
            matrix,
            teams=teams,
            fields=fields,
            avg_mph=avg_mph,
            urban_overhead_min=urban_overhead_min,
            road_circuity=road_circuity,
        )
    return matrix


def get_team_drive_minutes(
    team: Team,
    field_id: int,
    matrix: Optional[TravelMatrix],
    field_by_id: Optional[Dict[int, Field]] = None,
    avg_mph: float = DEFAULT_AVG_ROAD_MPH,
    urban_overhead_min: float = DEFAULT_URBAN_OVERHEAD_MIN,
    road_circuity: float = DEFAULT_ROAD_CIRCUITY,
) -> Optional[float]:
    """Return drive minutes from a team's hotel or local home origin to `field_id`."""
    if team.is_local:
        if matrix is not None:
            try:
                return matrix.get_minutes(-int(team.id), field_id)
            except KeyError:
                pass
        if (
            team.home_lat is not None
            and team.home_lng is not None
            and field_by_id
            and field_id in field_by_id
        ):
            field = field_by_id[field_id]
            if field.lat is not None and field.lng is not None:
                dist_miles = _road_miles_between(
                    team.home_lat,
                    team.home_lng,
                    field.lat,
                    field.lng,
                    road_circuity=road_circuity,
                )
                return estimate_drive_minutes(
                    dist_miles,
                    avg_mph=avg_mph,
                    urban_overhead_min=urban_overhead_min,
                )
    if team.hotel_id is not None and matrix is not None:
        try:
            return matrix.get_minutes(team.hotel_id, field_id)
        except KeyError:
            return None
    return None


def ensure_travel_matrix(data: TournamentData) -> Optional[TravelMatrix]:
    """Return `data.travel_matrix` or build it offline when all coordinates exist."""
    if data.travel_matrix is not None:
        if data.teams and data.fields:
            missing_local = [
                t
                for t in data.teams
                if t.is_local and t.home_lat is not None and t.home_lng is not None
            ]
            if missing_local and all(f.lat is not None and f.lng is not None for f in data.fields):
                _populate_local_team_entries(data.travel_matrix, missing_local, data.fields)
        return data.travel_matrix
    if data.hotels and data.fields:
        if all(h.lat is not None and h.lng is not None for h in data.hotels) and all(
            f.lat is not None and f.lng is not None for f in data.fields
        ):
            return build_travel_matrix(data.hotels, data.fields, teams=data.teams)
    return None


def save_travel_matrix(matrix: TravelMatrix, path: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        json.dump(matrix.to_dict(), handle, indent=2)


def load_travel_matrix(path: str) -> TravelMatrix:
    with Path(path).open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return TravelMatrix.from_dict(payload)
