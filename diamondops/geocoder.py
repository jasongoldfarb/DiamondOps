from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional, Tuple

from geopy.geocoders import Nominatim


@lru_cache(maxsize=1)
def _get_geolocator() -> Nominatim:
    return Nominatim(user_agent="diamondops")


def _load_cache(cache_path: Optional[str]) -> Dict[str, Tuple[float, float]]:
    if not cache_path:
        return {}
    path = Path(cache_path)
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        raw = json.load(handle)
    return {str(k): (float(v[0]), float(v[1])) for k, v in raw.items()}


def _save_cache(cache_path: Optional[str], cache: Dict[str, Tuple[float, float]]) -> None:
    if not cache_path:
        return
    path = Path(cache_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    serializable = {k: [v[0], v[1]] for k, v in sorted(cache.items())}
    with path.open("w", encoding="utf-8") as handle:
        json.dump(serializable, handle, indent=2)


def geocode_address(address: str, cache_path: Optional[str] = None) -> Tuple[float, float]:
    """Geocode an address, reading/writing a local JSON cache when provided."""
    key = address.strip()
    cache = _load_cache(cache_path)
    if key in cache:
        return cache[key]

    location = _get_geolocator().geocode(key)
    if not location:
        raise ValueError(f"Unable to geocode: {address}")
    coords = (float(location.latitude), float(location.longitude))
    if cache_path:
        cache[key] = coords
        _save_cache(cache_path, cache)
    return coords
