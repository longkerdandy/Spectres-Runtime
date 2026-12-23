"""Thin Agno adapter for bounded, owner-scoped health reads."""

import logging
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from agno.run import RunContext
from agno.tools.toolkit import Toolkit
from pydantic import ValidationError

from spectres.health.queries import HealthQueryService, validate_limit
from spectres.logging import bind_trace, current_trace_id, new_trace
from spectres.profile.queries import UserProfileQueryService

logger = logging.getLogger(__name__)


class HealthToolkit(Toolkit):
    """Expose only on-demand reads of the current owner's health data."""

    def __init__(self, *, health: HealthQueryService, profile_queries: UserProfileQueryService) -> None:
        """Reuse the Core composition root's shared health query services."""
        self._health = health
        self._profile_queries = profile_queries
        super().__init__(
            name="health",
            tools=[
                self.get_health_context,
                self.get_daily_health_summaries,
                self.get_body_measurements,
                self.get_sleep_sessions,
                self.get_workouts,
            ],
        )

    def get_health_context(self, run_context: RunContext) -> dict[str, Any]:
        """Read current demographics, height, activity goals, and latest weight.

        Use for current health context. Missing values are null and do not mean zero.
        This performs no Provider request and no data mutation.
        """

        def read(owner: str) -> dict[str, Any]:
            return self._profile_queries.health_context(owner).model_dump(mode="json")

        return self._execute("get_health_context", run_context, read)

    def get_daily_health_summaries(
        self,
        run_context: RunContext,
        start_day: date | None = None,
        end_day: date | None = None,
        limit: int = 31,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Read one bounded page of canonical daily health summaries.

        Day bounds are inclusive. Results are newest first. Use offset for more pages
        and report actual date coverage instead of assuming the page is complete.
        """

        def read(owner: str) -> dict[str, Any]:
            validate_limit(limit, maximum=100)
            page = self._health.daily_summaries(owner, start_day=start_day, end_day=end_day, limit=limit, offset=offset)
            return page.model_dump(mode="json")

        return self._execute("get_daily_health_summaries", run_context, read)

    def get_body_measurements(
        self,
        run_context: RunContext,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Read one bounded page of weight and body-composition history.

        Time filters must be timezone-aware and are inclusive. Results are newest first.
        """

        def read(owner: str) -> dict[str, Any]:
            validate_limit(limit, maximum=100)
            page = self._health.body_measurements(owner, start_time=start_time, end_time=end_time, limit=limit, offset=offset)
            return page.model_dump(mode="json")

        return self._execute("get_body_measurements", run_context, read)

    def get_sleep_sessions(
        self,
        run_context: RunContext,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Read one bounded page of sleep-session history.

        Time filters must be timezone-aware and are inclusive. Null sleep metrics are
        unavailable values, not zero measurements.
        """

        def read(owner: str) -> dict[str, Any]:
            validate_limit(limit, maximum=100)
            page = self._health.sleep_sessions(owner, start_time=start_time, end_time=end_time, limit=limit, offset=offset)
            return page.model_dump(mode="json")

        return self._execute("get_sleep_sessions", run_context, read)

    def get_workouts(
        self,
        run_context: RunContext,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Read one bounded page of workout summaries.

        Time filters must be timezone-aware and are inclusive. Do not sum overlapping
        records or invent cross-Provider deduplication.
        """

        def read(owner: str) -> dict[str, Any]:
            validate_limit(limit, maximum=100)
            page = self._health.workouts(owner, start_time=start_time, end_time=end_time, limit=limit, offset=offset)
            return page.model_dump(mode="json")

        return self._execute("get_workouts", run_context, read)

    def _execute(
        self,
        tool: str,
        run_context: RunContext | None,
        action: Callable[[str], dict[str, Any]],
    ) -> dict[str, Any]:
        try:
            return {"ok": True, "data": action(_run_user_id(run_context))}
        except PermissionError:
            return _tool_error("authentication_required", "A verified run owner is required")
        except (ValidationError, ValueError):
            return _tool_error("validation_error", "Invalid health query; check timezone-aware ranges, limit, and offset")
        except Exception:
            trace_id = current_trace_id()
            if trace_id is None:
                trace_id = new_trace()
                bind_trace(trace_id)
            logger.error("Health tool call failed", extra={"event": "health_tool_failed", "tool": tool})
            return _tool_error("internal_error", "Health tool failed unexpectedly", trace_id=trace_id)


def _tool_error(error_type: str, message: str, *, trace_id: str | None = None) -> dict[str, Any]:
    error: dict[str, str] = {"type": error_type, "message": message}
    if trace_id is not None:
        error["trace_id"] = trace_id
    return {"ok": False, "error": error}


def _run_user_id(run_context: RunContext | None) -> str:
    if run_context is None or not run_context.user_id:
        raise PermissionError("verified run owner is required")
    return run_context.user_id
