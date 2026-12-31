from __future__ import annotations

import json
import webbrowser
from pathlib import Path
from typing import Any, List, Optional

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from diamondops.web.api import (
    SCENARIO_REGISTRY,
    ScenarioNotFoundError,
    get_overview,
    list_scenarios,
    list_wizard_tournaments,
    run_optimize,
    run_resolve,
    run_seeding,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class StrictJSONResponse(Response):
    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return json.dumps(content, allow_nan=False, separators=(",", ":")).encode("utf-8")


class SeedRequest(BaseModel):
    scenario_id: str = "confusing_play"
    forfeit_policy: str = "forfeit_wl_only"
    ranking_metric: str = "win_pct"
    revert_to_head_to_head: bool = True
    pool_winners_seed_first: bool = True
    run_diff_cap: int = Field(default=8, ge=1, le=50)
    bracket_size: Optional[int] = Field(default=None, ge=2, le=64)


class OptimizeRequest(BaseModel):
    scenario_id: str = "best_case"
    stage: int = Field(default=1, ge=1, le=2)
    assign_umpires: bool = True
    time_limit_s: float = Field(default=5.0, ge=0.5, le=30.0)


class ResolveRequest(BaseModel):
    scenario_id: str = "bad_storms"
    now: Optional[str] = None
    preset: str = "all"
    closed_field_ids: Optional[List[int]] = None
    delay_minutes: int = Field(default=0, ge=0, le=720)
    withdrawn_team_ids: Optional[List[int]] = None
    time_limit_s: float = Field(default=5.0, ge=0.5, le=30.0)


def create_app() -> FastAPI:
    application = FastAPI(
        title="DiamondOps Director Dashboard API",
        description=(
            "Interactive tournament seeding, capacity planning, CP-SAT schedule optimization, "
            "and storm/dropout disruption re-solving service."
        ),
        version="0.1.0",
    )

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.exception_handler(ScenarioNotFoundError)
    async def _handle_not_found(_request: Request, exc: ScenarioNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"error": str(exc.args[0] if exc.args else exc)})

    @application.exception_handler(FileNotFoundError)
    async def _handle_missing_file(_request: Request, exc: FileNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"error": str(exc)})

    @application.exception_handler(ValueError)
    async def _handle_bad_request(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": str(exc)})

    @application.get("/", include_in_schema=False)
    def index() -> Response:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            return JSONResponse(
                status_code=503,
                content={"error": "Dashboard frontend assets not found."},
            )
        return FileResponse(str(index_path), media_type="text/html")

    @application.get("/classic", include_in_schema=False)
    def classic_dashboard() -> Response:
        classic_path = STATIC_DIR / "classic.html"
        if not classic_path.exists():
            return JSONResponse(
                status_code=503,
                content={"error": "Classic dashboard frontend assets not found."},
            )
        return FileResponse(str(classic_path), media_type="text/html")

    @application.get("/api/health")
    def health() -> Response:
        return StrictJSONResponse(
            {
                "status": "ok",
                "service": "diamondops",
                "scenario_count": len(SCENARIO_REGISTRY),
            }
        )

    @application.get("/api/scenarios")
    def scenarios() -> Response:
        return StrictJSONResponse({"scenarios": list_scenarios()})

    @application.get("/api/wizard-tournaments")
    def wizard_tournaments() -> Response:
        return StrictJSONResponse({"tournaments": list_wizard_tournaments()})

    @application.get("/api/overview")
    def overview(
        scenario: str = Query(default="best_case"),
        guarantee: Optional[int] = Query(default=None, ge=1, le=12),
        bracket_size: Optional[int] = Query(default=None, ge=0, le=64),
        bracket_format: Optional[str] = Query(default=None),
        fields_override: Optional[int] = Query(default=None, ge=1, le=40),
        extra_hours: int = Query(default=0, ge=0, le=4),
    ) -> Response:
        payload = get_overview(
            scenario_id=scenario,
            guarantee=guarantee,
            bracket_size=bracket_size,
            bracket_format=bracket_format,
            fields_override=fields_override,
            extra_hours=extra_hours,
        )
        return StrictJSONResponse(payload)

    @application.post("/api/seed")
    def seed(req: SeedRequest) -> Response:
        payload = run_seeding(
            scenario_id=req.scenario_id,
            forfeit_policy=req.forfeit_policy,
            ranking_metric=req.ranking_metric,
            revert_to_head_to_head=req.revert_to_head_to_head,
            pool_winners_seed_first=req.pool_winners_seed_first,
            run_diff_cap=req.run_diff_cap,
            bracket_size=req.bracket_size,
        )
        return StrictJSONResponse(payload)

    @application.post("/api/optimize")
    def optimize(req: OptimizeRequest) -> Response:
        payload = run_optimize(
            scenario_id=req.scenario_id,
            stage=req.stage,
            assign_umpires=req.assign_umpires,
            time_limit_s=req.time_limit_s,
        )
        return StrictJSONResponse(payload)

    @application.post("/api/resolve")
    def resolve(req: ResolveRequest) -> Response:
        payload = run_resolve(
            scenario_id=req.scenario_id,
            now=req.now,
            preset=req.preset,
            closed_field_ids=req.closed_field_ids,
            delay_minutes=req.delay_minutes,
            withdrawn_team_ids=req.withdrawn_team_ids,
            time_limit_s=req.time_limit_s,
        )
        return StrictJSONResponse(payload)

    return application


app = create_app()


def serve_dashboard(
    host: str = "127.0.0.1",
    port: int = 8080,
    open_browser: bool = False,
) -> None:
    url = f"http://{host}:{port}"
    print(f"DiamondOps Director Dashboard running at {url} (OpenAPI docs: {url}/docs)")
    if open_browser:
        webbrowser.open(url)
    uvicorn.run(app, host=host, port=int(port), log_level="info")
