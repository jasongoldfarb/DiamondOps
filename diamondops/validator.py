from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from diamondops.models import Field, Game, Team, TournamentData, ValidationIssue

ACTIVE_SCHEDULE_STATUSES = {"scheduled", "in_progress", "completed", "delayed"}


def _parse_window(game: Game) -> Optional[Tuple[datetime, datetime]]:
    if not game.start_time:
        return None
    start = datetime.fromisoformat(game.start_time)
    end = start + timedelta(minutes=int(game.duration_minutes))
    return start, end


def _overlaps(a: Tuple[datetime, datetime], b: Tuple[datetime, datetime]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _check_overlap_group(
    grouped: Dict[object, List[Tuple[Game, Tuple[datetime, datetime]]]],
    code: str,
    label: str,
    id_key: str,
    issues: List[ValidationIssue],
) -> None:
    for entity_key, items in sorted(grouped.items(), key=lambda kv: str(kv[0])):
        ordered = sorted(items, key=lambda pair: (pair[1][0], pair[0].id))
        for i in range(len(ordered)):
            g1, w1 = ordered[i]
            for j in range(i + 1, len(ordered)):
                g2, w2 = ordered[j]
                if w2[0] >= w1[1]:
                    break
                if _overlaps(w1, w2):
                    if code == "COACH_DOUBLE_BOOKED":
                        g1_teams = {g1.team1_id, g1.team2_id} - {None}
                        g2_teams = {g2.team1_id, g2.team2_id} - {None}
                        if g1_teams & g2_teams:
                            # Same team already reported under TEAM_DOUBLE_BOOKED
                            continue
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code=code,
                            message=(
                                f"{label} {entity_key} double-booked between "
                                f"Game {g1.id} ({w1[0].isoformat()}) and Game {g2.id} ({w2[0].isoformat()})"
                            ),
                            entity_ids={id_key: entity_key, "game_ids": [g1.id, g2.id]},
                        )
                    )


def _check_transit_buffers(
    grouped: Dict[object, List[Tuple[Game, Tuple[datetime, datetime]]]],
    field_by_id: Dict[int, Field],
    buffer_minutes: int,
    code: str,
    label: str,
    id_key: str,
    issues: List[ValidationIssue],
) -> None:
    if buffer_minutes <= 0:
        return
    for entity_key, items in sorted(grouped.items(), key=lambda kv: str(kv[0])):
        ordered = sorted(items, key=lambda pair: (pair[1][0], pair[0].id))
        for i in range(len(ordered) - 1):
            g1, w1 = ordered[i]
            g2, w2 = ordered[i + 1]
            if w1[0].date() != w2[0].date():
                continue
            f1 = field_by_id.get(g1.field_id) if g1.field_id is not None else None
            f2 = field_by_id.get(g2.field_id) if g2.field_id is not None else None
            if not (f1 and f2 and f1.complex and f2.complex and f1.complex != f2.complex):
                continue
            gap_minutes = (w2[0] - w1[1]).total_seconds() / 60.0
            if 0.0 <= gap_minutes < buffer_minutes:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code=code,
                        message=(
                            f"{label} {entity_key} has only {gap_minutes:.0f}m transit between "
                            f"Game {g1.id} ({f1.complex}) and Game {g2.id} ({f2.complex}) "
                            f"(< {buffer_minutes}m buffer)"
                        ),
                        entity_ids={
                            id_key: entity_key,
                            "game_ids": [g1.id, g2.id],
                            "gap_minutes": round(gap_minutes, 1),
                        },
                    )
                )


def _check_field_turnaround_buffers(
    grouped: Dict[object, List[Tuple[Game, Tuple[datetime, datetime]]]],
    buffer_minutes: int,
    issues: List[ValidationIssue],
) -> None:
    if buffer_minutes <= 0:
        return
    for field_id, items in sorted(grouped.items(), key=lambda kv: str(kv[0])):
        ordered = sorted(items, key=lambda pair: (pair[1][0], pair[0].id))
        for i in range(len(ordered) - 1):
            g1, w1 = ordered[i]
            g2, w2 = ordered[i + 1]
            if w1[0].date() != w2[0].date():
                continue
            gap_minutes = (w2[0] - w1[1]).total_seconds() / 60.0
            if 0.0 <= gap_minutes < buffer_minutes:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code="FIELD_TURNAROUND_BUFFER",
                        message=(
                            f"Field {field_id} has only {gap_minutes:.0f}m turnaround between "
                            f"Game {g1.id} and Game {g2.id} (< {buffer_minutes}m buffer)"
                        ),
                        entity_ids={
                            "field_id": field_id,
                            "game_ids": [g1.id, g2.id],
                            "gap_minutes": round(gap_minutes, 1),
                        },
                    )
                )


def _check_duplicate_ids(
    items: List[object],
    entity_label: str,
    id_key: str,
    issues: List[ValidationIssue],
) -> None:
    seen: set = set()
    reported: set = set()
    for item in items:
        eid = getattr(item, "id", None)
        if eid in seen and eid not in reported:
            reported.add(eid)
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="DUPLICATE_ID",
                    message=f"Duplicate {entity_label} id={eid} detected",
                    entity_ids={id_key: eid},
                )
            )
        seen.add(eid)


def validate_tournament(data: TournamentData, transit_buffer_minutes: int = 30) -> List[ValidationIssue]:
    """Validate structural integrity, conflicts, pool balance, curfews, and division rules."""
    issues: List[ValidationIssue] = []

    _check_duplicate_ids(data.hotels, "Hotel", "hotel_id", issues)
    _check_duplicate_ids(data.fields, "Field", "field_id", issues)
    _check_duplicate_ids(data.teams, "Team", "team_id", issues)
    _check_duplicate_ids(data.umpires, "Umpire", "umpire_id", issues)
    _check_duplicate_ids(data.schedule, "Game", "game_id", issues)

    hotel_by_id = {h.id: h for h in data.hotels}
    field_by_id: Dict[int, Field] = {f.id: f for f in data.fields}
    team_by_id: Dict[int, Team] = {t.id: t for t in data.teams}
    all_divisions = sorted({t.division for t in data.teams} | set(data.config.divisions))
    multi_division = len(all_divisions) > 1

    # 1. Missing coordinates when no precomputed travel matrix is available
    if data.travel_matrix is None:
        for h in data.hotels:
            if h.lat is None or h.lng is None:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code="MISSING_COORDINATES",
                        message=f"Hotel '{h.name}' (id={h.id}) is missing lat/lng coordinates",
                        entity_ids={"hotel_id": h.id},
                    )
                )
        for f in data.fields:
            if f.lat is None or f.lng is None:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code="MISSING_COORDINATES",
                        message=f"Field '{f.name}' (id={f.id}) is missing lat/lng coordinates",
                        entity_ids={"field_id": f.id},
                    )
                )

    # 2. Team references, pool balance, and pool org/coach collisions
    pools: Dict[str, List[Team]] = defaultdict(list)
    for team in data.teams:
        if team.is_local:
            if team.hotel_id is not None and team.hotel_id not in hotel_by_id:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_REFERENCE",
                        message=f"Team '{team.name}' (id={team.id}) references unknown hotel_id={team.hotel_id}",
                        entity_ids={"team_id": team.id, "hotel_id": team.hotel_id},
                    )
                )
            elif (
                team.hotel_id is None
                and (team.home_lat is None or team.home_lng is None)
                and data.travel_matrix is None
            ):
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code="MISSING_COORDINATES",
                        message=f"Local team '{team.name}' (id={team.id}) is missing home_lat/home_lng coordinates",
                        entity_ids={"team_id": team.id},
                    )
                )
        elif team.hotel_id is None or team.hotel_id not in hotel_by_id:
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="UNKNOWN_REFERENCE",
                    message=f"Team '{team.name}' (id={team.id}) references unknown hotel_id={team.hotel_id}",
                    entity_ids={"team_id": team.id, "hotel_id": team.hotel_id},
                )
            )
        if team.pool:
            pools[team.pool].append(team)

    pool_means: Dict[str, float] = {}
    for pool_name, pool_teams in sorted(pools.items()):
        if len(pool_teams) >= 3:
            pool_means[pool_name] = sum(t.seed for t in pool_teams) / len(pool_teams)

        org_seen: Dict[str, List[int]] = defaultdict(list)
        coach_seen: Dict[str, List[int]] = defaultdict(list)
        for t in pool_teams:
            if t.organization:
                org_seen[t.organization].append(t.id)
            if t.head_coach:
                coach_seen[t.head_coach].append(t.id)

        for org, tids in sorted(org_seen.items()):
            if len(tids) > 1:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code="POOL_COLLISION",
                        message=f"Pool {pool_name} has multiple teams from organization '{org}': {tids}",
                        entity_ids={"pool": pool_name, "organization": org, "team_ids": tids},
                    )
                )
        for coach, tids in sorted(coach_seen.items()):
            if len(tids) > 1:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code="POOL_COLLISION",
                        message=f"Pool {pool_name} has multiple teams coached by '{coach}': {tids}",
                        entity_ids={"pool": pool_name, "head_coach": coach, "team_ids": tids},
                    )
                )

    if len(pool_means) >= 2:
        min_pool = min(pool_means, key=lambda p: pool_means[p])
        max_pool = max(pool_means, key=lambda p: pool_means[p])
        spread = pool_means[max_pool] - pool_means[min_pool]
        threshold = max(2.5, len(data.teams) * 0.12)
        if spread > threshold:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    code="STACKED_POOL_IMBALANCE",
                    message=(
                        f"Pools are stacked/imbalanced: Pool {min_pool} mean seed={pool_means[min_pool]:.1f} "
                        f"vs Pool {max_pool} mean seed={pool_means[max_pool]:.1f} "
                        f"(spread={spread:.1f} > threshold={threshold:.1f})"
                    ),
                    entity_ids={
                        "best_pool": min_pool,
                        "worst_pool": max_pool,
                        "spread": round(spread, 2),
                    },
                )
            )

    # 3. Game-level checks and overlap maps
    team_windows: Dict[object, List[Tuple[Game, Tuple[datetime, datetime]]]] = defaultdict(list)
    field_windows: Dict[object, List[Tuple[Game, Tuple[datetime, datetime]]]] = defaultdict(list)
    coach_windows: Dict[object, List[Tuple[Game, Tuple[datetime, datetime]]]] = defaultdict(list)
    umpire_windows: Dict[object, List[Tuple[Game, Tuple[datetime, datetime]]]] = defaultdict(list)

    for game in data.schedule:
        status_norm = game.status.strip().lower()
        is_active_status = status_norm in ACTIVE_SCHEDULE_STATUSES
        is_scheduled = status_norm == "scheduled"

        # References
        field_obj: Optional[Field] = None
        if game.field_id is not None:
            field_obj = field_by_id.get(game.field_id)
            if field_obj is None:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_REFERENCE",
                        message=f"Game {game.id} references unknown field_id={game.field_id}",
                        entity_ids={"game_id": game.id, "field_id": game.field_id},
                    )
                )

        t1 = None
        if game.team1_id is not None:
            t1 = team_by_id.get(game.team1_id)
            if t1 is None:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_REFERENCE",
                        message=f"Game {game.id} references unknown team1_id={game.team1_id}",
                        entity_ids={"game_id": game.id, "team_id": game.team1_id},
                    )
                )

        t2 = None
        if game.team2_id is not None:
            t2 = team_by_id.get(game.team2_id)
            if t2 is None:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        code="UNKNOWN_REFERENCE",
                        message=f"Game {game.id} references unknown team2_id={game.team2_id}",
                        entity_ids={"game_id": game.id, "team_id": game.team2_id},
                    )
                )

        # Closed field scheduled
        if is_scheduled and field_obj is not None and not field_obj.is_available:
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="CLOSED_FIELD_SCHEDULED",
                    message=(
                        f"Game {game.id} is scheduled on unavailable field "
                        f"'{field_obj.name}' (status='{field_obj.status}')"
                    ),
                    entity_ids={"game_id": game.id, "field_id": field_obj.id},
                )
            )

        # Withdrawn team scheduled
        if is_scheduled:
            for team_obj in (t1, t2):
                if team_obj is not None and not team_obj.is_active:
                    issues.append(
                        ValidationIssue(
                            severity="error",
                            code="WITHDRAWN_TEAM_SCHEDULED",
                            message=(
                                f"Game {game.id} is scheduled with withdrawn/inactive team "
                                f"'{team_obj.name}' (status='{team_obj.status}')"
                            ),
                            entity_ids={"game_id": game.id, "team_id": team_obj.id},
                        )
                    )

        # Division checks
        if t1 is not None and t2 is not None and t1.division != t2.division:
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="DIVISION_MISMATCH",
                    message=(
                        f"Game {game.id} mixes divisions: '{t1.name}' ({t1.division}) vs '{t2.name}' ({t2.division})"
                    ),
                    entity_ids={"game_id": game.id, "divisions": [t1.division, t2.division]},
                )
            )
        elif multi_division and not game.division and (game.team1_placeholder or game.team2_placeholder):
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="DIVISION_MISMATCH",
                    message=(
                        f"Game {game.id} ({game.round}) has unscoped bracket placeholders "
                        f"in a multi-division tournament ({all_divisions})"
                    ),
                    entity_ids={"game_id": game.id, "divisions": all_divisions},
                )
            )
        elif (
            field_obj is not None
            and game.division
            and "/" not in game.division
            and field_obj.allowed_divisions
            and game.division not in field_obj.allowed_divisions
        ):
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="DIVISION_MISMATCH",
                    message=(
                        f"Game {game.id} ({game.division}) assigned to incompatible field "
                        f"'{field_obj.name}' (allowed={field_obj.allowed_divisions})"
                    ),
                    entity_ids={
                        "game_id": game.id,
                        "field_id": field_obj.id,
                        "division": game.division,
                    },
                )
            )

        # Time window checks
        window = _parse_window(game)
        if window is None or not is_active_status:
            continue

        # Curfew check
        if is_scheduled and field_obj is not None:
            end_dt = window[1]
            end_minutes = end_dt.hour * 60 + end_dt.minute
            curfew_minutes = int(round(float(field_obj.curfew_hour) * 60))
            unlit_minutes = int(round(float(data.config.unlit_curfew_hour) * 60))
            if not field_obj.has_lights:
                curfew_minutes = min(curfew_minutes, unlit_minutes)
            if end_dt.date() > window[0].date() or end_minutes > curfew_minutes:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        code="CURFEW_VIOLATION",
                        message=(
                            f"Game {game.id} ends at {end_dt.strftime('%H:%M')} past curfew "
                            f"({curfew_minutes // 60:02d}:{curfew_minutes % 60:02d}) on '{field_obj.name}'"
                        ),
                        entity_ids={"game_id": game.id, "field_id": field_obj.id},
                    )
                )

        if game.field_id is not None:
            field_windows[game.field_id].append((game, window))

        for team_obj in (t1, t2):
            if team_obj is not None:
                team_windows[team_obj.id].append((game, window))
                if team_obj.head_coach:
                    coach_windows[team_obj.head_coach].append((game, window))

        for uid in set(game.umpire_ids):
            umpire_windows[uid].append((game, window))

    _check_overlap_group(team_windows, "TEAM_DOUBLE_BOOKED", "Team", "team_id", issues)
    _check_overlap_group(field_windows, "FIELD_DOUBLE_BOOKED", "Field", "field_id", issues)
    _check_overlap_group(coach_windows, "COACH_DOUBLE_BOOKED", "Coach", "head_coach", issues)
    _check_overlap_group(umpire_windows, "UMPIRE_DOUBLE_BOOKED", "Umpire", "umpire_id", issues)
    _check_field_turnaround_buffers(field_windows, int(data.config.buffer_minutes), issues)
    _check_transit_buffers(
        coach_windows, field_by_id, transit_buffer_minutes, "COACH_TRANSIT_BUFFER", "Coach", "head_coach", issues
    )
    _check_transit_buffers(
        umpire_windows, field_by_id, transit_buffer_minutes, "UMPIRE_TRANSIT_BUFFER", "Umpire", "umpire_id", issues
    )

    return issues
