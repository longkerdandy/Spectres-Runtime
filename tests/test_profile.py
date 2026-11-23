"""Unit tests for typed profile contracts and normalization."""

from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from spectres.profile.normalization import clean_language, clean_note, clean_subject, clean_timezone, normalize_subject
from spectres.profile.schemas import BasicProfilePatch, InferredPreferenceInput, PreferenceCreate, PreferenceUpdate
from spectres.profile.services import PreferenceService, ProfileService

pytestmark = pytest.mark.unit


def test_basic_patch_distinguishes_omitted_fields_from_explicit_null() -> None:
    """Partial-update contracts retain which nullable fields were actually supplied."""
    patch = BasicProfilePatch(preferred_name=None, biography="  A concise biography  ")

    assert patch.model_fields_set == {"preferred_name", "biography"}
    assert patch.preferred_name is None
    assert patch.biography == "A concise biography"
    assert patch.location is None
    assert "location" not in patch.model_fields_set


def test_basic_patch_validates_temporal_timezone_and_language_fields() -> None:
    """Basic values use full dates, IANA timezones, and bounded language tags."""
    with pytest.raises(ValidationError, match="birth_date"):
        BasicProfilePatch(birth_date=date.today() + timedelta(days=1))
    with pytest.raises(ValidationError, match="IANA"):
        BasicProfilePatch(timezone="Mars/Olympus")
    with pytest.raises(ValidationError, match="language tag"):
        BasicProfilePatch(language="not a language")

    patch = BasicProfilePatch(birth_date=date(1990, 1, 2), timezone=" Asia/Shanghai ", language="zh-CN")

    assert patch.birth_date == date(1990, 1, 2)
    assert patch.timezone == "Asia/Shanghai"
    assert patch.language == "zh-CN"


@pytest.mark.parametrize("field", ["preferred_name", "location", "biography"])
def test_basic_text_rejects_blank_but_allows_explicit_clear(field: str) -> None:
    """Blank text is invalid while null remains the explicit clearing operation."""
    with pytest.raises(ValidationError, match="use null to clear"):
        BasicProfilePatch.model_validate({field: "   "})
    assert BasicProfilePatch.model_validate({field: None}).model_dump()[field] is None


def test_basic_patch_rejects_unknown_owner_and_invalid_settings() -> None:
    """Closed schemas reject ownership overrides and unsupported interaction values."""
    with pytest.raises(ValidationError, match="user_id"):
        BasicProfilePatch(user_id="bob")  # type: ignore[call-arg]
    with pytest.raises(ValidationError, match="response_detail"):
        BasicProfilePatch(response_detail="verbose")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="measurement_units"):
        BasicProfilePatch(measurement_units="imperial-us")  # type: ignore[arg-type]


def test_subject_normalization_is_bounded_and_casefolded() -> None:
    """Whitespace/casefold normalization deduplicates without resolving aliases."""
    assert clean_subject("  The   Expanse  ") == "The   Expanse"
    assert normalize_subject("  The   Expanse  ") == "the expanse"
    assert normalize_subject("  STRASSE  ") == "strasse"
    assert normalize_subject("  Straße  ") == "strasse"
    assert normalize_subject("The Expanse") != normalize_subject("Expanse, The")


@pytest.mark.parametrize("value", ["", "   "])
def test_subject_rejects_blank_values(value: str) -> None:
    """A preference must identify one non-empty subject."""
    with pytest.raises(ValueError, match="must not be blank"):
        clean_subject(value)


@pytest.mark.parametrize("category", ["food", "book", "entertainment", "game", "music", "movie", "tv_show"])
def test_every_declared_preference_category_is_accepted(category: str) -> None:
    """The fixed allowlist accepts exactly the initial declared categories."""
    data = PreferenceCreate(category=category, subject="  Example  ", sentiment="like", note="  concise context  ")  # type: ignore[arg-type]

    assert data.category == category
    assert data.subject == "Example"
    assert data.note == "concise context"


def test_preference_contracts_reject_arbitrary_categories_and_owner_fields() -> None:
    """No catch-all category or request-supplied identity can enter the service contract."""
    with pytest.raises(ValidationError, match="category"):
        PreferenceCreate(category="other", subject="Example", sentiment="like")  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="user_id"):
        PreferenceCreate(category="book", subject="Example", sentiment="like", user_id="bob")  # type: ignore[call-arg]
    with pytest.raises(ValidationError, match="sentiment"):
        PreferenceUpdate(sentiment="neutral")  # type: ignore[arg-type]


def test_note_and_rationale_limits_are_enforced() -> None:
    """Bounded context rejects raw-transcript-sized values and blank inference rationale."""
    assert clean_note("   ") is None
    with pytest.raises(ValidationError, match="2000"):
        PreferenceCreate(category="book", subject="Example", sentiment="like", note="x" * 2001)
    with pytest.raises(ValidationError, match="rationale"):
        InferredPreferenceInput(category="book", subject="Example", sentiment="like", rationale="   ")


def test_language_and_timezone_helpers_return_none_for_explicit_clear() -> None:
    """Nullable basic settings preserve an explicit clearing value."""
    assert clean_language(None) is None
    assert clean_timezone(None) is None


def test_domain_services_fail_closed_before_database_work_for_missing_owner() -> None:
    """Empty runtime identity cannot reach a profile database session."""
    session_factory = MagicMock()
    profiles = ProfileService(session_factory)
    preferences = PreferenceService(session_factory)

    with pytest.raises(PermissionError, match="verified profile owner"):
        profiles.get("")
    with pytest.raises(PermissionError, match="verified profile owner"):
        preferences.list("")
    session_factory.assert_not_called()
