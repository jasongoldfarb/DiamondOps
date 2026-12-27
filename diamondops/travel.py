from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from haversine import Unit, haversine

from diamondops.models import Field, Hotel, TournamentData, TravelEntry, TravelMatrix


def travel_miles(hotel: Hotel, field: Field) -> float:
    """Compute great-circle distance in miles between a hotel and a field."""
    if hotel.lat is None or hotel.lng is None:
        raise ValueError(f"Hotel '{hotel.name}' (id={hotel.id}) is missing lat/lng coordinates")
    if field.lat is None or field.lng is None:
        raise ValueError(f"Field '{field.name}' (id={field.id}) is missing lat/lng coordinates")
    return round(
        float(haversine((hotel.lat, hotel.lng), (field.lat, field.lng), unit=Unit.MILES)),
        2,
    )


def estimate_drive_minutes(
    distance_miles: float,
    avg_mph: float = 28.0,
    urban_overhead_min: float = 4.0,
) -> float:
    """Estimate metro drive time in minutes from straight-line miles."""
    if avg_mph <= 0:
        raise ValueError("avg_mph must be positive")
    return round(urban_overhead_min + (distance_miles / avg_mph) * 60.0, 1)


def build_travel_matrix(
    hotels: List[Hotel],
    fields: List[Field],
    avg_mph: float = 28.0,
    urban_overhead_min: float = 4.0,
    overrides: Optional[Dict[Tuple[int, int], Tuple[float, float]]] = None,
) -> TravelMatrix:
    """Batch-build an offline hotel x field travel matrix."""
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
                dist_miles = travel_miles(hotel, field)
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
    return matrix


def ensure_travel_matrix(data: TournamentData) -> Optional[TravelMatrix]:
    """Return `data.travel_matrix` or build it offline when all coordinates exist."""
    if data.travel_matrix is not None:
        return data.travel_matrix
    if data.hotels and data.fields:
        if all(h.lat is not None and h.lng is not None for h in data.hotels) and all(
            f.lat is not None and f.lng is not None for f in data.fields
        ):
            return build_travel_matrix(data.hotels, data.fields)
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
