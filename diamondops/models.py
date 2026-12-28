from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class Hotel:
    id: int
    name: str
    address: str
    lat: Optional[float] = None
    lng: Optional[float] = None
    block_code: Optional[str] = None
    rooms_blocked: int = 0


@dataclass
class Field:
    id: int
    name: str
    address: str
    active: bool = True
    lat: Optional[float] = None
    lng: Optional[float] = None
    complex: str = ""
    surface: str = "grass"
    status: str = "open"
    has_lights: bool = True
    curfew_hour: int = 22
    allowed_divisions: List[str] = field(default_factory=lambda: ["15U"])

    @property
    def is_available(self) -> bool:
        return bool(self.active) and self.status.strip().lower() == "open"


@dataclass
class Team:
    id: int
    name: str
    seed: int
    hotel_id: Optional[int] = None
    division: str = "15U"
    pool: Optional[str] = None
    organization: Optional[str] = None
    head_coach: Optional[str] = None
    status: str = "active"
    withdrawn_at: Optional[str] = None
    withdrawal_reason: Optional[str] = None
    is_local: bool = False
    home_address: Optional[str] = None
    home_lat: Optional[float] = None
    home_lng: Optional[float] = None

    @property
    def is_active(self) -> bool:
        return self.status.strip().lower() == "active"


@dataclass
class Umpire:
    id: int
    name: str
    home_complex: Optional[str] = None
    available: bool = True
    certified_divisions: List[str] = field(default_factory=lambda: ["15U"])


@dataclass
class GameResult:
    team1_score: Optional[int] = None
    team2_score: Optional[int] = None
    innings_played: Optional[float] = None
    winner_id: Optional[int] = None
    loser_id: Optional[int] = None
    is_forfeit: bool = False
    is_tie: bool = False
    rain_shortened: bool = False


@dataclass
class Game:
    id: int
    round: str
    division: str = "15U"
    pool: Optional[str] = None
    field_id: Optional[int] = None
    start_time: Optional[str] = None
    original_start_time: Optional[str] = None
    duration_minutes: int = 105
    team1_id: Optional[int] = None
    team2_id: Optional[int] = None
    team1_placeholder: Optional[str] = None
    team2_placeholder: Optional[str] = None
    umpire_ids: List[int] = field(default_factory=list)
    status: str = "scheduled"
    result: Optional[GameResult] = None
    feeder_game1_id: Optional[int] = None
    feeder_game2_id: Optional[int] = None


@dataclass
class SeedingPolicy:
    tiebreaker_order: Tuple[str, ...] = (
        "points_or_win_pct",
        "head_to_head",
        "runs_allowed_per_inning",
        "capped_run_diff",
        "runs_scored_per_game",
        "pre_seed",
    )
    ranking_metric: str = "win_pct"  # "win_pct" or "points"
    win_points: int = 2
    tie_points: int = 1
    loss_points: int = 0
    revert_to_head_to_head: bool = True
    run_diff_cap: int = 8
    forfeit_policy: str = "forfeit_wl_only"  # "forfeit_wl_only", "void_withdrawn", "forfeit_full"
    forfeit_win_score: int = 7
    forfeit_loss_score: int = 0
    pool_winners_seed_first: bool = True
    avoid_same_org_in_pool: bool = True
    avoid_same_coach_in_pool: bool = True
    regulation_innings: float = 7.0


@dataclass
class TournamentConfig:
    name: str = "DiamondOps Tournament"
    location: str = "Omaha, NE"
    dates: List[str] = field(default_factory=list)
    divisions: List[str] = field(default_factory=lambda: ["15U"])
    pool_games_guarantee: int = 3
    bracket_size: int = 8
    min_game_length: int = 75
    max_game_length: int = 105
    buffer_minutes: int = 30
    start_hour: float = 8.0
    end_hour: float = 21.0
    unlit_curfew_hour: float = 20.5
    prime_start_hour: int = 10
    prime_end_hour: int = 18
    freeze_horizon_minutes: int = 60
    seeding_policy: SeedingPolicy = field(default_factory=SeedingPolicy)


@dataclass
class TravelEntry:
    hotel_id: int
    field_id: int
    distance_miles: float
    drive_minutes: float


class TravelMatrix:
    """Offline hotel x field distance and drive-time lookup table."""

    def __init__(self, entries: Optional[List[TravelEntry]] = None) -> None:
        self._entries: Dict[Tuple[int, int], TravelEntry] = {}
        if entries:
            for entry in entries:
                self._entries[(int(entry.hotel_id), int(entry.field_id))] = entry

    def set(self, entry: TravelEntry) -> None:
        self._entries[(int(entry.hotel_id), int(entry.field_id))] = entry

    def get(self, hotel_id: int, field_id: int) -> TravelEntry:
        key = (int(hotel_id), int(field_id))
        if key not in self._entries:
            raise KeyError(f"TravelMatrix missing entry for hotel_id={hotel_id}, field_id={field_id}")
        return self._entries[key]

    def get_miles(self, hotel_id: int, field_id: int) -> float:
        return self.get(hotel_id, field_id).distance_miles

    def get_minutes(self, hotel_id: int, field_id: int) -> float:
        return self.get(hotel_id, field_id).drive_minutes

    def entries(self) -> List[TravelEntry]:
        return [self._entries[k] for k in sorted(self._entries)]

    def __len__(self) -> int:
        return len(self._entries)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entries": [
                {
                    "hotel_id": e.hotel_id,
                    "field_id": e.field_id,
                    "distance_miles": e.distance_miles,
                    "drive_minutes": e.drive_minutes,
                }
                for e in self.entries()
            ]
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "TravelMatrix":
        raw_entries = payload.get("entries", []) if isinstance(payload, dict) else []
        entries = [
            TravelEntry(
                hotel_id=int(item["hotel_id"]),
                field_id=int(item["field_id"]),
                distance_miles=float(item["distance_miles"]),
                drive_minutes=float(item["drive_minutes"]),
            )
            for item in raw_entries
        ]
        return cls(entries)


@dataclass
class ValidationIssue:
    severity: str  # "error" or "warning"
    code: str
    message: str
    entity_ids: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TournamentData:
    config: TournamentConfig
    hotels: List[Hotel]
    fields: List[Field]
    teams: List[Team]
    schedule: List[Game] = field(default_factory=list)
    umpires: List[Umpire] = field(default_factory=list)
    travel_matrix: Optional[TravelMatrix] = None
    extra_reports: Dict[str, Any] = field(default_factory=dict)
