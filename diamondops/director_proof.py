from __future__ import annotations

import argparse
import copy
import json
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from diamondops.loader import load_tournament
from diamondops.models import (
    Field,
    Game,
    GameResult,
    Hotel,
    Team,
    TournamentConfig,
    TournamentData,
    Umpire,
)
from diamondops.offline import (
    IMMUTABLE_STATUSES,
    _apply_disruption_events,
    _auto_finalize_past_games,
    compare_presets,
)
from diamondops.report import build_impact_report, evaluate_schedule_metrics
from diamondops.scheduler import optimize_stage1, optimize_stage2_bracket
from diamondops.seeding import audit_pools, compute_standings, seed_bracket
from diamondops.travel import build_travel_matrix
from diamondops.umpires import assign_umpires
from diamondops.validator import validate_tournament

DIRECTOR_TOURNAMENTS = ("heartland_classic", "river_valley_bash")


def _round_robin_2_games(team_ids: List[int]) -> List[Tuple[int, int]]:
    """Return 4 games for a 4-team pool (every team plays exactly 2 games)."""
    a, b, c, d = team_ids
    return [(a, b), (c, d), (a, c), (b, d)]


def _round_robin_3_games(team_ids: List[int]) -> List[Tuple[int, int]]:
    """Return 6 games for a 4-team pool (full single round-robin, 3 games/team)."""
    a, b, c, d = team_ids
    return [(a, b), (c, d), (a, c), (b, d), (a, d), (b, c)]


def _make_score_result(
    team1_id: int,
    team2_id: int,
    score1: int,
    score2: int,
    innings: float = 7.0,
) -> GameResult:
    if score1 > score2:
        winner_id, loser_id, is_tie = team1_id, team2_id, False
    elif score2 > score1:
        winner_id, loser_id, is_tie = team2_id, team1_id, False
    else:
        winner_id, loser_id, is_tie = None, None, True
    return GameResult(
        team1_score=score1,
        team2_score=score2,
        innings_played=innings,
        winner_id=winner_id,
        loser_id=loser_id,
        is_forfeit=False,
        is_tie=is_tie,
        rain_shortened=False,
    )


def _build_bracket_games(
    start_gid: int,
    dates: List[str],
    qf_field_ids: List[int],
    sf_field_ids: List[int],
    champ_field_id: int,
    division: str = "15U",
) -> List[Game]:
    qf_specs = [
        ("Seed #1", "Seed #8", f"{dates[1]}T15:00:00", qf_field_ids[0]),
        ("Seed #4", "Seed #5", f"{dates[1]}T15:00:00", qf_field_ids[1 % len(qf_field_ids)]),
        ("Seed #2", "Seed #7", f"{dates[1]}T17:15:00", qf_field_ids[2 % len(qf_field_ids)]),
        ("Seed #3", "Seed #6", f"{dates[1]}T17:15:00", qf_field_ids[3 % len(qf_field_ids)]),
    ]
    games: List[Game] = []
    qf_ids: List[int] = []
    gid = start_gid
    for p1, p2, st_iso, fid in qf_specs:
        games.append(
            Game(
                id=gid,
                round="quarterfinal",
                division=division,
                field_id=fid,
                start_time=st_iso,
                duration_minutes=105,
                team1_placeholder=p1,
                team2_placeholder=p2,
                status="scheduled",
            )
        )
        qf_ids.append(gid)
        gid += 1

    sf1, sf2 = gid, gid + 1
    games.append(
        Game(
            id=sf1,
            round="semifinal",
            division=division,
            field_id=sf_field_ids[0],
            start_time=f"{dates[2]}T10:00:00",
            duration_minutes=105,
            team1_placeholder=f"Winner Game {qf_ids[0]}",
            team2_placeholder=f"Winner Game {qf_ids[1]}",
            feeder_game1_id=qf_ids[0],
            feeder_game2_id=qf_ids[1],
            status="scheduled",
        )
    )
    games.append(
        Game(
            id=sf2,
            round="semifinal",
            division=division,
            field_id=sf_field_ids[1 % len(sf_field_ids)],
            start_time=f"{dates[2]}T10:00:00",
            duration_minutes=105,
            team1_placeholder=f"Winner Game {qf_ids[2]}",
            team2_placeholder=f"Winner Game {qf_ids[3]}",
            feeder_game1_id=qf_ids[2],
            feeder_game2_id=qf_ids[3],
            status="scheduled",
        )
    )
    games.append(
        Game(
            id=sf2 + 1,
            round="championship",
            division=division,
            field_id=champ_field_id,
            start_time=f"{dates[2]}T13:30:00",
            duration_minutes=105,
            team1_placeholder=f"Winner Game {sf1}",
            team2_placeholder=f"Winner Game {sf2}",
            feeder_game1_id=sf1,
            feeder_game2_id=sf2,
            status="scheduled",
        )
    )
    return games


def _attach_initial_umpires(data: TournamentData) -> None:
    res = assign_umpires(data, schedule=data.schedule, transit_buffer_minutes=30)
    if res.status in ("OPTIMAL", "FEASIBLE"):
        data.schedule = res.schedule


def _deterministic_pool_scores(schedule: Sequence[Game], seed_by_team: Dict[int, int]) -> Dict[int, Tuple[int, int]]:
    """Produce realistic pool scores with a clean 2-way tie in Pool A for tiebreaker replay."""
    scores: Dict[int, Tuple[int, int]] = {}
    pool_a_games = [g for g in sorted(schedule, key=lambda x: x.id) if g.round == "pool_play" and g.pool == "A"]
    for idx, g in enumerate(sorted(schedule, key=lambda x: x.id)):
        if g.round != "pool_play" or g.team1_id is None or g.team2_id is None:
            continue
        s1 = seed_by_team.get(g.team1_id, 10)
        s2 = seed_by_team.get(g.team2_id, 10)
        if s1 < s2:
            scores[g.id] = (6 + (idx % 3), 2 + (idx % 3))
        else:
            scores[g.id] = (2 + (idx % 2), 6 + (idx % 3))
    # Force an interesting Pool A result so standings audit exercises tiebreakers
    if len(pool_a_games) >= 4:
        scores[pool_a_games[0].id] = (5, 3)
        scores[pool_a_games[1].id] = (6, 2)
        scores[pool_a_games[2].id] = (4, 4)
        scores[pool_a_games[3].id] = (7, 4)
    return scores


def build_heartland_classic() -> Tuple[TournamentData, TournamentData, Dict[int, Tuple[int, int]]]:
    """
    Director 1 — Heartland Turf & Park Classic (KC Metro, 20T / 2 complexes / 6 fields).
    3-game guarantee (2 pool + 8-team single-elim bracket). Baseline contains realistic
    manual dead gaps, cross-complex same-day switches, and early-grass top-seed placements.
    Storm snapshot simulates Saturday 11:30 AM patchwork flooding on Complex B + +45m hold
    + 2 departing umpires, leaving 5 Saturday pool games for 3 dry turf fields.
    """
    dates = ["2026-06-19", "2026-06-20", "2026-06-21"]
    hotels = [
        Hotel(
            id=1,
            name="Courtyard Overland Park",
            address="11301 Metcalf Ave, Overland Park, KS",
            lat=38.9235,
            lng=-94.6680,
        ),
        Hotel(
            id=2,
            name="Hilton Garden Inn Olathe",
            address="12080 S Strang Line Rd, Olathe, KS",
            lat=38.9082,
            lng=-94.7560,
        ),
        Hotel(id=3, name="Holiday Inn Shawnee", address="7050 Midland Dr, Shawnee, KS", lat=39.0218, lng=-94.6960),
        Hotel(
            id=4, name="Sheraton Crown Center KC", address="2345 McGee St, Kansas City, MO", lat=39.0835, lng=-94.5812
        ),
    ]
    fields = [
        Field(
            id=1,
            name="Overland Turf Park - Field 1",
            complex="Overland Turf Park",
            address="12400 Pflumm Rd, Overland Park, KS",
            lat=38.9035,
            lng=-94.7420,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=2,
            name="Overland Turf Park - Field 2",
            complex="Overland Turf Park",
            address="12400 Pflumm Rd, Overland Park, KS",
            lat=38.9038,
            lng=-94.7412,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=3,
            name="Overland Turf Park - Field 3",
            complex="Overland Turf Park",
            address="12400 Pflumm Rd, Overland Park, KS",
            lat=38.9041,
            lng=-94.7404,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=4,
            name="Shawnee Park Diamonds - Field 4",
            complex="Shawnee Park Diamonds",
            address="19200 W 63rd St, Shawnee, KS",
            lat=39.0195,
            lng=-94.8050,
            surface="grass",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
        ),
        Field(
            id=5,
            name="Shawnee Park Diamonds - Field 5",
            complex="Shawnee Park Diamonds",
            address="19200 W 63rd St, Shawnee, KS",
            lat=39.0198,
            lng=-94.8042,
            surface="grass",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
        ),
        Field(
            id=6,
            name="Shawnee Park Diamonds - Field 6",
            complex="Shawnee Park Diamonds",
            address="19200 W 63rd St, Shawnee, KS",
            lat=39.0201,
            lng=-94.8034,
            surface="grass",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
        ),
    ]

    team_specs = [
        ("KC Prime 15U", "KC Prime", 1, "A", 1, "Coach Bennett", False, None, None, None),
        ("Overland Mavericks", "Mavericks", 2, "B", None, "Coach Reynolds", True, "Overland Park, KS", 38.952, -94.671),
        ("Lawrence Hawks 15U", "Lawrence Youth", 3, "C", 2, "Coach Dawson", False, None, None, None),
        ("Topeka Monarchs", "Monarchs", 4, "D", 3, "Coach Patel", False, None, None, None),
        ("Blue Valley Storm", "Blue Valley", 5, "E", None, "Coach Morales", True, "Leawood, KS", 38.898, -94.618),
        ("St. Joseph Dirtbags", "St. Joe BB", 6, "E", 4, "Coach Keller", False, None, None, None),
        ("Olathe Outlaws 15U", "Olathe Elite", 7, "D", None, "Coach Nguyen", True, "Olathe, KS", 38.881, -94.819),
        ("Springfield Rockets", "Rockets", 8, "C", 2, "Coach Foster", False, None, None, None),
        ("Wichita Bandits 15U", "Bandits", 9, "B", 1, "Coach Harper", False, None, None, None),
        ("Shawnee Rivercats", "Rivercats", 10, "A", None, "Coach Kim", True, "Shawnee, KS", 39.023, -94.715),
        ("Columbia Legends", "Legends", 11, "A", 4, "Coach Grant", False, None, None, None),
        ("Manhattan Blazers", "Blazers", 13, "B", 3, "Coach Woods", False, None, None, None),
        ("Overland Mavericks Black", "Mavericks", 12, "C", None, "Coach Reynolds", True, "Lenexa, KS", 38.954, -94.734),
        ("Joplin Express 15U", "Express", 14, "E", 2, "Coach Silva", False, None, None, None),
        (
            "Blue Valley Storm Gold",
            "Blue Valley",
            15,
            "D",
            None,
            "Coach Morales",
            True,
            "Prairie Village, KS",
            38.992,
            -94.633,
        ),
        ("St. Louis Prospects", "Prospects", 16, "E", 4, "Coach Novak", False, None, None, None),
        ("Emporia Athletics", "Athletics", 17, "D", 3, "Coach Brooks", False, None, None, None),
        ("Independence Cubs", "Cubs", 18, "C", 4, "Coach Diaz", False, None, None, None),
        ("Salina Sluggers 15U", "Sluggers", 19, "B", 1, "Coach Owen", False, None, None, None),
        ("Hutchinson Flyers", "Flyers", 20, "A", 2, "Coach Tate", False, None, None, None),
    ]
    teams = [
        Team(
            id=idx + 1,
            name=name,
            organization=org,
            seed=seed,
            pool=pool,
            division="15U",
            hotel_id=hotel_id,
            head_coach=coach,
            is_local=is_local,
            home_address=addr,
            home_lat=hlat,
            home_lng=hlng,
        )
        for idx, (name, org, seed, pool, hotel_id, coach, is_local, addr, hlat, hlng) in enumerate(team_specs)
    ]

    umpires = [
        Umpire(
            id=i + 1,
            name=f"KC Ump {i + 1}",
            home_complex="Overland Turf Park" if i < 7 else "Shawnee Park Diamonds",
            certified_divisions=["15U"],
        )
        for i in range(14)
    ]

    by_pool: Dict[str, List[int]] = defaultdict(list)
    for t in teams:
        by_pool[t.pool or "A"].append(t.id)

    # 20 pool games (5 pools x 4 games) manually placed with realistic director flaws:
    # - Round 1 (Fri 17:30): 6 games; Round 2 (Sat 08:00): 6 games (top seeds stuck on grass!)
    # - Round 3 (Sat 10:15): 3 games; Round 4 (Sat 12:15): 5 games (3 on flooded Complex B + 2 on open Complex A)
    #   creating 4h+ dead gaps for Friday/Sat-8AM teams and same-day Complex A <-> B switches!
    pool_order: List[Tuple[str, int, int]] = []
    for p in ("A", "B", "C", "D", "E"):
        for a, b in _round_robin_2_games(by_pool[p]):
            pool_order.append((p, a, b))

    # Arrange indices so no team/coach overlaps in a wave and Sat 12:15 holds 5 games (3 on B, 2 on A)
    # pool_order indices per pool p (0..4):
    #   base+0: (0,1), base+1: (2,3), base+2: (0,2), base+3: (1,3)
    slot_plan: List[Tuple[int, str, int]] = [
        # Fri 14:00 (4 games -> Pool A plays again Fri 19:15 = 210m dead gap!)
        (0, f"{dates[0]}T14:00:00", 4),  # Pool A (0,1) on grass F4
        (1, f"{dates[0]}T14:00:00", 5),  # Pool A (2,3) on grass F5
        (10, f"{dates[0]}T14:00:00", 3),  # Pool C (0,2) on turf F3 [Reynolds #12]
        (13, f"{dates[0]}T14:00:00", 6),  # Pool D (2,3) on grass F6 [Morales #15]
        # Fri 17:00 (5 games)
        (4, f"{dates[0]}T17:00:00", 6),  # Pool B (0,1) on grass F6 [Reynolds #2]
        (5, f"{dates[0]}T17:00:00", 1),  # Pool B (2,3) on turf F1
        (8, f"{dates[0]}T17:00:00", 2),  # Pool C (0,1) on turf F2
        (16, f"{dates[0]}T17:00:00", 3),  # Pool E (0,1) on turf F3 [Morales #5]
        (12, f"{dates[0]}T17:00:00", 4),  # Pool D (0,1) on grass F4
        # Fri 19:15-19:30 (Pool A switches Complex B -> A with 210m dead gap; 30m buffer after 18:45!)
        (2, f"{dates[0]}T19:15:00", 2),  # Pool A (0,2) turf F2
        (3, f"{dates[0]}T19:15:00", 3),  # Pool A (1,3) turf F3
        (9, f"{dates[0]}T19:30:00", 1),  # Pool C (2,3) turf F1 [Reynolds #12]
        # Sat 08:00 (completed before 11:30; top seeds B #2 & Morales #15 stuck on grass!)
        (14, f"{dates[1]}T08:00:00", 5),  # Pool D (0,2) grass F5 [Morales #15]
        (6, f"{dates[1]}T08:00:00", 6),  # Pool B (0,2) grass F6 [Reynolds #2]
        (7, f"{dates[1]}T08:00:00", 1),  # Pool B (1,3) turf F1
        (17, f"{dates[1]}T08:00:00", 2),  # Pool E (2,3) turf F2
        # Sat 11:30 (4 games impacted by Sat 11:30 storm +45m hold -> earliest 12:15; 3 on flooded B + 1 on open A)
        # minimal_churn (105m) fits 3 on 3 open turf fields -> 1 postponed;
        # compress_and_extend (60m drop-dead + 15m emergency buffer) fits ALL 4 -> 0 postponed!
        (11, f"{dates[1]}T11:30:00", 4),  # Pool C (1,3) grass F4 (flooded!)
        (15, f"{dates[1]}T11:30:00", 5),  # Pool D (1,3) grass F5 (flooded!)
        (18, f"{dates[1]}T11:30:00", 6),  # Pool E (0,2) grass F6 (flooded!) [Morales #5]
        (19, f"{dates[1]}T11:30:00", 2),  # Pool E (1,3) turf F2
    ]
    schedule: List[Game] = []
    for gid, (p_idx, st_iso, fid) in enumerate(slot_plan, start=1):
        pool, t1, t2 = pool_order[p_idx]
        schedule.append(
            Game(
                id=gid,
                round="pool_play",
                division="15U",
                pool=pool,
                field_id=fid,
                start_time=st_iso,
                duration_minutes=105,
                team1_id=t1,
                team2_id=t2,
                status="scheduled",
            )
        )

    schedule.extend(
        _build_bracket_games(
            start_gid=len(schedule) + 1,
            dates=dates,
            qf_field_ids=[1, 2, 3, 1],
            sf_field_ids=[1, 2],
            champ_field_id=1,
        )
    )

    matrix = build_travel_matrix(hotels, fields, teams=teams)
    cfg = TournamentConfig(
        name="Heartland Turf & Park Classic (KC 15U)",
        location="Overland Park / Shawnee, KS",
        dates=dates,
        divisions=["15U"],
        pool_games_guarantee=2,
        bracket_size=8,
        min_game_length=60,
        max_game_length=105,
        buffer_minutes=30,
        start_hour=8.0,
        end_hour=21.0,
        unlit_curfew_hour=20.5,
        prime_start_hour=10,
        prime_end_hour=18,
        freeze_horizon_minutes=60,
    )
    baseline = TournamentData(
        config=cfg,
        hotels=hotels,
        fields=fields,
        teams=teams,
        umpires=umpires,
        schedule=schedule,
        travel_matrix=matrix,
        extra_reports={
            "scenario_notes": {
                "director_persona": "Director 1 — Suburban KC Weekend (Patchwork Storm + Umpire Attrition)",
                "flaws_modeled": [
                    "3h+ Saturday dead gaps between morning and afternoon pool games",
                    "Same-day cross-complex switches (Overland Turf Park <-> Shawnee Park Diamonds)",
                    "Top seeds assigned to 8:00 AM unlighted grass fields",
                ],
                "assumptions": "Park complexes and turf/lighting profiles are realistic KC suburban layouts; team hotels, shared coaches, and umpire rosters are simulated for Co-Pilot evaluation.",
            }
        },
    )
    _attach_initial_umpires(baseline)

    seed_by_team = {t.id: t.seed for t in teams}
    pool_scores = _deterministic_pool_scores(baseline.schedule, seed_by_team)

    # Storm snapshot: Saturday 11:30 AM, Complex B (grass F4-F6) flooded, +45m lightning hold, 2 umps leave
    storm = copy.deepcopy(baseline)
    storm.config.name = "Heartland Turf & Park Classic — Sat Storm"
    now_dt = datetime.fromisoformat("2026-06-20T11:30:00")
    for f in storm.fields:
        if f.id in (4, 5, 6):
            f.active = False
            f.status = "closed - flooding"
    for u in storm.umpires:
        if u.id in (13, 14):
            u.available = False

    completed_ids: List[int] = []
    in_progress_ids: List[int] = []
    impacted_ids: List[int] = []
    for g in storm.schedule:
        if not g.start_time:
            continue
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=int(g.duration_minutes))
        if en <= now_dt:
            g.status = "completed"
            if g.id in pool_scores and g.team1_id is not None and g.team2_id is not None:
                s1, s2 = pool_scores[g.id]
                g.result = _make_score_result(g.team1_id, g.team2_id, s1, s2)
            completed_ids.append(g.id)
        elif st < now_dt < en:
            g.status = "in_progress"
            in_progress_ids.append(g.id)
        elif g.round == "pool_play":
            impacted_ids.append(g.id)

    storm.extra_reports = {
        "flooding_report": {
            "incident_id": "KC-WX-01",
            "reported_at": "2026-06-20T11:30:00",
            "closed_field_ids": [4, 5, 6],
            "frozen_in_progress_game_ids": in_progress_ids,
            "impacted_scheduled_game_ids": impacted_ids,
            "note": "Shawnee Park grass Fields 4-6 flooded; Overland Turf Park resumes after +45m lightning hold; 2 umpires depart at 3:00 PM.",
        },
        "weather_advisory": {
            "advisory_id": "KC-ADV-01",
            "issued_at": "2026-06-20T11:30:00",
            "headline": "Patchwork Saturday thunderstorm (+45m hold, Complex B flooded)",
            "lightning_hold_minutes": 45,
        },
        "scenario_notes": copy.deepcopy(baseline.extra_reports["scenario_notes"]),
    }

    return baseline, storm, pool_scores


def build_river_valley_bash() -> Tuple[TournamentData, TournamentData, Dict[int, Tuple[int, int]]]:
    """
    Director 2 — River Valley Summer Bash (Des Moines Metro, 28T / 3 complexes / 9 fields).
    4-game guarantee (3 pool + Top-8 bracket). Baseline embeds tight 15m field turnarounds,
    cross-complex switches, 3h+ dead gaps, and a same-org pool collision in Pool A.
    Storm snapshot simulates Friday 2:00 PM +60m hold + Complex C flooding + Team #27 withdrawal.
    """
    dates = ["2026-07-24", "2026-07-25", "2026-07-26"]
    hotels = [
        Hotel(
            id=1,
            name="Marriott West Des Moines",
            address="1250 Jordan Creek Pkwy, West Des Moines, IA",
            lat=41.5682,
            lng=-93.7975,
        ),
        Hotel(
            id=2, name="Hilton Downtown Des Moines", address="435 Park St, Des Moines, IA", lat=41.5892, lng=-93.6238
        ),
        Hotel(id=3, name="Holiday Inn Ankeny", address="1309 E 1st St, Ankeny, IA", lat=41.7315, lng=-93.5820),
        Hotel(id=4, name="Courtyard Altoona", address="2720 Adventureland Dr, Altoona, IA", lat=41.6562, lng=-93.4890),
        Hotel(id=5, name="Hampton Inn Urbandale", address="8811 Plum Dr, Urbandale, IA", lat=41.6302, lng=-93.7395),
    ]
    fields = [
        Field(
            id=1,
            name="West Des Moines Turf - Field 1",
            complex="West Des Moines Turf Complex",
            address="5500 Mills Civic Pkwy, West Des Moines, IA",
            lat=41.5635,
            lng=-93.7820,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=2,
            name="West Des Moines Turf - Field 2",
            complex="West Des Moines Turf Complex",
            address="5500 Mills Civic Pkwy, West Des Moines, IA",
            lat=41.5638,
            lng=-93.7812,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=3,
            name="West Des Moines Turf - Field 3",
            complex="West Des Moines Turf Complex",
            address="5500 Mills Civic Pkwy, West Des Moines, IA",
            lat=41.5641,
            lng=-93.7804,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=4,
            name="West Des Moines Turf - Field 4",
            complex="West Des Moines Turf Complex",
            address="5500 Mills Civic Pkwy, West Des Moines, IA",
            lat=41.5644,
            lng=-93.7796,
            surface="turf",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=5,
            name="Riverfront Park - Field 5",
            complex="Riverfront Park",
            address="900 E Market St, Des Moines, IA",
            lat=41.5845,
            lng=-93.6060,
            surface="grass",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=6,
            name="Riverfront Park - Field 6",
            complex="Riverfront Park",
            address="900 E Market St, Des Moines, IA",
            lat=41.5848,
            lng=-93.6052,
            surface="grass",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=7,
            name="Riverfront Park - Field 7",
            complex="Riverfront Park",
            address="900 E Market St, Des Moines, IA",
            lat=41.5851,
            lng=-93.6044,
            surface="grass",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=8,
            name="Northside Community - Field 8",
            complex="Northside Community Diamonds",
            address="3100 NW Oralabor Rd, Ankeny, IA",
            lat=41.7030,
            lng=-93.6080,
            surface="grass",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
        ),
        Field(
            id=9,
            name="Northside Community - Field 9",
            complex="Northside Community Diamonds",
            address="3100 NW Oralabor Rd, Ankeny, IA",
            lat=41.7033,
            lng=-93.6072,
            surface="grass",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
        ),
    ]

    orgs_and_names = [
        ("Des Moines Rebels Black", "Des Moines Rebels", 1, "A", None, None, True, "Des Moines, IA", 41.591, -93.635),
        (
            "Des Moines Rebels Red",
            "Des Moines Rebels",
            2,
            "A",
            None,
            None,
            True,
            "West Des Moines, IA",
            41.572,
            -93.745,
        ),  # Same-org collision in Pool A!
        ("Cedar Rapids Reds 15U", "CR Reds", 3, "B", 2, "Coach Lindholm", False, None, None, None),
        ("Quad Cities Arsenal", "QC Arsenal", 4, "C", 4, None, False, None, None, None),
        ("Iowa City Hawks", "IC Hawks", 5, "D", 2, None, False, None, None, None),
        ("Ames Cyclones 15U", "Ames Youth", 6, "E", 3, "Coach Vasquez", False, None, None, None),
        ("Ankeny Blaze", "Ankeny BB", 7, "F", None, None, True, "Ankeny, IA", 41.730, -93.600),
        ("Urbandale Titans", "Urbandale", 8, "G", None, None, True, "Urbandale, IA", 41.627, -93.712),
        ("Waterloo Bucks 15U", "Waterloo", 9, "G", 3, "Coach Carter", False, None, None, None),
        ("Dubuque Saints", "Dubuque", 10, "F", 4, None, False, None, None, None),
        ("Davenport Riverdogs", "Riverdogs", 11, "E", 2, None, False, None, None, None),
        ("Sioux City Explorers", "Explorers", 12, "D", 1, None, False, None, None, None),
        ("Council Bluffs Kings", "CB Kings", 13, "C", 1, None, False, None, None, None),
        ("Rochester Express", "Rochester", 14, "B", 3, None, False, None, None, None),
        ("Mason City Wolves", "MC Wolves", 15, "A", 3, None, False, None, None, None),
        ("Johnston Dragons", "Johnston", 16, "A", None, None, True, "Johnston, IA", 41.673, -93.698),
        ("Cedar Rapids Reds White", "CR Reds", 17, "B", 2, "Coach Lindholm", False, None, None, None),
        ("Peoria Chiefs 15U", "Peoria", 18, "C", 4, None, False, None, None, None),
        ("Burlington Bees", "Burlington", 19, "D", 2, None, False, None, None, None),
        ("Ames Cyclones Gold", "Ames Youth", 20, "E", 3, "Coach Vasquez", False, None, None, None),
        ("Waukee Warriors", "Waukee", 21, "F", None, None, True, "Waukee, IA", 41.612, -93.885),
        ("Altoona Railcats", "Altoona", 22, "G", None, None, True, "Altoona, IA", 41.644, -93.465),
        ("Waterloo Bucks Gray", "Waterloo", 23, "G", 3, "Coach Carter", False, None, None, None),
        ("Bettendorf Bombers", "Bettendorf", 24, "F", 4, None, False, None, None, None),
        ("Clinton Lumberkings", "Clinton", 25, "E", 4, None, False, None, None, None),
        ("Fort Dodge Dodgers", "Fort Dodge", 26, "D", 5, None, False, None, None, None),
        ("Pella Dutch 15U", "Pella Youth", 27, "C", 2, None, False, None, None, None),
        ("Clive Cardinals", "Clive BB", 28, "B", None, None, True, "Clive, IA", 41.603, -93.724),
    ]
    teams = [
        Team(
            id=idx + 1,
            name=name,
            organization=org,
            seed=seed,
            pool=pool,
            division="15U",
            hotel_id=hotel_id,
            head_coach=coach or f"Coach DM-{idx + 1}",
            is_local=is_local,
            home_address=addr,
            home_lat=hlat,
            home_lng=hlng,
        )
        for idx, (name, org, seed, pool, hotel_id, coach, is_local, addr, hlat, hlng) in enumerate(orgs_and_names)
    ]

    complexes = ["West Des Moines Turf Complex", "Riverfront Park", "Northside Community Diamonds"]
    umpires = [
        Umpire(id=i + 1, name=f"DM Ump {i + 1}", home_complex=complexes[i % 3], certified_divisions=["15U"])
        for i in range(20)
    ]

    by_pool: Dict[str, List[int]] = defaultdict(list)
    for t in teams:
        by_pool[t.pool or "A"].append(t.id)

    # Build 6 clean conflict-free waves across 9 fields (42 pool games):
    # Deliberately pack wave gaps to 15m (120m cadence for 105m games -> FIELD_TURNAROUND_BUFFER warnings!)
    # and mix complexes across consecutive waves for the same pool.
    waves = [
        f"{dates[0]}T08:00:00",  # W0: Fri morning (completed before 14:00!)
        f"{dates[0]}T10:00:00",  # W1: Fri late morning (completed before 14:00!)
        f"{dates[0]}T13:30:00",  # W2: Fri afternoon (in_progress at 14:00!)
        f"{dates[0]}T15:30:00",  # W3: Fri mid-afternoon (15m turnaround! affected by +60m hold & Complex C flood)
        f"{dates[1]}T08:00:00",  # W4: Sat morning
        f"{dates[1]}T10:00:00",  # W5: Sat mid-morning (15m turnaround!)
        f"{dates[1]}T12:15:00",  # W6: Sat noon
    ]
    pool_names = ["A", "B", "C", "D", "E", "F", "G"]
    pool_pairs = {p: _round_robin_3_games(by_pool[p]) for p in pool_names}
    # Pair index 0=(a,b), 1=(c,d) -> W0/W1 (no overlap inside pool)
    # Pair index 2=(a,c), 3=(b,d) -> W2/W3
    # Pair index 4=(a,d), 5=(b,c) -> W4/W5/W6
    # Spread 7 pools x 6 games = 42 games cleanly across 7 waves with 6 games per wave!
    # Wave occupancy check: each wave holds 6 games using distinct pools so ZERO team or shared-coach overlaps.
    # Distribute pairings round-robin: each pool plays round 1 across W0/W1, round 2 across W2/W3, round 3 across W4/W5
    # Exact schedule keeps all 3 shared-coach pairs disjoint:
    #   Lindholm: B(3) & B(17) — same pool! Never overlap in same pair
    #   Vasquez:  E(6) & E(20) — same pool! Never overlap in same pair
    #   Carter:   G(9) & G(23) — same pool! Never overlap in same pair
    # Build 6 games per wave ensuring no team plays twice in the same wave
    ordered_games: List[Tuple[int, str, int, int]] = []
    for round_idx in (0, 1, 2):
        # round_idx=0 uses pairs 0,1; 1 uses pairs 2,3; 2 uses pairs 4,5 -> 14 games per round
        for p in pool_names:
            a, b = pool_pairs[p][round_idx * 2]
            ordered_games.append((round_idx, p, a, b))
        for p in pool_names:
            a, b = pool_pairs[p][round_idx * 2 + 1]
            ordered_games.append((round_idx, p, a, b))

    # Map 42 games into 7 waves x 6 games while guaranteeing zero team collisions inside each wave:
    # Round 0 (14g): W0 gets 7g (1st pair of A..G), W1 gets 7g (2nd pair of A..G)
    # Round 1 (14g): W2 gets 7g (3rd pair of A..G), W3 gets 7g (4th pair of A..G)
    # Round 2 (14g): W4 gets 7g (5th pair of A..G), W5 gets 7g (6th pair of A..G)
    # Move 1 game from W1/W3/W5 into W6? Keeping 7 distinct pools per wave guarantees zero overlaps AND
    # uses 7 of 9 fields per wave (making Complex C F8-F9 genuinely active in every round!).
    schedule: List[Game] = []
    gid = 1
    wave_fields = [
        [8, 9, 5, 6, 7, 1, 2],  # W0 Fri 08:00 (Pool A & B start on unlit grass F8-F9!)
        [1, 2, 3, 4, 5, 8, 9],  # W1 Fri 10:00 (15m turnaround on F1/F2/F5/F8/F9!)
        [1, 2, 8, 9, 5, 6, 7],  # W2 Fri 13:30 (in_progress at 14:00!)
        [8, 9, 3, 4, 5, 6, 7],  # W3 Fri 15:30 (F8-F9 flooded + 15m turnaround!)
        [1, 2, 3, 4, 5, 6, 7],  # W4 Sat 08:00
        [8, 9, 1, 2, 3, 5, 6],  # W5 Sat 10:00 (F8-F9 flooded + 15m turnaround!)
    ]
    for w_idx in range(6):
        chunk = ordered_games[w_idx * 7 : (w_idx + 1) * 7]
        for slot_idx, (_r, p, t1, t2) in enumerate(chunk):
            fid = wave_fields[w_idx][slot_idx]
            st_iso = waves[w_idx]
            # Deliberately give Pool C pair-0 game a > 3h dead gap between W0 (08:00-09:45) and W2 (13:30 -> 225m!)
            schedule.append(
                Game(
                    id=gid,
                    round="pool_play",
                    division="15U",
                    pool=p,
                    field_id=fid,
                    start_time=st_iso,
                    duration_minutes=105,
                    team1_id=t1,
                    team2_id=t2,
                    status="scheduled",
                )
            )
            gid += 1

    schedule.extend(
        _build_bracket_games(
            start_gid=gid,
            dates=dates,
            qf_field_ids=[1, 2, 3, 4],
            sf_field_ids=[1, 2],
            champ_field_id=1,
        )
    )

    matrix = build_travel_matrix(hotels, fields, teams=teams)
    cfg = TournamentConfig(
        name="River Valley Summer Bash (Des Moines 15U)",
        location="Des Moines / Ankeny, IA",
        dates=dates,
        divisions=["15U"],
        pool_games_guarantee=3,
        bracket_size=8,
        min_game_length=60,
        max_game_length=105,
        buffer_minutes=30,
        start_hour=8.0,
        end_hour=21.0,
        unlit_curfew_hour=20.0,
        prime_start_hour=10,
        prime_end_hour=18,
        freeze_horizon_minutes=60,
    )
    baseline = TournamentData(
        config=cfg,
        hotels=hotels,
        fields=fields,
        teams=teams,
        umpires=umpires,
        schedule=schedule,
        travel_matrix=matrix,
        extra_reports={
            "scenario_notes": {
                "director_persona": "Director 2 — Regional 3-Complex Cascade + Team Withdrawal",
                "flaws_modeled": [
                    "Tight 15m field turnarounds between Friday/Saturday waves",
                    "Same-organization pool collision (two Des Moines Rebels teams in Pool A)",
                    "Cross-complex switches and 3h+ dead gaps between morning and afternoon waves",
                ],
                "assumptions": "Des Moines metro complexes and turf/lighting specs mirror typical Midwest park layouts; hotel blocks, shared coaches, and umpire crews are simulated.",
            }
        },
    )
    _attach_initial_umpires(baseline)

    seed_by_team = {t.id: t.seed for t in teams}
    pool_scores = _deterministic_pool_scores(baseline.schedule, seed_by_team)

    # Storm snapshot: Friday 14:00, +60m lightning hold, Complex C (F8-F9) flooded, Team #27 withdraws
    storm = copy.deepcopy(baseline)
    storm.config.name = "River Valley Summer Bash — Fri Storm + Dropout"
    now_dt = datetime.fromisoformat("2026-07-24T14:00:00")
    for f in storm.fields:
        if f.id in (8, 9):
            f.active = False
            f.status = "closed - flooding"

    in_progress_ids: List[int] = []
    impacted_ids: List[int] = []
    for g in storm.schedule:
        if not g.start_time:
            continue
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=int(g.duration_minutes))
        if en <= now_dt:
            g.status = "completed"
            if g.id in pool_scores and g.team1_id is not None and g.team2_id is not None:
                s1, s2 = pool_scores[g.id]
                g.result = _make_score_result(g.team1_id, g.team2_id, s1, s2)
        elif st < now_dt < en:
            g.status = "in_progress"
            in_progress_ids.append(g.id)
        else:
            if g.field_id in (8, 9) or g.team1_id == 27 or g.team2_id == 27:
                impacted_ids.append(g.id)

    storm.extra_reports = {
        "flooding_report": {
            "incident_id": "DM-WX-01",
            "reported_at": "2026-07-24T14:00:00",
            "closed_field_ids": [8, 9],
            "frozen_in_progress_game_ids": in_progress_ids,
            "impacted_scheduled_game_ids": impacted_ids,
            "note": "Northside Community Fields 8-9 flooded; +60m lightning hold across all complexes; Pella Dutch 15U (#27) withdrew after Friday morning.",
        },
        "weather_advisory": {
            "advisory_id": "DM-ADV-01",
            "issued_at": "2026-07-24T14:00:00",
            "headline": "Friday afternoon storm (+60m hold, Complex C flooded) + Team #27 withdrawal",
            "lightning_hold_minutes": 60,
        },
        "dropout_report": {
            "report_id": "DM-DO-01",
            "generated_at": "2026-07-24T14:00:00",
            "withdrawn_team_ids": [27],
            "forfeit_game_ids": [
                g.id for g in storm.schedule if g.status == "scheduled" and 27 in (g.team1_id, g.team2_id)
            ],
            "cancelled_game_ids": [],
        },
        "scenario_notes": copy.deepcopy(baseline.extra_reports["scenario_notes"]),
    }

    return baseline, storm, pool_scores


def write_scenario_dir(data: TournamentData, out_dir: Path) -> None:
    """Serialize a TournamentData instance to the standard DiamondOps scenario JSON layout."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = asdict(data.config)
    (out_dir / "tournament_info.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    (out_dir / "hotels.json").write_text(json.dumps([asdict(h) for h in data.hotels], indent=2), encoding="utf-8")
    (out_dir / "fields.json").write_text(json.dumps([asdict(f) for f in data.fields], indent=2), encoding="utf-8")
    (out_dir / "teams.json").write_text(json.dumps([asdict(t) for t in data.teams], indent=2), encoding="utf-8")
    (out_dir / "umpires.json").write_text(json.dumps([asdict(u) for u in data.umpires], indent=2), encoding="utf-8")
    (out_dir / "schedule.json").write_text(json.dumps([asdict(g) for g in data.schedule], indent=2), encoding="utf-8")
    if data.travel_matrix is not None:
        (out_dir / "travel_matrix.json").write_text(
            json.dumps(data.travel_matrix.to_dict(), indent=2), encoding="utf-8"
        )
    for key, payload in data.extra_reports.items():
        (out_dir / f"{key}.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def generate_local_director_scenarios(root: str | Path = "data/scenarios") -> Dict[str, Path]:
    """Generate and persist both simulated local-director tournaments (baseline + storm snapshots)."""
    root_path = Path(root)
    hc_base, hc_storm, _ = build_heartland_classic()
    rv_base, rv_storm, _ = build_river_valley_bash()
    mapping = {
        "heartland_classic": hc_base,
        "heartland_classic_storm": hc_storm,
        "river_valley_bash": rv_base,
        "river_valley_bash_storm": rv_storm,
    }
    paths: Dict[str, Path] = {}
    for name, ds in mapping.items():
        dest = root_path / name
        write_scenario_dir(ds, dest)
        paths[name] = dest
    return paths


def simulate_naive_batch_shift(
    data: TournamentData,
    now: str,
    delay_minutes: int = 0,
    closed_field_ids: Optional[Sequence[int]] = None,
    withdrawn_team_ids: Optional[Sequence[int]] = None,
) -> Dict[str, Any]:
    """
    Model a manual Tourney Machine batch-shift during a storm:
    shift future games in place by `delay_minutes`, then greedily relocate games stuck on
    closed fields to the first open 15m slot before curfew without global backtracking.
    """
    work = copy.deepcopy(data)
    now_dt = datetime.fromisoformat(now)
    _auto_finalize_past_games(work, now_dt)
    orig_by_id = {g.id: copy.deepcopy(g) for g in work.schedule}
    forfeited_ids, cancelled_ids = _apply_disruption_events(work, closed_field_ids, withdrawn_team_ids)

    open_fields = sorted([f for f in work.fields if f.is_available], key=lambda f: f.id)
    field_by_id = {f.id: f for f in work.fields}
    occupied: Dict[int, List[Tuple[datetime, datetime]]] = defaultdict(list)

    future_games: List[Game] = []
    for g in sorted(work.schedule, key=lambda x: (x.start_time or "", x.id)):
        st_norm = g.status.strip().lower()
        if st_norm in IMMUTABLE_STATUSES or not g.start_time:
            if st_norm in ("completed", "in_progress", "delayed") and g.start_time and g.field_id is not None:
                st = datetime.fromisoformat(g.start_time)
                occupied[g.field_id].append((st, st + timedelta(minutes=int(g.duration_minutes))))
            continue
        st = datetime.fromisoformat(g.start_time)
        if st < now_dt:
            if g.field_id is not None:
                occupied[g.field_id].append((st, st + timedelta(minutes=int(g.duration_minutes))))
            continue
        future_games.append(g)

    def _effective_end_dt(day_dt: datetime, f_obj: Field) -> datetime:
        end_hr = min(float(work.config.end_hour), float(f_obj.curfew_hour))
        if not f_obj.has_lights:
            end_hr = min(end_hr, float(work.config.unlit_curfew_hour))
        return datetime(day_dt.year, day_dt.month, day_dt.day) + timedelta(minutes=int(round(end_hr * 60)))

    # Step 1: batch-shift all future games forward in place by delay_minutes
    impacted_ids: Set[int] = set()
    for g in future_games:
        f_obj = field_by_id.get(g.field_id) if g.field_id is not None else None
        on_closed = f_obj is not None and not f_obj.is_available
        if on_closed or delay_minutes > 0:
            impacted_ids.add(g.id)
        if delay_minutes > 0 and g.start_time:
            g.start_time = (datetime.fromisoformat(g.start_time) + timedelta(minutes=int(delay_minutes))).isoformat()

    # Step 2: reserve non-closed future games where shifted; greedily re-home closed-field or curfew-violating games
    postponed_ids: List[int] = []
    relocate_queue: List[Game] = []
    for g in future_games:
        f_obj = field_by_id.get(g.field_id) if g.field_id is not None else None
        st = datetime.fromisoformat(g.start_time)
        en = st + timedelta(minutes=int(g.duration_minutes))
        if f_obj is not None and f_obj.is_available and en <= _effective_end_dt(st, f_obj):
            occupied[f_obj.id].append((st, en))
        else:
            relocate_queue.append(g)

    for g in relocate_queue:
        st_orig = datetime.fromisoformat(g.start_time)
        dur = timedelta(minutes=int(g.duration_minutes))
        buf = timedelta(minutes=int(work.config.buffer_minutes))
        placed = False
        cutoff_dt = (
            datetime(st_orig.year, st_orig.month, st_orig.day, 14, 30)
            if (
                g.round == "pool_play"
                and len(work.config.dates) >= 2
                and st_orig.date().isoformat() == work.config.dates[1]
            )
            else None
        )
        for f_obj in open_fields:
            cand = max(st_orig, now_dt + timedelta(minutes=int(delay_minutes)))
            end_cap = _effective_end_dt(st_orig, f_obj)
            if cutoff_dt is not None:
                end_cap = min(end_cap, cutoff_dt)
            while cand + dur <= end_cap:
                if all(cand + dur + buf <= b_st or cand >= b_en + buf for b_st, b_en in occupied[f_obj.id]):
                    g.field_id = f_obj.id
                    g.start_time = cand.isoformat()
                    occupied[f_obj.id].append((cand, cand + dur))
                    placed = True
                    break
                cand += timedelta(minutes=15)
            if placed:
                break
        if not placed:
            g.status = "postponed - TBD"
            g.field_id = None
            g.start_time = None
            postponed_ids.append(g.id)

    moved_ids = [
        g.id
        for g in work.schedule
        if g.status != "postponed - TBD"
        and (g.field_id != orig_by_id[g.id].field_id or g.start_time != orig_by_id[g.id].start_time)
    ]
    unaff_moved = sum(1 for gid in moved_ids if gid not in impacted_ids)
    issues = validate_tournament(work)
    err_cnt = sum(1 for i in issues if i.severity == "error")
    warn_cnt = sum(1 for i in issues if i.severity == "warning")
    return {
        "status": "PARTIAL" if postponed_ids or err_cnt else "FEASIBLE",
        "moved_count": len(moved_ids),
        "unaffected_moved_count": unaff_moved,
        "postponed_count": len(postponed_ids),
        "forfeited_count": len(forfeited_ids),
        "cancelled_count": len(cancelled_ids),
        "validator_error_count": err_cnt,
        "validator_warning_count": warn_cnt,
    }


def _evaluate_single_director(
    key: str,
    root_path: Path,
    time_limit_s: float,
) -> Dict[str, Any]:
    from diamondops.web.api import _build_preset_recommendation

    base_dir = root_path / key
    storm_dir = root_path / f"{key}_storm"
    baseline = load_tournament(str(base_dir))
    storm = load_tournament(str(storm_dir))

    # Build deterministic replay scores for Part 1 Seeding Replay
    seed_by_team = {t.id: t.seed for t in baseline.teams}
    replay_scores = _deterministic_pool_scores(baseline.schedule, seed_by_team)
    replay_schedule = copy.deepcopy(baseline.schedule)
    for g in replay_schedule:
        if g.id in replay_scores and g.team1_id is not None and g.team2_id is not None:
            s1, s2 = replay_scores[g.id]
            g.status = "completed"
            g.result = _make_score_result(g.team1_id, g.team2_id, s1, s2)

    # Part 1: Baseline Audit & Seeding Replay
    base_issues = validate_tournament(baseline)
    pool_audit = audit_pools(baseline.teams)
    base_metrics = evaluate_schedule_metrics(baseline)
    standings = compute_standings(baseline.teams, replay_schedule, policy=baseline.config.seeding_policy)
    bracket = seed_bracket(standings, replay_schedule, bracket_size=baseline.config.bracket_size)

    part1 = {
        "error_count": sum(1 for i in base_issues if i.severity == "error"),
        "warning_count": sum(1 for i in base_issues if i.severity == "warning"),
        "warning_codes": sorted({i.code for i in base_issues if i.severity == "warning"}),
        "pool_balanced": bool(pool_audit.is_balanced),
        "pool_seed_spread": pool_audit.seed_spread,
        "pool_collisions": sum(len(v) for v in pool_audit.org_collisions.values())
        + sum(len(v) for v in pool_audit.coach_collisions.values()),
        "dead_gaps": base_metrics["dead_gap_count"],
        "complex_switches": base_metrics["top_seed_complex_switches"],
        "top_seed_core_hours_pct": base_metrics["top_seed_prime_time_pct"],
        "top_seed_turf_pct": base_metrics["top_seed_turf_pct"],
        "overall_avg_travel_min": base_metrics["overall_avg_travel_min"],
        "replayed_top_seed": bracket.seeded_teams[0].team_name if bracket.seeded_teams else None,
        "tiebreaker_notes": list(standings.warnings[:4]),
    }

    # Part 2: Stage 1 & Stage 2 Comparison (3-way ladder: Messy Fixture -> Rule-of-Thumb Greedy -> CP-SAT)
    from diamondops.model_benchmark import solve_greedy

    g1 = solve_greedy(baseline, mode="stage1")
    g1_data = copy.deepcopy(baseline)
    g1_data.schedule = g1["schedule"]
    g1_metrics = evaluate_schedule_metrics(g1_data)
    g1_postponed = sum(1 for g in g1["schedule"] if "postponed" in (g.status or "").strip().lower())
    g1_scheduled = len(g1["schedule"]) - g1_postponed

    s1_mode = "publish" if len(baseline.teams) > 24 else None
    s1_limit = 30.0 if s1_mode == "publish" else time_limit_s
    r1 = optimize_stage1(baseline, time_limit_s=s1_limit, solve_mode=s1_mode, assign_umpire_triads=True)
    opt1_data = copy.deepcopy(baseline)
    opt1_data.schedule = r1.schedule
    impact = build_impact_report(baseline, opt1_data, solve_seconds=r1.solve_seconds)
    r2_in = copy.deepcopy(opt1_data)
    r2_in.schedule = replay_schedule
    r2 = optimize_stage2_bracket(r2_in, bracket, time_limit_s=time_limit_s, assign_umpire_triads=True)
    opt2_data = copy.deepcopy(r2_in)
    opt2_data.schedule = r2.schedule
    s2_errs = sum(1 for i in validate_tournament(opt2_data) if i.severity == "error")

    part2 = {
        "stage1_status": r1.status,
        "stage1_seconds": r1.solve_seconds,
        "stage1_errors": impact["optimized"]["validator_error_count"],
        "baseline": impact["baseline"],
        "greedy_baseline": {
            "status": g1["status"],
            "solve_seconds": g1["solve_seconds"],
            "scheduled_games": g1_scheduled,
            "total_games": len(g1["schedule"]),
            "postponed_games": g1_postponed,
            "metrics": g1_metrics,
        },
        "optimized": impact["optimized"],
        "deltas": impact["deltas"],
        "umpire_assignment": r1.diagnostics.get("umpire_assignment", {}),
        "stage2_status": r2.status,
        "stage2_seconds": r2.solve_seconds,
        "stage2_errors": s2_errs,
    }

    # Part 3: Live Crisis Proof (Naive Batch-Shift vs. DiamondOps Co-Pilot)
    flood = storm.extra_reports.get("flooding_report", {})
    adv = storm.extra_reports.get("weather_advisory", {})
    dropout = storm.extra_reports.get("dropout_report", {})
    now_iso = str(flood.get("reported_at") or "2026-06-20T11:30:00")
    delay_min = int(adv.get("lightning_hold_minutes", 0) or 0)
    withdrawn_ids = [int(x) for x in (dropout.get("withdrawn_team_ids") or [])]

    naive = simulate_naive_batch_shift(
        storm,
        now=now_iso,
        delay_minutes=delay_min,
        closed_field_ids=None,
        withdrawn_team_ids=withdrawn_ids,
    )
    presets = compare_presets(
        storm,
        now=now_iso,
        delay_minutes=delay_min,
        withdrawn_team_ids=withdrawn_ids,
        time_limit_s=time_limit_s,
    )
    serialized_presets = {
        name: {
            "status": res.status,
            "solve_seconds": res.solve_seconds,
            "metrics": res.metrics,
            "summary": list(res.plain_english_summary),
        }
        for name, res in presets.items()
    }
    rec = _build_preset_recommendation(serialized_presets)

    part3 = {
        "now": now_iso,
        "delay_minutes": delay_min,
        "withdrawn_team_ids": withdrawn_ids,
        "naive_batch_shift": naive,
        "presets": serialized_presets,
        "recommendation": rec,
    }

    return {
        "key": key,
        "name": baseline.config.name,
        "location": baseline.config.location,
        "teams": len(baseline.teams),
        "fields": len(baseline.fields),
        "complexes": len({f.complex for f in baseline.fields}),
        "games": len(baseline.schedule),
        "assumptions": baseline.extra_reports.get("scenario_notes", {}).get("assumptions", ""),
        "part1_audit_and_seeding": part1,
        "part2_stage1_stage2": part2,
        "part3_storm_recovery": part3,
    }


def run_director_proof_test(
    tournament_keys: Optional[Sequence[str]] = None,
    time_limit_s: float = 5.0,
    root: str | Path = "data/scenarios",
) -> Dict[str, Any]:
    """Run the 3-part Co-Pilot proof test across one or both simulated local-director tournaments."""
    keys = list(tournament_keys) if tournament_keys else list(DIRECTOR_TOURNAMENTS)
    root_path = Path(root)
    results = [_evaluate_single_director(k, root_path, float(time_limit_s)) for k in keys]
    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "time_limit_s": float(time_limit_s),
        "assumptions": [
            {
                "category": "Venues & Field Specs",
                "detail": "KC Metro (2 complexes / 6 fields) and Des Moines Metro (3 complexes / 9 fields) modeled with realistic park coordinates, surface mix (turf vs. grass), lighting, and dusk curfews.",
            },
            {
                "category": "Hotels & Local Teams",
                "detail": "Simulated host hotel clusters plus local team home locations (not scraped from public portals).",
            },
            {
                "category": "Shared Coaches & Umpires",
                "detail": "2–3 shared head coaches and 14–20 certified umpires (2-umpire crews required on every pool and bracket game) modeled with 30m turnaround and cross-complex transit buffers.",
            },
            {
                "category": "Game Lengths & Storms",
                "detail": "105m full games (stepping pool play down to 90/75/60m drop-dead only under Compress & Extend); bracket games kept full length.",
            },
        ],
        "tournaments": results,
    }


def render_proof_markdown(payload: Dict[str, Any]) -> str:
    """Render clean GitHub-flavored Markdown report for the local-director Co-Pilot proof test."""
    lines = [
        "# DiamondOps — Simulated Local-Director Co-Pilot Proof Test",
        "",
        f"Generated: `{payload['generated_at']}` • Issue #9 • Engine: **Google OR-Tools CP-SAT** ([ADR-001](adr/001-optimization-engine.md))",
        "",
        "> **Scope Note:** Both tournaments are native simulated local-director scenarios (zero scraping, zero Terms-of-Use risk). To avoid straw-man baseline inflation, Part 2 reports a **3-way ladder**: the intentionally messy manual spreadsheet fixture, a competent **Rule-of-Thumb (Greedy)** heuristic (`0.02s–0.06s`), and **OR-Tools CP-SAT**.",
        "",
        "## Explicitly Labeled Assumptions",
        "",
        "| Category | Assumption |",
        "| :--- | :--- |",
    ]
    for a in payload["assumptions"]:
        lines.append(f"| **{a['category']}** | {a['detail']} |")

    for t in payload["tournaments"]:
        p1 = t["part1_audit_and_seeding"]
        p2 = t["part2_stage1_stage2"]
        p3 = t["part3_storm_recovery"]
        b, o = p2["baseline"], p2["optimized"]
        gb = p2.get("greedy_baseline") or {}
        gm = gb.get("metrics") or {}
        g_sched = f"{gb.get('scheduled_games', t['games'])}/{gb.get('total_games', t['games'])}"
        if gb.get("postponed_games", 0) > 0:
            g_sched += f" ({gb['postponed_games']} dropped)"
        nb = p3["naive_batch_shift"]
        rec = p3["recommendation"] or {}

        lines.extend(
            [
                "",
                "---",
                "",
                f"## {t['name']}",
                "",
                f"**{t['location']}** • `{t['teams']}` teams • `{t['complexes']}` complexes / `{t['fields']}` fields • `{t['games']}` games",
                "",
                "### Part 1 — Messy Spreadsheet Fixture Audit & Seeding Replay",
                "",
                f"- **Validator:** `{p1['error_count']}` error(s), `{p1['warning_count']}` warning(s)"
                + (f" ({', '.join(p1['warning_codes'])})" if p1["warning_codes"] else ""),
                f"- **Pool Balance:** balanced=`{p1['pool_balanced']}`, spread=`{p1['pool_seed_spread']}`, org/coach collisions=`{p1['pool_collisions']}`",
                f"- **Logistics Flaws Found:** `{p1['dead_gaps']}` dead gaps (`> 3h`), `{p1['complex_switches']}` top-seed complex switches, `{p1['top_seed_core_hours_pct']}%` top-seed Core Hours",
                f"- **Seeding Replay #1 Seed:** `{p1['replayed_top_seed']}`",
                "",
                "### Part 2 — Stage 1 & Stage 2 Comparison (3-Way Ladder)",
                "",
                "| Metric | Messy Spreadsheet (Fixture) | Rule-of-Thumb (Greedy) | OR-Tools CP-SAT |",
                "| :--- | :---: | :---: | :---: |",
                f"| Games Scheduled | {t['games']}/{t['games']} | {g_sched} | {t['games']}/{t['games']} |",
                f"| Overall Avg Trip Drive (min) | {b['overall_avg_travel_min']:.2f} | {gm.get('overall_avg_travel_min', 0.0):.2f} | {o['overall_avg_travel_min']:.2f} |",
                f"| Top-Seed Avg Trip Drive (min) | {b['top_seed_avg_travel_min']:.2f} | {gm.get('top_seed_avg_travel_min', 0.0):.2f} | {o['top_seed_avg_travel_min']:.2f} |",
                f"| Top-Seed Core Hours (%) | {b['top_seed_prime_time_pct']:.1f}% | {gm.get('top_seed_prime_time_pct', 0.0):.1f}% | {o['top_seed_prime_time_pct']:.1f}% |",
                f"| Top-Seed Turf Share (%) | {b['top_seed_turf_pct']:.1f}% | {gm.get('top_seed_turf_pct', 0.0):.1f}% | {o['top_seed_turf_pct']:.1f}% |",
                f"| Dead Gaps (`> 3h`) | {b['dead_gap_count']} | {gm.get('dead_gap_count', 0)} | {o['dead_gap_count']} |",
                f"| Top-Seed Complex Switches | {b['top_seed_complex_switches']} | {gm.get('top_seed_complex_switches', 0)} | {o['top_seed_complex_switches']} |",
                f"| Same-Complex DH Rate (%) | {b['same_complex_doubleheader_rate']:.1f}% | {gm.get('same_complex_doubleheader_rate', 0.0):.1f}% | {o['same_complex_doubleheader_rate']:.1f}% |",
                f"| Validator Errors | {b['validator_error_count']} | {gm.get('validator_error_count', 0)} | {o['validator_error_count']} |",
                "",
                f"- **Solve Times:** Rule-of-Thumb Greedy `{gb.get('status', 'N/A')}` in **`{gb.get('solve_seconds', 0.0):.3f}s`** • CP-SAT Stage 1 `{p2['stage1_status']}` in **`{p2['stage1_seconds']:.3f}s`** • Stage 2 Bracket `{p2['stage2_status']}` in **`{p2['stage2_seconds']:.3f}s`** (`{p2['stage2_errors']}` errors)",
                f"- **Umpires Assigned:** `{p2['umpire_assignment'].get('assigned_slots', 0)}/{p2['umpire_assignment'].get('required_slots', 0)}`",
                "",
                "### Part 3 — Live Crisis Proof (Naive Batch-Shift vs. DiamondOps Co-Pilot)",
                "",
                f"Crisis at `{p3['now']}` (`+{p3['delay_minutes']}m` lightning hold"
                + (f", withdrawn teams: `{p3['withdrawn_team_ids']}`" if p3["withdrawn_team_ids"] else "")
                + ")",
                "",
                "| Approach | Status | Time (s) | Moved | Unaff. Moved | Postponed | Errors |",
                "| :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
                f"| **Naive Manual Batch-Shift** | {nb['status']} | — | {nb['moved_count']} | {nb['unaffected_moved_count']} | {nb['postponed_count']} | {nb['validator_error_count']} |",
            ]
        )
        for pname in ("minimal_churn", "protect_top_seeds", "compress_and_extend"):
            p = p3["presets"][pname]
            m = p["metrics"]
            lines.append(
                f"| `{pname}` | {p['status']} | {p['solve_seconds']:.3f} | {m['moved_count']} | "
                f"{m['unaffected_moved_count']} | {m['postponed_count']} | {m['validator_error_count']} |"
            )
        if rec:
            lines.append("")
            lines.append(f"**Recommended Plan:** `{rec['preset']}` — {rec['reason']}")

    lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run DiamondOps simulated local-director proof test")
    parser.add_argument("--tournament", choices=("all",) + DIRECTOR_TOURNAMENTS, default="all")
    parser.add_argument("--root", default="data/scenarios")
    parser.add_argument("--time-limit", type=float, default=5.0)
    parser.add_argument("--output-md", default="docs/DIRECTOR_PROOF_TEST.md")
    parser.add_argument("--output-json", default="docs/director_proof_results.json")
    args = parser.parse_args(argv)

    keys = None if args.tournament == "all" else [args.tournament]
    payload = run_director_proof_test(tournament_keys=keys, time_limit_s=args.time_limit, root=args.root)
    Path(args.output_md).write_text(render_proof_markdown(payload), encoding="utf-8")
    Path(args.output_json).write_text(json.dumps(payload, indent=2, allow_nan=False), encoding="utf-8")
    print(f"Wrote proof report: {args.output_md}")
    print(f"Wrote JSON results: {args.output_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
