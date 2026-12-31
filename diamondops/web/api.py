from __future__ import annotations

import copy
import math
import re
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from diamondops.loader import load_tournament
from diamondops.models import Field, Game, SeedingPolicy, Team, TournamentData, Umpire, ValidationIssue
from diamondops.offline import VALID_PRESETS, compare_presets, resolve_disruption
from diamondops.planner import compute_storm_capacity_impact, stress_test, suggest_game_duration
from diamondops.report import build_impact_report, evaluate_schedule_metrics
from diamondops.scheduler import optimize_stage1, optimize_stage2_bracket
from diamondops.seeding import audit_pools, compute_standings, seed_bracket
from diamondops.validator import validate_tournament

REPO_ROOT = Path(__file__).resolve().parents[2]

SCENARIO_REGISTRY: Dict[str, Dict[str, Any]] = {
    "best_case": {
        "id": "best_case",
        "label": "Best Case (15U)",
        "description": "Balanced 24-team 15U Omaha tournament with 6 fields, 14 umpires (2-umpire crews), and a clean 43-game schedule.",
        "path": REPO_ROOT / "data" / "scenarios" / "best_case",
        "is_legacy": False,
        "badge": "Clean Baseline",
    },
    "bad_storms": {
        "id": "bad_storms",
        "label": "Bad Storms (15U)",
        "description": "Morning thunderstorm delay (+1h, 30m lightning hold) with flooded grass Fields 4 & 6 and frozen in-progress games.",
        "path": REPO_ROOT / "data" / "scenarios" / "bad_storms",
        "is_legacy": False,
        "badge": "Weather Crisis",
    },
    "team_dropouts": {
        "id": "team_dropouts",
        "label": "Team Dropouts (15U)",
        "description": "Four Friday-evening withdrawals leaving an asymmetric Pool B, forfeits, and a cancelled game.",
        "path": REPO_ROOT / "data" / "scenarios" / "team_dropouts",
        "is_legacy": False,
        "badge": "Withdrawals",
    },
    "confusing_play": {
        "id": "confusing_play",
        "label": "Confusing Play (15U)",
        "description": "3-way circular H2H ties, rain-shortened innings, 17-1 blowout cap, forfeit forks, and tie games.",
        "path": REPO_ROOT / "data" / "scenarios" / "confusing_play",
        "is_legacy": False,
        "badge": "Tiebreaker Lab",
    },
    "heartland_classic": {
        "id": "heartland_classic",
        "label": "Director 1: Heartland Turf & Park Classic (KC 15U)",
        "description": "Simulated 20-team KC suburban tournament (2 complexes / 6 fields, 3-game guarantee) with manual dead gaps and cross-complex switches.",
        "path": REPO_ROOT / "data" / "scenarios" / "heartland_classic",
        "is_legacy": False,
        "badge": "Director 1",
    },
    "heartland_classic_storm": {
        "id": "heartland_classic_storm",
        "label": "Director 1 Storm: Heartland Patchwork Flooding",
        "description": "Saturday 11:30 AM storm floods Complex B grass fields (+45m lightning hold, 2 departing umpires).",
        "path": REPO_ROOT / "data" / "scenarios" / "heartland_classic_storm",
        "is_legacy": False,
        "badge": "Director 1 Crisis",
    },
    "river_valley_bash": {
        "id": "river_valley_bash",
        "label": "Director 2: River Valley Summer Bash (Des Moines 15U)",
        "description": "Simulated 28-team regional tournament (3 complexes / 9 fields, 4-game guarantee) with tight 15m turnarounds and a Pool A org collision.",
        "path": REPO_ROOT / "data" / "scenarios" / "river_valley_bash",
        "is_legacy": False,
        "badge": "Director 2",
    },
    "river_valley_bash_storm": {
        "id": "river_valley_bash_storm",
        "label": "Director 2 Storm: River Valley Cascade + Dropout",
        "description": "Friday 2:00 PM storm (+60m hold, Complex C flooded) combined with Team #27 withdrawal.",
        "path": REPO_ROOT / "data" / "scenarios" / "river_valley_bash_storm",
        "is_legacy": False,
        "badge": "Director 2 Crisis",
    },
    "legacy_messy_baseline": {
        "id": "legacy_messy_baseline",
        "label": "Import Audit: Broken 84-Team Schedule",
        "description": "Sample broken 84-team schedule showing double-booked teams, stacked pools, and mixed 12U/14U divisions.",
        "path": REPO_ROOT / "baseball-tournment-data" / "baseline",
        "is_legacy": True,
        "badge": "Import Audit",
    },
}

WIZARD_TOURNAMENTS: List[Dict[str, Any]] = [
    {
        "id": "omaha_classic",
        "label": "Omaha 15U Summer Classic (24T • 2 Complexes)",
        "short_label": "Omaha 15U Summer Classic",
        "baseline_scenario": "best_case",
        "storm_scenario": "bad_storms",
        "finals_day": "2026-07-19",
        "storm_cta": "Fast-Forward: Friday 1:00 PM Storm Hits →",
        "default_delay_minutes": 0,
        "default_withdrawn_team_ids": [],
    },
    {
        "id": "heartland_classic",
        "label": "Director 1: Heartland Turf & Park Classic (20T • KC)",
        "short_label": "Heartland Turf & Park Classic",
        "baseline_scenario": "heartland_classic",
        "storm_scenario": "heartland_classic_storm",
        "finals_day": "2026-06-21",
        "storm_cta": "Fast-Forward: Saturday 11:30 AM Storm Hits →",
        "default_delay_minutes": 45,
        "default_withdrawn_team_ids": [],
    },
    {
        "id": "river_valley_bash",
        "label": "Director 2: River Valley Summer Bash (28T • Des Moines)",
        "short_label": "River Valley Summer Bash",
        "baseline_scenario": "river_valley_bash",
        "storm_scenario": "river_valley_bash_storm",
        "finals_day": "2026-07-26",
        "storm_cta": "Fast-Forward: Friday 2:00 PM Storm + Dropout →",
        "default_delay_minutes": 60,
        "default_withdrawn_team_ids": [27],
    },
]


class ScenarioNotFoundError(KeyError):
    """Raised when an unknown scenario_id is requested."""


def list_wizard_tournaments() -> List[Dict[str, Any]]:
    return [copy.deepcopy(item) for item in WIZARD_TOURNAMENTS]


VALID_FORFEIT_POLICIES = ("forfeit_wl_only", "void_withdrawn", "forfeit_full")
VALID_RANKING_METRICS = ("win_pct", "points")


def resolve_scenario_path(scenario_id: str) -> Path:
    entry = SCENARIO_REGISTRY.get(scenario_id)
    if entry is None:
        valid = ", ".join(SCENARIO_REGISTRY.keys())
        raise ScenarioNotFoundError(f"Unknown scenario_id '{scenario_id}'. Valid options: {valid}")
    path = Path(entry["path"])
    if not path.exists():
        raise FileNotFoundError(f"Scenario directory not found for '{scenario_id}': {path}")
    return path


def list_scenarios() -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for sid, meta in SCENARIO_REGISTRY.items():
        path = Path(meta["path"])
        try:
            rel_path = str(path.relative_to(REPO_ROOT))
        except ValueError:
            rel_path = str(path)
        items.append(
            {
                "id": sid,
                "label": meta["label"],
                "description": meta["description"],
                "path": rel_path,
                "is_legacy": bool(meta["is_legacy"]),
                "badge": meta["badge"],
                "available": path.exists(),
            }
        )
    return items


def _default_now(data: TournamentData) -> str:
    flooding = data.extra_reports.get("flooding_report")
    if isinstance(flooding, dict) and flooding.get("reported_at"):
        return str(flooding["reported_at"])
    dropout = data.extra_reports.get("dropout_report")
    if isinstance(dropout, dict) and dropout.get("generated_at"):
        return str(dropout["generated_at"])
    starts = sorted(g.start_time for g in data.schedule if g.start_time)
    if starts:
        return starts[0]
    first_date = data.config.dates[0] if data.config.dates else "2026-07-17"
    return f"{first_date}T08:00:00"


def _human_field_status(raw_status: str) -> Tuple[str, str]:
    norm = (raw_status or "").strip().lower()
    if norm == "open":
        return "Open", "Open"
    if norm == "closed - flooding":
        return "Closed (Flooded)", "Flooded"
    if norm == "closed - offline":
        return "Closed (Offline)", "Offline"
    if norm.startswith("closed -"):
        reason = raw_status.split("-", 1)[1].strip().title()
        return f"Closed ({reason})", reason
    label = raw_status.strip().title() if raw_status else "Unknown"
    return label, label


def _clean_issue_message(message: str) -> str:
    def _replace_status(match: re.Match) -> str:
        full_label, _ = _human_field_status(match.group(1))
        return full_label

    return re.sub(r"status='([^']+)'", _replace_status, message)


def _extract_game_ids_from_issue(issue: ValidationIssue) -> List[int]:
    ids: List[int] = []
    eids = issue.entity_ids or {}
    if eids.get("game_id") is not None:
        ids.append(int(eids["game_id"]))
    for gid in eids.get("game_ids") or []:
        if gid is not None:
            ids.append(int(gid))
    return ids


def _build_grouped_alerts(data: TournamentData, issues: List[ValidationIssue]) -> Dict[str, Any]:
    field_by_id = {f.id: f for f in data.fields}
    game_by_id = {g.id: g for g in data.schedule}
    team_by_id = {t.id: t for t in data.teams}

    grouped: Dict[Tuple[int, str], List[ValidationIssue]] = defaultdict(list)
    other_issues: List[Dict[str, Any]] = []

    for issue in issues:
        fid_raw = (issue.entity_ids or {}).get("field_id")
        if fid_raw is not None and int(fid_raw) in field_by_id:
            grouped[(int(fid_raw), issue.code)].append(issue)
        else:
            d = asdict(issue)
            d["message"] = _clean_issue_message(issue.message)
            other_issues.append(d)

    field_groups: List[Dict[str, Any]] = []
    severity_rank = {"error": 0, "warning": 1}
    for (fid, code), group_issues in sorted(
        grouped.items(),
        key=lambda kv: (
            min(severity_rank.get(i.severity, 2) for i in kv[1]),
            kv[0][0],
            kv[0][1],
        ),
    ):
        f_obj = field_by_id[fid]
        display_status, short_cause = _human_field_status(f_obj.status)
        complex_name = f_obj.complex or ""
        short_field = (
            f_obj.name.replace(f"{complex_name} - ", "").strip()
            if complex_name and f_obj.name.startswith(f"{complex_name} - ")
            else f_obj.name
        )
        field_label = f_obj.name.replace(" - ", " — ")

        game_id_set: Set[int] = set()
        items: List[Dict[str, Any]] = []
        seen_item_keys: Set[Tuple[Optional[int], str]] = set()
        team_ids: Set[int] = set()
        umpire_ids: Set[int] = set()

        for iss in group_issues:
            gids = _extract_game_ids_from_issue(iss)
            for gid in gids:
                game_id_set.add(gid)
                g_obj = game_by_id.get(gid)
                if g_obj:
                    if g_obj.team1_id is not None:
                        team_ids.add(g_obj.team1_id)
                    if g_obj.team2_id is not None:
                        team_ids.add(g_obj.team2_id)
                    umpire_ids.update(g_obj.umpire_ids)
            if gids:
                g_obj = game_by_id.get(gids[0])
                t1_name = (
                    team_by_id[g_obj.team1_id].name
                    if g_obj and g_obj.team1_id in team_by_id
                    else (g_obj.team1_placeholder if g_obj and g_obj.team1_placeholder else "TBD")
                )
                t2_name = (
                    team_by_id[g_obj.team2_id].name
                    if g_obj and g_obj.team2_id in team_by_id
                    else (g_obj.team2_placeholder if g_obj and g_obj.team2_placeholder else "TBD")
                )
                msg_clean = _clean_issue_message(iss.message)
                item_key = (gids[0], msg_clean)
                if item_key not in seen_item_keys:
                    seen_item_keys.add(item_key)
                    items.append(
                        {
                            "game_id": gids[0],
                            "round": g_obj.round if g_obj else "",
                            "start_time": g_obj.start_time if g_obj else None,
                            "team1_name": t1_name,
                            "team2_name": t2_name,
                            "message": msg_clean,
                        }
                    )

        sorted_game_ids = sorted(game_id_set)
        cnt = len(sorted_game_ids)
        game_word = "game" if cnt == 1 else "games"
        preview_ids = ", ".join(f"#{gid}" for gid in sorted_game_ids[:8])
        if cnt > 8:
            preview_ids = f"{preview_ids}, +{cnt - 8} more"
        id_suffix = f" ({preview_ids})" if preview_ids else ""

        if code == "CLOSED_FIELD_SCHEDULED":
            headline = f"{field_label} ({short_cause}): {cnt} {game_word} affected{id_suffix}"
        elif code == "FIELD_DOUBLE_BOOKED":
            headline = f"{field_label}: {cnt} overlapping {game_word}{id_suffix}"
        elif code == "CURFEW_VIOLATION":
            headline = f"{field_label}: {cnt} {game_word} past curfew{id_suffix}"
        elif code == "DIVISION_MISMATCH":
            headline = f"{field_label}: {cnt} division mismatch {game_word}{id_suffix}"
        else:
            code_label = code.replace("_", " ").title()
            headline = f"{field_label} ({code_label}): {cnt} {game_word} affected{id_suffix}"

        group_severity = "error" if any(i.severity == "error" for i in group_issues) else "warning"
        items.sort(key=lambda item: (item["start_time"] or "", item["game_id"] or 0))
        field_groups.append(
            {
                "field_id": fid,
                "field_name": f_obj.name,
                "complex": complex_name or f_obj.name,
                "short_field_name": short_field,
                "field_status_label": display_status,
                "field_cause": short_cause,
                "code": code,
                "severity": group_severity,
                "game_ids": sorted_game_ids,
                "affected_game_count": cnt,
                "affected_team_count": len(team_ids),
                "affected_umpire_count": len(umpire_ids),
                "reroutable": code in ("CLOSED_FIELD_SCHEDULED", "FIELD_DOUBLE_BOOKED", "CURFEW_VIOLATION"),
                "headline": headline,
                "items": items,
            }
        )

    return {"field_groups": field_groups, "other_issues": other_issues}


def _build_incident_summary(data: TournamentData) -> Optional[Dict[str, Any]]:
    flooding = data.extra_reports.get("flooding_report")
    advisory = data.extra_reports.get("weather_advisory")
    dropout = data.extra_reports.get("dropout_report")

    if isinstance(flooding, dict):
        closed_field_ids = {f.id for f in data.fields if not f.is_available}
        reported_ids = {int(gid) for gid in flooding.get("impacted_scheduled_game_ids") or []}
        impacted_games: List[Game] = []
        seen_gids: Set[int] = set()
        for g in data.schedule:
            on_closed = (
                g.field_id is not None and g.field_id in closed_field_ids and g.status.strip().lower() == "scheduled"
            )
            if g.id in reported_ids or on_closed:
                if g.id not in seen_gids:
                    seen_gids.add(g.id)
                    impacted_games.append(g)

        team_ids: Set[int] = set()
        umpire_ids: Set[int] = set()
        tbd_games = 0
        for g in impacted_games:
            if g.team1_id is not None:
                team_ids.add(g.team1_id)
            if g.team2_id is not None:
                team_ids.add(g.team2_id)
            if g.team1_id is None or g.team2_id is None:
                tbd_games += 1
            umpire_ids.update(g.umpire_ids)

        closed_fields = []
        for f in data.fields:
            if not f.is_available:
                display_status, short_cause = _human_field_status(f.status)
                closed_fields.append(
                    {
                        "id": f.id,
                        "name": f.name,
                        "display_status": display_status,
                        "short_cause": short_cause,
                    }
                )

        delay_minutes = 0
        if isinstance(advisory, dict) and advisory.get("lightning_hold_minutes") is not None:
            delay_minutes = int(advisory["lightning_hold_minutes"] or 0)

        return {
            "type": "weather",
            "incident_id": flooding.get("incident_id"),
            "reported_at": flooding.get("reported_at") or _default_now(data),
            "note": flooding.get("note", ""),
            "affected_games": len(impacted_games),
            "affected_teams": len(team_ids),
            "tbd_games": tbd_games,
            "affected_umpire_crews": len(umpire_ids),
            "closed_fields": closed_fields,
            "weather_delay_minutes": delay_minutes,
        }

    if isinstance(dropout, dict):
        wd_ids = {int(tid) for tid in dropout.get("withdrawn_team_ids") or []}
        forfeit_ids = {int(gid) for gid in dropout.get("forfeit_game_ids") or []}
        cancelled_ids = {int(gid) for gid in dropout.get("cancelled_game_ids") or []}
        opp_teams: Set[int] = set()
        for g in data.schedule:
            if g.id in forfeit_ids or g.id in cancelled_ids:
                for tid in (g.team1_id, g.team2_id):
                    if tid is not None and tid not in wd_ids:
                        opp_teams.add(tid)
        return {
            "type": "dropout",
            "incident_id": dropout.get("report_id"),
            "reported_at": dropout.get("generated_at") or _default_now(data),
            "withdrawn_teams": len(wd_ids),
            "forfeit_games": len(forfeit_ids),
            "cancelled_games": len(cancelled_ids),
            "affected_teams": len(opp_teams),
        }

    return None


def _serialize_field(field_obj: Field) -> Dict[str, Any]:
    display_status, short_cause = _human_field_status(field_obj.status)
    return {
        "id": field_obj.id,
        "name": field_obj.name,
        "complex": field_obj.complex or field_obj.name,
        "surface": field_obj.surface,
        "has_lights": field_obj.has_lights,
        "curfew_hour": field_obj.curfew_hour,
        "status": field_obj.status,
        "display_status": display_status,
        "short_cause": short_cause,
        "active": field_obj.active,
        "is_available": field_obj.is_available,
        "allowed_divisions": list(field_obj.allowed_divisions),
    }


def _serialize_team(team: Team, hotel_by_id: Optional[Dict[int, Any]] = None) -> Dict[str, Any]:
    if team.is_local:
        origin_label = team.home_address or "Local Area"
    elif hotel_by_id and team.hotel_id is not None and team.hotel_id in hotel_by_id:
        origin_label = hotel_by_id[team.hotel_id].name
    else:
        origin_label = "Host Hotel"
    return {
        "id": team.id,
        "name": team.name,
        "seed": team.seed,
        "pool": team.pool,
        "division": team.division,
        "hotel_id": team.hotel_id,
        "is_local": team.is_local,
        "home_address": team.home_address,
        "origin_label": origin_label,
        "organization": team.organization,
        "head_coach": team.head_coach,
        "status": team.status,
        "is_active": team.is_active,
    }


def _format_human_date_in_text(text: str) -> str:
    from datetime import datetime as _dt

    def _repl(match: re.Match) -> str:
        try:
            d = _dt.fromisoformat(match.group(0))
            return f"{d.strftime('%a')}, {d.strftime('%b')} {d.day}"
        except ValueError:
            return match.group(0)

    return re.sub(r"\b\d{4}-\d{2}-\d{2}\b", _repl, text)


def _group_schedule_warnings(warnings: Sequence[str]) -> List[Dict[str, Any]]:
    buckets: Dict[str, Dict[str, Any]] = {
        "daily_load": {
            "key": "daily_load",
            "title": "3-Game Days",
            "subtitle": "Teams scheduled for more than 2 games in one day",
            "severity": "warning",
            "default_expanded": True,
            "items": [],
        },
        "complex_switch": {
            "key": "complex_switch",
            "title": "Same-Day Complex Switches",
            "subtitle": "Teams changing complexes between games on the same day",
            "severity": "warning",
            "default_expanded": True,
            "items": [],
        },
        "dead_gap": {
            "key": "dead_gap",
            "title": "Long Waits (> 3h)",
            "subtitle": "Teams waiting more than 3 hours between games",
            "severity": "warning",
            "default_expanded": True,
            "items": [],
        },
        "longer_commute": {
            "key": "longer_commute",
            "title": "Longer Commutes",
            "subtitle": "Games at the farther complex (>12m longer than closest complex)",
            "severity": "info",
            "default_expanded": False,
            "items": [],
        },
        "other": {
            "key": "other",
            "title": "Other Notes",
            "subtitle": "Additional scheduling notes",
            "severity": "info",
            "default_expanded": True,
            "items": [],
        },
    }

    regret_re = re.compile(
        r"^Travel regret: Team '([^']+)' Game (\d+) drive ([\d.]+)m exceeds best option ([\d.]+)m by ([\d.]+)m$"
    )
    for raw in warnings:
        m = regret_re.match(raw)
        if m:
            team_name, gid, drive_m, best_m, _extra = m.groups()
            buckets["longer_commute"]["items"].append(
                f"{team_name} (Game #{gid}): {drive_m}m drive vs. {best_m}m closest complex"
            )
        elif raw.startswith("Daily load:"):
            cleaned = _format_human_date_in_text(raw.replace("Daily load:", "", 1).strip())
            buckets["daily_load"]["items"].append(cleaned)
        elif raw.startswith("Complex switch:"):
            cleaned = _format_human_date_in_text(raw.replace("Complex switch:", "", 1).strip().replace("->", "→"))
            buckets["complex_switch"]["items"].append(cleaned)
        elif raw.startswith("Dead gap:"):
            cleaned = _format_human_date_in_text(raw.replace("Dead gap:", "", 1).strip())
            buckets["dead_gap"]["items"].append(cleaned)
        else:
            buckets["other"]["items"].append(_format_human_date_in_text(raw))

    order = ("daily_load", "complex_switch", "dead_gap", "longer_commute", "other")
    result: List[Dict[str, Any]] = []
    for k in order:
        b = buckets[k]
        if b["items"]:
            result.append(
                {
                    "key": b["key"],
                    "title": b["title"],
                    "subtitle": b["subtitle"],
                    "severity": b["severity"],
                    "default_expanded": b["default_expanded"],
                    "count": len(b["items"]),
                    "items": b["items"],
                }
            )
    return result


def _serialize_umpire(ump: Umpire) -> Dict[str, Any]:
    return {
        "id": ump.id,
        "name": ump.name,
        "home_complex": ump.home_complex,
        "available": ump.available,
        "certified_divisions": list(ump.certified_divisions),
    }


def _serialize_schedule(data: TournamentData, schedule: Sequence[Game]) -> List[Dict[str, Any]]:
    field_by_id = {f.id: f for f in data.fields}
    team_by_id = {t.id: t for t in data.teams}
    umpire_by_id = {u.id: u for u in data.umpires}
    top_cutoff = max(1, math.ceil(len(data.teams) * 0.25)) if data.teams else 0

    rows: List[Dict[str, Any]] = []
    for g in schedule:
        f_obj = field_by_id.get(g.field_id) if g.field_id is not None else None
        t1 = team_by_id.get(g.team1_id) if g.team1_id is not None else None
        t2 = team_by_id.get(g.team2_id) if g.team2_id is not None else None
        t1_label = t1.name if t1 else (g.team1_placeholder or "TBD")
        t2_label = t2.name if t2 else (g.team2_placeholder or "TBD")
        is_top_seed = bool((t1 and t1.seed <= top_cutoff) or (t2 and t2.seed <= top_cutoff))
        day = g.start_time[:10] if g.start_time and len(g.start_time) >= 10 else None
        time_str = g.start_time[11:16] if g.start_time and len(g.start_time) >= 16 else None

        rows.append(
            {
                "id": g.id,
                "round": g.round,
                "division": g.division,
                "pool": g.pool,
                "field_id": g.field_id,
                "field_name": f_obj.name if f_obj else None,
                "complex": (f_obj.complex or f_obj.name) if f_obj else None,
                "surface": f_obj.surface if f_obj else None,
                "has_lights": f_obj.has_lights if f_obj else None,
                "start_time": g.start_time,
                "original_start_time": g.original_start_time,
                "day": day,
                "time": time_str,
                "duration_minutes": g.duration_minutes,
                "team1_id": g.team1_id,
                "team2_id": g.team2_id,
                "team1_name": t1_label,
                "team2_name": t2_label,
                "team1_seed": t1.seed if t1 else None,
                "team2_seed": t2.seed if t2 else None,
                "is_top_seed": is_top_seed,
                "status": g.status,
                "umpire_ids": list(g.umpire_ids),
                "umpire_names": [
                    umpire_by_id[uid].name if uid in umpire_by_id else f"Ump #{uid}" for uid in g.umpire_ids
                ],
                "score": (
                    f"{g.result.team1_score}-{g.result.team2_score}"
                    if g.result and g.result.team1_score is not None and g.result.team2_score is not None
                    else None
                ),
                "is_forfeit": bool(g.result and g.result.is_forfeit),
                "rain_shortened": bool(g.result and g.result.rain_shortened),
            }
        )
    return rows


def get_overview(
    scenario_id: str,
    guarantee: Optional[int] = None,
    bracket_size: Optional[int] = None,
    bracket_format: Optional[str] = None,
    fields_override: Optional[int] = None,
    extra_hours: int = 0,
) -> Dict[str, Any]:
    path = resolve_scenario_path(scenario_id)
    meta = SCENARIO_REGISTRY[scenario_id]
    data = load_tournament(str(path))

    if guarantee is not None and guarantee < 1:
        raise ValueError("guarantee must be >= 1")
    if bracket_size is not None and bracket_size < 0:
        raise ValueError("bracket_size must be >= 0")
    if bracket_format not in (None, "all_teams", "top_n"):
        raise ValueError("bracket_format must be 'all_teams' or 'top_n'")
    if fields_override is not None and fields_override < 1:
        raise ValueError("fields_override must be >= 1")
    if not (0 <= int(extra_hours) <= 4):
        raise ValueError("extra_hours must be between 0 and 4")

    eff_guarantee = guarantee if guarantee is not None else data.config.pool_games_guarantee
    eff_format = (
        bracket_format if bracket_format is not None else ("top_n" if bracket_size is not None else "all_teams")
    )
    all_teams_bracket = eff_format == "all_teams"

    issues = validate_tournament(data)
    errors = [i for i in issues if i.severity == "error"]
    warnings = [i for i in issues if i.severity == "warning"]
    code_counts = dict(Counter(i.code for i in issues).most_common())
    grouped_alerts = _build_grouped_alerts(data, issues)
    incident_summary = _build_incident_summary(data)

    audit = audit_pools(data.teams)
    metrics = evaluate_schedule_metrics(data)

    active_teams = sum(1 for t in data.teams if t.is_active)
    local_teams = sum(1 for t in data.teams if t.is_local)
    hotel_teams = len(data.teams) - local_teams
    open_fields = sum(1 for f in data.fields if f.is_available)
    dates = data.config.dates or sorted({g.start_time[:10] for g in data.schedule if g.start_time})
    days = max(1, len(dates))
    eff_fields = int(fields_override) if fields_override is not None else open_fields
    eff_extra_hours = int(extra_hours)
    eff_end_hour = min(23, data.config.end_hour + eff_extra_hours)
    hotel_by_id = {h.id: h for h in data.hotels}

    eff_bracket = (
        active_teams if all_teams_bracket else (bracket_size if bracket_size is not None else data.config.bracket_size)
    )

    open_field_objs = [f for f in data.fields if f.is_available]
    health_report = suggest_game_duration(
        teams=active_teams,
        guarantee=eff_guarantee,
        fields=eff_fields,
        days=days,
        start_hour=data.config.start_hour,
        end_hour=eff_end_hour,
        min_game_length=data.config.min_game_length,
        max_game_length=data.config.max_game_length,
        buffer=data.config.buffer_minutes,
        bracket_size=eff_bracket,
        all_teams_bracket=all_teams_bracket,
        field_configs=open_field_objs,
        unlit_curfew_hour=data.config.unlit_curfew_hour,
    )
    sweep = stress_test(
        teams=active_teams,
        guarantee=eff_guarantee,
        fields=eff_fields,
        days=days,
        start_hour=data.config.start_hour,
        end_hour=eff_end_hour,
        min_game_length=data.config.min_game_length,
        max_game_length=data.config.max_game_length,
        buffer=data.config.buffer_minutes,
        step=4,
        bracket_size=eff_bracket,
        all_teams_bracket=all_teams_bracket,
        field_configs=open_field_objs,
        unlit_curfew_hour=data.config.unlit_curfew_hour,
    )

    storm_active = (
        bool(data.extra_reports.get("flooding_report"))
        or bool(data.extra_reports.get("weather_advisory"))
        or open_fields < len(data.fields)
    )
    storm_impact: Optional[Dict[str, Any]] = None
    if storm_active and dates:
        advisory = data.extra_reports.get("weather_advisory")
        delay_minutes = int(advisory.get("lightning_hold_minutes") or 0) if isinstance(advisory, dict) else 0
        completed_games = sum(1 for g in data.schedule if g.status.strip().lower() == "completed")
        storm_impact = compute_storm_capacity_impact(
            teams=active_teams,
            guarantee=eff_guarantee,
            total_fields=max(len(data.fields), eff_fields) if fields_override is not None else len(data.fields),
            open_fields=eff_fields,
            dates=dates,
            start_hour=data.config.start_hour,
            end_hour=eff_end_hour,
            min_game_length=data.config.min_game_length,
            max_game_length=data.config.max_game_length,
            buffer=data.config.buffer_minutes,
            now_iso=_default_now(data),
            completed_games=completed_games,
            delay_minutes=delay_minutes,
            bracket_size=eff_bracket,
            all_teams_bracket=all_teams_bracket,
            all_fields=None if fields_override is not None else data.fields,
            open_field_objs=None if fields_override is not None else open_field_objs,
            unlit_curfew_hour=data.config.unlit_curfew_hour,
        )

    display_util = storm_impact["after"]["utilization"] if storm_impact else health_report["utilization"]
    display_risk = storm_impact["after"]["risk"] if storm_impact else health_report["risk"]

    try:
        rel_path = str(path.relative_to(REPO_ROOT))
    except ValueError:
        rel_path = str(path)

    return {
        "scenario": {
            "id": scenario_id,
            "label": meta["label"],
            "description": meta["description"],
            "path": rel_path,
            "is_legacy": bool(meta["is_legacy"]),
            "badge": meta["badge"],
        },
        "tournament": {
            "name": data.config.name,
            "location": data.config.location,
            "dates": dates,
            "divisions": list(data.config.divisions),
            "pool_games_guarantee": data.config.pool_games_guarantee,
            "bracket_size": data.config.bracket_size,
            "min_game_length": data.config.min_game_length,
            "max_game_length": data.config.max_game_length,
            "buffer_minutes": data.config.buffer_minutes,
            "start_hour": data.config.start_hour,
            "end_hour": data.config.end_hour,
            "unlit_curfew_hour": data.config.unlit_curfew_hour,
            "prime_start_hour": data.config.prime_start_hour,
            "prime_end_hour": data.config.prime_end_hour,
            "freeze_horizon_minutes": data.config.freeze_horizon_minutes,
            "default_now": _default_now(data),
        },
        "kpis": {
            "active_teams": active_teams,
            "total_teams": len(data.teams),
            "local_teams": local_teams,
            "hotel_teams": hotel_teams,
            "withdrawn_teams": len(data.teams) - active_teams,
            "open_fields": open_fields,
            "total_fields": len(data.fields),
            "closed_fields": len(data.fields) - open_fields,
            "total_games": len(data.schedule),
            "umpires_count": len(data.umpires),
            "error_count": len(errors),
            "warning_count": len(warnings),
            "is_balanced": audit.is_balanced,
            "utilization": display_util,
            "risk": display_risk,
            "original_utilization": storm_impact["before"]["utilization"]
            if storm_impact
            else health_report["utilization"],
            "original_slots": storm_impact["before"]["original_slots"]
            if storm_impact
            else health_report["available_slots"],
            "remaining_slots": storm_impact["after"]["remaining_slots"]
            if storm_impact
            else health_report["remaining_slots"],
            "overall_avg_travel_min": metrics["overall_avg_travel_min"],
            "top_seed_avg_travel_min": metrics["top_seed_avg_travel_min"],
            "has_travel_matrix": data.travel_matrix is not None,
        },
        "incident_summary": incident_summary,
        "validation": {
            "error_count": len(errors),
            "warning_count": len(warnings),
            "code_counts": code_counts,
            "field_groups": grouped_alerts["field_groups"],
            "other_issues": grouped_alerts["other_issues"],
            "issues": [asdict(i) for i in issues],
        },
        "pool_audit": {
            "pool_counts": audit.pool_counts,
            "pool_mean_seeds": audit.pool_mean_seeds,
            "seed_spread": audit.seed_spread,
            "org_collisions": {
                pool: [{"name": name, "team_ids": tids} for name, tids in entries]
                for pool, entries in audit.org_collisions.items()
            },
            "coach_collisions": {
                pool: [{"name": name, "team_ids": tids} for name, tids in entries]
                for pool, entries in audit.coach_collisions.items()
            },
            "is_balanced": audit.is_balanced,
            "warnings": audit.warnings,
        },
        "capacity": {
            "effective_guarantee": eff_guarantee,
            "effective_bracket_size": eff_bracket,
            "effective_bracket_format": eff_format,
            "effective_fields": eff_fields,
            "effective_extra_hours": eff_extra_hours,
            "default_open_fields": open_fields,
            "room_to_expand_safe": max(0, health_report["recommended_team_cap"] - active_teams),
            "room_to_expand_max": max(0, health_report["max_supported_teams"] - active_teams),
            "health_report": health_report,
            "storm_impact": storm_impact,
            "stress_test": sweep,
        },
        "fields": [_serialize_field(f) for f in data.fields],
        "teams": [_serialize_team(t, hotel_by_id=hotel_by_id) for t in data.teams],
        "umpires": [_serialize_umpire(u) for u in data.umpires],
        "schedule": _serialize_schedule(data, data.schedule),
        "metrics": metrics,
        "extra_reports": data.extra_reports,
    }


def run_seeding(
    scenario_id: str,
    forfeit_policy: str = "forfeit_wl_only",
    ranking_metric: str = "win_pct",
    revert_to_head_to_head: bool = True,
    pool_winners_seed_first: bool = True,
    run_diff_cap: int = 8,
    bracket_size: Optional[int] = None,
) -> Dict[str, Any]:
    if forfeit_policy not in VALID_FORFEIT_POLICIES:
        raise ValueError(f"Invalid forfeit_policy '{forfeit_policy}'. Must be one of {VALID_FORFEIT_POLICIES}")
    if ranking_metric not in VALID_RANKING_METRICS:
        raise ValueError(f"Invalid ranking_metric '{ranking_metric}'. Must be one of {VALID_RANKING_METRICS}")
    if run_diff_cap < 1:
        raise ValueError("run_diff_cap must be >= 1")
    if bracket_size is not None and bracket_size < 2:
        raise ValueError("bracket_size must be >= 2")

    data = load_tournament(str(resolve_scenario_path(scenario_id)))
    policy = SeedingPolicy(
        ranking_metric=ranking_metric,
        forfeit_policy=forfeit_policy,
        revert_to_head_to_head=bool(revert_to_head_to_head),
        pool_winners_seed_first=bool(pool_winners_seed_first),
        run_diff_cap=int(run_diff_cap),
    )
    standings = compute_standings(data.teams, data.schedule, policy=policy)
    eff_bracket = bracket_size if bracket_size is not None else data.config.bracket_size
    bracket = seed_bracket(standings, data.schedule, bracket_size=eff_bracket, policy=policy)

    return {
        "scenario_id": scenario_id,
        "policy": asdict(policy),
        "pool_standings": {pool: [asdict(s) for s in rows] for pool, rows in standings.pool_standings.items()},
        "overall_standings": [asdict(s) for s in standings.overall_standings],
        "warnings": list(standings.warnings),
        "bracket": {
            "bracket_size": bracket.bracket_size,
            "byes": bracket.byes,
            "seeded_teams": [asdict(s) for s in bracket.seeded_teams],
            "round_one_matchups": [asdict(m) for m in bracket.round_one_matchups],
            "warnings": list(bracket.warnings),
        },
    }


def run_optimize(
    scenario_id: str,
    stage: int = 1,
    assign_umpires: bool = True,
    time_limit_s: float = 5.0,
) -> Dict[str, Any]:
    if stage not in (1, 2):
        raise ValueError("stage must be 1 or 2")
    if not (0.5 <= float(time_limit_s) <= 30.0):
        raise ValueError("time_limit_s must be between 0.5 and 30.0")

    data = load_tournament(str(resolve_scenario_path(scenario_id)))
    if stage == 2:
        standings = compute_standings(data.teams, data.schedule, policy=data.config.seeding_policy)
        bracket = seed_bracket(
            standings,
            data.schedule,
            bracket_size=data.config.bracket_size,
            policy=data.config.seeding_policy,
        )
        res = optimize_stage2_bracket(
            data,
            bracket,
            time_limit_s=float(time_limit_s),
            assign_umpire_triads=bool(assign_umpires),
        )
    else:
        res = optimize_stage1(
            data,
            time_limit_s=float(time_limit_s),
            assign_umpire_triads=bool(assign_umpires),
        )

    opt_data = copy.deepcopy(data)
    opt_data.schedule = res.schedule
    impact = build_impact_report(data, opt_data, solve_seconds=res.solve_seconds)

    return {
        "scenario_id": scenario_id,
        "stage": res.stage,
        "stage_number": stage,
        "status": res.status,
        "solve_seconds": round(float(res.solve_seconds), 4),
        "objective_value": res.objective_value,
        "impact_report": impact,
        "soft_warnings": list(res.soft_warnings),
        "warning_groups": _group_schedule_warnings(res.soft_warnings),
        "diagnostics": res.diagnostics,
        "baseline_schedule": _serialize_schedule(data, data.schedule),
        "optimized_schedule": _serialize_schedule(opt_data, res.schedule),
    }


def _build_preset_recommendation(serialized_presets: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not serialized_presets:
        return None

    pros_cons: Dict[str, Dict[str, str]] = {}
    for name, p in serialized_presets.items():
        m = p.get("metrics") or {}
        moved = int(m.get("moved_count", 0))
        unaff = int(m.get("unaffected_moved_count", 0))
        postp = int(m.get("postponed_count", 0))
        comp = int(m.get("duration_compressed_count", 0))
        turf_pct = float(m.get("top_seed_turf_pct", 0.0))
        pool_len = int(m.get("pool_game_length_minutes") or 90)
        dd_tag = " (1h drop-dead)" if pool_len <= 60 else ""

        if name == "minimal_churn":
            pro = (
                f"Simplest fix: only {moved} disrupted game(s) moved, full 105m lengths, and {unaff} unaffected team changes."
                if postp == 0
                else "Keeps full 105m game lengths and leaves unaffected teams untouched."
            )
            con = (
                f"Leaves {postp} game(s) postponed TBD because remaining slots are tight."
                if postp > 0
                else "Some top seeds may slide to later slots or grass fields."
            )
        elif name == "protect_top_seeds":
            pro = f"Rewards earned seeds with core hours & turf ({turf_pct:.0f}% top-seed turf share)."
            con = (
                f"Moves {moved} games ({unaff} unaffected) and still postpones {postp}."
                if postp > 0
                else f"Moves {moved} games ({unaff} unaffected), requiring broader coach notifications."
            )
        elif name == "compress_and_extend":
            pro = (
                "Keeps every game on the schedule (0 postponed) while protecting full-length bracket play."
                if postp == 0
                else f"Maximizes playable slots ({postp} postponed) while keeping bracket games full length."
            )
            con = (
                f"Shortens {comp} pool-play game(s) to {pool_len}m{dd_tag} and extends lighted fields +1h."
                if comp > 0
                else "Extends lighted fields +1h for evening buffer."
            )
        else:
            pro = f"Valid recovery option ({moved} game(s) moved)."
            con = f"{postp} postponed game(s)." if postp > 0 else "May shift some unaffected slots."

        pros_cons[name] = {"pro": pro, "con": con}

    def _rank_key(item: Tuple[str, Dict[str, Any]]) -> Tuple[int, int, int, int, int, int]:
        _name, p = item
        m = p.get("metrics") or {}
        return (
            0 if p.get("status") in ("OPTIMAL", "FEASIBLE") else 1,
            int(m.get("validator_error_count", 0)),
            int(m.get("postponed_count", 0)),
            1 if int(m.get("duration_compressed_count", 0)) > 0 else 0,
            int(m.get("unaffected_moved_count", 0)),
            int(m.get("moved_count", 0)),
        )

    best_preset, best_data = min(serialized_presets.items(), key=_rank_key)
    bm = best_data.get("metrics") or {}
    moved = int(bm.get("moved_count", 0))
    postp = int(bm.get("postponed_count", 0))
    turf_pct = float(bm.get("top_seed_turf_pct", 0.0))
    pool_len = int(bm.get("pool_game_length_minutes") or 90)
    tier = bm.get("compression_tier")

    if best_preset == "minimal_churn":
        reason = (
            f"Simplest fix: moves only {moved} disrupted game(s), keeps full game lengths, "
            "and leaves all other teams untouched."
        )
    elif best_preset == "compress_and_extend":
        tier_txt = tier or f"{pool_len}m pool play"
        reason = (
            f"Best fit for this delay: keeps the most games on the schedule ({postp} postponed) "
            f"using {tier_txt} while keeping bracket games full length."
        )
    else:
        reason = (
            f"Best balance for this storm: keeps 0 postponements while protecting top seeds ({turf_pct:.0f}% turf)."
        )

    return {
        "preset": best_preset,
        "reason": reason,
        "pros_cons": pros_cons,
    }


def run_resolve(
    scenario_id: str,
    now: Optional[str] = None,
    preset: str = "all",
    closed_field_ids: Optional[Sequence[int]] = None,
    delay_minutes: int = 0,
    withdrawn_team_ids: Optional[Sequence[int]] = None,
    time_limit_s: float = 5.0,
) -> Dict[str, Any]:
    if preset != "all" and preset not in VALID_PRESETS:
        raise ValueError(f"Invalid preset '{preset}'. Must be 'all' or one of {VALID_PRESETS}")
    if int(delay_minutes) < 0:
        raise ValueError("delay_minutes must be >= 0")
    if not (0.5 <= float(time_limit_s) <= 30.0):
        raise ValueError("time_limit_s must be between 0.5 and 30.0")

    data = load_tournament(str(resolve_scenario_path(scenario_id)))
    now_str = now.strip() if isinstance(now, str) and now.strip() else _default_now(data)

    if preset == "all":
        results = compare_presets(
            data,
            now=now_str,
            closed_field_ids=closed_field_ids,
            delay_minutes=int(delay_minutes),
            withdrawn_team_ids=withdrawn_team_ids,
            time_limit_s=float(time_limit_s),
        )
    else:
        single = resolve_disruption(
            data,
            now=now_str,
            preset=preset,
            closed_field_ids=closed_field_ids,
            delay_minutes=int(delay_minutes),
            withdrawn_team_ids=withdrawn_team_ids,
            time_limit_s=float(time_limit_s),
        )
        results = {preset: single}

    field_by_id = {f.id: f for f in data.fields}
    serialized_presets: Dict[str, Any] = {}
    for name, res in results.items():
        enriched_diffs: List[Dict[str, Any]] = []
        for d in res.game_diffs:
            entry = asdict(d)
            old_f = field_by_id.get(d.old_field_id) if d.old_field_id is not None else None
            new_f = field_by_id.get(d.new_field_id) if d.new_field_id is not None else None
            old_cmp = (old_f.complex or old_f.name) if old_f is not None else None
            new_cmp = (new_f.complex or new_f.name) if new_f is not None else None
            entry["old_complex"] = old_cmp
            entry["new_complex"] = new_cmp
            entry["same_complex"] = (old_cmp == new_cmp) if (old_cmp and new_cmp) else None
            enriched_diffs.append(entry)
        serialized_presets[name] = {
            "preset": name,
            "status": res.status,
            "solve_seconds": round(float(res.solve_seconds), 4),
            "metrics": res.metrics,
            "summary": list(res.plain_english_summary),
            "soft_warnings": list(res.soft_warnings),
            "moved_games": list(res.moved_games),
            "postponed_games": list(res.postponed_games),
            "forfeited_games": list(res.forfeited_games),
            "cancelled_games": list(res.cancelled_games),
            "diffs": enriched_diffs,
            "updated_schedule": _serialize_schedule(data, res.updated_schedule),
        }

    locked_summary = {
        "completed_count": sum(1 for g in data.schedule if g.status.strip().lower() == "completed"),
        "in_progress_count": sum(1 for g in data.schedule if g.status.strip().lower() == "in_progress"),
        "freeze_horizon_minutes": int(data.config.freeze_horizon_minutes),
    }

    return {
        "scenario_id": scenario_id,
        "now": now_str,
        "preset": preset,
        "locked_summary": locked_summary,
        "recommendation": _build_preset_recommendation(serialized_presets),
        "presets": serialized_presets,
    }
