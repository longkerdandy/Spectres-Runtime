"""Thin Agno adapter for bounded, owner-scoped preference Tools."""

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID

from agno.run import RunContext
from agno.tools.toolkit import Toolkit
from pydantic import ValidationError

from spectres.logging import bind_trace, current_trace_id, new_trace
from spectres.profile.schemas import (
    DeletePreferenceInput,
    ExplicitPreferenceInput,
    InferredPreferenceInput,
    PreferenceCategory,
    PreferenceResponse,
    PreferenceSearchInput,
    PreferenceSentiment,
)
from spectres.profile.services import (
    ExplicitConfirmationRequiredError,
    PreferenceConflictError,
    PreferenceNotFoundError,
    PreferenceService,
)

logger = logging.getLogger(__name__)


class ProfileToolkit(Toolkit):
    """Expose only preference reads and domain-authorized preference mutations."""

    def __init__(self, *, preferences: PreferenceService) -> None:
        """Reuse the Core composition root's preference service."""
        self._preferences = preferences
        super().__init__(
            name="profile",
            tools=[
                self.search_preferences,
                self.apply_explicit_preference,
                self.delete_explicit_preference,
                self.record_inferred_preference,
            ],
        )

    def search_preferences(
        self,
        run_context: RunContext,
        category: PreferenceCategory,
        subject_query: str | None = None,
        sentiment: PreferenceSentiment | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Search the current owner's preferences in one declared category.

        Use before every preference mutation and for on-demand recommendations.
        Subject matching is a normalized substring lookup. Returns at most 200
        independent entries and never exposes owner ids or normalization keys.
        """

        def search(owner: str) -> dict[str, Any]:
            data = PreferenceSearchInput(category=category, subject_query=subject_query, sentiment=sentiment, limit=limit)
            page = self._preferences.list(
                owner,
                category=data.category,
                subject_query=data.subject_query,
                sentiment=data.sentiment,
                limit=data.limit,
            )
            return {
                "items": [_preference_json(row) for row in page.items],
                "total": page.total,
                "limit": page.limit,
                "offset": page.offset,
            }

        return self._execute("search_preferences", run_context, search)

    def apply_explicit_preference(
        self,
        run_context: RunContext,
        category: PreferenceCategory,
        subject: str,
        sentiment: PreferenceSentiment,
        note: str | None = None,
        preference_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Create, correct, or reverse one explicitly stated preference.

        Search first and pass the matched preference id when correcting or
        reversing an existing entry. Use only for an explicit like, dislike,
        correction, or sentiment reversal in the current conversation. An
        omitted note preserves existing context; an empty note explicitly clears it.
        """

        def apply(owner: str) -> dict[str, Any]:
            arguments: dict[str, Any] = {"category": category, "subject": subject, "sentiment": sentiment, "preference_id": preference_id}
            if note is not None:
                arguments["note"] = note
            data = ExplicitPreferenceInput.model_validate(arguments)
            result = self._preferences.apply_explicit(owner, data)
            return {"operation": result.operation, "preference": _preference_json(result.entry)}

        return self._execute("apply_explicit_preference", run_context, apply)

    def delete_explicit_preference(self, run_context: RunContext, preference_id: UUID) -> dict[str, Any]:
        """Delete one owner-matched preference after an explicit user request.

        Search first and use the exact matched id. "No longer like" removes the
        existing like without creating a dislike. Ask for clarification when
        the subject or matched entry is ambiguous.
        """

        def delete(owner: str) -> dict[str, Any]:
            data = DeletePreferenceInput(preference_id=preference_id)
            row = self._preferences.delete_explicit(owner, data.preference_id)
            return {"deleted_id": str(row.id), "category": row.category, "subject": row.subject}

        return self._execute("delete_explicit_preference", run_context, delete)

    def record_inferred_preference(
        self,
        run_context: RunContext,
        category: PreferenceCategory,
        subject: str,
        sentiment: PreferenceSentiment,
        rationale: str,
    ) -> dict[str, Any]:
        """Record one bounded inference supported by repeated evidence.

        Do not infer from a recommendation request or one observed action. This
        operation only creates a missing entry or merges new same-sentiment
        context. It cannot delete or reverse sentiment; conflicting inference
        requires explicit user confirmation.
        """

        def record(owner: str) -> dict[str, Any]:
            data = InferredPreferenceInput(category=category, subject=subject, sentiment=sentiment, rationale=rationale)
            result = self._preferences.apply_inferred(owner, data)
            return {"operation": result.operation, "preference": _preference_json(result.entry)}

        return self._execute("record_inferred_preference", run_context, record)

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
        except PreferenceNotFoundError:
            return _tool_error("preference_not_found", "Preference not found")
        except PreferenceConflictError:
            return _tool_error("preference_conflict", "Preference already exists for this category and subject")
        except ExplicitConfirmationRequiredError:
            return _tool_error(
                "explicit_confirmation_required",
                "Explicit user input is required to reverse preference sentiment",
            )
        except (ValidationError, ValueError):
            return _tool_error(
                "validation_error",
                "Invalid preference input; check the category, sentiment, UUID, subject, note, rationale, and limit",
            )
        except Exception:
            trace_id = current_trace_id()
            if trace_id is None:
                trace_id = new_trace()
                bind_trace(trace_id)
            logger.error("Profile tool call failed", extra={"event": "profile_tool_failed", "tool": tool})
            return _tool_error("internal_error", "Profile tool failed unexpectedly", trace_id=trace_id)


def _preference_json(row: object) -> dict[str, Any]:
    return PreferenceResponse.model_validate(row).model_dump(mode="json")


def _tool_error(error_type: str, message: str, *, trace_id: str | None = None) -> dict[str, Any]:
    error: dict[str, str] = {"type": error_type, "message": message}
    if trace_id is not None:
        error["trace_id"] = trace_id
    return {"ok": False, "error": error}


def _run_user_id(run_context: RunContext | None) -> str:
    if run_context is None or not run_context.user_id:
        raise PermissionError("verified run owner is required")
    return run_context.user_id
