from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from diamondops.models import Game, SeedingPolicy, Team


@dataclass
class PoolAuditResult:
    pool_counts: Dict[str, int]
    pool_mean_seeds: Dict[str, float]
    seed_spread: float
    org_collisions: Dict[str, List[Tuple[str, List[int]]]]
    coach_collisions: Dict[str, List[Tuple[str, List[int]]]]
    is_balanced: bool
    warnings: List[str] = field(default_factory=list)


@dataclass
class TeamStanding:
    team_id: int
    team_name: str
    pool: str
    division: str
    pre_seed: int
    pool_rank: int = 0
    overall_seed: Optional[int] = None
    games_played: int = 0
    wins: int = 0
    losses: int = 0
    ties: int = 0
    forfeit_wins: int = 0
    forfeit_losses: int = 0
    points: int = 0
    win_pct: float = 0.0
    runs_scored: int = 0
    runs_allowed: int = 0
    innings_played: float = 0.0
    ra_per_inning: float = 0.0
    ra_per_game: float = 0.0
    capped_run_diff: int = 0
    capped_run_diff_per_game: float = 0.0
    rs_per_game: float = 0.0
    stat_games: int = 0
    is_active: bool = True
    tiebreak_notes: List[str] = field(default_factory=list)


@dataclass
class StandingsReport:
    policy: SeedingPolicy
    pool_standings: Dict[str, List[TeamStanding]]
    overall_standings: List[TeamStanding]
    warnings: List[str] = field(default_factory=list)


@dataclass
class BracketMatchup:
    slot: int
    round: str
    high_seed: int
    low_seed: Optional[int]
    high_team_id: int
    high_team_name: str
    low_team_id: Optional[int]
    low_team_name: Optional[str]
    is_bye: bool


@dataclass
class BracketSeedingResult:
    bracket_size: int
    byes: int
    seeded_teams: List[TeamStanding]
    round_one_matchups: List[BracketMatchup]
    warnings: List[str] = field(default_factory=list)


def _collision_count(
    team: Team,
    pool_teams: List[Team],
    avoid_org: bool,
    avoid_coach: bool,
) -> int:
    collisions = 0
    for other in pool_teams:
        if avoid_org and team.organization and other.organization == team.organization:
            collisions += 1
        if avoid_coach and team.head_coach and other.head_coach == team.head_coach:
            collisions += 1
    return collisions


def _pool_labels(num_pools: int) -> List[str]:
    return [chr(ord("A") + i) if i < 26 else f"P{i + 1}" for i in range(num_pools)]


def generate_snake_pools(
    teams: List[Team],
    num_pools: int,
    policy: Optional[SeedingPolicy] = None,
) -> Tuple[Dict[str, List[Team]], List[str]]:
    """Assign active teams into snake-drafted pools while avoiding org/coach collisions."""
    if num_pools <= 0:
        raise ValueError("num_pools must be positive")

    cfg = policy or SeedingPolicy()
    labels = _pool_labels(num_pools)
    active = sorted([t for t in teams if t.is_active], key=lambda t: (t.seed, t.id))
    pools: Dict[str, List[Team]] = {label: [] for label in labels}
    warnings: List[str] = []

    bands: List[List[Team]] = [active[i : i + num_pools] for i in range(0, len(active), num_pools)]
    for band_idx, band in enumerate(bands):
        target_order = labels if band_idx % 2 == 0 else list(reversed(labels))
        available_pools = target_order[: len(band)]
        remaining_teams = list(band)

        for pool_label in available_pools:
            # Prefer team with lowest collision count, breaking ties by original snake order
            best_idx = 0
            best_score: Optional[Tuple[int, int]] = None
            for idx, candidate in enumerate(remaining_teams):
                score = (
                    _collision_count(
                        candidate,
                        pools[pool_label],
                        cfg.avoid_same_org_in_pool,
                        cfg.avoid_same_coach_in_pool,
                    ),
                    idx,
                )
                if best_score is None or score < best_score:
                    best_score = score
                    best_idx = idx
            chosen = remaining_teams.pop(best_idx)
            pools[pool_label].append(chosen)

    # Second pass: resolve any leftover collision by swapping within the same snake band
    for band_idx in range(len(bands)):
        for p1 in labels:
            if band_idx >= len(pools[p1]):
                continue
            t1 = pools[p1][band_idx]
            others_p1 = [t for idx, t in enumerate(pools[p1]) if idx != band_idx]
            if _collision_count(t1, others_p1, cfg.avoid_same_org_in_pool, cfg.avoid_same_coach_in_pool) == 0:
                continue
            swapped = False
            for p2 in labels:
                if p2 == p1 or band_idx >= len(pools[p2]):
                    continue
                t2 = pools[p2][band_idx]
                others_p2 = [t for idx, t in enumerate(pools[p2]) if idx != band_idx]
                before = (
                    _collision_count(t1, others_p1, cfg.avoid_same_org_in_pool, cfg.avoid_same_coach_in_pool)
                    + _collision_count(t2, others_p2, cfg.avoid_same_org_in_pool, cfg.avoid_same_coach_in_pool)
                )
                after = (
                    _collision_count(t2, others_p1, cfg.avoid_same_org_in_pool, cfg.avoid_same_coach_in_pool)
                    + _collision_count(t1, others_p2, cfg.avoid_same_org_in_pool, cfg.avoid_same_coach_in_pool)
                )
                if after < before:
                    pools[p1][band_idx], pools[p2][band_idx] = t2, t1
                    swapped = True
                    break
            if not swapped:
                warnings.append(
                    f"Unable to eliminate org/coach collision for '{t1.name}' in Pool {p1}"
                )

    return pools, warnings


def audit_pools(teams: List[Team]) -> PoolAuditResult:
    """Audit existing pool assignments for seed balance and org/coach collisions."""
    grouped: Dict[str, List[Team]] = defaultdict(list)
    for t in teams:
        if t.pool:
            grouped[t.pool].append(t)

    pool_counts: Dict[str, int] = {}
    pool_means: Dict[str, float] = {}
    org_collisions: Dict[str, List[Tuple[str, List[int]]]] = {}
    coach_collisions: Dict[str, List[Tuple[str, List[int]]]] = {}
    warnings: List[str] = []

    for pool_name in sorted(grouped):
        p_teams = grouped[pool_name]
        pool_counts[pool_name] = len(p_teams)
        pool_means[pool_name] = round(sum(t.seed for t in p_teams) / max(len(p_teams), 1), 2)

        orgs: Dict[str, List[int]] = defaultdict(list)
        coaches: Dict[str, List[int]] = defaultdict(list)
        for t in p_teams:
            if t.organization:
                orgs[t.organization].append(t.id)
            if t.head_coach:
                coaches[t.head_coach].append(t.id)

        p_org_col = [(org, tids) for org, tids in sorted(orgs.items()) if len(tids) > 1]
        p_coach_col = [(coach, tids) for coach, tids in sorted(coaches.items()) if len(tids) > 1]
        if p_org_col:
            org_collisions[pool_name] = p_org_col
            for org, tids in p_org_col:
                warnings.append(f"Pool {pool_name}: organization '{org}' appears multiple times ({tids})")
        if p_coach_col:
            coach_collisions[pool_name] = p_coach_col
            for coach, tids in p_coach_col:
                warnings.append(f"Pool {pool_name}: coach '{coach}' appears multiple times ({tids})")

    spread = 0.0
    if len(pool_means) >= 2:
        spread = round(max(pool_means.values()) - min(pool_means.values()), 2)

    threshold = max(2.5, len(teams) * 0.12)
    is_balanced = spread <= threshold
    if not is_balanced:
        warnings.append(
            f"Pool mean-seed spread ({spread:.2f}) exceeds balance threshold ({threshold:.2f})"
        )

    return PoolAuditResult(
        pool_counts=pool_counts,
        pool_mean_seeds=pool_means,
        seed_spread=spread,
        org_collisions=org_collisions,
        coach_collisions=coach_collisions,
        is_balanced=is_balanced,
        warnings=warnings,
    )


@dataclass
class _CountedGame:
    team1_id: int
    team2_id: int
    winner_id: Optional[int]
    is_tie: bool
    is_forfeit: bool


def _compute_h2h_win_pcts(
    group_ids: Set[int],
    counted_games: List[_CountedGame],
) -> Tuple[Optional[Dict[int, float]], bool]:
    """
    Compute head-to-head win% among teams in `group_ids`.
    Returns (win_pct_map_or_None, is_circular_or_incomplete_flag).
    Only applies when every pair inside `group_ids` has played at least one game.
    """
    if len(group_ids) < 2:
        return None, False

    played_pairs: Set[Tuple[int, int]] = set()
    wins: Dict[int, float] = {tid: 0.0 for tid in group_ids}
    games: Dict[int, int] = {tid: 0 for tid in group_ids}

    for g in counted_games:
        if g.team1_id in group_ids and g.team2_id in group_ids:
            pair = (min(g.team1_id, g.team2_id), max(g.team1_id, g.team2_id))
            played_pairs.add(pair)
            games[g.team1_id] += 1
            games[g.team2_id] += 1
            if g.is_tie:
                wins[g.team1_id] += 0.5
                wins[g.team2_id] += 0.5
            elif g.winner_id == g.team1_id:
                wins[g.team1_id] += 1.0
            elif g.winner_id == g.team2_id:
                wins[g.team2_id] += 1.0

    # Check complete sub-graph
    ordered_ids = sorted(group_ids)
    for i in range(len(ordered_ids)):
        for j in range(i + 1, len(ordered_ids)):
            if (ordered_ids[i], ordered_ids[j]) not in played_pairs:
                return None, False

    pcts = {tid: (wins[tid] / games[tid] if games[tid] > 0 else 0.0) for tid in group_ids}
    distinct = {round(v, 6) for v in pcts.values()}
    if len(distinct) == 1:
        return None, True
    return pcts, False


def _metric_value(
    standing: TeamStanding,
    criterion: str,
    policy: SeedingPolicy,
    group: List[TeamStanding],
) -> Tuple[float, bool, str]:
    """
    Return (rounded_value, higher_is_better, readable_label).
    """
    if criterion == "points_or_win_pct":
        if policy.ranking_metric == "points":
            return float(standing.points), True, f"Points ({standing.points})"
        return round(standing.win_pct, 6), True, f"Win% ({standing.win_pct:.3f})"
    if criterion == "runs_allowed_per_inning":
        # Fall back to RA/Game if any team in the group has no recorded innings
        if any(s.innings_played <= 0 for s in group):
            val = standing.ra_per_game if standing.stat_games > 0 else 999.0
            return round(val, 6), False, f"RA/Game ({val:.3f}, innings fallback)"
        val = standing.ra_per_inning
        return round(val, 6), False, f"RA/IP ({val:.3f})"
    if criterion == "runs_allowed_per_game":
        val = standing.ra_per_game if standing.stat_games > 0 else 999.0
        return round(val, 6), False, f"RA/Game ({val:.3f})"
    if criterion == "capped_run_diff":
        # Use per-game average when games differ inside a tied group, total otherwise
        if len({s.stat_games for s in group}) > 1:
            val = standing.capped_run_diff_per_game
            return round(val, 6), True, f"Capped RD/G ({val:+.2f})"
        val = float(standing.capped_run_diff)
        return val, True, f"Capped RD ({int(val):+d})"
    if criterion == "runs_scored_per_game":
        val = standing.rs_per_game
        return round(val, 6), True, f"RS/G ({val:.3f})"
    if criterion == "pre_seed":
        return float(standing.pre_seed), False, f"Pre-seed (#{standing.pre_seed})"
    raise ValueError(f"Unknown tiebreaker criterion: {criterion}")


def _rank_group(
    group: List[TeamStanding],
    counted_games: List[_CountedGame],
    policy: SeedingPolicy,
    start_idx: int = 0,
    is_reverted: bool = False,
) -> List[TeamStanding]:
    if len(group) <= 1:
        return list(group)

    order = policy.tiebreaker_order
    for idx in range(start_idx, len(order)):
        criterion = order[idx]

        if criterion == "head_to_head":
            group_ids = {s.team_id for s in group}
            h2h_map, is_circle = _compute_h2h_win_pcts(group_ids, counted_games)
            if h2h_map is None:
                if is_circle and len(group) >= 3:
                    for s in group:
                        s.tiebreak_notes.append(f"{len(group)}-way circular H2H tie; fell through")
                continue

            buckets: Dict[float, List[TeamStanding]] = defaultdict(list)
            for s in group:
                buckets[round(h2h_map[s.team_id], 6)].append(s)

            if len(buckets) > 1:
                prefix = "Reverted to H2H" if is_reverted else "Head-to-Head"
                result: List[TeamStanding] = []
                for key in sorted(buckets.keys(), reverse=True):
                    sub = buckets[key]
                    for s in sub:
                        s.tiebreak_notes.append(f"{prefix} ({key:.3f})")
                    if len(sub) > 1:
                        next_start = idx + 1
                        result.extend(_rank_group(sub, counted_games, policy, start_idx=next_start))
                    else:
                        result.extend(sub)
                return result
            continue

        buckets = defaultdict(list)
        labels: Dict[int, str] = {}
        higher_is_better = True
        for s in group:
            val, hib, label = _metric_value(s, criterion, policy, group)
            higher_is_better = hib
            buckets[val].append(s)
            labels[s.team_id] = label

        if len(buckets) > 1:
            result = []
            for key in sorted(buckets.keys(), reverse=higher_is_better):
                sub = buckets[key]
                if criterion != "points_or_win_pct":
                    for s in sub:
                        s.tiebreak_notes.append(f"Broke tie on {labels[s.team_id]}")
                if len(sub) > 1:
                    if (
                        len(group) >= 3
                        and len(sub) < len(group)
                        and policy.revert_to_head_to_head
                        and "head_to_head" in order
                        and criterion != "points_or_win_pct"
                    ):
                        h2h_idx = order.index("head_to_head")
                        result.extend(
                            _rank_group(
                                sub,
                                counted_games,
                                policy,
                                start_idx=h2h_idx,
                                is_reverted=True,
                            )
                        )
                    else:
                        result.extend(_rank_group(sub, counted_games, policy, start_idx=idx + 1))
                else:
                    result.extend(sub)
            return result

    return sorted(group, key=lambda s: (s.pre_seed, s.team_id))


def compute_standings(
    teams: List[Team],
    games: List[Game],
    policy: Optional[SeedingPolicy] = None,
) -> StandingsReport:
    """Compute pool and overall standings using a configurable SeedingPolicy."""
    cfg = policy or SeedingPolicy()
    team_by_id = {t.id: t for t in teams}
    standings_by_id: Dict[int, TeamStanding] = {
        t.id: TeamStanding(
            team_id=t.id,
            team_name=t.name,
            pool=t.pool or "",
            division=t.division,
            pre_seed=t.seed,
            is_active=t.is_active,
        )
        for t in teams
    }
    warnings: List[str] = []
    counted_games: List[_CountedGame] = []

    for game in games:
        if game.round != "pool_play":
            continue
        status = game.status.strip().lower()
        if status not in ("completed", "forfeit"):
            continue
        if game.team1_id is None or game.team2_id is None:
            continue
        t1 = team_by_id.get(game.team1_id)
        t2 = team_by_id.get(game.team2_id)
        if t1 is None or t2 is None:
            continue

        s1 = standings_by_id[t1.id]
        s2 = standings_by_id[t2.id]
        res = game.result
        is_forfeit = status == "forfeit" or (res is not None and res.is_forfeit)

        if cfg.forfeit_policy == "void_withdrawn" and (is_forfeit or not t1.is_active or not t2.is_active):
            continue

        if is_forfeit:
            winner_id = res.winner_id if res else None
            if winner_id is None:
                if t1.is_active and not t2.is_active:
                    winner_id = t1.id
                elif t2.is_active and not t1.is_active:
                    winner_id = t2.id
            if winner_id is None:
                warnings.append(f"Forfeit Game {game.id} lacks winner_id; skipped")
                continue

            ws, ls = (s1, s2) if winner_id == t1.id else (s2, s1)
            ws.games_played += 1
            ws.wins += 1
            ws.forfeit_wins += 1
            ws.points += cfg.win_points
            ls.games_played += 1
            ls.losses += 1
            ls.forfeit_losses += 1
            ls.points += cfg.loss_points

            if cfg.forfeit_policy == "forfeit_full":
                reg_ip = float(cfg.regulation_innings)
                ws.runs_scored += cfg.forfeit_win_score
                ws.runs_allowed += cfg.forfeit_loss_score
                ws.innings_played += reg_ip
                ws.capped_run_diff += min(cfg.run_diff_cap, cfg.forfeit_win_score - cfg.forfeit_loss_score)
                ws.stat_games += 1
                ls.runs_scored += cfg.forfeit_loss_score
                ls.runs_allowed += cfg.forfeit_win_score
                ls.innings_played += reg_ip
                ls.capped_run_diff += max(-cfg.run_diff_cap, cfg.forfeit_loss_score - cfg.forfeit_win_score)
                ls.stat_games += 1

            counted_games.append(
                _CountedGame(
                    team1_id=t1.id,
                    team2_id=t2.id,
                    winner_id=winner_id,
                    is_tie=False,
                    is_forfeit=True,
                )
            )
            continue

        # Completed non-forfeit game
        if res is None or res.team1_score is None or res.team2_score is None:
            warnings.append(f"Completed Game {game.id} missing scores; skipped")
            continue

        sc1, sc2 = int(res.team1_score), int(res.team2_score)
        innings = float(res.innings_played) if res.innings_played is not None else float(cfg.regulation_innings)

        s1.games_played += 1
        s2.games_played += 1
        s1.stat_games += 1
        s2.stat_games += 1
        s1.runs_scored += sc1
        s1.runs_allowed += sc2
        s2.runs_scored += sc2
        s2.runs_allowed += sc1
        s1.innings_played += innings
        s2.innings_played += innings

        diff = sc1 - sc2
        s1.capped_run_diff += max(-cfg.run_diff_cap, min(cfg.run_diff_cap, diff))
        s2.capped_run_diff += max(-cfg.run_diff_cap, min(cfg.run_diff_cap, -diff))

        if sc1 > sc2:
            s1.wins += 1
            s1.points += cfg.win_points
            s2.losses += 1
            s2.points += cfg.loss_points
            winner_id = t1.id
            is_tie = False
        elif sc2 > sc1:
            s2.wins += 1
            s2.points += cfg.win_points
            s1.losses += 1
            s1.points += cfg.loss_points
            winner_id = t2.id
            is_tie = False
        else:
            s1.ties += 1
            s2.ties += 1
            s1.points += cfg.tie_points
            s2.points += cfg.tie_points
            winner_id = None
            is_tie = True

        counted_games.append(
            _CountedGame(
                team1_id=t1.id,
                team2_id=t2.id,
                winner_id=winner_id,
                is_tie=is_tie,
                is_forfeit=False,
            )
        )

    # Finalize rate stats
    for s in standings_by_id.values():
        if s.games_played > 0:
            s.win_pct = round((s.wins + 0.5 * s.ties) / s.games_played, 6)
        if s.innings_played > 0:
            s.ra_per_inning = round(s.runs_allowed / s.innings_played, 6)
        if s.stat_games > 0:
            s.ra_per_game = round(s.runs_allowed / s.stat_games, 6)
            s.rs_per_game = round(s.runs_scored / s.stat_games, 6)
            s.capped_run_diff_per_game = round(s.capped_run_diff / s.stat_games, 6)

    # Rank each pool (active teams first, withdrawn listed after for visibility)
    by_pool: Dict[str, List[TeamStanding]] = defaultdict(list)
    for s in standings_by_id.values():
        by_pool[s.pool].append(s)

    pool_standings: Dict[str, List[TeamStanding]] = {}
    for pool_name in sorted(by_pool):
        pool_members = by_pool[pool_name]
        active_members = [s for s in pool_members if s.is_active]
        inactive_members = sorted([s for s in pool_members if not s.is_active], key=lambda s: (s.pre_seed, s.team_id))
        ranked_active = _rank_group(active_members, counted_games, cfg)
        for rank, st in enumerate(ranked_active, start=1):
            st.pool_rank = rank
        for st in inactive_members:
            st.pool_rank = 0
            st.tiebreak_notes.append("Withdrawn")
        pool_standings[pool_name] = ranked_active + inactive_members

    # Overall standings
    all_active = [s for s in standings_by_id.values() if s.is_active]
    overall_ranked = _rank_group(all_active, counted_games, cfg)
    for seed_num, st in enumerate(overall_ranked, start=1):
        st.overall_seed = seed_num

    return StandingsReport(
        policy=cfg,
        pool_standings=pool_standings,
        overall_standings=overall_ranked,
        warnings=warnings,
    )


def _standard_bracket_seed_order(size: int) -> List[Tuple[int, int]]:
    """
    Generate standard single-elimination first-round seed pairings for a power-of-2 bracket.
    Example (8): [(1, 8), (4, 5), (2, 7), (3, 6)].
    """
    if size < 2 or (size & (size - 1)) != 0:
        raise ValueError(f"bracket_size must be a power of 2 >= 2, got {size}")
    seeds = [1]
    while len(seeds) < size:
        next_size = len(seeds) * 2
        expanded: List[int] = []
        for s in seeds:
            expanded.append(s)
            expanded.append(next_size + 1 - s)
        seeds = expanded
    return [(seeds[i], seeds[i + 1]) for i in range(0, size, 2)]


def _round_name(bracket_size: int) -> str:
    names = {2: "championship", 4: "semifinal", 8: "quarterfinal", 16: "round_of_16", 32: "round_of_32"}
    return names.get(bracket_size, f"round_of_{bracket_size}")


def seed_bracket(
    standings: StandingsReport,
    games: Sequence[Game],
    bracket_size: int = 8,
    policy: Optional[SeedingPolicy] = None,
) -> BracketSeedingResult:
    """Seed the elimination bracket from computed pool standings."""
    cfg = policy or standings.policy
    if bracket_size < 2 or (bracket_size & (bracket_size - 1)) != 0:
        raise ValueError(f"bracket_size must be a power of 2 >= 2, got {bracket_size}")

    # Rebuild counted games strictly for cross-pool ranking comparisons
    active_ids = {
        st.team_id
        for pool_rows in standings.pool_standings.values()
        for st in pool_rows
        if st.is_active
    }
    counted_games: List[_CountedGame] = []
    for g in games:
        if g.round != "pool_play" or g.team1_id is None or g.team2_id is None:
            continue
        status = g.status.strip().lower()
        if status not in ("completed", "forfeit"):
            continue
        is_forfeit = status == "forfeit" or (g.result is not None and g.result.is_forfeit)
        if cfg.forfeit_policy == "void_withdrawn" and (
            is_forfeit or g.team1_id not in active_ids or g.team2_id not in active_ids
        ):
            continue
        res = g.result
        winner_id = res.winner_id if res else None
        is_tie = bool(res.is_tie) if res else False
        if winner_id is None and res and res.team1_score is not None and res.team2_score is not None:
            if res.team1_score > res.team2_score:
                winner_id = g.team1_id
            elif res.team2_score > res.team1_score:
                winner_id = g.team2_id
            else:
                is_tie = True
        counted_games.append(
            _CountedGame(
                team1_id=g.team1_id,
                team2_id=g.team2_id,
                winner_id=winner_id,
                is_tie=is_tie,
                is_forfeit=(status == "forfeit" or (res is not None and res.is_forfeit)),
            )
        )

    active_standings = [
        st for pool in sorted(standings.pool_standings) for st in standings.pool_standings[pool] if st.is_active
    ]
    warnings: List[str] = []

    if cfg.pool_winners_seed_first:
        pool_winners = [st for st in active_standings if st.pool_rank == 1]
        non_winners = [st for st in active_standings if st.pool_rank != 1]
        ranked_winners = _rank_group(pool_winners, counted_games, cfg)
        ranked_wildcards = _rank_group(non_winners, counted_games, cfg)
        for st in ranked_winners:
            st.tiebreak_notes.append("Pool winner priority")
        combined = ranked_winners + ranked_wildcards
        seeded = combined[:bracket_size]
        for st in ranked_wildcards[: max(0, bracket_size - len(ranked_winners))]:
            st.tiebreak_notes.append("Cross-pool wildcard selection")
    else:
        seeded = _rank_group(active_standings, counted_games, cfg)[:bracket_size]

    byes = max(0, bracket_size - len(seeded))
    if byes > 0:
        warnings.append(f"Only {len(seeded)} active teams available for {bracket_size}-team bracket ({byes} byes)")

    for idx, st in enumerate(seeded, start=1):
        st.overall_seed = idx

    by_seed = {idx + 1: st for idx, st in enumerate(seeded)}
    pairings = _standard_bracket_seed_order(bracket_size)
    matchups: List[BracketMatchup] = []
    rname = _round_name(bracket_size)

    for slot, (high_seed, low_seed) in enumerate(pairings, start=1):
        high_team = by_seed.get(high_seed)
        low_team = by_seed.get(low_seed)
        if high_team is None:
            continue
        matchups.append(
            BracketMatchup(
                slot=slot,
                round=rname,
                high_seed=high_seed,
                low_seed=low_seed if low_team is not None else None,
                high_team_id=high_team.team_id,
                high_team_name=high_team.team_name,
                low_team_id=low_team.team_id if low_team is not None else None,
                low_team_name=low_team.team_name if low_team is not None else None,
                is_bye=(low_team is None),
            )
        )

    return BracketSeedingResult(
        bracket_size=bracket_size,
        byes=byes,
        seeded_teams=seeded,
        round_one_matchups=matchups,
        warnings=warnings,
    )
