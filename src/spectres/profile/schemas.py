"""Typed inputs and allowlisted responses for the Core UserProfile API."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from spectres.profile.normalization import clean_language, clean_note, clean_subject, clean_timezone, normalize_subject

Sex = Literal["female", "male", "other"]
ResponseDetail = Literal["auto", "concise", "detailed"]
MeasurementUnits = Literal["metric", "imperial"]
PreferenceCategory = Literal["food", "book", "entertainment", "game", "music", "movie", "tv_show"]
PreferenceSentiment = Literal["like", "dislike"]


class ProfileInput(BaseModel):
    """Reject undeclared fields, including payload-supplied ownership."""

    model_config = ConfigDict(extra="forbid")


class BasicProfilePatch(ProfileInput):
    """Fields supplied to one partial basic-profile update."""

    preferred_name: str | None = Field(default=None, max_length=200)
    birth_date: date | None = None
    sex: Sex | None = None
    location: str | None = Field(default=None, max_length=200)
    timezone: str | None = Field(default=None, max_length=64)
    biography: str | None = Field(default=None, max_length=5000)
    language: str | None = Field(default=None, max_length=32)
    response_detail: ResponseDetail | None = None
    measurement_units: MeasurementUnits | None = None

    @field_validator("preferred_name", "location", "biography")
    @classmethod
    def nonblank_text(cls, value: str | None) -> str | None:
        """Trim textual fields and reject blank values instead of storing them."""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("text profile values must not be blank; use null to clear")
        return cleaned

    @field_validator("birth_date")
    @classmethod
    def not_future_birth_date(cls, value: date | None) -> date | None:
        """Reject a birth date after the current local date."""
        if value is not None and value > date.today():
            raise ValueError("birth_date must not be in the future")
        return value

    _timezone = field_validator("timezone")(clean_timezone)
    _language = field_validator("language")(clean_language)


class BasicProfileResponse(BaseModel):
    """Current basic values, or an unpersisted empty/default representation."""

    model_config = ConfigDict(from_attributes=True)

    preferred_name: str | None = None
    birth_date: date | None = None
    sex: Sex | None = None
    location: str | None = None
    timezone: str | None = None
    biography: str | None = None
    language: str | None = None
    response_detail: ResponseDetail = "auto"
    measurement_units: MeasurementUnits = "metric"
    created_at: datetime | None = None
    updated_at: datetime | None = None


class PreferenceCreate(ProfileInput):
    """One explicit preference creation."""

    category: PreferenceCategory
    subject: str = Field(min_length=1, max_length=200)
    sentiment: PreferenceSentiment
    note: str | None = Field(default=None, max_length=2000)

    _subject = field_validator("subject")(clean_subject)
    _note = field_validator("note")(clean_note)


class PreferenceUpdate(ProfileInput):
    """One owner correction; omitted fields preserve current values."""

    subject: str | None = Field(default=None, min_length=1, max_length=200)
    sentiment: PreferenceSentiment | None = None
    note: str | None = Field(default=None, max_length=2000)

    _subject = field_validator("subject")(clean_subject)
    _note = field_validator("note")(clean_note)


class PreferenceSearchInput(ProfileInput):
    """One bounded owner/category preference search from an Agent run."""

    category: PreferenceCategory
    subject_query: str | None = Field(default=None, min_length=1, max_length=200)
    sentiment: PreferenceSentiment | None = None
    limit: int = Field(default=50, ge=1, le=200)

    @field_validator("subject_query")
    @classmethod
    def normalized_query(cls, value: str | None) -> str | None:
        """Match normalized substrings without accepting blank queries."""
        if value is None:
            return None
        return normalize_subject(value)


class ExplicitPreferenceInput(PreferenceCreate):
    """One conversation-authorized explicit write, optionally targeting an id."""

    preference_id: uuid.UUID | None = None


class DeletePreferenceInput(ProfileInput):
    """One owner-matched explicit preference deletion."""

    preference_id: uuid.UUID


class InferredPreferenceInput(ProfileInput):
    """One bounded inference that cannot delete or reverse sentiment."""

    category: PreferenceCategory
    subject: str = Field(min_length=1, max_length=200)
    sentiment: PreferenceSentiment
    rationale: str = Field(min_length=1, max_length=2000)

    _subject = field_validator("subject")(clean_subject)

    @field_validator("rationale")
    @classmethod
    def required_rationale(cls, value: str) -> str:
        """Require concise non-empty inference context."""
        cleaned = clean_note(value, field="rationale")
        if cleaned is None:
            raise ValueError("preference rationale must not be blank")
        return cleaned


class PreferenceResponse(BaseModel):
    """Allowlisted current preference fields without owner or normalization key."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category: PreferenceCategory
    subject: str
    sentiment: PreferenceSentiment
    note: str | None
    created_at: datetime
    updated_at: datetime


class PreferenceListResponse(BaseModel):
    """One bounded owner-scoped preference page."""

    items: list[PreferenceResponse]
    total: int
    limit: int
    offset: int
