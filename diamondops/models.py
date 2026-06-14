from dataclasses import dataclass
from typing import Optional

@dataclass
class Hotel:
    id: int
    name: str
    address: str
    lat: Optional[float] = None
    lng: Optional[float] = None

@dataclass
class Team:
    id: int
    name: str
    seed: int
    hotel_id: int

@dataclass
class Field:
    id: int
    name: str
    address: str
    active: bool = True
    lat: Optional[float] = None
    lng: Optional[float] = None