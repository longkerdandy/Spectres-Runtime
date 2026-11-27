"""Domain services for current basic information and preference entries."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from spectres.profile.models import ProfileBasic, ProfilePreference
from spectres.profile.normalization import clean_note, clean_subject, normalize_subject
from spectres.profile.schemas import (
    BasicProfilePatch,
    ExplicitPreferenceInput,
    InferredPreferenceInput,
    PreferenceCategory,
    PreferenceCreate,
    PreferenceSentiment,
    PreferenceUpdate,
)

PreferenceOperation = Literal["created", "updated", "unchanged"]


class PreferenceNotFoundError(LookupError):
    """The requested preference id is absent or belongs to another owner."""


class PreferenceConflictError(ValueError):
    """The normalized preference identity already exists for this owner."""


class ExplicitConfirmationRequiredError(ValueError):
    """An inference attempted to contradict an existing preference."""


@dataclass(frozen=True)
class PreferenceMutation:
    """One persisted entry and its safe mutation outcome."""

    entry: ProfilePreference
    operation: PreferenceOperation


@dataclass(frozen=True)
class PreferencePage:
    """Detached entries and pagination metadata for one owner."""

    items: list[ProfilePreference]
    total: int
    limit: int
    offset: int


class ProfileService:
    """Own all authoritative basic-profile reads and manual writes."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Inject the Core composition root's shared session factory."""
        self._session_factory = session_factory

    def get(self, user_id: str) -> ProfileBasic | None:
        """Return the current basic row only for the verified owner."""
        owner = _require_owner(user_id)
        with self._session_factory() as session:
            row = session.get(ProfileBasic, owner)
            if row is not None:
                session.expunge(row)
            return row

    def update(self, user_id: str, patch: BasicProfilePatch) -> ProfileBasic | None:
        """Update supplied fields while preserving every omitted current field."""
        owner = _require_owner(user_id)
        supplied = patch.model_fields_set
        for field in ("response_detail", "measurement_units"):
            if field in supplied and getattr(patch, field) is None:
                raise ValueError(f"{field} cannot be cleared")
        if not supplied:
            return self.get(owner)
        with self._session_factory() as session, session.begin():
            row = session.get(ProfileBasic, owner, with_for_update=True)
            if row is None:
                row = ProfileBasic(user_id=owner)
                session.add(row)
            for field in supplied:
                setattr(row, field, getattr(patch, field))
            session.flush()
            session.refresh(row)
            session.expunge(row)
            return row


class PreferenceService:
    """Own all UI and Agent preference reads and writes."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        """Inject the Core composition root's shared session factory."""
        self._session_factory = session_factory

    def list(
        self,
        user_id: str,
        *,
        category: PreferenceCategory | None = None,
        subject_query: str | None = None,
        sentiment: PreferenceSentiment | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> PreferencePage:
        """Return one bounded, stable owner-scoped preference page."""
        owner = _require_owner(user_id)
        if not 1 <= limit <= 200:
            raise ValueError("preference limit must be between 1 and 200")
        if offset < 0:
            raise ValueError("preference offset must be nonnegative")
        filters = [ProfilePreference.user_id == owner]
        if category is not None:
            filters.append(ProfilePreference.category == category)
        if subject_query is not None:
            filters.append(ProfilePreference.normalized_subject.contains(normalize_subject(subject_query), autoescape=True))
        if sentiment is not None:
            filters.append(ProfilePreference.sentiment == sentiment)
        with self._session_factory() as session:
            rows = list(session.scalars(select(ProfilePreference).where(*filters).order_by(ProfilePreference.updated_at.desc(), ProfilePreference.id).limit(limit).offset(offset)))
            total = session.scalar(select(func.count()).select_from(ProfilePreference).where(*filters))
            for row in rows:
                session.expunge(row)
            return PreferencePage(items=rows, total=total or 0, limit=limit, offset=offset)

    def create_explicit(self, user_id: str, data: PreferenceCreate) -> ProfilePreference:
        """Create one independent UI preference or report a normalized conflict."""
        owner = _require_owner(user_id)
        try:
            with self._session_factory() as session, session.begin():
                row = _new_preference(owner, data.category, data.subject, data.sentiment, data.note)
                session.add(row)
                session.flush()
                session.refresh(row)
                session.expunge(row)
                return row
        except IntegrityError as exc:
            raise PreferenceConflictError("preference already exists for this category and subject") from exc

    def update_explicit(self, user_id: str, preference_id: UUID, patch: PreferenceUpdate) -> ProfilePreference:
        """Correct one owner-matched entry without touching unrelated entries."""
        owner = _require_owner(user_id)
        try:
            with self._session_factory() as session, session.begin():
                row = _owned_by_id(session, owner, preference_id)
                supplied = patch.model_fields_set
                if "subject" in supplied:
                    if patch.subject is None:
                        raise ValueError("preference subject cannot be cleared")
                    row.subject = clean_subject(patch.subject)
                    row.normalized_subject = normalize_subject(patch.subject)
                if "sentiment" in supplied:
                    if patch.sentiment is None:
                        raise ValueError("preference sentiment cannot be cleared")
                    row.sentiment = patch.sentiment
                if "note" in supplied:
                    row.note = clean_note(patch.note)
                session.flush()
                session.refresh(row)
                session.expunge(row)
                return row
        except IntegrityError as exc:
            raise PreferenceConflictError("preference already exists for this category and subject") from exc

    def delete_explicit(self, user_id: str, preference_id: UUID) -> ProfilePreference:
        """Permanently delete one owner-matched current preference."""
        owner = _require_owner(user_id)
        with self._session_factory() as session, session.begin():
            row = _owned_by_id(session, owner, preference_id)
            session.delete(row)
            session.flush()
            session.expunge(row)
            return row

    def apply_explicit(self, user_id: str, data: ExplicitPreferenceInput) -> PreferenceMutation:
        """Create, refine, or reverse one explicitly confirmed conversation entry."""
        owner = _require_owner(user_id)
        try:
            with self._session_factory() as session, session.begin():
                row = _owned_by_id(session, owner, data.preference_id) if data.preference_id is not None else _by_normalized_subject(session, owner, data.category, data.subject, for_update=True)
                if row is None:
                    row = _new_preference(owner, data.category, data.subject, data.sentiment, data.note)
                    session.add(row)
                    operation: PreferenceOperation = "created"
                else:
                    if row.category != data.category:
                        raise ValueError("preference category does not match the targeted entry")
                    operation = "updated" if _apply_explicit_values(row, data) else "unchanged"
                session.flush()
                session.refresh(row)
                session.expunge(row)
                return PreferenceMutation(entry=row, operation=operation)
        except IntegrityError as exc:
            raise PreferenceConflictError("preference already exists for this category and subject") from exc

    def apply_inferred(self, user_id: str, data: InferredPreferenceInput) -> PreferenceMutation:
        """Create a missing inference or merge same-sentiment context idempotently."""
        owner = _require_owner(user_id)
        rationale = clean_note(data.rationale, field="rationale")
        if rationale is None:
            raise ValueError("preference rationale must not be blank")
        try:
            with self._session_factory() as session, session.begin():
                row = _by_normalized_subject(session, owner, data.category, data.subject, for_update=True)
                if row is None:
                    row = _new_preference(owner, data.category, data.subject, data.sentiment, rationale)
                    session.add(row)
                    operation: PreferenceOperation = "created"
                else:
                    if row.sentiment != data.sentiment:
                        raise ExplicitConfirmationRequiredError("explicit user input is required to reverse preference sentiment")
                    merged = _merge_note(row.note, rationale)
                    if merged == row.note:
                        operation = "unchanged"
                    else:
                        row.note = merged
                        operation = "updated"
                session.flush()
                session.refresh(row)
                session.expunge(row)
                return PreferenceMutation(entry=row, operation=operation)
        except IntegrityError as exc:
            raise PreferenceConflictError("preference already exists for this category and subject") from exc


def _require_owner(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id:
        raise PermissionError("verified profile owner is required")
    return user_id


def _new_preference(owner: str, category: str, subject: str, sentiment: str, note: str | None) -> ProfilePreference:
    return ProfilePreference(
        user_id=owner,
        category=category,
        subject=clean_subject(subject),
        normalized_subject=normalize_subject(subject),
        sentiment=sentiment,
        note=clean_note(note),
    )


def _owned_by_id(session: Session, owner: str, preference_id: UUID) -> ProfilePreference:
    row = session.scalar(select(ProfilePreference).where(ProfilePreference.id == preference_id, ProfilePreference.user_id == owner).with_for_update())
    if row is None:
        raise PreferenceNotFoundError("preference not found")
    return row


def _by_normalized_subject(session: Session, owner: str, category: str, subject: str, *, for_update: bool) -> ProfilePreference | None:
    statement = select(ProfilePreference).where(
        ProfilePreference.user_id == owner,
        ProfilePreference.category == category,
        ProfilePreference.normalized_subject == normalize_subject(subject),
    )
    if for_update:
        statement = statement.with_for_update()
    return session.scalar(statement)


def _apply_explicit_values(row: ProfilePreference, data: ExplicitPreferenceInput) -> bool:
    before = (row.subject, row.normalized_subject, row.sentiment, row.note)
    row.subject = clean_subject(data.subject)
    row.normalized_subject = normalize_subject(data.subject)
    row.sentiment = data.sentiment
    if "note" in data.model_fields_set:
        row.note = clean_note(data.note)
    return before != (row.subject, row.normalized_subject, row.sentiment, row.note)


def _merge_note(existing: str | None, rationale: str) -> str:
    if existing is None:
        return rationale
    if rationale in existing.splitlines():
        return existing
    merged = f"{existing}\n{rationale}"
    if len(merged) > 2000:
        raise ValueError("preference note must not exceed 2000 characters after merging")
    return merged
