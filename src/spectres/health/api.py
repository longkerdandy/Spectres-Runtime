"""Owner-scoped FastAPI adapter for Core health reads."""

from collections.abc import Callable, Coroutine
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from spectres.health.contracts import BodyMeasurement, DailySummary, HealthPage, SleepSession, WorkoutSummary
from spectres.health.queries import HealthQueryService
from spectres.profile.queries import ProfileHealthContext, UserProfileQueryService


class HealthRoute(APIRoute):
    """Validate requests without reflecting private input values in errors."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the standard route with a sanitized validation response."""
        original = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await original(request)
            except RequestValidationError as exc:
                errors = [{"type": error["type"], "loc": list(error["loc"]), "msg": error["msg"]} for error in exc.errors()]
                return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": errors})

        return handle


def create_router(*, health: HealthQueryService, profile_queries: UserProfileQueryService) -> APIRouter:
    """Build typed self-scoped health context and history routes."""
    router = APIRouter(prefix="/health", tags=["health"], route_class=HealthRoute)

    @router.get("/context", response_model=ProfileHealthContext)
    def get_context(request: Request) -> ProfileHealthContext:
        return profile_queries.health_context(_require_user_id(request))

    @router.get("/daily-summaries", response_model=HealthPage[DailySummary])
    def get_daily_summaries(
        request: Request,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = Query(default=31, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> HealthPage[DailySummary]:
        try:
            return health.daily_summaries(_require_user_id(request), start_day=start_day, end_day=end_day, limit=limit, offset=offset)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @router.get("/body-measurements", response_model=HealthPage[BodyMeasurement])
    def get_body_measurements(
        request: Request,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> HealthPage[BodyMeasurement]:
        try:
            return health.body_measurements(_require_user_id(request), start_time=start_time, end_time=end_time, limit=limit, offset=offset)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @router.get("/sleep-sessions", response_model=HealthPage[SleepSession])
    def get_sleep_sessions(
        request: Request,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> HealthPage[SleepSession]:
        try:
            return health.sleep_sessions(_require_user_id(request), start_time=start_time, end_time=end_time, limit=limit, offset=offset)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    @router.get("/workouts", response_model=HealthPage[WorkoutSummary])
    def get_workouts(
        request: Request,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> HealthPage[WorkoutSummary]:
        try:
            return health.workouts(_require_user_id(request), start_time=start_time, end_time=end_time, limit=limit, offset=offset)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    return router


def _require_user_id(request: Request) -> str:
    user_id = getattr(request.state, "user_id", None)
    if not isinstance(user_id, str) or not user_id or getattr(request.state, "is_internal_service", False):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="authenticated user identity required")
    return user_id
