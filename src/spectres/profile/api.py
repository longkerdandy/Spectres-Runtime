"""Owner-scoped FastAPI adapter for the Core UserProfile domain."""

import logging
from collections.abc import Callable, Coroutine
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from spectres.profile.schemas import (
    BasicProfilePatch,
    BasicProfileResponse,
    PreferenceCategory,
    PreferenceCreate,
    PreferenceListResponse,
    PreferenceResponse,
    PreferenceSentiment,
    PreferenceUpdate,
)
from spectres.profile.services import PreferenceConflictError, PreferenceNotFoundError, PreferenceService, ProfileService

logger = logging.getLogger(__name__)


class ProfileRoute(APIRoute):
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


def create_router(*, profiles: ProfileService, preferences: PreferenceService) -> APIRouter:
    """Build typed self-scoped basic-profile and preference routes."""
    router = APIRouter(prefix="/profile", tags=["profile"], route_class=ProfileRoute)

    @router.get("/basic", response_model=BasicProfileResponse)
    def get_basic(request: Request) -> BasicProfileResponse:
        row = profiles.get(_require_user_id(request))
        return BasicProfileResponse() if row is None else BasicProfileResponse.model_validate(row)

    @router.patch("/basic", response_model=BasicProfileResponse)
    def update_basic(body: BasicProfilePatch, request: Request) -> BasicProfileResponse:
        user_id = _require_user_id(request)
        try:
            row = profiles.update(user_id, body)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
        logger.info("Basic profile updated", extra={"event": "profile_basic_updated", "user_id": user_id})
        return BasicProfileResponse() if row is None else BasicProfileResponse.model_validate(row)

    @router.get("/preferences", response_model=PreferenceListResponse)
    def list_preferences(
        request: Request,
        category: PreferenceCategory | None = None,
        sentiment: PreferenceSentiment | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> PreferenceListResponse:
        page = preferences.list(_require_user_id(request), category=category, sentiment=sentiment, limit=limit, offset=offset)
        return PreferenceListResponse(
            items=[PreferenceResponse.model_validate(row) for row in page.items],
            total=page.total,
            limit=page.limit,
            offset=page.offset,
        )

    @router.post("/preferences", status_code=status.HTTP_201_CREATED, response_model=PreferenceResponse)
    def create_preference(body: PreferenceCreate, request: Request) -> PreferenceResponse:
        user_id = _require_user_id(request)
        try:
            row = preferences.create_explicit(user_id, body)
        except PreferenceConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
        logger.info(
            "Preference created",
            extra={"event": "profile_preference_created", "user_id": user_id, "preference_id": str(row.id)},
        )
        return PreferenceResponse.model_validate(row)

    @router.patch("/preferences/{preference_id}", response_model=PreferenceResponse)
    def update_preference(preference_id: UUID, body: PreferenceUpdate, request: Request) -> PreferenceResponse:
        user_id = _require_user_id(request)
        try:
            row = preferences.update_explicit(user_id, preference_id, body)
        except PreferenceNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except PreferenceConflictError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
        logger.info(
            "Preference updated",
            extra={"event": "profile_preference_updated", "user_id": user_id, "preference_id": str(preference_id)},
        )
        return PreferenceResponse.model_validate(row)

    @router.delete("/preferences/{preference_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_preference(preference_id: UUID, request: Request) -> Response:
        user_id = _require_user_id(request)
        try:
            preferences.delete_explicit(user_id, preference_id)
        except PreferenceNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        logger.info(
            "Preference deleted",
            extra={"event": "profile_preference_deleted", "user_id": user_id, "preference_id": str(preference_id)},
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return router


def _require_user_id(request: Request) -> str:
    user_id = getattr(request.state, "user_id", None)
    if not isinstance(user_id, str) or not user_id or getattr(request.state, "is_internal_service", False):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="authenticated user identity required")
    return user_id
