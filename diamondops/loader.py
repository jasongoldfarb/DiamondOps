from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from diamondops.models import (
    Field,
    Game,
    GameResult,
    Hotel,
    SeedingPolicy,
    Team,
    TournamentConfig,
    TournamentData,
    TravelMatrix,
    Umpire,
)

EXTRA_REPORT_FILES = (
    "weather_advisory.json",
    "flooding_report.json",
    "dropout_report.json",
    "scenario_notes.json",
)


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _parse_hotel(raw: Dict[str, Any]) -> Hotel:
    return Hotel(
        id=int(raw["id"]),
        name=str(raw["name"]),
        address=str(raw.get("address", "")),
        lat=float(raw["lat"]) if raw.get("lat") is not None else None,
        lng=float(raw["lng"]) if raw.get("lng") is not None else None,
        block_code=raw.get("block_code"),
        rooms_blocked=int(raw.get("rooms_blocked", 0) or 0),
    )


def _parse_field(raw: Dict[str, Any], default_divisions: List[str]) -> Field:
    status = str(raw.get("status", "open"))
    if "active" in raw and raw["active"] is not None:
        active = bool(raw["active"])
    else:
        active = status.strip().lower() == "open"

    allowed = raw.get("allowed_divisions")
    if allowed is None:
        allowed_divisions = list(default_divisions) if default_divisions else ["15U"]
    else:
        allowed_divisions = [str(d) for d in allowed]

    raw_name = str(raw["name"])
    complex_name = str(raw.get("complex", ""))
    if not complex_name and " - " in raw_name:
        complex_name = raw_name.split(" - ", 1)[0].strip()

    return Field(
        id=int(raw["id"]),
        name=raw_name,
        address=str(raw.get("address", "")),
        active=active,
        lat=float(raw["lat"]) if raw.get("lat") is not None else None,
        lng=float(raw["lng"]) if raw.get("lng") is not None else None,
        complex=complex_name,
        surface=str(raw.get("surface", "grass")),
        status=status,
        has_lights=bool(raw.get("has_lights", True)),
        curfew_hour=int(raw.get("curfew_hour", 22 if raw.get("has_lights", True) else 20)),
        allowed_divisions=allowed_divisions,
    )


def _parse_team(raw: Dict[str, Any], default_division: str) -> Team:
    raw_hotel_id = raw.get("hotel_id")
    return Team(
        id=int(raw["id"]),
        name=str(raw["name"]),
        seed=int(raw["seed"]),
        hotel_id=int(raw_hotel_id) if raw_hotel_id is not None else None,
        division=str(raw.get("division", default_division)),
        pool=str(raw["pool"]) if raw.get("pool") is not None else None,
        organization=str(raw["organization"]) if raw.get("organization") is not None else None,
        head_coach=str(raw["head_coach"]) if raw.get("head_coach") is not None else None,
        status=str(raw.get("status", "active")),
        withdrawn_at=raw.get("withdrawn_at"),
        withdrawal_reason=raw.get("withdrawal_reason"),
        is_local=bool(raw.get("is_local", False)),
        home_address=str(raw["home_address"]) if raw.get("home_address") is not None else None,
        home_lat=float(raw["home_lat"]) if raw.get("home_lat") is not None else None,
        home_lng=float(raw["home_lng"]) if raw.get("home_lng") is not None else None,
    )


def _parse_umpire(raw: Dict[str, Any], default_divisions: List[str]) -> Umpire:
    certs = raw.get("certified_divisions")
    return Umpire(
        id=int(raw["id"]),
        name=str(raw["name"]),
        home_complex=raw.get("home_complex"),
        available=bool(raw.get("available", True)),
        certified_divisions=[str(d) for d in certs] if certs is not None else list(default_divisions),
    )


def _parse_result(raw: Optional[Dict[str, Any]], status: str) -> Optional[GameResult]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return None
    is_forfeit = bool(raw.get("is_forfeit", False)) or status.strip().lower() == "forfeit"
    t1 = raw.get("team1_score")
    t2 = raw.get("team2_score")
    is_tie = bool(raw.get("is_tie", False))
    if not is_tie and t1 is not None and t2 is not None and t1 == t2 and not is_forfeit:
        is_tie = True
    return GameResult(
        team1_score=int(t1) if t1 is not None else None,
        team2_score=int(t2) if t2 is not None else None,
        innings_played=float(raw["innings_played"]) if raw.get("innings_played") is not None else None,
        winner_id=int(raw["winner_id"]) if raw.get("winner_id") is not None else None,
        loser_id=int(raw["loser_id"]) if raw.get("loser_id") is not None else None,
        is_forfeit=is_forfeit,
        is_tie=is_tie,
        rain_shortened=bool(raw.get("rain_shortened", False)),
    )


def _parse_game(
    raw: Dict[str, Any],
    team_by_id: Dict[int, Team],
    all_divisions: List[str],
    default_duration: int,
) -> Game:
    status = str(raw.get("status", "scheduled"))
    team1_id = int(raw["team1_id"]) if raw.get("team1_id") is not None else None
    team2_id = int(raw["team2_id"]) if raw.get("team2_id") is not None else None

    explicit_division = raw.get("division")
    if explicit_division is not None:
        division = str(explicit_division)
    else:
        t1 = team_by_id.get(team1_id) if team1_id is not None else None
        t2 = team_by_id.get(team2_id) if team2_id is not None else None
        if t1 and t2 and t1.division == t2.division:
            division = t1.division
        elif t1 and not t2:
            division = t1.division
        elif t2 and not t1:
            division = t2.division
        elif t1 and t2 and t1.division != t2.division:
            # Preserve the mismatch cleanly so validator flags DIVISION_MISMATCH
            division = f"{t1.division}/{t2.division}"
        elif len(all_divisions) == 1:
            division = all_divisions[0]
        else:
            # Unscoped placeholder game in a multi-division tournament
            division = ""

    umpire_ids = [int(uid) for uid in (raw.get("umpire_ids") or [])]
    return Game(
        id=int(raw["id"]),
        round=str(raw.get("round", "pool_play")),
        division=division,
        pool=str(raw["pool"]) if raw.get("pool") is not None else None,
        field_id=int(raw["field_id"]) if raw.get("field_id") is not None else None,
        start_time=raw.get("start_time"),
        original_start_time=raw.get("original_start_time"),
        duration_minutes=int(raw.get("duration_minutes", default_duration)),
        team1_id=team1_id,
        team2_id=team2_id,
        team1_placeholder=raw.get("team1_placeholder"),
        team2_placeholder=raw.get("team2_placeholder"),
        umpire_ids=umpire_ids,
        status=status,
        result=_parse_result(raw.get("result"), status=status),
        feeder_game1_id=int(raw["feeder_game1_id"]) if raw.get("feeder_game1_id") is not None else None,
        feeder_game2_id=int(raw["feeder_game2_id"]) if raw.get("feeder_game2_id") is not None else None,
    )


def _parse_policy(raw: Optional[Dict[str, Any]]) -> SeedingPolicy:
    if not raw:
        return SeedingPolicy()
    default = SeedingPolicy()
    order = raw.get("tiebreaker_order")
    return SeedingPolicy(
        tiebreaker_order=tuple(str(x) for x in order) if order else default.tiebreaker_order,
        ranking_metric=str(raw.get("ranking_metric", default.ranking_metric)),
        win_points=int(raw.get("win_points", default.win_points)),
        tie_points=int(raw.get("tie_points", default.tie_points)),
        loss_points=int(raw.get("loss_points", default.loss_points)),
        revert_to_head_to_head=bool(raw.get("revert_to_head_to_head", default.revert_to_head_to_head)),
        run_diff_cap=int(raw.get("run_diff_cap", default.run_diff_cap)),
        forfeit_policy=str(raw.get("forfeit_policy", default.forfeit_policy)),
        forfeit_win_score=int(raw.get("forfeit_win_score", default.forfeit_win_score)),
        forfeit_loss_score=int(raw.get("forfeit_loss_score", default.forfeit_loss_score)),
        pool_winners_seed_first=bool(raw.get("pool_winners_seed_first", default.pool_winners_seed_first)),
        avoid_same_org_in_pool=bool(raw.get("avoid_same_org_in_pool", default.avoid_same_org_in_pool)),
        avoid_same_coach_in_pool=bool(raw.get("avoid_same_coach_in_pool", default.avoid_same_coach_in_pool)),
        regulation_innings=float(raw.get("regulation_innings", default.regulation_innings)),
    )


def _parse_config(info: Optional[Dict[str, Any]], team_divisions: List[str], name_fallback: str) -> TournamentConfig:
    if not info:
        divs = sorted(set(team_divisions)) if team_divisions else ["15U"]
        return TournamentConfig(name=name_fallback, location="Omaha, NE", divisions=divs)

    raw_divs = info.get("divisions")
    divisions = [str(d) for d in raw_divs] if raw_divs else (sorted(set(team_divisions)) if team_divisions else ["15U"])
    return TournamentConfig(
        name=str(info.get("name", name_fallback)),
        location=str(info.get("location", "Omaha, NE")),
        dates=[str(d) for d in (info.get("dates") or [])],
        divisions=divisions,
        pool_games_guarantee=int(info.get("pool_games_guarantee", 3)),
        bracket_size=int(info.get("bracket_size", 8)),
        min_game_length=int(info.get("min_game_length", 75)),
        max_game_length=int(info.get("max_game_length", 105)),
        buffer_minutes=int(info.get("buffer_minutes", 30)),
        start_hour=float(info.get("start_hour", 8.0)),
        end_hour=float(info.get("end_hour", 21.0)),
        unlit_curfew_hour=float(info.get("unlit_curfew_hour", 20.5)),
        prime_start_hour=int(info.get("prime_start_hour", 10)),
        prime_end_hour=int(info.get("prime_end_hour", 18)),
        freeze_horizon_minutes=int(info.get("freeze_horizon_minutes", 60)),
        seeding_policy=_parse_policy(info.get("seeding_policy")),
    )


def load_tournament(data_dir: str) -> TournamentData:
    """Load a tournament dataset directory (v4 scenario or legacy layout)."""
    root = Path(data_dir)
    if not root.exists():
        raise FileNotFoundError(f"Tournament directory not found: {data_dir}")

    info_path = root / "tournament_info.json"
    info_raw = _read_json(info_path) if info_path.exists() else None

    teams_raw = _read_json(root / "teams.json")
    default_div = "15U"
    if info_raw and info_raw.get("divisions"):
        default_div = str(info_raw["divisions"][0])
    teams = [_parse_team(x, default_division=default_div) for x in teams_raw]
    team_divisions = sorted({t.division for t in teams})

    config = _parse_config(info_raw, team_divisions, name_fallback=root.name)
    all_divisions = sorted(set(config.divisions) | set(team_divisions))

    hotels_raw = _read_json(root / "hotels.json")
    hotels = [_parse_hotel(x) for x in hotels_raw]

    fields_raw = _read_json(root / "fields.json")
    fields = [_parse_field(x, default_divisions=all_divisions) for x in fields_raw]

    team_by_id = {t.id: t for t in teams}
    schedule_path = root / "schedule.json"
    schedule: List[Game] = []
    if schedule_path.exists():
        schedule_raw = _read_json(schedule_path)
        schedule = [
            _parse_game(
                x,
                team_by_id=team_by_id,
                all_divisions=all_divisions,
                default_duration=config.max_game_length,
            )
            for x in schedule_raw
        ]

    umpires_path = root / "umpires.json"
    umpires: List[Umpire] = []
    if umpires_path.exists():
        umpires = [_parse_umpire(x, default_divisions=all_divisions) for x in _read_json(umpires_path)]

    matrix_path = root / "travel_matrix.json"
    travel_matrix: Optional[TravelMatrix] = None
    if matrix_path.exists():
        travel_matrix = TravelMatrix.from_dict(_read_json(matrix_path))

    extra_reports: Dict[str, Any] = {}
    for fname in EXTRA_REPORT_FILES:
        fpath = root / fname
        if fpath.exists():
            extra_reports[fname.replace(".json", "")] = _read_json(fpath)

    return TournamentData(
        config=config,
        hotels=hotels,
        fields=fields,
        teams=teams,
        schedule=schedule,
        umpires=umpires,
        travel_matrix=travel_matrix,
        extra_reports=extra_reports,
    )
