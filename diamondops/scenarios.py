from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Tuple

from diamondops.models import Field, Hotel, SeedingPolicy, Team, Umpire
from diamondops.seeding import generate_snake_pools
from diamondops.travel import build_travel_matrix, save_travel_matrix


def _base_hotels() -> List[Hotel]:
    return [
        Hotel(
            id=1,
            name="Hilton Omaha Downtown",
            address="1001 Cass St, Omaha, NE 68102",
            lat=41.2636,
            lng=-95.9301,
            block_code="DO-HIL",
            rooms_blocked=48,
        ),
        Hotel(
            id=2,
            name="Holiday Inn Express West Omaha",
            address="17677 Wright St, Omaha, NE 68130",
            lat=41.2335,
            lng=-96.1912,
            block_code="DO-HIE",
            rooms_blocked=42,
        ),
        Hotel(
            id=3,
            name="Courtyard Omaha La Vista",
            address="12560 Westport Pkwy, La Vista, NE 68128",
            lat=41.1844,
            lng=-96.1086,
            block_code="DO-CYM",
            rooms_blocked=36,
        ),
        Hotel(
            id=4,
            name="Residence Inn Aksarben Village",
            address="1717 S 67th St, Omaha, NE 68106",
            lat=41.2426,
            lng=-96.0156,
            block_code="DO-AKS",
            rooms_blocked=36,
        ),
        Hotel(
            id=5,
            name="La Quinta Inn Omaha Airport",
            address="2424 Abbott Dr, Omaha, NE 68110",
            lat=41.2810,
            lng=-95.9083,
            block_code="DO-LQA",
            rooms_blocked=30,
        ),
    ]


def _base_fields() -> List[Field]:
    return [
        Field(
            id=1,
            name="Championship Complex - Field 1",
            complex="Championship Complex",
            address="15600 Q St, Omaha, NE 68137",
            lat=41.2045,
            lng=-96.1568,
            surface="turf",
            status="open",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=2,
            name="Championship Complex - Field 2",
            complex="Championship Complex",
            address="15600 Q St, Omaha, NE 68137",
            lat=41.2048,
            lng=-96.1558,
            surface="turf",
            status="open",
            has_lights=True,
            curfew_hour=22,
            allowed_divisions=["15U"],
        ),
        Field(
            id=3,
            name="Championship Complex - Field 3",
            complex="Championship Complex",
            address="15600 Q St, Omaha, NE 68137",
            lat=41.2052,
            lng=-96.1548,
            surface="grass",
            status="open",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=4,
            name="Championship Complex - Field 4",
            complex="Championship Complex",
            address="15600 Q St, Omaha, NE 68137",
            lat=41.2055,
            lng=-96.1538,
            surface="grass",
            status="open",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=5,
            name="Riverfront Sports Complex - Field 5",
            complex="Riverfront Sports Complex",
            address="450 Riverfront Dr, Omaha, NE 68102",
            lat=41.2682,
            lng=-95.9245,
            surface="grass",
            status="open",
            has_lights=True,
            curfew_hour=21,
            allowed_divisions=["15U"],
        ),
        Field(
            id=6,
            name="Riverfront Sports Complex - Field 6",
            complex="Riverfront Sports Complex",
            address="450 Riverfront Dr, Omaha, NE 68102",
            lat=41.2686,
            lng=-95.9235,
            surface="grass",
            status="open",
            has_lights=False,
            curfew_hour=20,
            allowed_divisions=["15U"],
        ),
    ]


def _base_umpires() -> List[Umpire]:
    # 14 certified 15U umpires (9 at 4-field Championship Complex, 5 at 2-field Riverfront)
    # supports 2-umpire crews across all 6 concurrent fields (12 active + 2 backup umpires).
    return [
        Umpire(id=1, name="M. Alvarez", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=2, name="D. Brooks", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=3, name="R. Callahan", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=4, name="K. Dawson", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=5, name="T. Ellison", home_complex="Riverfront Sports Complex", certified_divisions=["15U"]),
        Umpire(id=6, name="J. Foster", home_complex="Riverfront Sports Complex", certified_divisions=["15U"]),
        Umpire(id=7, name="S. Grant", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=8, name="B. Hughes", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=9, name="C. Jensen", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=10, name="L. Kowalski", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=11, name="N. Morales", home_complex="Riverfront Sports Complex", certified_divisions=["15U"]),
        Umpire(id=12, name="P. O'Brien", home_complex="Riverfront Sports Complex", certified_divisions=["15U"]),
        Umpire(id=13, name="R. Patel", home_complex="Championship Complex", certified_divisions=["15U"]),
        Umpire(id=14, name="E. Vance", home_complex="Riverfront Sports Complex", certified_divisions=["15U"]),
    ]


def _base_teams() -> List[Team]:
    # 24 realistic 15U Midwest travel baseball teams; 2 multi-team orgs and 1 shared coach
    specs = [
        (1, "Omaha Patriots 15U", 1, "Patriots Baseball", "Coach Miller"),
        (2, "Kansas City Royals Scout 15U", 2, "KC Scout", "Coach Rivera"),
        (3, "Des Moines Vipers 15U", 3, "DM Vipers", "Coach Thompson"),
        (4, "Lincoln Storm 15U", 4, "Lincoln Storm", "Coach Carter"),
        (5, "Minneapolis Blizzard 15U", 5, "MN Blizzard", "Coach Nelson"),
        (6, "Sioux Falls Cyclones 15U", 1, "SF Cyclones", "Coach Baker"),
        (7, "Wichita Outlaws 15U", 2, "Wichita Outlaws", "Coach Adams"),
        (8, "St. Louis Gamers 15U", 3, "STL Gamers", "Coach Mitchell"),
        (9, "Chicago Elite 15U", 4, "Chicago Elite", "Coach Roberts"),
        (10, "Denver Sluggers 15U", 5, "Denver Sluggers", "Coach Turner"),
        (11, "Cedar Rapids Hawks 15U", 1, "CR Hawks", "Coach Phillips"),
        (12, "Fargo Timberwolves 15U", 2, "Fargo Wolves", "Coach Campbell"),
        (13, "Omaha Patriots National 15U", 3, "Patriots Baseball", "Coach Miller"),  # shared org + coach with #1
        (14, "Tulsa Heat 15U", 4, "Tulsa Heat", "Coach Parker"),
        (15, "Milwaukee Brewers Acad 15U", 5, "MKE Acad", "Coach Evans"),
        (16, "Madison Muskies 15U", 1, "Madison Muskies", "Coach Edwards"),
        (17, "Lincoln Storm Gold 15U", 2, "Lincoln Storm", "Coach Collins"),  # shared org with #4
        (18, "Topeka Titans 15U", 3, "Topeka Titans", "Coach Stewart"),
        (19, "Ames Express 15U", 4, "Ames Express", "Coach Sanchez"),
        (20, "Grand Island Grit 15U", 5, "GI Grit", "Coach Morris"),
        (21, "Kearney Crush 15U", 1, "Kearney Crush", "Coach Rogers"),
        (22, "Rapid City Rush 15U", 2, "RC Rush", "Coach Reed"),
        (23, "Columbia Bats 15U", 3, "Columbia Bats", "Coach Cook"),
        (24, "Davenport Riverdogs 15U", 4, "Quad Cities Club", "Coach Morgan"),
    ]
    raw_teams: List[Team] = []
    local_origins = {
        1: ("West Omaha / Elkhorn, NE", 41.2588, -96.2015),
        13: ("Papillion / La Vista, NE", 41.1544, -96.0422),
    }
    for tid, name, hotel_id, org, coach in specs:
        if tid in local_origins:
            addr, lat, lng = local_origins[tid]
            raw_teams.append(
                Team(
                    id=tid,
                    name=name,
                    seed=tid,
                    hotel_id=None,
                    division="15U",
                    organization=org,
                    head_coach=coach,
                    status="active",
                    is_local=True,
                    home_address=addr,
                    home_lat=lat,
                    home_lng=lng,
                )
            )
        else:
            raw_teams.append(
                Team(
                    id=tid,
                    name=name,
                    seed=tid,
                    hotel_id=hotel_id,
                    division="15U",
                    organization=org,
                    head_coach=coach,
                    status="active",
                )
            )
    pools, _ = generate_snake_pools(raw_teams, num_pools=4, policy=SeedingPolicy())
    for pool_name, members in pools.items():
        for t in members:
            t.pool = pool_name
    return sorted(raw_teams, key=lambda t: t.id)


def _pool_matchups(pool_teams: List[Team]) -> List[Tuple[int, int]]:
    """
    Create 3 guaranteed games per team for a 6-team pool (9 games total),
    grouped into 3 clean non-overlapping rounds of 3 simultaneous games.
    """
    ids = [t.id for t in sorted(pool_teams, key=lambda t: t.seed)]
    # Round 1: (0,1), (2,3), (4,5)
    # Round 2: (0,2), (1,4), (3,5)
    # Round 3: (0,3), (1,5), (2,4)
    return [
        (ids[0], ids[1]),
        (ids[2], ids[3]),
        (ids[4], ids[5]),
        (ids[0], ids[2]),
        (ids[1], ids[4]),
        (ids[3], ids[5]),
        (ids[0], ids[3]),
        (ids[1], ids[5]),
        (ids[2], ids[4]),
    ]


def _build_base_schedule(teams: List[Team]) -> List[Dict[str, Any]]:
    """
    Build a conflict-free 43-game 15U schedule (36 pool play + 7 bracket).
    Slot stride = 135 minutes (105m game + 30m buffer) across 6 fields.
    Pool play: Fri 7/17 (4 waves x 6 = 24 games) + Sat 7/18 AM (2 waves x 6 = 12 games).
    Bracket: Sat 7/18 PM (4 QF at 15:00, leaving a 12:30 storm-makeup wave) + Sun 7/19 (2 SF + 1 Champ).
    Zero team, field, or coach overlaps; zero curfew violations (even unlit Field 6 ends <= 17:00).
    """
    by_pool: Dict[str, List[Team]] = {"A": [], "B": [], "C": [], "D": []}
    for t in teams:
        by_pool[t.pool or "A"].append(t)

    matchups_by_pool = {p: _pool_matchups(members) for p, members in by_pool.items()}
    # Each wave has 2 disjoint rounds (3 games each) on different pools so every team
    # plays at most once per wave and Coach Miller (A & B/C) never overlaps!
    # Check Coach Miller's pools: #1 is in Pool A, #13 is in another pool (say D).
    coach_pools: Dict[str, List[str]] = {}
    for t in teams:
        if t.head_coach:
            coach_pools.setdefault(t.head_coach, []).append(t.pool or "A")
    shared_pool_pairs = {tuple(sorted(set(ps))) for ps in coach_pools.values() if len(set(ps)) > 1}

    # Choose wave pairing that avoids pairing pools with a shared coach in the same wave
    candidate_pairings = [
        [("A", "B"), ("C", "D")],
        [("A", "C"), ("B", "D")],
        [("A", "D"), ("B", "C")],
    ]
    chosen_pair = candidate_pairings[0]
    for pairing in candidate_pairings:
        if all(tuple(sorted(pair)) not in shared_pool_pairs for pair in pairing):
            chosen_pair = pairing
            break

    waves = [
        # (iso_start, pool_pair, round_index_0_based)
        ("2026-07-17T08:00:00", chosen_pair[0], 0),
        ("2026-07-17T10:15:00", chosen_pair[1], 0),
        ("2026-07-17T13:00:00", chosen_pair[0], 1),
        ("2026-07-17T15:15:00", chosen_pair[1], 1),
        ("2026-07-18T08:00:00", chosen_pair[0], 2),
        ("2026-07-18T10:15:00", chosen_pair[1], 2),
    ]

    team_coach = {t.id: t.head_coach for t in teams}
    shared_coaches = {c for c, ps in coach_pools.items() if len(set(ps)) > 1}

    schedule: List[Dict[str, Any]] = []
    gid = 1
    for start_iso, (p1, p2), r_idx in waves:
        p1_games = [(p1, matchups_by_pool[p1][r_idx * 3 + k]) for k in range(3)]
        p2_games = [(p2, matchups_by_pool[p2][r_idx * 3 + k]) for k in range(3)]
        # Keep any shared-coach matchup in p2 on Championship Complex (slot 0 -> Field 4)
        # so Coach Miller never faces a 15-minute cross-complex jump between waves.
        for idx, (_, (ta, tb)) in enumerate(p2_games):
            if team_coach.get(ta) in shared_coaches or team_coach.get(tb) in shared_coaches:
                p2_games[0], p2_games[idx] = p2_games[idx], p2_games[0]
                break
        wave_games = p1_games + p2_games
        for field_idx, (pool_name, (t1_id, t2_id)) in enumerate(wave_games, start=1):
            schedule.append(
                {
                    "id": gid,
                    "round": "pool_play",
                    "division": "15U",
                    "pool": pool_name,
                    "field_id": field_idx,
                    "start_time": start_iso,
                    "duration_minutes": 105,
                    "team1_id": t1_id,
                    "team2_id": t2_id,
                    "team1_placeholder": None,
                    "team2_placeholder": None,
                    "umpire_ids": [field_idx, field_idx + 6],
                    "status": "scheduled",
                    "result": None,
                    "feeder_game1_id": None,
                    "feeder_game2_id": None,
                }
            )
            gid += 1

    # 8-team single-elim bracket (Quarterfinals Sat 15:00, Semis + Champ Sun; 2 umpires on all bracket games)
    qf_specs = [
        (1, "2026-07-18T15:00:00", "Seed #1", "Seed #8", [1, 7]),
        (2, "2026-07-18T15:00:00", "Seed #4", "Seed #5", [2, 8]),
        (3, "2026-07-18T15:00:00", "Seed #2", "Seed #7", [3, 9]),
        (4, "2026-07-18T15:00:00", "Seed #3", "Seed #6", [4, 10]),
    ]
    qf_ids: List[int] = []
    for fid, start_iso, ph1, ph2, ump_ids in qf_specs:
        schedule.append(
            {
                "id": gid,
                "round": "quarterfinal",
                "division": "15U",
                "pool": None,
                "field_id": fid,
                "start_time": start_iso,
                "duration_minutes": 105,
                "team1_id": None,
                "team2_id": None,
                "team1_placeholder": ph1,
                "team2_placeholder": ph2,
                "umpire_ids": ump_ids,
                "status": "scheduled",
                "result": None,
                "feeder_game1_id": None,
                "feeder_game2_id": None,
            }
        )
        qf_ids.append(gid)
        gid += 1

    sf1_id = gid
    schedule.append(
        {
            "id": gid,
            "round": "semifinal",
            "division": "15U",
            "pool": None,
            "field_id": 1,
            "start_time": "2026-07-19T10:00:00",
            "duration_minutes": 105,
            "team1_id": None,
            "team2_id": None,
            "team1_placeholder": f"Winner Game {qf_ids[0]}",
            "team2_placeholder": f"Winner Game {qf_ids[1]}",
            "umpire_ids": [1, 7],
            "status": "scheduled",
            "result": None,
            "feeder_game1_id": qf_ids[0],
            "feeder_game2_id": qf_ids[1],
        }
    )
    gid += 1

    sf2_id = gid
    schedule.append(
        {
            "id": gid,
            "round": "semifinal",
            "division": "15U",
            "pool": None,
            "field_id": 2,
            "start_time": "2026-07-19T10:00:00",
            "duration_minutes": 105,
            "team1_id": None,
            "team2_id": None,
            "team1_placeholder": f"Winner Game {qf_ids[2]}",
            "team2_placeholder": f"Winner Game {qf_ids[3]}",
            "umpire_ids": [2, 8],
            "status": "scheduled",
            "result": None,
            "feeder_game1_id": qf_ids[2],
            "feeder_game2_id": qf_ids[3],
        }
    )
    gid += 1

    schedule.append(
        {
            "id": gid,
            "round": "championship",
            "division": "15U",
            "pool": None,
            "field_id": 1,
            "start_time": "2026-07-19T13:30:00",
            "duration_minutes": 120,
            "team1_id": None,
            "team2_id": None,
            "team1_placeholder": f"Winner Game {sf1_id}",
            "team2_placeholder": f"Winner Game {sf2_id}",
            "umpire_ids": [1, 2],
            "status": "scheduled",
            "result": None,
            "feeder_game1_id": sf1_id,
            "feeder_game2_id": sf2_id,
        }
    )
    return schedule


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)


def _tournament_info(name: str, description: str) -> Dict[str, Any]:
    return {
        "name": name,
        "location": "Omaha, NE",
        "dates": ["2026-07-17", "2026-07-18", "2026-07-19"],
        "divisions": ["15U"],
        "pool_games_guarantee": 3,
        "bracket_size": 8,
        "min_game_length": 75,
        "max_game_length": 105,
        "buffer_minutes": 30,
        "start_hour": 8,
        "end_hour": 21,
        "unlit_curfew_hour": 20.5,
        "prime_start_hour": 10,
        "prime_end_hour": 18,
        "freeze_horizon_minutes": 60,
        "description": description,
    }


def _generate_best_case(
    root: Path, hotels: List[Hotel], fields: List[Field], teams: List[Team], umpires: List[Umpire]
) -> None:
    out = root / "best_case"
    matrix = build_travel_matrix(hotels, fields, teams=teams)
    schedule = _build_base_schedule(teams)
    _write_json(
        out / "tournament_info.json",
        _tournament_info("Omaha 15U Classic — Best Case", "Clean balanced baseline scenario with zero conflicts."),
    )
    _write_json(out / "hotels.json", [asdict(h) for h in hotels])
    _write_json(out / "fields.json", [asdict(f) for f in fields])
    _write_json(out / "teams.json", [asdict(t) for t in teams])
    _write_json(out / "umpires.json", [asdict(u) for u in umpires])
    _write_json(out / "schedule.json", schedule)
    save_travel_matrix(matrix, str(out / "travel_matrix.json"))


def _generate_bad_storms(
    root: Path, hotels: List[Hotel], fields: List[Field], teams: List[Team], umpires: List[Umpire]
) -> None:
    out = root / "bad_storms"
    matrix = build_travel_matrix(hotels, fields, teams=teams)
    storm_fields = [asdict(f) for f in fields]
    closed_ids = [4, 6]
    for f in storm_fields:
        if f["id"] in closed_ids:
            f["status"] = "closed - flooding"
            f["active"] = False

    schedule = _build_base_schedule(teams)
    delayed_ids: List[int] = []
    frozen_ids: List[int] = []
    impacted_ids: List[int] = []
    for g in schedule:
        st = datetime.fromisoformat(g["start_time"])
        if st.date().isoformat() == "2026-07-17":
            if st.hour < 11:
                g["status"] = "completed"
                g["original_start_time"] = g["start_time"]
                g["start_time"] = (st + timedelta(minutes=60)).isoformat()
                g["result"] = {
                    "team1_score": 5,
                    "team2_score": 3,
                    "innings_played": 7.0,
                    "winner_id": g["team1_id"],
                    "loser_id": g["team2_id"],
                    "is_forfeit": False,
                    "is_tie": False,
                    "rain_shortened": False,
                }
                delayed_ids.append(g["id"])
            elif st.hour == 13:
                g["status"] = "in_progress"
                frozen_ids.append(g["id"])
            elif st.hour == 15 and g["field_id"] in closed_ids:
                impacted_ids.append(g["id"])
        elif g["field_id"] in closed_ids and g["status"] == "scheduled":
            impacted_ids.append(g["id"])

    _write_json(
        out / "tournament_info.json",
        _tournament_info(
            "Omaha 15U Classic — Bad Storms",
            "Lightning delay +1h and flooded grass Fields 4 & 6 with completed and freeze-horizon games.",
        ),
    )
    _write_json(out / "hotels.json", [asdict(h) for h in hotels])
    _write_json(out / "fields.json", storm_fields)
    _write_json(out / "teams.json", [asdict(t) for t in teams])
    _write_json(out / "umpires.json", [asdict(u) for u in umpires])
    _write_json(out / "schedule.json", schedule)
    save_travel_matrix(matrix, str(out / "travel_matrix.json"))
    _write_json(
        out / "weather_advisory.json",
        {
            "advisory_id": "WX-15U-01",
            "issued_at": "2026-07-17T06:00:00",
            "headline": "Morning thunderstorm delay (+1h) across Omaha metro",
            "lightning_hold_minutes": 30,
            "games_delayed_morning": delayed_ids,
        },
    )
    _write_json(
        out / "flooding_report.json",
        {
            "incident_id": "FLD-15U-01",
            "reported_at": "2026-07-17T13:00:00",
            "closed_field_ids": closed_ids,
            "frozen_in_progress_game_ids": frozen_ids,
            "impacted_scheduled_game_ids": impacted_ids,
            "note": "Turf Fields 1-2 drained immediately; grass Fields 4 & 6 flooded.",
        },
    )


def _generate_team_dropouts(
    root: Path, hotels: List[Hotel], fields: List[Field], teams: List[Team], umpires: List[Umpire]
) -> None:
    out = root / "team_dropouts"
    matrix = build_travel_matrix(hotels, fields, teams=teams)
    by_pool: Dict[str, List[Team]] = {"A": [], "B": [], "C": [], "D": []}
    for t in teams:
        by_pool[t.pool or "A"].append(t)

    # Withdraw 2 teams from Pool B (depleting it to 4 teams), 1 from Pool C, 1 from Pool D
    b_ids = sorted(t.id for t in by_pool["B"])
    c_ids = sorted(t.id for t in by_pool["C"])
    d_ids = sorted(t.id for t in by_pool["D"])
    withdrawn_reasons = {
        b_ids[-1]: "Multiple pitching injuries",
        b_ids[-2]: "Travel cancellation after storm delay",
        c_ids[-1]: "Illness outbreak",
        d_ids[-1]: "Roster fell below minimum",
    }
    withdrawn_set = set(withdrawn_reasons)

    teams_out = [asdict(t) for t in teams]
    for t in teams_out:
        if t["id"] in withdrawn_set:
            t["status"] = "withdrawn"
            t["withdrawn_at"] = "2026-07-17T19:00:00"
            t["withdrawal_reason"] = withdrawn_reasons[t["id"]]

    schedule = _build_base_schedule(teams)
    forfeit_ids: List[int] = []
    cancelled_ids: List[int] = []
    for g in schedule:
        if g["round"] != "pool_play":
            continue
        t1_out = g["team1_id"] in withdrawn_set
        t2_out = g["team2_id"] in withdrawn_set
        if t1_out and t2_out:
            g["status"] = "cancelled"
            g["result"] = None
            cancelled_ids.append(g["id"])
        elif t1_out or t2_out:
            winner_id = g["team2_id"] if t1_out else g["team1_id"]
            loser_id = g["team1_id"] if t1_out else g["team2_id"]
            g["status"] = "forfeit"
            g["result"] = {
                "team1_score": 0 if t1_out else 7,
                "team2_score": 7 if t1_out else 0,
                "innings_played": 0.0,
                "winner_id": winner_id,
                "loser_id": loser_id,
                "is_forfeit": True,
                "is_tie": False,
                "rain_shortened": False,
            }
            forfeit_ids.append(g["id"])

    _write_json(
        out / "tournament_info.json",
        _tournament_info(
            "Omaha 15U Classic — Team Dropouts",
            "Four withdrawals including two from Pool B leaving asymmetric standings.",
        ),
    )
    _write_json(out / "hotels.json", [asdict(h) for h in hotels])
    _write_json(out / "fields.json", [asdict(f) for f in fields])
    _write_json(out / "teams.json", teams_out)
    _write_json(out / "umpires.json", [asdict(u) for u in umpires])
    _write_json(out / "schedule.json", schedule)
    save_travel_matrix(matrix, str(out / "travel_matrix.json"))
    _write_json(
        out / "dropout_report.json",
        {
            "report_id": "WD-15U-01",
            "generated_at": "2026-07-17T19:00:00",
            "withdrawn_team_ids": sorted(withdrawn_set),
            "depleted_pools": {
                "B": {"active": 4, "withdrawn": 2},
                "C": {"active": 5, "withdrawn": 1},
                "D": {"active": 5, "withdrawn": 1},
            },
            "forfeit_game_ids": forfeit_ids,
            "cancelled_game_ids": cancelled_ids,
        },
    )


def _set_result(
    game: Dict[str, Any],
    team_a_id: int,
    score_a: int,
    score_b: int,
    innings: float = 6.0,
    rain_shortened: bool = False,
    is_forfeit: bool = False,
) -> None:
    if game["team1_id"] == team_a_id:
        s1, s2 = score_a, score_b
    elif game["team2_id"] == team_a_id:
        s1, s2 = score_b, score_a
    else:
        raise ValueError(f"team_a_id={team_a_id} not in Game {game['id']} ({game['team1_id']}, {game['team2_id']})")

    if is_forfeit:
        game["status"] = "forfeit"
    else:
        game["status"] = "completed"

    winner_id = None
    loser_id = None
    is_tie = s1 == s2 and not is_forfeit
    if s1 > s2:
        winner_id, loser_id = game["team1_id"], game["team2_id"]
    elif s2 > s1:
        winner_id, loser_id = game["team2_id"], game["team1_id"]

    game["result"] = {
        "team1_score": s1,
        "team2_score": s2,
        "innings_played": innings,
        "winner_id": winner_id,
        "loser_id": loser_id,
        "is_forfeit": is_forfeit,
        "is_tie": is_tie,
        "rain_shortened": rain_shortened,
    }


def _generate_confusing_play(
    root: Path, hotels: List[Hotel], fields: List[Field], teams: List[Team], umpires: List[Umpire]
) -> None:
    """
    Construct realistic tiebreaker & seeding puzzles across all 4 pools:
    - Pool A: 3-way circular H2H tie (T1 > T2 > T3 > T1), blowout 17-1 win (capped +-8),
              rain-shortened 4-inning game so RA/Inning crowns T2, and T1/T3 tied at RA/IP=0.667
              so revert_to_head_to_head=True puts T3 #2 vs False putting T1 #2 on capped RD/RS!
    - Pool B: Mid-pool withdrawal creating a forfeit policy fork between X and Y.
    - Pool C: Ties comparing Points vs Win% (1-0-2 vs 2-1-0 and 1-1-1 vs 1-0-1).
    - Pool D: Cross-pool wildcard tiebreak puzzle.
    """
    out = root / "confusing_play"
    matrix = build_travel_matrix(hotels, fields, teams=teams)
    teams_out = [asdict(t) for t in teams]
    schedule = _build_base_schedule(teams)

    by_pool: Dict[str, List[Team]] = {"A": [], "B": [], "C": [], "D": []}
    for t in teams:
        by_pool[t.pool or "A"].append(t)

    def pool_games(pool_name: str) -> List[Dict[str, Any]]:
        return [g for g in schedule if g["round"] == "pool_play" and g["pool"] == pool_name]

    def find_game(pool_name: str, a: int, b: int) -> Dict[str, Any]:
        for g in pool_games(pool_name):
            if {g["team1_id"], g["team2_id"]} == {a, b}:
                return g
        raise KeyError(f"Game ({a}, {b}) not found in Pool {pool_name}")

    # --- POOL A ---
    a_ids = [t.id for t in sorted(by_pool["A"], key=lambda t: t.seed)]
    t1, t2, t3, t4, t5, t6 = a_ids
    # Matchups in _pool_matchups:
    # (t1,t2), (t3,t4), (t5,t6), (t1,t3), (t2,t5), (t4,t6), (t1,t4), (t2,t6), (t3,t5)
    # Wait: make the circular triangle (t1, t2, t3) ALL play each other?
    # In _pool_matchups, t2 and t3 don't play! Use (t1, t2, t3) -> instead use triangle (t1, t2, t5)?
    # Check edges in _pool_matchups:
    # t1 plays: t2, t3, t4
    # t2 plays: t1, t5, t6
    # t3 plays: t4, t1, t5
    # t4 plays: t3, t6, t1
    # t5 plays: t6, t2, t3
    # t6 plays: t5, t4, t2
    # Clean triangle exists? Let's check: (t1, t3, t4)! Edges: (t1,t3), (t3,t4), (t1,t4) ALL exist!
    a1, a2, a3 = t1, t3, t4
    # Circular H2H: a1 beats a2, a2 beats a3, a3 beats a1!
    # Also ensure ALL three finish 2-1:
    # a1 plays a2 (W), a3 (L), t2 (W) -> 2-1
    # a2 plays a3 (W), a1 (L), t5 (W) -> 2-1
    # a3 plays a1 (W), a2 (L), t6 (W) -> 2-1
    # Target stats (all 3 finish 2-1):
    # - a2 (wins Pool A on RA/IP): 8 RA in 16 IP (0.500 RA/IP) via rain-shortened 4-inn game
    # - a1: 12 RA in 18 IP (0.667 RA/IP), HUGE 17-1 blowout win -> high RS & uncapped RD, Capped RD = +8+1-4 = +5
    # - a3: 12 RA in 18 IP (0.667 RA/IP), beat a1 H2H! Capped RD = +3+1-1 = +3 (lower than a1!)
    # So:
    # - With revert_to_head_to_head=True: a2 #1 (RA/IP 0.500), then a1 vs a3 revert to H2H -> a3 #2, a1 #3!
    # - With revert_to_head_to_head=False: a2 #1 (RA/IP 0.500), then a1 vs a3 continue to Capped RD -> a1 #2 (+5), a3 #3 (+3)!
    _set_result(find_game("A", a1, a2), a1, 5, 4, innings=6.0)  # a1 W (+1 cap), a2 L (-1 cap); a1 RA=4, a2 RA=5
    _set_result(find_game("A", a2, a3), a2, 4, 3, innings=6.0)  # a2 W (+1 cap), a3 L (-1 cap); a2 RA=3, a3 RA=4
    _set_result(find_game("A", a3, a1), a3, 7, 3, innings=6.0)  # a3 W (+4 cap), a1 L (-4 cap); a3 RA=3, a1 RA=7
    _set_result(
        find_game("A", a1, t2), a1, 17, 1, innings=6.0
    )  # a1 blowout! (+8 cap, RA=1 -> total RA=12, IP=18, CapRD=+5)
    _set_result(
        find_game("A", a2, t5), a2, 6, 0, innings=4.0, rain_shortened=True
    )  # a2 rain-shortened! (total RA=8, IP=16 -> 0.500 RA/IP!)
    _set_result(find_game("A", a3, t6), a3, 6, 5, innings=6.0)  # a3 W (+1 cap -> total RA=12, IP=18, CapRD=+4)
    # Remaining Pool A games (t2, t5, t6) -> keep below 2-1
    _set_result(find_game("A", t5, t6), t5, 4, 3, innings=6.0)
    _set_result(find_game("A", t2, t5), t2, 3, 2, innings=6.0)
    _set_result(find_game("A", t2, t6), t6, 4, 2, innings=6.0)

    # Check Pool A edge overwrite bug! find_game("A", a2, t5) IS (t3, t5) and find_game("A", t2, t5) IS (t2, t5) -> disjoint!
    # Re-verify a2=t3 games: (t3,t4), (t1,t3), (t3,t5). None overlap with (t2,t5)!

    # --- POOL B (Forfeit Policy Fork) ---
    b_ids = [t.id for t in sorted(by_pool["B"], key=lambda t: t.seed)]
    b0, b1, b2, b3, b4, b5 = b_ids
    # Withdraw b1 so b4 gets a forfeit win (edge (b1, b4) exists!).
    # Contender X = b4 (plays b1 forfeit, b0 real, b2 real)
    # Contender Y = b0 (plays b1 forfeit? Wait: avoid b0 playing b1!)
    # Check b1 edges: (b0,b1), (b1,b4), (b1,b5).
    # So pick Contender X = b4 (has forfeit vs b1) and Contender Y = b3 (plays b2, b5, b0 -> NO forfeit!).
    for t in teams_out:
        if t["id"] == b1:
            t["status"] = "withdrawn"
            t["withdrawn_at"] = "2026-07-17T18:00:00"
            t["withdrawal_reason"] = "Withdrew mid-pool due to injury"
    # b4 (X): forfeit W vs b1, real W vs b2 (7-4), real L vs b0 (3-5) -> real 1-1, 9 RA in 12 IP (0.750 RA/IP); full forfeit: 9 RA in 18 IP (0.500)!
    # b3 (Y): real W vs b2 (6-3), real W vs b5 (5-3), real L vs b0 (2-4) -> 2-1, 10 RA in 18 IP (0.556 RA/IP)
    # b0: real W vs b3 (4-2), real L vs b2 (1-6), forfeit W vs b1 -> keep b0 out of tie? Make b0 play forfeit W, wait b0 beats b3 and b4 -> b0 is 2-1 too, make b0 lose to b2 (1-6) so b0 RA=10? Make b0 lose 1-9 to b2 so b0 RA=14 (clear #3)
    # Wait: b0 plays (b0,b1), (b0,b2), (b0,b3)! It does NOT play b4! So use b4's real opponent b2!
    # Check b4 edges: (b1,b4), (b2,b4), (b0,b4)? No, b4 plays: b1, b2, and (not b0) -> in _pool_matchups:
    # (0,1), (2,3), (4,5), (0,2), (1,4), (3,5), (0,3), (1,5), (2,4)
    # b4 plays: b5, b1, b2!
    _set_result(find_game("B", b1, b4), b4, 7, 0, innings=0.0, is_forfeit=True)
    _set_result(find_game("B", b4, b5), b4, 6, 4, innings=6.0)
    _set_result(
        find_game("B", b2, b4), b2, 5, 4, innings=6.0
    )  # b4 real: 1-1, 9 RA / 12 IP = 0.750 (forfeit_full: 0.500!)
    _set_result(find_game("B", b2, b3), b3, 6, 3, innings=6.0)
    _set_result(find_game("B", b3, b5), b3, 5, 3, innings=6.0)
    _set_result(find_game("B", b0, b3), b0, 4, 2, innings=6.0)  # b3 real: 2-1, 10 RA / 18 IP = 0.556
    _set_result(find_game("B", b0, b1), b0, 7, 0, innings=0.0, is_forfeit=True)
    _set_result(
        find_game("B", b0, b2), b2, 10, 1, innings=6.0
    )  # b0 RA=12 in 12 IP (1.000) -> clearly behind b3 and b4 under wl_only
    _set_result(find_game("B", b1, b5), b5, 7, 0, innings=0.0, is_forfeit=True)

    # --- POOL C (Ties: Points vs Win%) ---
    c_ids = [t.id for t in sorted(by_pool["C"], key=lambda t: t.seed)]
    c0, c1, c2, c3, c4, c5 = c_ids
    # c0: 1-0-2 (Win%=0.667, Pts=4), c1: 2-1-0 (Win%=0.667, Pts=4), tied record!
    _set_result(find_game("C", c0, c1), c0, 4, 4, innings=6.0)  # tie
    _set_result(find_game("C", c0, c2), c0, 3, 3, innings=6.0)  # tie
    _set_result(find_game("C", c0, c3), c0, 6, 2, innings=6.0)  # c0 W -> 1-0-2 (9 RA / 18 IP = 0.500)
    _set_result(find_game("C", c1, c4), c1, 6, 2, innings=6.0)
    _set_result(find_game("C", c1, c5), c5, 5, 2, innings=6.0)  # c1: 1-1-1 (Win%=0.500, Pts=3)
    _set_result(find_game("C", c2, c3), c2, 5, 2, innings=6.0)
    _set_result(find_game("C", c2, c4), c4, 4, 3, innings=6.0)  # c2: 1-1-1
    _set_result(find_game("C", c3, c5), c3, 5, 4, innings=6.0)  # c3: 1-2-0
    _set_result(find_game("C", c4, c5), c4, 5, 2, innings=6.0)  # c4: 2-1-0 (Win%=0.667, Pts=4, RA/IP=0.611)
    # Note: c0 (1-0-2) and c4 (2-1-0) both have Win%=0.667 and Pts=4; c0 wins on RA/IP (0.500 vs 0.611)!

    # --- POOL D (Cross-pool Wildcard Battle) ---
    d_ids = [t.id for t in sorted(by_pool["D"], key=lambda t: t.seed)]
    d0, d1, d2, d3, d4, d5 = d_ids
    _set_result(find_game("D", d0, d1), d0, 6, 1, innings=6.0)
    _set_result(find_game("D", d0, d2), d0, 5, 2, innings=6.0)
    _set_result(find_game("D", d0, d3), d0, 4, 1, innings=6.0)  # d0: 3-0 (Pool D #1)
    _set_result(find_game("D", d1, d4), d1, 7, 2, innings=6.0)
    _set_result(find_game("D", d1, d5), d1, 4, 2, innings=6.0)  # d1: 2-1, RA=10/18=0.556 (strong wildcard!)
    _set_result(find_game("D", d2, d3), d2, 6, 3, innings=6.0)
    _set_result(find_game("D", d2, d4), d2, 5, 2, innings=6.0)  # d2: 2-1, RA=10/18=0.556 (tied with d1, loses H2H/RD)
    _set_result(find_game("D", d3, d5), d3, 5, 3, innings=6.0)  # d3: 1-2
    _set_result(find_game("D", d4, d5), d4, 4, 2, innings=6.0)  # d4: 1-2, d5: 0-3

    _write_json(
        out / "tournament_info.json",
        _tournament_info(
            "Omaha 15U Classic — Confusing Play",
            "Engineered tiebreakers: 3-way circular H2H, rain-shortened innings, blowout cap, forfeit fork, ties, and wildcards.",
        ),
    )
    _write_json(out / "hotels.json", [asdict(h) for h in hotels])
    _write_json(out / "fields.json", [asdict(f) for f in fields])
    _write_json(out / "teams.json", teams_out)
    _write_json(out / "umpires.json", [asdict(u) for u in umpires])
    _write_json(out / "schedule.json", schedule)
    save_travel_matrix(matrix, str(out / "travel_matrix.json"))
    _write_json(
        out / "scenario_notes.json",
        {
            "pool_a": {
                "puzzles": [
                    "3-way circular H2H",
                    "rain-shortened innings (4 IP)",
                    "17-1 blowout capped at +-8",
                    "revert_to_head_to_head toggle",
                ],
                "triangle_team_ids": [a1, a2, a3],
                "expected_winner_ra_ip": a2,
                "expected_second_with_revert": a3,
                "expected_second_without_revert": a1,
            },
            "pool_b": {
                "puzzles": ["withdrawn team mid-pool", "forfeit_wl_only vs forfeit_full vs void_withdrawn"],
                "withdrawn_team_id": b1,
                "forfeit_contender_id": b4,
                "full_games_contender_id": b3,
            },
            "pool_c": {
                "puzzles": ["ties", "1-0-2 vs 2-1-0 exact Win% / Points tie"],
                "tied_contenders": [c0, c4],
            },
            "pool_d": {
                "puzzles": ["cross-pool wildcard tiebreaks"],
                "pool_winner_id": d0,
                "wildcard_contenders": [d1, d2],
            },
        },
    )


def generate_all_scenarios(output_root: str = "data/scenarios") -> List[Path]:
    root = Path(output_root)
    hotels = _base_hotels()
    fields = _base_fields()
    teams = _base_teams()
    umpires = _base_umpires()

    _generate_best_case(root, hotels, fields, teams, umpires)
    _generate_bad_storms(root, hotels, fields, teams, umpires)
    _generate_team_dropouts(root, hotels, fields, teams, umpires)
    _generate_confusing_play(root, hotels, fields, teams, umpires)

    return [root / name for name in ("best_case", "bad_storms", "team_dropouts", "confusing_play")]


if __name__ == "__main__":
    paths = generate_all_scenarios()
    for p in paths:
        print(f"Generated scenario: {p}")
